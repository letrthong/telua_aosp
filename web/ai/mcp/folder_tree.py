"""Adaptive subfolder splitting & folder-tree inspection for large AOSP / code sources."""

import logging
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_log = logging.getLogger("telua.ai.mcp.folder_tree")


def _mcp_facade():
    """Late import of telua_mcp_skill so unittest mock.patch on the facade always applies."""
    try:
        from .. import telua_mcp_skill as ms
    except ImportError:
        import telua_mcp_skill as ms
    return ms


def _adaptive_split_folder_tree(
    root_dir: Path,
    *,
    target_bytes: int = 0,
    max_depth: int = 4,
) -> Tuple[List[dict], int, int, int]:
    """Single-pass adaptive subfolder splitting algorithm for large AOSP / code trees.

    1. Walks `root_dir` ONCE to build an exact in-memory directory tree with
       `(own_bytes, own_files, total_bytes, total_files, children)`.
    2. Computes a relative target size when `target_bytes == 0`:
       - Small trees (< 15 MB): keep natural top-level folders (no over-splitting).
       - Large trees (e.g. 300 MB `frameworks/base`): `clamp(total_bytes // 6, 15 MB, 60 MB)`
         so folders split into balanced, meaningful modules rather than a rigid 30 MB cut.
    3. Recursively drills down into any folder exceeding `target_bytes` (automatically
       unwrapping single-child wrapper chains like `core/java/com/android/...` without
       wasting depth levels) up to `max_depth`.

    Returns `(items, total_bytes, total_files, eff_target_bytes)`.
    """
    ms = _mcp_facade()
    nodes: Dict[str, dict] = {}

    def _get_node(rel_k: str) -> dict:
        nd = nodes.get(rel_k)
        if nd is None:
            nd = {
                "rel": rel_k,
                "own_bytes": 0,
                "own_files": 0,
                "total_bytes": 0,
                "total_files": 0,
                "children": [],
            }
            nodes[rel_k] = nd
        return nd

    _get_node(".")
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [
            d for d in dirnames
            if d not in ms.SKILL_IGNORE_DIRS and not d.startswith(".")
        ]
        rel_p = Path(dirpath).relative_to(root_dir)
        rel_k = "." if not rel_p.parts else rel_p.as_posix()
        nd = _get_node(rel_k)
        for d in dirnames:
            child_k = d if rel_k == "." else f"{rel_k}/{d}"
            _get_node(child_k)
            nd["children"].append(child_k)
        for fn in filenames:
            ext = Path(fn).suffix.lower()
            if ext not in ms.SKILL_VALID_EXTS:
                continue
            try:
                sz = (Path(dirpath) / fn).stat().st_size
            except OSError:
                continue
            nd["own_bytes"] += sz
            nd["own_files"] += 1

    # Bottom-up aggregation (deepest paths first)
    for rel_k in sorted(nodes.keys(), key=lambda k: (0 if k == "." else k.count("/") + 1), reverse=True):
        nd = nodes[rel_k]
        tb = nd["own_bytes"]
        tf = nd["own_files"]
        non_empty_children = []
        for ck in nd["children"]:
            cnd = nodes[ck]
            if cnd["total_files"] > 0:
                tb += cnd["total_bytes"]
                tf += cnd["total_files"]
                non_empty_children.append(ck)
        nd["total_bytes"] = tb
        nd["total_files"] = tf
        nd["children"] = non_empty_children

    root_nd = nodes["."]
    total_bytes = root_nd["total_bytes"]
    total_files = root_nd["total_files"]

    # Determine effective target threshold
    # target_bytes < 0  -> top-level only (no recursive split)
    # target_bytes == 0 -> default to configured sync_auto_split_mb (e.g. 30 MB)
    # target_bytes > 0  -> explicit user threshold
    if target_bytes < 0:
        eff_target = 0
    elif target_bytes == 0:
        cfg_split_mb = ms._cfg_int(
            ms.get_mcp_skill_config(), "sync_auto_split_mb", ms.DEFAULT_SYNC_AUTO_SPLIT_MB, 0, 2000
        )
        eff_target = cfg_split_mb * 1024 * 1024 if cfg_split_mb > 0 else 0
    else:
        eff_target = int(target_bytes)

    items: List[dict] = []

    def _emit_subtree(rel_k: str, depth: int) -> None:
        nd = nodes[rel_k]
        if nd["total_files"] <= 0:
            return
        # Unwrap single-child wrapper directories (e.g. core/java/android/...) without burning depth
        cur_k = rel_k
        cur_nd = nd
        while (
            eff_target > 0
            and cur_nd["total_bytes"] > eff_target
            and len(cur_nd["children"]) == 1
            and cur_nd["own_files"] == 0
        ):
            cur_k = cur_nd["children"][0]
            cur_nd = nodes[cur_k]

        should_split = (
            eff_target > 0
            and cur_nd["total_bytes"] > eff_target
            and depth < max_depth
            and len(cur_nd["children"]) >= 1
        )
        if not should_split:
            items.append({
                "rel_path": cur_k,
                "bytes": cur_nd["total_bytes"],
                "files": cur_nd["total_files"],
                "auto_split": cur_k != rel_k or depth > 1,
            })
            return

        for ck in cur_nd["children"]:
            _emit_subtree(ck, depth + 1)
        if cur_nd["own_files"] > 0:
            items.append({
                "rel_path": cur_k,
                "bytes": cur_nd["own_bytes"],
                "files": cur_nd["own_files"],
                "direct_only": True,
                "auto_split": True,
            })

    if root_nd["children"]:
        for ck in root_nd["children"]:
            _emit_subtree(ck, depth=1)
    if root_nd["own_files"] > 0:
        items.append({
            "rel_path": ".",
            "bytes": root_nd["own_bytes"],
            "files": root_nd["own_files"],
            "direct_only": True,
            "auto_split": False,
        })

    return items, total_bytes, total_files, eff_target


def list_source_subfolders(source_key: str, target_mb: Optional[int] = None) -> Tuple[dict, int]:
    """List balanced subfolders of a configured Knowledge Source using adaptive relative splitting.

    - `target_mb=None` or `0`: Auto-relative mode (splits folders > clamp(total/6, 15..60 MB),
      unwrapping single-child wrapper dirs like `core/java/android/...`).
    - `target_mb=-1`: Top-level folders only (no recursive split).
    - `target_mb > 0`: Explicit threshold in MB (e.g. 20, 40, 60).
    """
    ms = _mcp_facade()
    key = str(source_key or "").strip()
    if not key:
        return {"ok": False, "error": "Missing source key."}, 400
    all_sources = ms.get_all_configured_sources()
    target = next(
        (s for s in all_sources if str(s.get("uuid") or "") == key or str(s.get("id") or "") == key),
        None,
    )
    if not target:
        return {"ok": False, "error": f"Knowledge Source '{key}' not found."}, 404
    raw_root = str(target.get("resolved_path") or target.get("local_path") or "").strip()
    root_dir = Path(raw_root)
    if not root_dir.is_dir():
        root_dir = (ms._repo_root() / raw_root).resolve()
    if not root_dir.is_dir():
        return {"ok": False, "error": f"Source directory not found on disk: {raw_root}"}, 400
    root_dir = root_dir.resolve()

    sid = str(target.get("id") or "")
    sname = str(target.get("name") or sid)
    proj = str(target.get("project") or "aosp_aaos")
    ver = str(target.get("aosp_version") or "")
    vis = str(target.get("visibility") or ("private" if target.get("is_private") else "public"))

    existing_paths = set()
    for s in all_sources:
        rp = str(s.get("resolved_path") or s.get("local_path") or "").strip()
        if rp:
            try:
                existing_paths.add(Path(rp).resolve().as_posix().lower())
            except OSError:
                existing_paths.add(rp.replace("\\", "/").rstrip("/").lower())

    prog = ms.get_sync_progress()
    parent_status = ms.get_source_sync_status(sid, has_data=bool(target.get("exists")))
    active_file_str = str(prog.get("current_file") or "") if prog.get("running") else ""
    snap_dirs = {}
    try:
        snap = ms.get_source_snapshots().get(sid)
        if isinstance(snap, dict) and isinstance(snap.get("dirs"), dict):
            snap_dirs = snap["dirs"]
    except Exception as _exc:
        _log.debug("list_source_subfolders ignored error: %s", _exc, exc_info=True)

    try:
        t_mb = 0 if target_mb is None else int(target_mb)
    except (TypeError, ValueError):
        t_mb = 0
    target_bytes = -1 if t_mb < 0 else (t_mb * 1024 * 1024 if t_mb > 0 else 0)

    try:
        raw_items, total_bytes, total_files, eff_target = ms._adaptive_split_folder_tree(
            root_dir, target_bytes=target_bytes, max_depth=4
        )
    except OSError as exc:
        return {"ok": False, "error": f"Failed to scan subfolders: {exc}"}, 500

    folders = []
    for it in raw_items:
        rel_p = it["rel_path"]
        is_direct = bool(it.get("direct_only"))
        if rel_p == ".":
            full_p = root_dir
            already_added = True
            disp_name = "(root files)"
        else:
            full_p = (root_dir / rel_p).resolve()
            already_added = is_direct or (full_p.as_posix().lower() in existing_paths)
            disp_name = f"{rel_p} (direct files)" if is_direct else rel_p

        folder_status = parent_status
        if parent_status == ms.SOURCE_SYNC_IS_SYNC:
            if rel_p != "." and (f"📁 {rel_p}" in active_file_str or f"/{rel_p}/" in active_file_str):
                folder_status = ms.SOURCE_SYNC_IS_SYNC
            elif any(d == rel_p or d.startswith(f"{rel_p}/") for d in snap_dirs):
                folder_status = ms.SOURCE_SYNC_READY
        folders.append({
            "name": disp_name,
            "rel_path": rel_p,
            "full_path": full_p.as_posix(),
            "file_count": it["files"],
            "size_bytes": it["bytes"],
            "size_human": ms._format_bytes(it["bytes"]),
            "status": folder_status,
            "auto_split": bool(it.get("auto_split")),
            "already_added": already_added,
            "suggested_id": re.sub(r"[^a-z0-9_]", "_", f"{sid}_{rel_p}".lower()).strip("_"),
            "suggested_name": f"{sname} / {rel_p}" if rel_p != "." else sname,
        })

    folders.sort(key=lambda x: (x["rel_path"] == ".", -x["size_bytes"], x["name"]))
    return {
        "ok": True,
        "source_id": sid,
        "source_name": sname,
        "root_path": root_dir.as_posix(),
        "project": proj,
        "aosp_version": ver,
        "visibility": vis,
        "total_bytes": total_bytes,
        "total_human": ms._format_bytes(total_bytes),
        "total_files": total_files,
        "target_mb": t_mb,
        "effective_target_human": ms._format_bytes(eff_target) if eff_target > 0 else "Top-level",
        "folders": folders,
    }, 200
