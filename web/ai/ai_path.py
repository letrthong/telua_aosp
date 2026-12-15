#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-12: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-12: Antigravity AI - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# ai_path.py — Shared workspace, AOSP, Visual Code & AI Agent path resolution.
#
# Single Source of Truth used by:
#   - web/telua_web_aosp.py   (_project_source_dir -> AOSP tab & Visual Code)
#   - web/ai/agent_tools.py   (read_file / write_file / edit_file / run_tel)
#   - web/ai/telua_web_flow.py (Spec-Kit context workspace paths)
# ==============================================================================

import os
import re
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

AOSP_TOP_CANDIDATES: Tuple[str, ...] = ("android/qssi", "qssi", "android")

AOSP_TOP_PREFIXES: Tuple[str, ...] = (
    "packages/",
    "vendor/",
    "frameworks/",
    "hardware/",
    "system/",
    "device/",
    "external/",
    "cts/",
    "bootable/",
)

MODULE_REL_PREFIXES: Tuple[str, ...] = (
    "src/",
    "tests/",
    "res/",
    "aidl/",
    "jni/",
    "java/",
    "kotlin/",
    "Android.bp",
    "Android.mk",
    "AndroidManifest.xml",
)


def resolve_project_source_dir(info: Optional[dict]) -> Optional[Path]:
    """Resolve the active project's source directory from AOSP tab config.

    Supports both:
    - Real AOSP trees (e.g. <AOSP_ROOT_DIR>/android/qssi/<SOURCE_CODE_RELATIVE_PATH>)
    - Flat/demo roots without android/qssi (e.g. /opt/<SOURCE_CODE_RELATIVE_PATH>, /tmp/demo_spec_kit)
    - Standalone absolute SOURCE_CODE_RELATIVE_PATH when AOSP_ROOT_DIR is empty
    """
    info = info or {}
    raw_src = str(info.get("source_path") or "").strip()
    root = str(info.get("aosp_root_dir") or "").strip()

    if not root:
        if raw_src and (raw_src.startswith("/") or Path(raw_src).is_absolute()):
            return Path(raw_src)
        return None

    src_rel = raw_src.strip("/\\")
    if not src_rel:
        return None

    aosp_root = Path(root)
    top_rel = str(info.get("aosp_top_rel_path") or "").strip().strip("/\\")

    # 1. Configured AOSP_TOP_REL_PATH (e.g. android/qssi) — use only when that subtree exists
    if top_rel and (aosp_root / top_rel).is_dir():
        return aosp_root / top_rel / src_rel
    # 2. Direct <AOSP_ROOT_DIR>/<SOURCE_CODE_RELATIVE_PATH>
    if (aosp_root / src_rel).is_dir():
        return aosp_root / src_rel
    # 3. Auto-detect standard AOSP top subdirs (android/qssi -> qssi -> android)
    for rel in AOSP_TOP_CANDIDATES:
        if (aosp_root / rel).is_dir():
            return aosp_root / rel / src_rel
    # 4. Flat existing root (e.g. /opt or /tmp without android/qssi) -> anchor directly under AOSP_ROOT_DIR
    if aosp_root.is_dir():
        return aosp_root / src_rel
    # 5. Fallback when AOSP_ROOT_DIR itself doesn't exist yet
    return (aosp_root / top_rel / src_rel) if top_rel else (aosp_root / src_rel)


def resolve_aosp_source_dir_str(info: Optional[dict]) -> str:
    """Return the resolved active project source directory as a normalized POSIX-friendly string."""
    info = info or {}
    pre = str(info.get("source_dir") or "").strip()
    if pre and Path(pre).is_dir():
        return pre.rstrip("/\\")
    resolved = resolve_project_source_dir(info)
    if resolved is not None:
        return str(resolved).rstrip("/\\")
    return pre.rstrip("/\\") or str(info.get("aosp_root_dir") or "").strip().rstrip("/\\")


def resolve_knowledge_abs_path(meta: Optional[dict], source_dirs: Optional[dict] = None) -> str:
    """Resolve the real on-disk file path for a VectorDB knowledge hit.

    Uses stored `abs_path` when present; otherwise dynamically reconstructs it
    from `source_dirs[source_id] / rel_path` so previously indexed VectorDB
    records work immediately without needing a full re-index.
    """
    m = meta or {}
    abs_p = str(m.get("abs_path") or "").strip()
    if abs_p:
        return abs_p
    s_id = str(m.get("source_id") or "").strip()
    rel = str(m.get("rel_path") or "").strip().lstrip("/\\")
    if s_id and rel and source_dirs:
        base = source_dirs.get(s_id)
        if base:
            try:
                return (Path(base) / rel).resolve().as_posix()
            except Exception:
                clean_base = str(base).rstrip("/\\")
                return f"{clean_base}/{rel}"
    return ""


def normalize_workspace_path(
    raw_path: str,
    root: Path,
    active_docs_dir: Optional[Path] = None,
    target_dir: str = "",
    aosp_info: Optional[dict] = None,
    source_dirs: Optional[dict] = None,
) -> Path:
    """Normalize a user/LLM file path against Active_Docs_Dir, Target Path, AOSP project, or toolkit root.

    Prevents common LLM path mistakes:
    - Missing leading '/' on POSIX absolute paths
    - Embedded duplicated prefixes (e.g. '/.../docs/home/.../docs/file.rst')
    - Relative module paths (e.g. 'demo_spec_kit/src/...', 'packages/...', 'src/...')
      falling into the toolkit repo instead of the active AOSP/Target project directory.
    """
    p_str = str(raw_path or "").strip()
    if not p_str:
        return root
    if os.name != "nt":
        p_str = p_str.replace("\\", "/")

    # 1. Fix missing leading '/' or embedded duplicate prefix on POSIX
    if os.name != "nt":
        prefix_candidates: List[str] = []
        if active_docs_dir is not None:
            dd_posix = active_docs_dir.as_posix().rstrip("/")
            if dd_posix and dd_posix != "/":
                prefix_candidates.append(dd_posix)
        root_posix = root.as_posix().rstrip("/")
        if root_posix and root_posix != "/" and root_posix not in prefix_candidates:
            prefix_candidates.append(root_posix)

        prefix_candidates.sort(key=len, reverse=True)
        norm_p = re.sub(r"/+", "/", p_str)
        for pref in prefix_candidates:
            no_lead = pref.lstrip("/")
            if not no_lead:
                continue
            if norm_p == no_lead or norm_p.startswith(no_lead + "/"):
                norm_p = "/" + norm_p
            marker = "/" + no_lead
            idx = norm_p.rfind(marker)
            if idx > 0:
                tail = norm_p[idx:]
                if tail == pref or tail.startswith(pref + "/"):
                    norm_p = tail
                    break
        p_str = norm_p

    cand = Path(p_str)
    if cand.is_absolute():
        return cand.resolve()

    clean_rel = p_str.lstrip("/\\")

    # 2. Relative .rst paths when Active_Docs_Dir is set (excluding sphinx/templates/...)
    if (
        active_docs_dir is not None
        and clean_rel.lower().endswith(".rst")
        and not clean_rel.startswith("sphinx/")
    ):
        if clean_rel.startswith("docs/") and active_docs_dir.name == "docs":
            sub_rel = clean_rel[len("docs/"):]
            return (active_docs_dir / sub_rel).resolve()
        if not (root / clean_rel).is_file():
            return (active_docs_dir / clean_rel).resolve()

    # 3. Relative source paths: anchor in Target Path or active AOSP project when not a toolkit file
    if not (root / clean_rel).exists():
        # 3a. Active Target Path chosen in AI Agent UI
        ctx_target = str(target_dir or "").strip()
        if ctx_target:
            try:
                p_ctx = Path(ctx_target)
                p_ctx_res = (p_ctx if p_ctx.is_absolute() else (root / ctx_target)).resolve()
                if p_ctx_res.is_dir():
                    if p_ctx_res.name and clean_rel.startswith(p_ctx_res.name + "/"):
                        sub = clean_rel[len(p_ctx_res.name) + 1:]
                        return (p_ctx_res / sub).resolve()
                    cand_ctx = (p_ctx_res / clean_rel).resolve()
                    if cand_ctx.exists() or cand_ctx.parent.exists() or clean_rel.startswith(MODULE_REL_PREFIXES):
                        return cand_ctx
            except Exception:
                pass

        # 3b. Active AOSP project source_dir / AOSP top
        if aosp_info:
            try:
                aosp_root_str = str(aosp_info.get("aosp_root_dir") or "").strip()
                src_rel_cfg = str(aosp_info.get("source_path") or "").strip().strip("/\\")
                src_dir_str = resolve_aosp_source_dir_str(aosp_info)

                # Direct match against SOURCE_CODE_RELATIVE_PATH or module folder name
                # e.g. "demo_spec_kit/src/Foo.java" + src_dir="/opt/demo_spec_kit" -> "/opt/demo_spec_kit/src/Foo.java"
                if src_dir_str:
                    p_src = Path(src_dir_str).resolve()
                    if src_rel_cfg and (clean_rel == src_rel_cfg or clean_rel.startswith(src_rel_cfg + "/")):
                        sub = clean_rel[len(src_rel_cfg):].lstrip("/\\")
                        return (p_src / sub).resolve() if sub else p_src
                    if p_src.name and clean_rel.startswith(p_src.name + "/"):
                        sub = clean_rel[len(p_src.name) + 1:]
                        return (p_src / sub).resolve()

                if aosp_root_str and clean_rel.startswith(AOSP_TOP_PREFIXES):
                    p_aosp = Path(aosp_root_str)
                    p_aosp_res = (p_aosp if p_aosp.is_absolute() else (root / aosp_root_str)).resolve()
                    top_rel = str(aosp_info.get("aosp_top_rel_path") or "").strip().strip("/\\")
                    top_candidates: List[Path] = []
                    if top_rel:
                        top_candidates.append(p_aosp_res / top_rel)
                    for sub in (*AOSP_TOP_CANDIDATES, ""):
                        cand_top = (p_aosp_res / sub) if sub else p_aosp_res
                        if cand_top not in top_candidates:
                            top_candidates.append(cand_top)
                    for cand_top in top_candidates:
                        if cand_top.is_dir():
                            cand_file = (cand_top / clean_rel).resolve()
                            if (
                                cand_file.exists()
                                or cand_file.parent.exists()
                                or (cand_top / clean_rel.split("/")[0]).is_dir()
                            ):
                                return cand_file

                if src_dir_str:
                    p_src = Path(src_dir_str).resolve()
                    cand_src = (p_src / clean_rel).resolve()
                    if cand_src.exists() or clean_rel.startswith(MODULE_REL_PREFIXES):
                        return cand_src
            except Exception:
                pass

        # 3c. Configured MCP/VectorDB source dirs (handles "<source_id>/<rel_path>" or "<rel_path>")
        if source_dirs:
            try:
                for s_id, s_dir in source_dirs.items():
                    if not s_dir:
                        continue
                    p_sdir = Path(s_dir).resolve()
                    if s_id and clean_rel.startswith(f"{s_id}/"):
                        sub = clean_rel[len(s_id) + 1:]
                        cand_s = (p_sdir / sub).resolve()
                        if cand_s.exists():
                            return cand_s
                    cand_rel = (p_sdir / clean_rel).resolve()
                    if cand_rel.exists():
                        return cand_rel
            except Exception:
                pass

    return (root / clean_rel).resolve()


def collect_allowed_roots(
    root: Path,
    active_docs_dir: Optional[Path] = None,
    target_dir: str = "",
    aosp_info: Optional[dict] = None,
    extra_dirs: Optional[Iterable[str]] = None,
    allow_docs: bool = True,
    allow_aosp_root: bool = True,
) -> List[Path]:
    """Collect all resolved base directories that file tools are permitted to access."""
    allowed: List[Path] = [root.resolve()]
    if allow_docs and active_docs_dir is not None:
        allowed.append(active_docs_dir.resolve())

    ctx_target = str(target_dir or "").strip()
    if ctx_target:
        try:
            p_ctx = Path(ctx_target)
            p_ctx_res = (p_ctx if p_ctx.is_absolute() else (root / ctx_target)).resolve()
            if p_ctx_res.is_dir():
                allowed.append(p_ctx_res)
            elif p_ctx_res.parent.is_dir():
                allowed.append(p_ctx_res.parent)
        except Exception:
            pass

    # Include user-added Visual Code custom project folders (config/overlay/vscode_workspaces.json)
    try:
        ws_file = root / "config" / "overlay" / "vscode_workspaces.json"
        if ws_file.is_file():
            import json
            ws_items = json.loads(ws_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(ws_items, list):
                for item in ws_items:
                    wp = str((item or {}).get("path") or "").strip() if isinstance(item, dict) else ""
                    if wp:
                        p_ws = Path(wp).expanduser().resolve()
                        if p_ws.is_dir():
                            allowed.append(p_ws)
    except Exception:
        pass

    if allow_aosp_root and aosp_info:
        try:
            aosp_root = str(aosp_info.get("aosp_root_dir") or "").strip()
            if aosp_root:
                p_aosp = Path(aosp_root)
                allowed.append((p_aosp if p_aosp.is_absolute() else (root / aosp_root)).resolve())
            src_dir = resolve_aosp_source_dir_str(aosp_info)
            if src_dir:
                p_src = Path(src_dir)
                allowed.append((p_src if p_src.is_absolute() else (root / src_dir)).resolve())
        except Exception:
            pass

    for d in extra_dirs or ():
        ds = str(d or "").strip()
        if not ds:
            continue
        try:
            p = Path(ds)
            allowed.append((p if p.is_absolute() else (root / ds)).resolve())
        except Exception:
            pass

    return allowed


def is_path_allowed(target: Path, allowed: Iterable[Path]) -> bool:
    """Return True if `target` resides inside any directory in `allowed`."""
    for base in allowed:
        try:
            target.relative_to(base)
            return True
        except ValueError:
            continue
    return False
