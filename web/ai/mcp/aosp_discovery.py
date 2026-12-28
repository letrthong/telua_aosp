"""AOSP tree & subfolder discovery helpers extracted from telua_mcp_skill.py."""

from datetime import datetime
import hashlib
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _mcp_facade():
    """Late import of telua_mcp_skill so unittest mock.patch on the facade always applies."""
    try:
        from .. import telua_mcp_skill as ms
    except ImportError:
        import telua_mcp_skill as ms
    return ms


def _estimate_indexable_dir_size(
    path: Path,
    *,
    deadline: Optional[float] = None,
    max_file_bytes: int = 2 * 1024 * 1024,
) -> Tuple[int, int, bool]:
    """Fast iterative size & file-count scan of indexable (`SKILL_VALID_EXTS`) files under `path`.

    Skips `SKILL_IGNORE_DIRS`, hidden dirs, and symlinks so numbers match actual VectorDB sync.
    Returns ``(total_bytes, file_count, timed_out)``.
    """
    _ms = _mcp_facade()
    SKILL_IGNORE_DIRS = _ms.SKILL_IGNORE_DIRS
    SKILL_VALID_EXTS = _ms.SKILL_VALID_EXTS
    if not path.is_dir():
        return 0, 0, False
    total_bytes = 0
    file_count = 0
    stack = [str(path)]
    ignore_low = {d.lower() for d in SKILL_IGNORE_DIRS}
    while stack:
        if deadline is not None and time.monotonic() >= deadline:
            return total_bytes, file_count, True
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if name.lower() not in ignore_low:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            ext = os.path.splitext(name)[1].lower()
                            if ext not in SKILL_VALID_EXTS:
                                continue
                            sz = entry.stat(follow_symlinks=False).st_size
                            if sz <= max_file_bytes:
                                total_bytes += sz
                                file_count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, file_count, False


def discover_aosp_subfolders(
    root_path: str,
    base_project: str = "aosp_aaos",
    base_version: str = "",
    max_size_mb: int = 0,
    max_depth: int = 3,
) -> Tuple[Optional[dict], str]:
    """Subfolder discovery for splitting a large AOSP/code tree into isolated Knowledge Sources & shards.

    When ``max_size_mb > 0`` (e.g. 40 MB), estimates indexable code/doc size per subfolder and
    recursively splits any non-heavy folder exceeding ``max_size_mb`` (up to ``max_depth`` levels)
    so each resulting ChromaDB shard stays compact (~300–400 MB) and fast to repair/re-sync.
    """
    _ms = _mcp_facade()
    SKILL_IGNORE_DIRS = _ms.SKILL_IGNORE_DIRS
    _AOSP_HEAVY_SKIP_DIRS = _ms._AOSP_HEAVY_SKIP_DIRS
    _AOSP_MARKER_DIRS = _ms._AOSP_MARKER_DIRS
    _AOSP_RECOMMENDED_RELPATHS = _ms._AOSP_RECOMMENDED_RELPATHS
    _estimate_indexable_dir_size = _ms._estimate_indexable_dir_size
    _format_bytes = _ms._format_bytes
    _repo_root = _ms._repo_root
    detect_aosp_version_from_path = _ms.detect_aosp_version_from_path
    get_all_configured_sources = _ms.get_all_configured_sources
    raw = str(root_path or "").strip()
    if not raw:
        return None, "Please enter a local folder path first (e.g. /home/dev/aosp_a16)."

    p = Path(raw)
    if not p.is_dir():
        p = (_repo_root() / raw).resolve()
    if not p.is_dir():
        return None, f"Directory not found on disk: {raw}"

    p = p.resolve()
    detected = detect_aosp_version_from_path(p)
    clean_proj = re.sub(r"[^a-z0-9_\-]", "_", str(base_project or "aosp_aaos").strip().lower()).strip("_") or "aosp_aaos"
    if clean_proj == "__manage__":
        clean_proj = "aosp_aaos"
    eff_ver = str(base_version or "").strip().lower()
    if eff_ver in ("", "auto", "__manage__", "custom"):
        eff_ver = str(detected.get("aosp_version") or "").strip().lower()

    try:
        limit_mb = max(0, min(int(max_size_mb or 0), 2000))
    except (TypeError, ValueError):
        limit_mb = 0
    limit_bytes = limit_mb * 1024 * 1024
    max_split_depth = max(1, min(int(max_depth or 3), 5))
    scan_deadline = time.monotonic() + 8.0 if limit_mb > 0 else None
    ignore_low = {d.lower() for d in SKILL_IGNORE_DIRS}

    existing_paths = set()
    for s in get_all_configured_sources():
        rp = str(s.get("resolved_path") or "").strip()
        if rp:
            try:
                existing_paths.add(str(Path(rp).resolve()).lower())
            except Exception:
                existing_paths.add(rp.lower())

    top_dirs = []
    try:
        with os.scandir(str(p)) as it:
            for entry in it:
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                top_dirs.append(entry.name)
    except OSError as exc:
        return None, f"Cannot list directory '{p}': {exc}"

    top_set = set(top_dirs)
    is_aosp = len(top_set & _AOSP_MARKER_DIRS) >= 2
    root_label = p.name or "source"
    candidates: List[dict] = []
    seen_rel = set()
    try:
        from ..db import shard_key as _shard_key
    except ImportError:
        from db import shard_key as _shard_key

    def _make_candidate_entry(
        rel_norm: str,
        full: Path,
        recommended: bool,
        heavy: bool,
        reason: str,
        *,
        size_bytes: Optional[int] = None,
        file_count: Optional[int] = None,
        auto_split: bool = False,
        over_limit: bool = False,
    ) -> dict:
        slug = re.sub(r"[^a-z0-9_]+", "_", rel_norm.lower()).strip("_")
        # Preserve tail segments when deep paths exceed 28 chars so sibling shards never collide
        if len(slug) > 28:
            parts = [pt for pt in rel_norm.lower().split("/") if pt]
            tail = "_".join(re.sub(r"[^a-z0-9]+", "", pt)[:10] for pt in parts[-3:])
            short_slug = tail[:28].strip("_") or slug[:28].strip("_") or "sub"
        else:
            short_slug = slug or "sub"
        shard_proj = f"{clean_proj}_{short_slug}"
        est_vdb_human = _format_bytes(int(size_bytes * 9)) if size_bytes is not None and size_bytes > 0 else ""
        return {
            "rel_path": rel_norm,
            "full_path": str(full),
            "suggested_name": f"{root_label} · {rel_norm}",
            "suggested_id": re.sub(r"[^a-z0-9_]+", "_", f"{root_label}_{rel_norm}".lower()).strip("_")[:64],
            "suggested_shard_project": shard_proj,
            "isolated_shard_key": _shard_key(shard_proj, eff_ver),
            "shared_shard_key": _shard_key(clean_proj, eff_ver),
            "recommended": recommended,
            "heavy": heavy,
            "reason": reason,
            "already_added": str(full).lower() in existing_paths,
            "size_bytes": size_bytes,
            "size_human": _format_bytes(size_bytes) if size_bytes is not None else "",
            "file_count": file_count,
            "est_vdb_human": est_vdb_human,
            "auto_split": auto_split,
            "over_limit": over_limit,
        }

    def _add_candidate(rel: str, recommended: bool, heavy: bool, reason: str, _depth: int = 0, _auto_split: bool = False):
        rel_norm = rel.replace("\\", "/").strip("/")
        if not rel_norm or rel_norm in seen_rel:
            return
        full = (p / rel_norm).resolve()
        if not full.is_dir():
            return

        if limit_mb <= 0 or heavy:
            seen_rel.add(rel_norm)
            candidates.append(_make_candidate_entry(rel_norm, full, recommended, heavy, reason))
            return

        sz_b, f_cnt, timed_out = _estimate_indexable_dir_size(full, deadline=scan_deadline)
        # Skip empty folders generated during recursive auto-splitting
        if _auto_split and f_cnt == 0:
            return

        if sz_b > limit_bytes and _depth < max_split_depth and not timed_out:
            child_dirs = []
            try:
                with os.scandir(str(full)) as cit:
                    for ce in cit:
                        if ce.name.startswith(".") or ce.is_symlink():
                            continue
                        if ce.is_dir(follow_symlinks=False) and ce.name.lower() not in ignore_low:
                            child_dirs.append(ce.name)
            except OSError:
                child_dirs = []
            # Recursively split when folder has manageable immediate children (1..30)
            if 1 <= len(child_dirs) <= 30:
                before_len = len(candidates)
                for cn in sorted(child_dirs):
                    _add_candidate(
                        f"{rel_norm}/{cn}",
                        recommended=recommended,
                        heavy=False,
                        reason=f"Auto-split from {rel_norm} (>{limit_mb} MB)",
                        _depth=_depth + 1,
                        _auto_split=True,
                    )
                if len(candidates) > before_len:
                    return

        seen_rel.add(rel_norm)
        candidates.append(_make_candidate_entry(
            rel_norm,
            full,
            recommended=(recommended and f_cnt > 0),
            heavy=heavy,
            reason=reason,
            size_bytes=sz_b,
            file_count=f_cnt,
            auto_split=_auto_split,
            over_limit=(sz_b > limit_bytes),
        ))

    if is_aosp:
        # 1. Curated AOSP engineering domain subfolders
        covered_tops = set()
        for rel, desc in _AOSP_RECOMMENDED_RELPATHS:
            if (p / rel).is_dir():
                _add_candidate(rel, recommended=True, heavy=False, reason=desc)
                covered_tops.add(rel.split("/")[0])

        # 1b. Expand vendor/<oem_dir> children as recommended OEM vendor subfolders
        vendor_dir = p / "vendor"
        if vendor_dir.is_dir():
            try:
                v_children = sorted(
                    e.name for e in os.scandir(str(vendor_dir))
                    if not e.name.startswith(".") and e.is_dir(follow_symlinks=False)
                )
            except OSError:
                v_children = []
            if v_children:
                for vc in v_children:
                    _add_candidate(f"vendor/{vc}", recommended=True, heavy=False, reason="OEM / vendor implementation")
                covered_tops.add("vendor")

        # 2. Remaining top-level directories (mark heavy/noisy AOSP dirs clearly)
        for td_name in sorted(top_dirs):
            if td_name in covered_tops:
                continue
            low = td_name.lower()
            if low in _AOSP_HEAVY_SKIP_DIRS:
                _add_candidate(td_name, recommended=False, heavy=True, reason="Heavy / noisy AOSP dir — skip unless needed")
            else:
                _add_candidate(td_name, recommended=False, heavy=False, reason="Optional AOSP top-level folder")
    else:
        ignore_non_aosp = {"node_modules", "__pycache__", "out", "dist", "build", "target", "venv"}
        for td_name in sorted(top_dirs):
            low = td_name.lower()
            is_heavy = low in ignore_non_aosp or low in _AOSP_HEAVY_SKIP_DIRS or low in ignore_low
            _add_candidate(
                td_name,
                recommended=not is_heavy,
                heavy=is_heavy,
                reason="Build/test/vendor folder — usually skip" if is_heavy else "Subfolder",
            )

    total_bytes = sum(int(c.get("size_bytes") or 0) for c in candidates if c.get("size_bytes") is not None)
    return {
        "root_path": str(p),
        "root_name": root_label,
        "is_aosp": is_aosp,
        "base_project": clean_proj,
        "detected_version": eff_ver,
        "max_size_mb": limit_mb,
        "total_size_bytes": total_bytes,
        "total_size_human": _format_bytes(total_bytes) if total_bytes > 0 else "",
        "subfolders": candidates,
        "recommended_count": sum(1 for c in candidates if c["recommended"] and not c["already_added"]),
    }, ""

