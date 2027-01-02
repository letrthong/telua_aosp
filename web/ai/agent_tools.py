#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# agent_tools.py — Tool executors, schemas, & staged write approvals for AI Agent
# ==============================================================================

import difflib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from .ai_notify import _tool_read_telegram_messages, _tool_send_telegram_notify
from .ai_email import _tool_read_emails, _tool_send_email
from .ai_teams import _tool_read_calendar_events, _tool_read_teams_messages, _tool_send_teams_message
from .ai_gerrit import (
    _tool_gerrit_get_change_detail,
    _tool_gerrit_get_change_diff,
    _tool_gerrit_get_file_content,
    _tool_gerrit_list_changes,
)
from .ai_rtc import (
    _tool_rtc_add_comment,
    _tool_rtc_get_comments,
    _tool_rtc_get_work_item,
    _tool_rtc_list_work_items,
)
from .telua_web_flow import (
    _tool_speckit_check_task,
    _tool_speckit_read_context,
    _tool_speckit_write_artifact,
)
from .telua_web_bugs import (
    _tool_bug_read_context,
    _tool_bug_write_artifact,
)
from .ai_trello import (
    _tool_trello_create_card,
    _tool_trello_list_cards,
)
from .ai_confluence import _tool_get_confluence_page, _tool_search_confluence
from .ai_path import (
    collect_allowed_roots,
    is_path_allowed,
    normalize_workspace_path,
    resolve_aosp_source_dir_str,
    resolve_knowledge_abs_path,
)
from .llm_providers import DEFAULT_MAX_TOOL_OUTPUT, _repo_root, get_ai_guardrails

_CHAT_CTX = threading.local()

BLOCKED_CMD_PATTERNS = [
    r"\brm\s+-rf\s+/(?!tmp|data/local/tmp)",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r":\(\)\{.*\};:",           # fork bomb
    r"\bflash\b.*\bbootloader\b",
    r"\bfastboot\s+flash\b",
    r"\bgit\s+push\s+.*--force\b",
    r"\bsudo\b",
    r"\bshutdown\b",
    r"\breboot\b(?!.*adb)",     # plain host reboot blocked; adb reboot allowed
]



_DEFAULT_CHROMA_DATA_DIR = _repo_root() / "ai_agent" / "data"
CHROMA_DATA_DIR = _DEFAULT_CHROMA_DATA_DIR
_CHROMA_CLIENT = None
_CHROMA_CLIENT_LOCK = threading.Lock()
CHROMA_COLLECTION_NAME = "telua_knowledge"


def _effective_chroma_data_dir() -> Path:
    """Return active ChromaDB storage directory (respects test patches of CHROMA_DATA_DIR)."""
    if CHROMA_DATA_DIR != _DEFAULT_CHROMA_DATA_DIR:
        return Path(CHROMA_DATA_DIR)
    from .db import get_chroma_storage_dir
    return get_chroma_storage_dir()


def _get_chroma_client():
    global _CHROMA_CLIENT
    if _CHROMA_CLIENT is not None:
        return _CHROMA_CLIENT
    with _CHROMA_CLIENT_LOCK:
        if _CHROMA_CLIENT is not None:
            return _CHROMA_CLIENT
        try:
            import chromadb
            data_dir = _effective_chroma_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            _CHROMA_CLIENT = chromadb.PersistentClient(path=str(data_dir))
            return _CHROMA_CLIENT
        except Exception:
            return None


def _get_chroma_collection(name: str = CHROMA_COLLECTION_NAME):
    client = _get_chroma_client()
    if client is None:
        return None
    try:
        return client.get_or_create_collection(
            name=name,
            metadata={"description": "Telua AOSP persistent training knowledge & docs"}
        )
    except Exception:
        return None


# ------------------------------------------------------------------------------
# Tool registry — the agent's "hands". Reuses tel's own capabilities.
# ------------------------------------------------------------------------------

def _cmd_is_blocked(cmd: str) -> Optional[str]:
    for pattern in BLOCKED_CMD_PATTERNS:
        if re.search(pattern, cmd):
            return pattern
    return None


_TEL_NEEDS_PROJECT_CWD_RE = re.compile(
    r"^\s*(?:tel|telua)\s+(?:-[a-zA-Z0-9_-]+(?:\s+[^\s-]+)?\s+)*(?:b|build|t|test)\b"
)


def _resolve_aosp_source_dir(info: dict = None) -> str:
    """Resolve the active project's full source directory (shared via ai_path.resolve_aosp_source_dir_str)."""
    info = info if info is not None else _get_aosp_build_info()
    return resolve_aosp_source_dir_str(info)


def _resolve_target_project_dir(raw_target: str = "") -> str:
    """Resolve the working directory for `tel b` / `tel t` from Target Path or AOSP config.

    If the given path doesn't exist on disk (e.g. missing the android/qssi
    layer), auto-detect the AOSP top like tel CLI does and re-resolve.
    """
    t = str(raw_target or "").strip()
    if t:
        p = Path(t)
        if p.is_dir():
            return str(p)
        if p.is_file():
            return str(p.parent)
        # Heuristic when path is on Linux or doesn't exist locally yet: if last segment has a dot, treat as file
        base = t.rstrip("/\\")
        last = base.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if "." in last and not last.startswith("."):
            base = base[: -(len(last) + 1)] or base
        # Path doesn't exist as-is: try inserting the AOSP top layer
        # (android/qssi -> qssi -> android) between root and source path,
        # mirroring resolve_android_paths() in src/telua_android.sh.
        info = _get_aosp_build_info()
        aosp_root = str(info.get("aosp_root_dir") or "").strip().rstrip("/\\")
        if aosp_root and base.startswith(aosp_root):
            src_rel = base[len(aosp_root):].strip("/\\")
            for top in ("android/qssi", "qssi", "android"):
                cand = f"{aosp_root}/{top}/{src_rel}"
                if Path(cand).is_dir():
                    return cand
        return base
    return _resolve_aosp_source_dir()


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _emit_tool_log(chunk: str) -> None:
    cb = getattr(_CHAT_CTX, "tool_log_cb", None)
    if callable(cb) and chunk:
        try:
            cb(chunk)
        except Exception:
            pass


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name != "nt" and hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


_SLOW_SHELL_SEARCH_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"(?:e|f)?grep\s+(?:[^\n|;&]*\s)?(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\b"
    r"|git\s+grep\b"
    r"|rg\s+"
    r"|ag\s+"
    r"|ack\s+"
    r"|fd(?:find)?\s+"
    r"|find\s+"
    r"|ls\s+(?:[^\n|;&]*\s)?(?:-[a-zA-Z]*R[a-zA-Z]*|--recursive)\b"
    r"|tree(?:\s+|$)"
    r"|locate\s+"
    r"|dir\s+(?:[^\n|;&]*\s)?/s\b"
    r"|(?:Get-ChildItem|gci)\s+[^\n|;&]*-Recurse\b"
    r")",
    re.IGNORECASE,
)


try:
    from .tools.file_ops import _tool_run_tel  # noqa: F401
except ImportError:
    from tools.file_ops import _tool_run_tel  # noqa: F401


def _get_active_docs_dir_path(root: Path) -> Optional[Path]:
    """Return resolved Active_Docs_Dir from current chat context if set."""
    active_dd = str(getattr(_CHAT_CTX, "docs_dir", "") or "").strip()
    if not active_dd:
        return None
    p_dd = Path(active_dd)
    return (p_dd if p_dd.is_absolute() else (root / active_dd)).resolve()


def _get_configured_source_dir_map() -> dict:
    """Return {source_id: dir_str} for all configured MCP/VectorDB sources."""
    out = {}
    try:
        from .telua_mcp_skill import get_all_configured_sources
        for s in get_all_configured_sources():
            sid = str(s.get("id") or "").strip()
            d = s.get("dir")
            if sid and d and Path(d).is_dir():
                out[sid] = str(d)
    except Exception:
        pass
    return out


def _normalize_docs_and_workspace_path(
    raw_path: str,
    root: Path,
    active_docs_dir: Optional[Path] = None,
) -> Path:
    """Normalize a tool path via shared ai_path.normalize_workspace_path."""
    ctx_target = str(getattr(_CHAT_CTX, "target_dir", "") or "").strip()
    try:
        aosp_info = _get_aosp_build_info()
    except Exception:
        aosp_info = None
    return normalize_workspace_path(
        raw_path,
        root,
        active_docs_dir=active_docs_dir,
        target_dir=ctx_target,
        aosp_info=aosp_info,
        source_dirs=_get_configured_source_dir_map(),
    )


def _resolve_workspace_or_docs_path(
    raw_path: str,
    allow_sources: bool = False,
    allow_docs: bool = True,
    allow_aosp_root: bool = True,
) -> Tuple[Optional[Path], str]:
    """Resolve a path inside toolkit root, configured AOSP_ROOT_DIR, or project docs / MCP sources."""
    root = _repo_root().resolve()
    p_str = str(raw_path or "").strip()
    if not p_str:
        return None, "[ERROR] missing 'path'"
    active_dd_path = _get_active_docs_dir_path(root) if allow_docs else None
    ctx_target = str(getattr(_CHAT_CTX, "target_dir", "") or "").strip()
    try:
        aosp_info = _get_aosp_build_info() if allow_aosp_root else None
    except Exception:
        aosp_info = None
    src_dir_map = _get_configured_source_dir_map() if allow_sources else {}

    target = normalize_workspace_path(
        p_str,
        root,
        active_docs_dir=active_dd_path,
        target_dir=ctx_target,
        aosp_info=aosp_info,
        source_dirs=src_dir_map,
    )

    extra_dirs: List[str] = []
    if allow_docs or allow_sources:
        try:
            from .telua_mcp_skill import get_mcp_skill_config, get_all_configured_sources
            if allow_docs:
                cfg = get_mcp_skill_config()
                for proj in (cfg.get("projects") or []):
                    dp = str((proj or {}).get("docs_path") or "").strip()
                    if dp:
                        extra_dirs.append(dp)
            if allow_sources:
                for s in get_all_configured_sources():
                    d = s.get("dir")
                    if d and Path(d).is_dir():
                        extra_dirs.append(str(d))
        except Exception:
            pass

    allowed = collect_allowed_roots(
        root,
        active_docs_dir=active_dd_path,
        target_dir=ctx_target,
        aosp_info=aosp_info,
        extra_dirs=extra_dirs,
        allow_docs=allow_docs,
        allow_aosp_root=allow_aosp_root,
    )
    if is_path_allowed(target, allowed):
        return target, ""
    return None, "[ERROR] path outside toolkit root, Active_Docs_Dir, and configured AOSP_ROOT_DIR is not allowed"


try:
    from .tools.file_ops import _tool_read_file  # noqa: F401
except ImportError:
    from tools.file_ops import _tool_read_file  # noqa: F401


try:
    from .tools.rst_docs import _validate_rst_mermaid_blocks  # noqa: F401
except ImportError:
    from tools.rst_docs import _validate_rst_mermaid_blocks  # noqa: F401


try:
    from .tools.rst_docs import _validate_rst_sphinx_build  # noqa: F401
except ImportError:
    from tools.rst_docs import _validate_rst_sphinx_build  # noqa: F401


_CODE_EXTS_FOR_TEST_GUARD = {".java", ".kt", ".py", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".js", ".ts"}
_TEST_CODE_RE = re.compile(
    r"(@Test\b|org\.junit\b|org\.mockito\b|androidx\.test\b|\bTEST_F?\s*\(|\bunittest\.TestCase\b|\bimport\s+pytest\b|\bdef\s+test_[a-zA-Z0-9_]*\s*\()"
)
_CLASS_DEF_RE = re.compile(r"\b(?:public\s+|final\s+|abstract\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)")


def _is_test_file_path(path: Path) -> bool:
    name = path.name
    posix = path.as_posix().lower()
    if re.search(r"(?:^test_|_test\.|tests?\.|spec\.)", name, re.IGNORECASE):
        return True
    return any(seg in posix for seg in ("/test/", "/tests/", "/androidtest/", "/unittest/", "/unittests/", "/gtest/"))


def _validate_test_vs_source_target(path: Path, content: str) -> str:
    """Prevent accidentally overwriting a production source file with Unit Test code (or vice versa)."""
    if path.suffix.lower() not in _CODE_EXTS_FOR_TEST_GUARD:
        return ""
    if not path.is_file():
        return ""
    target_is_test = _is_test_file_path(path)
    has_test_markers = bool(_TEST_CODE_RE.search(content))
    cls_m = _CLASS_DEF_RE.search(content)
    cls_name = cls_m.group(1) if cls_m else ""
    content_is_test = has_test_markers or bool(cls_name and re.search(r"Tests?$", cls_name))

    if content_is_test and not target_is_test:
        return (
            f"[ERROR] Target file mismatch: refusing to overwrite production source file '{path.as_posix()}' "
            f"with Unit Test code{f' ({cls_name})' if cls_name else ''}. "
            f"Write unit tests into the dedicated test file (e.g. *Test.java / test_*.py / *_test.cpp) instead."
        )
    if target_is_test and cls_name and not content_is_test:
        return (
            f"[ERROR] Target file mismatch: refusing to overwrite Unit Test file '{path.as_posix()}' "
            f"with non-test production class '{cls_name}'. Check the target file path."
        )
    return ""


try:
    from .tools.rst_docs import _auto_register_rst_in_toctree  # noqa: F401
except ImportError:
    from tools.rst_docs import _auto_register_rst_in_toctree  # noqa: F401


def _tool_write_file(args: dict) -> str:
    """Create a new file or overwrite an existing file in the workspace or Active_Docs_Dir."""
    rel = str(args.get("path", "")).strip()
    content = args.get("content", "")
    if content is None:
        return "[ERROR] missing 'content'"
    path, err = _resolve_workspace_or_docs_path(rel, allow_sources=True, allow_docs=True, allow_aosp_root=True)
    if err or path is None:
        return err
    target_err = _validate_test_vs_source_target(path, str(content))
    if target_err:
        return target_err
    build_err = _validate_rst_sphinx_build(path, str(content))
    if build_err:
        return build_err
    try:
        existed = path.is_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        toc_note = _auto_register_rst_in_toctree(path)
        verb = "overwrote" if existed else "wrote"
        return f"[SUCCESS] {verb} {len(content)} characters to {path.as_posix()}{toc_note}"
    except Exception as exc:
        return f"[ERROR] failed to write file: {exc}"


def _tool_edit_file(args: dict) -> str:
    """Replace an exact target snippet in an existing workspace or Active_Docs_Dir file."""
    rel = str(args.get("path", "")).strip()
    target = args.get("target", "")
    replacement = args.get("replacement", "")
    if not target:
        return "[ERROR] missing 'target' snippet to replace"
    path, err = _resolve_workspace_or_docs_path(rel, allow_sources=True, allow_docs=True, allow_aosp_root=True)
    if err or path is None:
        return err
    if not path.is_file():
        return f"[ERROR] file not found: {path.as_posix()}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        if target not in text:
            return f"[ERROR] target snippet not found in {path.as_posix()}"
        new_text = text.replace(target, replacement, 1)
        build_err = _validate_rst_sphinx_build(path, new_text)
        if build_err:
            return build_err
        path.write_text(new_text, encoding="utf-8")
        return f"[SUCCESS] updated {path.as_posix()} (replaced target snippet)"
    except Exception as exc:
        return f"[ERROR] failed to edit file: {exc}"


# Pending file write/edit approvals (used when Auto-Confirm Coding is OFF).
_PENDING_WRITES_LOCK = threading.Lock()
_PENDING_WRITES: dict = {}
_MAX_PENDING_WRITES = 100


def _build_write_preview(rel: str, old_text: Optional[str], new_text: str) -> str:
    """Build a compact unified diff (or new-file preview) for the UI approval card."""
    if old_text is None:
        lines = new_text.splitlines()
        head = lines[:60]
        body = "\n".join(f"+ {ln}" for ln in head)
        if len(lines) > 60:
            body += f"\n... (+{len(lines) - 60} more lines)"
        return body or "(empty file)"
    diff_lines = list(difflib.unified_diff(
        old_text.splitlines(),
        new_text.splitlines(),
        fromfile=f"a/{rel}",
        tofile=f"b/{rel}",
        lineterm="",
        n=3,
    ))
    if not diff_lines:
        return "(no textual changes)"
    if len(diff_lines) > 120:
        diff_lines = diff_lines[:120] + [f"... ({len(diff_lines) - 120} more diff lines truncated)"]
    return "\n".join(diff_lines)


try:
    from .tools.file_ops import _stage_pending_write  # noqa: F401
except ImportError:
    from tools.file_ops import _stage_pending_write  # noqa: F401


def _tool_list_files(args: dict) -> str:
    rel = str(args.get("path", "") or ".").strip() or "."
    path, err = _resolve_workspace_or_docs_path(rel, allow_sources=True, allow_docs=True, allow_aosp_root=True)
    if err or path is None:
        return err
    if not path.is_dir():
        return f"[ERROR] not a directory: {rel}"
    try:
        entries = sorted(path.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        lines = []
        for entry in entries[:200]:
            lines.append(("[D] " if entry.is_dir() else "[F] ") + entry.name)
        return "\n".join(lines) or "(empty directory)"
    except Exception as exc:
        return f"[ERROR] {exc}"


_GREP_IGNORE_DIRS = {
    ".git", ".repo", "out", "node_modules", "build", "target",
    "__pycache__", ".idea", ".gradle", "ai_agent",
}
_GREP_BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".zip", ".gz",
    ".tar", ".jar", ".apk", ".dex", ".so", ".a", ".o", ".class", ".bin",
    ".sqlite3", ".db", ".exe", ".dll", ".pyc", ".woff", ".woff2", ".ttf",
}


def _resolve_grep_target(raw_path: str) -> Tuple[Optional[Path], str]:
    """Allow searching inside toolkit root, configured AOSP_ROOT_DIR, project docs, or MCP sources."""
    return _resolve_workspace_or_docs_path(
        raw_path or ".",
        allow_sources=True,
        allow_docs=True,
        allow_aosp_root=True,
    )


try:
    from .tools.file_ops import _tool_grep_search  # noqa: F401
except ImportError:
    from tools.file_ops import _tool_grep_search  # noqa: F401


def _get_aosp_build_info() -> dict:
    """Safely load active AOSP project build/deploy info from the AOSP tab backend."""
    try:
        import telua_web_aosp as _aosp
        return _aosp._parse_aosp_info() or {}
    except Exception:
        try:
            from .. import telua_web_aosp as _aosp
            return _aosp._parse_aosp_info() or {}
        except Exception:
            return {}


def _tool_get_aosp_project_info(args: dict) -> str:
    """Return active AOSP tab configuration (project profile, lunch target, module, paths, build/deploy commands)."""
    info = _get_aosp_build_info()
    if not info:
        return "[WARNING] Could not read AOSP configuration from config/apk.config."
    active = info.get("active_project") or "—"
    prod = info.get("target_product") or ""
    var = info.get("target_variant") or ""
    lunch = f"{prod}-{var}" if prod and var else (prod or "—")
    profs = ", ".join(info.get("profiles") or []) or "—"
    aosp_root = str(info.get("aosp_root_dir") or "").strip().rstrip("/\\")
    src_rel = str(info.get("source_path") or "").strip().lstrip("/\\")
    work_dir = _resolve_aosp_source_dir(info) or (aosp_root or "<AOSP_ROOT_DIR>")
    return (
        f"ACTIVE_PROJECT: {active}\n"
        f"AOSP_ROOT_DIR: {aosp_root or '(auto-detect)'}\n"
        f"LUNCH_TARGET: {lunch}\n"
        f"MODULE_NAME: {info.get('module_name') or '—'} (type: {info.get('module_type') or 'apk'})\n"
        f"SOURCE_PATH: {src_rel or '—'}\n"
        f"FULL_PROJECT_DIR: {work_dir}\n"
        f"OUTPUT_FILE: {info.get('apk_name') or '—'}\n"
        f"DEPLOY_PATH: {info.get('deploy_path') or '—'}\n"
        f"AVAILABLE_PROFILES: {profs}\n"
        f"BUILD_DEPLOY_COMMANDS (always cd into FULL_PROJECT_DIR or AOSP_ROOT_DIR first):\n"
        f"  - Build active project: cd {work_dir} && tel b -y  (or: tel b -p {active} -y)\n"
        f"  - Run unit tests:       cd {work_dir} && tel t\n"
        f"  - Deploy to board:      cd {work_dir} && tel -y deploy\n"
        f"  - Capture logcat:       tel logcat"
    )


def _clean_filter_val(val) -> str:
    s = str(val or "").strip().lower()
    return "" if s in ("", "all", "auto", "any", "*") else s


def _build_chroma_where(project: str = "", aosp_version: str = "", source_id: str = "") -> Optional[dict]:
    """Build a ChromaDB `where` metadata filter dict (None if unfiltered)."""
    conds = []
    p = _clean_filter_val(project)
    v = _clean_filter_val(aosp_version)
    s = _clean_filter_val(source_id)
    if p:
        conds.append({"project": p})
    if v:
        conds.append({"aosp_version": v})
    if s:
        conds.append({"source_id": s})
    if not conds:
        return None
    return conds[0] if len(conds) == 1 else {"$and": conds}


def _parse_version_list(raw) -> List[str]:
    """Normalize aosp_versions (list or comma-separated string) into deduplicated version tags."""
    if not raw:
        return []
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    out = []
    for item in items:
        v = _clean_filter_val(item)
        if v and v not in out:
            out.append(v)
    return out


def _knowledge_chunk_key(rec: dict) -> Tuple[str, str, str]:
    """Stable identity key for a VectorDB chunk used for session-level deduplication."""
    m = rec.get("meta") or {}
    loc = str(m.get("abs_path") or m.get("rel_path") or m.get("source") or rec.get("id") or "").strip().lower()
    sl = str(m.get("start_line") or "")
    sym = str(m.get("symbol_name") or "").strip().lower()
    return (loc, sl, sym)


def _format_knowledge_ref(idx: int, rec: dict, source_dirs: Optional[dict] = None) -> str:
    """Compact 1-line reference for a chunk already shown in this session (body omitted to save tokens)."""
    m = rec.get("meta") or {}
    s_map = source_dirs if source_dirs is not None else _get_configured_source_dir_map()
    real_path = resolve_knowledge_abs_path(m, source_dirs=s_map)
    rel_path = str(m.get("rel_path") or m.get("source") or real_path or "unknown").strip()
    sl = m.get("start_line")
    el = m.get("end_line")
    line_seg = f":L{sl}-L{el}" if (sl and el) else (f":L{sl}" if sl else "")
    sym = str(m.get("symbol_name") or "").strip()
    sym_seg = f" | symbol: {sym}" if sym else ""
    shard_lbl = rec.get("shard") or ""
    shard_seg = f" | Shard: {shard_lbl}" if shard_lbl else ""
    path_seg = f" | Path: {real_path}" if (real_path and real_path != rel_path) else ""
    return f"[{idx}] {rel_path}{line_seg}{sym_seg}{shard_seg}{path_seg}"


def _format_knowledge_hit(idx: int, rec: dict, source_dirs: Optional[dict] = None) -> str:
    m = rec.get("meta") or {}
    proj = m.get("project") or "—"
    ver = m.get("aosp_version") or "generic"
    api_lvl = m.get("api_level")
    ver_disp = f"{ver} (API {api_lvl})" if api_lvl else ver
    src_name = m.get("source_name") or ""
    src_path = m.get("source") or "user_train"
    src_disp = f"{src_name} ({src_path})" if src_name and src_name != src_path else src_path
    topic = m.get("topic") or m.get("category") or "general"
    shard_lbl = rec.get("shard") or ""
    s_map = source_dirs if source_dirs is not None else _get_configured_source_dir_map()
    real_path = resolve_knowledge_abs_path(m, source_dirs=s_map)
    path_seg = f" | Path: {real_path}" if real_path else ""
    return f"[{idx}] (Shard: {shard_lbl} | Project: {proj} | AOSP: {ver_disp} | Source: {src_disp}{path_seg} | Topic: {topic})\n{rec.get('text', '')}"


def _is_private_rag_record(rec: dict) -> bool:
    meta = rec.get("meta") or {}
    if bool(meta.get("is_private")):
        return True
    return str(meta.get("visibility") or "").strip().lower() == "private"


try:
    from .tools.knowledge import _filter_rag_records  # noqa: F401
except ImportError:
    from tools.knowledge import _filter_rag_records  # noqa: F401


from .ai_defaults import (
    SEARCH_DEGRADED_COOLDOWN_S as _SEARCH_DEGRADED_COOLDOWN_S,
    SEARCH_TIMEOUT_COLD_S as _SEARCH_TIMEOUT_COLD_S,
    SEARCH_TIMEOUT_WARM_S as _SEARCH_TIMEOUT_WARM_S,
)

_SEARCH_WARMED_UP = False
_VDB_QUERY_CACHE_LOCK = threading.Lock()
_VDB_QUERY_CACHE: "dict" = {}  # insertion-ordered dict used as LRU + TTL cache: key -> (ts, result_str, refs_list, chunk_keys)
_VDB_QUERY_CACHE_TTL = 600.0   # 10 minutes
_VDB_QUERY_CACHE_MAX = 128

# Session-level dedup state: session_id -> {"ts": float, "queries": {cache_key: [ref_lines]}, "chunks": set(chunk_keys)}
_SESSION_VDB_LOCK = threading.Lock()
_SESSION_VDB_STATE: "dict" = {}
_SESSION_VDB_TTL = 1800.0  # 30 minutes
_SESSION_VDB_MAX = 64


def _get_session_vdb_state() -> dict:
    """Return mutable per-session (or per-turn) dedup state for search_knowledge."""
    sid = str(getattr(_CHAT_CTX, "session_id", "") or "").strip()
    if sid:
        now_t = time.monotonic()
        with _SESSION_VDB_LOCK:
            st = _SESSION_VDB_STATE.get(sid)
            if st is not None and (now_t - st.get("ts", 0.0)) <= _SESSION_VDB_TTL:
                st["ts"] = now_t
                _SESSION_VDB_STATE.pop(sid, None)
                _SESSION_VDB_STATE[sid] = st
                return st
            st = {"ts": now_t, "queries": {}, "chunks": set()}
            _SESSION_VDB_STATE.pop(sid, None)
            _SESSION_VDB_STATE[sid] = st
            while len(_SESSION_VDB_STATE) > _SESSION_VDB_MAX:
                _SESSION_VDB_STATE.pop(next(iter(_SESSION_VDB_STATE)), None)
            return st
    st = getattr(_CHAT_CTX, "vdb_session_state", None)
    if not isinstance(st, dict):
        st = {"ts": time.monotonic(), "queries": {}, "chunks": set()}
        _CHAT_CTX.vdb_session_state = st
    return st


_SEARCH_DEGRADED_UNTIL = 0.0


def invalidate_search_knowledge_cache() -> None:
    """Clear in-memory VectorDB query cache & session dedup state (called after VectorDB sync or save_training_knowledge)."""
    global _SEARCH_DEGRADED_UNTIL
    _SEARCH_DEGRADED_UNTIL = 0.0
    with _VDB_QUERY_CACHE_LOCK:
        _VDB_QUERY_CACHE.clear()
    with _SESSION_VDB_LOCK:
        _SESSION_VDB_STATE.clear()
    try:
        _CHAT_CTX.vdb_session_state = None
    except Exception:
        pass


def _extract_refs_from_formatted_output(text: str) -> List[str]:
    """Extract compact header lines (`[1] (...)`) from a formatted search_knowledge output string."""
    refs: List[str] = []
    for ln in str(text or "").splitlines():
        s = ln.strip()
        if re.match(r"^\[\d+\]\s+", s):
            refs.append(s)
    return refs


def _format_session_cache_hit(query: str, refs: List[str]) -> str:
    """Return a compact reference-only response when a query repeats within the same session."""
    if not refs:
        return (
            f"[ALREADY CHECKED — 0 MATCHES] Query '{query}' already returned 0 matches in this session. "
            "STOP retrying this query in a loop — proceed with available evidence, try a completely different exact symbol, "
            "or ask the user for the missing file/repo."
        )
    bullet_refs = "\n".join(f"- {r}" for r in refs)
    return (
        f"[SESSION CACHE HIT — bodies omitted; already shown earlier in this session for query '{query}']\n"
        f"{bullet_refs}\n"
        "Refer to the full code already provided above; do NOT repeat this query."
    )


def _make_vdb_cache_key(args: dict, allow_private: bool) -> Tuple:
    q_norm = re.sub(r"\s+", " ", str(args.get("query", "")).strip()).lower()
    project = _clean_filter_val(args.get("project")) or _clean_filter_val(getattr(_CHAT_CTX, "project", ""))
    source_id = _clean_filter_val(args.get("source_id"))
    versions = tuple(_parse_version_list(args.get("aosp_versions")))
    aosp_version = (
        (versions[0] if len(versions) == 1 else "")
        or _clean_filter_val(args.get("aosp_version"))
        or _clean_filter_val(getattr(_CHAT_CTX, "aosp_version", ""))
    )
    n_res = args.get("n_results")
    try:
        n_res_key = int(n_res) if n_res is not None else -1
    except (TypeError, ValueError):
        n_res_key = -1
    return (q_norm, project, aosp_version, versions, source_id, n_res_key, bool(allow_private))


def _tool_search_knowledge(args: dict) -> str:
    """Timeout-guarded & LRU/TTL-cached wrapper around VectorDB search using bounded ThreadPoolExecutor.

    - Identical queries return instantly (<0.1ms) from in-memory LRU/TTL cache (auto-invalidated on sync/save).
    - Uses short 20s cold / 12s warm timeout with an isolated BM25s fallback pool (`get_bm25_fallback_pool`)
      so clogged embedding workers never starve fast keyword fallback.
    - After a timeout, activates a short 15s degraded cooldown so follow-up calls in the same parallel
      batch immediately use fast BM25s fallback (<0.2s) instead of waiting another 20s each.
    """
    global _SEARCH_WARMED_UP, _SEARCH_DEGRADED_UNTIL
    from concurrent.futures import TimeoutError as FuturesTimeoutError
    from .ai_executors import get_bm25_fallback_pool, get_search_pool

    query = str((args or {}).get("query", "")).strip()
    if not query:
        return "[ERROR] missing 'query' parameter"

    allow_private = bool(get_ai_guardrails().get("allow_private_in_rag", False))
    cache_key = _make_vdb_cache_key(args, allow_private)
    sess_state = _get_session_vdb_state()
    now_t = time.monotonic()

    # 1. Session-level dedup: if this exact query was ALREADY run in this session,
    # return ONLY compact references (never dump the full body again, and stop 0-match retry loops).
    if cache_key in sess_state["queries"]:
        return _format_session_cache_hit(query, sess_state["queries"][cache_key])

    # 2. Global TTL/LRU cache (hit from another session): return full body once to this session,
    # and record its references so any subsequent call in this session returns references only.
    with _VDB_QUERY_CACHE_LOCK:
        entry = _VDB_QUERY_CACHE.get(cache_key)
        if entry is not None:
            ts, cached_out, cached_refs, cached_ckeys = entry
            if (now_t - ts) <= _VDB_QUERY_CACHE_TTL:
                _VDB_QUERY_CACHE.pop(cache_key, None)
                _VDB_QUERY_CACHE[cache_key] = (ts, cached_out, cached_refs, cached_ckeys)
                sess_state["queries"][cache_key] = list(cached_refs)
                if cached_ckeys:
                    sess_state["chunks"].update(cached_ckeys)
                return cached_out
            _VDB_QUERY_CACHE.pop(cache_key, None)

    ctx_snapshot = dict(getattr(_CHAT_CTX, "__dict__", {}))
    ctx_snapshot["vdb_session_state"] = sess_state

    def _run_bm25_fallback(timeout_s_ref: float, via_cooldown: bool = False) -> str:
        fallback_args = dict(args or {})
        fallback_args["_search_mode_override"] = "keyword"

        def _fb_worker() -> Tuple[str, List[str], List[Tuple[str, str, str]]]:
            try:
                for k, v in ctx_snapshot.items():
                    setattr(_CHAT_CTX, k, v)
                return _tool_search_knowledge_impl_with_refs(fallback_args, sess_state)
            except Exception as exc:
                return f"[ERROR searching knowledge] {exc}", [], []

        try:
            fb_fut = get_bm25_fallback_pool().submit(_fb_worker)
            fb_out, fb_refs, _fb_ckeys = fb_fut.result(timeout=3.0)
            if fb_out and fb_refs and not fb_out.startswith(("[ERROR", "[NO MATCHES")):
                reason = (
                    "Embedding model recently timed out (cooldown active); returning fast BM25s keyword partial results:"
                    if via_cooldown
                    else f"Vector/embedding search exceeded {int(timeout_s_ref)}s; returning fast BM25s keyword partial results:"
                )
                return (
                    f"[DEGRADED: true | mode: bm25_keyword_fallback | timeout_s: {int(timeout_s_ref)}]\n"
                    f"{reason}\n\n"
                    f"{fb_out}"
                )
        except Exception:
            pass
        if via_cooldown:
            return (
                "[DEGRADED: true | COOLDOWN] Embedding search recently timed out (still warming up / busy) "
                "and fast BM25 keyword fallback returned no hits. "
                "Do NOT retry in a loop — use list_telua_skills / get_telua_skill (instant), gerrit_get_file_content, or read_file."
            )
        return (
            f"[DEGRADED: true | TIMEOUT: {int(timeout_s_ref)}s] search_knowledge exceeded {int(timeout_s_ref)}s "
            "(local embedding model cold-start or VectorDB busy) and fast BM25 keyword fallback returned no hits. "
            "Do NOT retry in a loop — use list_telua_skills / get_telua_skill (instant), gerrit_get_file_content, or read_file."
        )

    timeout_s = _SEARCH_TIMEOUT_WARM_S if _SEARCH_WARMED_UP else _SEARCH_TIMEOUT_COLD_S

    # 3. Fast degraded cooldown: if a prior search in this burst just timed out, skip burning
    # another 20s waiting on the same cold-start/busy embedding pool and serve BM25s immediately.
    if now_t < _SEARCH_DEGRADED_UNTIL:
        return _run_bm25_fallback(timeout_s, via_cooldown=True)

    cancelled = threading.Event()
    # Pass an immutable snapshot of seen chunk keys to the worker so an abandoned
    # timed-out worker can never mutate live session state.
    worker_sess_snapshot = {"chunks": set(sess_state.get("chunks") or ())}

    submitted_at = time.perf_counter()

    def _worker() -> Tuple[str, List[str], List[Tuple[str, str, str]]]:
        log_elapsed("search pool wait", submitted_at)
        if cancelled.is_set():
            return "", [], []
        try:
            for k, v in ctx_snapshot.items():
                setattr(_CHAT_CTX, k, v)
            return _tool_search_knowledge_impl_with_refs(args, worker_sess_snapshot)
        except Exception as exc:
            return f"[ERROR searching knowledge] {exc}", [], []

    fut = get_search_pool().submit(_worker)
    try:
        out, refs, ckeys = fut.result(timeout=timeout_s)
        out = out or "(No knowledge results.)"
        _SEARCH_WARMED_UP = True
        _SEARCH_DEGRADED_UNTIL = 0.0
        if not out.startswith(("[ERROR", "[TIMEOUT", "[BLOCKED", "[DEGRADED", "[SYNC_STATUS:", "[SEARCH WARNINGS")):
            sess_state["queries"][cache_key] = list(refs)
            if ckeys:
                sess_state["chunks"].update(ckeys)
            with _VDB_QUERY_CACHE_LOCK:
                _VDB_QUERY_CACHE.pop(cache_key, None)
                _VDB_QUERY_CACHE[cache_key] = (time.monotonic(), out, list(refs), list(ckeys))
                while len(_VDB_QUERY_CACHE) > _VDB_QUERY_CACHE_MAX:
                    _VDB_QUERY_CACHE.pop(next(iter(_VDB_QUERY_CACHE)), None)
        return out
    except FuturesTimeoutError:
        cancelled.set()
        fut.cancel()
        _SEARCH_DEGRADED_UNTIL = time.monotonic() + _SEARCH_DEGRADED_COOLDOWN_S
        return _run_bm25_fallback(timeout_s, via_cooldown=False)


try:
    from .db.timing import log_elapsed
except ImportError:
    from db.timing import log_elapsed


try:
    from .tools.knowledge import _tool_search_knowledge_impl  # noqa: F401
except ImportError:
    from tools.knowledge import _tool_search_knowledge_impl  # noqa: F401


try:
    from .tools.knowledge import _tool_search_knowledge_impl_with_refs  # noqa: F401
except ImportError:
    from tools.knowledge import _tool_search_knowledge_impl_with_refs  # noqa: F401


try:
    from .tools.knowledge import _tool_save_training_knowledge  # noqa: F401
except ImportError:
    from tools.knowledge import _tool_save_training_knowledge  # noqa: F401


try:
    from .tools.devops import _tool_get_file_git_history  # noqa: F401
except ImportError:
    from tools.devops import _tool_get_file_git_history  # noqa: F401


try:
    from .tools.devops import _tool_get_commit_diff  # noqa: F401
except ImportError:
    from tools.devops import _tool_get_commit_diff  # noqa: F401


try:
    from .tools.devops import _get_github_token  # noqa: F401
except ImportError:
    from tools.devops import _get_github_token  # noqa: F401


try:
    from .tools.devops import _detect_github_repo  # noqa: F401
except ImportError:
    from tools.devops import _detect_github_repo  # noqa: F401


try:
    from .tools.devops import _tool_create_github_issue  # noqa: F401
except ImportError:
    from tools.devops import _tool_create_github_issue  # noqa: F401


try:
    from .tools.devops import _tool_create_git_fix_branch  # noqa: F401
except ImportError:
    from tools.devops import _tool_create_git_fix_branch  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_bi_get_active_data  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_bi_get_active_data  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_bi_add_chart  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_bi_add_chart  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_vscode_get_active_file  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_vscode_get_active_file  # noqa: F401


try:
    from .tools.rst_docs import _tool_get_sphinx_templates  # noqa: F401
except ImportError:
    from tools.rst_docs import _tool_get_sphinx_templates  # noqa: F401


try:
    from .tools.aosp_jobs import _tool_trigger_aosp_job, _tool_read_aosp_job_log, _tool_list_tel_commands  # noqa: F401
except ImportError:
    from tools.aosp_jobs import _tool_trigger_aosp_job, _tool_read_aosp_job_log, _tool_list_tel_commands  # noqa: F401


try:
    from .tools.logcat_tools import _tool_read_logcat, _tool_watch_logcat, _tool_control_logcat  # noqa: F401
except ImportError:
    from tools.logcat_tools import _tool_read_logcat, _tool_watch_logcat, _tool_control_logcat  # noqa: F401


TOOL_EXECUTORS = {
    "run_tel": _tool_run_tel,
    "trigger_aosp_job": lambda args: _tool_trigger_aosp_job(args),
    "read_aosp_job_log": lambda args: _tool_read_aosp_job_log(args),
    "list_tel_commands": lambda args: _tool_list_tel_commands(args),
    "read_logcat": lambda args: _tool_read_logcat(args),
    "watch_logcat": lambda args: _tool_watch_logcat(args),
    "control_logcat": lambda args: _tool_control_logcat(args),
    "get_aosp_project_info": _tool_get_aosp_project_info,
    "get_sphinx_templates": _tool_get_sphinx_templates,
    "read_file": _tool_read_file,
    "write_file": _tool_write_file,
    "edit_file": _tool_edit_file,
    "list_files": _tool_list_files,
    "grep_search": _tool_grep_search,
    "search_knowledge": _tool_search_knowledge,
    "query_code_graph": lambda args: _tool_query_code_graph(args),
    "save_training_knowledge": _tool_save_training_knowledge,
    "get_file_git_history": _tool_get_file_git_history,
    "get_commit_diff": _tool_get_commit_diff,
    "create_github_issue": _tool_create_github_issue,
    "create_git_fix_branch": _tool_create_git_fix_branch,
    "get_telua_skill": lambda args: _tool_get_telua_skill(args),
    "list_telua_skills": lambda args: _tool_list_telua_skills(args),
    "list_tasks": lambda args: _tool_list_tasks(args),
    "create_task": lambda args: _tool_create_task(args),
    "update_task": lambda args: _tool_update_task(args),
    "add_task_comment": lambda args: _tool_add_task_comment(args),
    "sync_rtc_tasks": lambda args: _tool_sync_rtc_tasks(args),
    "sync_trello_tasks": lambda args: _tool_sync_trello_tasks(args),
    "sync_gerrit_tasks": lambda args: _tool_sync_gerrit_tasks(args),
    "sync_all_tasks": lambda args: _tool_sync_all_tasks(args),
    "list_schedules": lambda args: _tool_list_schedules(args),
    "create_schedule": lambda args: _tool_create_schedule(args),
    "update_schedule": lambda args: _tool_update_schedule(args),
    "delete_schedule": lambda args: _tool_delete_schedule(args),
    "run_schedule_now": lambda args: _tool_run_schedule_now(args),
    "send_telegram_notify": lambda args: _tool_send_telegram_notify(args),
    "read_telegram_messages": lambda args: _tool_read_telegram_messages(args),
    "read_emails": lambda args: _tool_read_emails(args),
    "send_email": lambda args: _tool_send_email(args),
    "read_teams_messages": lambda args: _tool_read_teams_messages(args),
    "send_teams_message": lambda args: _tool_send_teams_message(args),
    "read_calendar_events": lambda args: _tool_read_calendar_events(args),
    "gerrit_list_changes": lambda args: _tool_gerrit_list_changes(args),
    "gerrit_get_change_detail": lambda args: _tool_gerrit_get_change_detail(args),
    "gerrit_get_change_diff": lambda args: _tool_gerrit_get_change_diff(args),
    "gerrit_get_file_content": lambda args: _tool_gerrit_get_file_content(args),
    "rtc_list_work_items": lambda args: _tool_rtc_list_work_items(args),
    "rtc_get_work_item": lambda args: _tool_rtc_get_work_item(args),
    "rtc_get_comments": lambda args: _tool_rtc_get_comments(args),
    "rtc_add_comment": lambda args: _tool_rtc_add_comment(args),
    "speckit_read_context": lambda args: _tool_speckit_read_context(args),
    "speckit_write_artifact": lambda args: _tool_speckit_write_artifact(args),
    "speckit_check_task": lambda args: _tool_speckit_check_task(args),
    "bug_read_context": lambda args: _tool_bug_read_context(args),
    "bug_write_artifact": lambda args: _tool_bug_write_artifact(args),
    "trello_list_cards": lambda args: _tool_trello_list_cards(args),
    "trello_create_card": lambda args: _tool_trello_create_card(args),
    "search_confluence": lambda args: _tool_search_confluence(args),
    "get_confluence_page": lambda args: _tool_get_confluence_page(args),
    "bi_get_active_data": lambda args: _tool_bi_get_active_data(args),
    "bi_add_chart": lambda args: _tool_bi_add_chart(args),
    "vscode_get_active_file": lambda args: _tool_vscode_get_active_file(args),
}

try:
    from .tools.tasks_schedules import _tool_list_tasks  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_list_tasks  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_create_task  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_create_task  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_sync_rtc_tasks  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_sync_rtc_tasks  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_sync_trello_tasks  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_sync_trello_tasks  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_sync_gerrit_tasks  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_sync_gerrit_tasks  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_sync_all_tasks  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_sync_all_tasks  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_list_schedules  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_list_schedules  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_create_schedule  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_create_schedule  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_update_schedule  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_update_schedule  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_delete_schedule  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_delete_schedule  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_run_schedule_now  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_run_schedule_now  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_update_task  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_update_task  # noqa: F401


try:
    from .tools.tasks_schedules import _tool_add_task_comment  # noqa: F401
except ImportError:
    from tools.tasks_schedules import _tool_add_task_comment  # noqa: F401

_SKILL_LOOKUP_TIMEOUT_S = 5.0
_SKILL_LOOKUP_PENDING: dict = {}


try:
    from .tools.knowledge import _tool_get_telua_skill  # noqa: F401
except ImportError:
    from tools.knowledge import _tool_get_telua_skill  # noqa: F401


try:
    from .tools.knowledge import _lookup_telua_skill  # noqa: F401
except ImportError:
    from tools.knowledge import _lookup_telua_skill  # noqa: F401

try:
    from .tools.knowledge import _tool_list_telua_skills  # noqa: F401
    from .tools.knowledge import _tool_query_code_graph  # noqa: F401
except ImportError:
    from tools.knowledge import _tool_list_telua_skills  # noqa: F401
    from tools.knowledge import _tool_query_code_graph  # noqa: F401

# OpenAI-style tool schemas (also converted for Anthropic).
try:
    from .tools.schemas import TOOL_SCHEMAS  # noqa: E402, F401
except ImportError:
    from tools.schemas import TOOL_SCHEMAS  # noqa: E402, F401
