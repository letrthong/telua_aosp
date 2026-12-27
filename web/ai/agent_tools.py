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


def _tool_run_tel(args: dict) -> str:
    cmd = str(args.get("cmd", "")).strip()
    if not cmd:
        return "[ERROR] empty command"
    blocked = _cmd_is_blocked(cmd)
    if blocked:
        return f"[BLOCKED] command matches safety rule '{blocked}' and was not executed."
    if _SLOW_SHELL_SEARCH_RE.search(cmd):
        return (
            "[BLOCKED BY PERFORMANCE GUARDRAIL] Do NOT run recursive shell grep/find/rg via `run_tel` "
            "(can hang for minutes/hours on large 100GB–1TB AOSP trees). "
            "Use `search_knowledge(query=...)` (VectorDB — instant indexed search) FIRST! "
            "Only if VectorDB lacks specific details, use `grep_search(query=..., path='<specific_file_or_small_subdir>')` "
            "or `read_file(path='<exact_Path_from_VectorDB>')`."
        )

    # Determine working directory: explicit `cwd` -> Target Path dir (for `tel b`/`tel t`) -> toolkit root
    run_cwd = str(_repo_root())
    req_cwd = str(args.get("cwd") or "").strip()
    if req_cwd:
        if Path(req_cwd).is_dir():
            run_cwd = req_cwd
        else:
            return f"[ERROR] cwd directory not found: {req_cwd}"
    elif _TEL_NEEDS_PROJECT_CWD_RE.match(cmd):
        # Fallback chain: active Target Path dir -> resolved AOSP source dir -> AOSP_ROOT_DIR -> Visual Code project root
        info = _get_aosp_build_info()
        aosp_root = str(info.get("aosp_root_dir") or "").strip().rstrip("/\\")
        candidates = [
            str(getattr(_CHAT_CTX, "target_dir", "") or "").strip(),
            _resolve_aosp_source_dir(info),
            aosp_root,
        ]
        try:
            from telua_web_code import get_code_roots
            for r in get_code_roots():
                if r.get("id") == "project" and r.get("exists") and r.get("path"):
                    candidates.append(str(r["path"]).strip())
        except Exception:
            pass
        for cand_dir in candidates:
            if cand_dir and Path(cand_dir).is_dir():
                run_cwd = cand_dir
                break

    build_script = str(_repo_root() / "build_apk.sh").replace("\\", "/")
    wrapped_cmd = (
        f'tel() {{ bash "{build_script}" "$@"; }}\n'
        f'telua() {{ bash "{build_script}" "$@"; }}\n'
        f"{cmd}\n"
    )
    _emit_tool_log(f"$ {cmd}\n[cwd: {run_cwd}]\n")
    try:
        popen_kwargs = {
            "cwd": run_cwd,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(["bash", "-c", wrapped_cmd], **popen_kwargs)
        from .ai_executors import register_subprocess, unregister_subprocess
        register_subprocess(proc)

        from collections import deque
        head_lines: List[str] = []
        tail_lines: "deque[str]" = deque(maxlen=1200)
        head_cap = 80
        log_cb = getattr(_CHAT_CTX, "tool_log_cb", None)
        start_t = time.monotonic()
        last_activity = [start_t]

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    clean = _ANSI_ESCAPE_RE.sub("", line)
                    last_activity[0] = time.monotonic()
                    if len(head_lines) < head_cap:
                        head_lines.append(clean)
                    else:
                        tail_lines.append(clean)
                    if callable(log_cb):
                        try:
                            log_cb(clean)
                        except Exception:
                            pass
            except Exception:
                pass

        t_read = threading.Thread(target=_reader, daemon=True)
        t_read.start()

        # Sliding idle timeout: resets to 300s every time new log output arrives so
        # real 30-60 min AOSP builds/tests are NEVER killed while making progress.
        idle_timeout_s = 300.0
        max_total_s = 7200.0  # 2h hard safety cap against infinite-print loops
        timeout_reason = ""
        while proc.poll() is None:
            now_t = time.monotonic()
            if (now_t - last_activity[0]) >= idle_timeout_s:
                timeout_reason = f"no output for {int(idle_timeout_s)}s (idle timeout)"
                break
            if (now_t - start_t) >= max_total_s:
                timeout_reason = f"exceeded max runtime limit ({int(max_total_s // 60)}m)"
                break
            time.sleep(0.15)

        if timeout_reason:
            _kill_proc_tree(proc)
            unregister_subprocess(proc)
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            t_read.join(timeout=1.0)
            partial = ("".join(head_lines) + "".join(tail_lines)).strip()
            tail = partial[-1500:] if partial else "(no output)"
            return f"[ERROR] command timed out ({timeout_reason}) in {run_cwd}\n--- Last output ---\n{tail}"

        # Main bash process exited — drain remaining buffered output briefly, then kill any
        # orphaned background children (e.g. RAM sampler / adb daemon) that inherited stdout pipe
        # so we NEVER hang waiting for EOF on a leaked pipe FD!
        t_read.join(timeout=0.6)
        if t_read.is_alive():
            _kill_proc_tree(proc)
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            t_read.join(timeout=0.5)
        else:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
        unregister_subprocess(proc)

        out = ("".join(head_lines) + "".join(tail_lines)).strip()
        header = f"[cwd: {run_cwd}] [exit_code: {proc.returncode}]"
        if not out:
            return f"{header}\n(no output)"
        if len(out) > DEFAULT_MAX_TOOL_OUTPUT:
            # Keep head + tail so compiler/test errors at the end are never truncated!
            head_len = min(800, DEFAULT_MAX_TOOL_OUTPUT // 4)
            tail_len = max(500, DEFAULT_MAX_TOOL_OUTPUT - head_len - 80)
            out = f"{out[:head_len]}\n... [truncated {len(out) - head_len - tail_len} chars] ...\n{out[-tail_len:]}"
        if proc.returncode != 0:
            return f"{header}\n{out}\n\n[NOTE] Command failed (exit_code={proc.returncode}). Diagnose the root cause and report clearly without blindly repeating the identical command."
        return f"{header}\n{out}"
    except Exception as exc:
        return f"[ERROR] {exc}"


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


def _tool_read_file(args: dict) -> str:
    """Read file content with line numbers, constrained by guardrails to prevent token burning."""
    rel = str(args.get("path", "")).strip()
    path, err = _resolve_workspace_or_docs_path(rel, allow_sources=True)
    if err or path is None:
        return err
    if not path.is_file():
        return f"[ERROR] file not found: {rel}"

    guardrails = get_ai_guardrails()
    max_lines = max(10, min(int(guardrails.get("max_lines_per_read", 150)), 500))
    max_chars = max(1000, min(int(guardrails.get("max_tool_output_chars", 6000)), 20000))

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return f"[ERROR] {exc}"

    if not text.strip():
        return f"(empty file: {rel})"

    # Structure & AST-aware code reading
    from .code_structure_engine import CodeStructureEngine

    # Mode 1: High-level symbol outline
    if args.get("outline"):
        return CodeStructureEngine.get_outline(text, path.name, rel_path=rel)

    # Mode 2: Complete method/symbol extraction
    target_symbol = str(args.get("method") or args.get("symbol") or "").strip()
    if target_symbol:
        sym_res = CodeStructureEngine.extract_symbol(text, path.name, target_symbol, rel_path=rel)
        if sym_res:
            return sym_res["output"]
        return (
            f"[NOT FOUND] Symbol '{target_symbol}' was not found in {rel}.\n"
            f"Use read_file(path='{rel}', outline=True) to inspect available classes and methods."
        )

    # Mode 3: Line range reading with flexible length & smart boundary snapping
    guardrails = get_ai_guardrails()
    default_max_lines = int(guardrails.get("max_lines_per_read", 150))
    requested_max_lines = args.get("max_lines")
    if requested_max_lines is not None:
        try:
            max_lines = max(10, min(int(requested_max_lines), 500))
        except (ValueError, TypeError):
            max_lines = default_max_lines
    else:
        max_lines = max(10, min(default_max_lines, 500))

    max_chars = max(1000, min(int(guardrails.get("max_tool_output_chars", 6000)), 20000))

    lines = text.splitlines()
    total_lines = len(lines)

    try:
        start_line = max(1, int(args.get("start_line", 1)))
    except (ValueError, TypeError):
        start_line = 1

    try:
        if "end_line" in args and args["end_line"] is not None:
            end_line = max(start_line, int(args["end_line"]))
        else:
            end_line = start_line + max_lines - 1
    except (ValueError, TypeError):
        end_line = start_line + max_lines - 1

    if (end_line - start_line + 1) > max_lines:
        end_line = start_line + max_lines - 1

    actual_end = min(total_lines, end_line)

    # Smart Boundary Snapping: expand end_line up to 50 lines to complete the active method
    snap_note = ""
    try:
        _, s_end, note = CodeStructureEngine.snap_boundaries(
            text, path.name, start_line, actual_end, max_snap=50
        )
        if s_end != actual_end and s_end <= total_lines:
            actual_end = s_end
            snap_note = f" {note}" if note else ""
    except Exception:
        pass

    selected_lines = lines[start_line - 1 : actual_end]

    numbered_lines = []
    char_count = 0
    hit_char_limit = False

    for idx, line in enumerate(selected_lines, start=start_line):
        formatted = f"{idx:4d} | {line}"
        if char_count + len(formatted) > max_chars:
            hit_char_limit = True
            break
        numbered_lines.append(formatted)
        char_count += len(formatted) + 1

    if hit_char_limit:
        if not numbered_lines:  # a single line longer than the limit
            numbered_lines.append(f"{start_line:4d} | {selected_lines[0]}"[:max_chars])
        actual_end = start_line + len(numbered_lines) - 1

    header = f"=== FILE: {rel} (Lines {start_line}-{actual_end} of {total_lines} total lines){snap_note} ==="
    body = "\n".join(numbered_lines)

    footer = ""
    if actual_end < total_lines:
        rem = total_lines - actual_end
        footer = f"\n... [{rem} lines remaining. Use read_file with start_line={actual_end+1} to read next chunk] ..."
    elif hit_char_limit:
        footer = f"\n... [Output truncated at {max_chars} chars guardrail limit] ..."

    return f"{header}\n{body}{footer}"


def _validate_rst_mermaid_blocks(new_text: str) -> Optional[str]:
    """Catch common Mermaid JS parse errors inside `.. mermaid::` blocks before saving .rst.

    Sphinx itself does not execute Mermaid JS during sphinx-build, so syntax errors like
    unquoted `()` or `&` inside edge labels (`A -->|Calls setup() & release()| B`) or
    unquoted `()` inside `[...]` node labels only fail later in the browser.
    """
    lines = str(new_text or "").splitlines()
    errors: List[str] = []
    i = 0
    while i < len(lines):
        # Reject unsupported/fabricated `.. code-block:: tex|text|ascii|plain` blocks used for ASCII diagrams
        m_cb = re.match(r"^\s*\.\.\s+code-block::\s*(\S+)\s*$", lines[i], flags=re.IGNORECASE)
        if m_cb and m_cb.group(1).lower() in ("tex", "text", "ascii", "plain", "none"):
            cb_lang = m_cb.group(1)
            cb_line = i + 1
            cb_indent = len(lines[i]) - len(lines[i].lstrip(" \t"))
            # Check recent non-empty heading above this block
            prev_heading = ""
            for back in range(i - 1, max(-1, i - 6), -1):
                st = lines[back].strip()
                if st and not re.match(r"^[-=~^`\"#*+]{3,}$", st):
                    prev_heading = st.lower()
                    break
            i += 1
            cb_body: List[str] = []
            while i < len(lines):
                ln = lines[i]
                if not ln.strip():
                    i += 1
                    continue
                if len(ln) - len(ln.lstrip(" \t")) <= cb_indent:
                    break
                cb_body.append(ln)
                i += 1
            body_text = "\n".join(cb_body)
            is_diag_heading = any(k in prev_heading for k in ("sequence", "diagram", "flow", "architecture", "impact"))
            has_ascii_arrows = bool(re.search(r"(-->|<--|->>|<<-|\+---+|[│┌┐└┘├┤┬┴┼])", body_text)) or len(re.findall(r"->", body_text)) >= 2
            if cb_lang.lower() == "tex" or (is_diag_heading and has_ascii_arrows):
                errors.append(
                    f"Line {cb_line}: `.. code-block:: {cb_lang}` is NOT allowed for diagrams (Sphinx templates do not use ASCII/tex blocks for diagrams). "
                    "Replace it with a valid `.. mermaid::` block (`sequenceDiagram` or `graph LR`) matching `sphinx/templates/review/review/cl_sample.rst`."
                )
            continue

        if re.match(r"^\s*\.\.\s+mermaid::\s*$", lines[i]):
            dir_indent = len(lines[i]) - len(lines[i].lstrip(" \t"))
            i += 1
            block_lines: List[Tuple[int, str]] = []
            while i < len(lines):
                ln = lines[i]
                if not ln.strip():
                    i += 1
                    continue
                cur_indent = len(ln) - len(ln.lstrip(" \t"))
                if cur_indent <= dir_indent:
                    break
                if not ln.strip().startswith(":"):  # skip directive options like :align:
                    block_lines.append((i + 1, ln.strip()))
                i += 1

            if not block_lines:
                continue
            # Skip leading %%{init:...}%% directive lines when checking diagram type
            first_idx = 0
            while first_idx < len(block_lines) and block_lines[first_idx][1].startswith("%%"):
                first_idx += 1
            if first_idx >= len(block_lines):
                continue
            header_raw = block_lines[first_idx][1]
            header_low = header_raw.lower()
            valid_headers = (
                "graph ", "flowchart ", "sequencediagram", "classdiagram",
                "statediagram", "erdiagram", "gantt", "pie", "mindmap",
                "timeline", "gitgraph", "journey", "quadrantchart",
                "xychart-beta", "block-beta", "c4",
            )
            if not any(header_low.startswith(h) for h in valid_headers):
                errors.append(
                    f"Line {block_lines[first_idx][0]}: Invalid Mermaid 10.9.8 diagram header `{header_raw[:60]}`. "
                    "Start with e.g. `graph TD`, `flowchart LR`, `sequenceDiagram`, or `classDiagram`."
                )
                continue

            is_graph = header_low.startswith("graph ") or header_low.startswith("flowchart ")
            is_seq = header_low.startswith("sequencediagram")

            if is_graph:
                subgraph_depth = 0
                for lineno, s in block_lines[first_idx + 1:]:
                    if s.startswith("%%"):
                        continue
                    # Track subgraph / end balance & strict Mermaid 10.9.8 subgraph title syntax
                    m_sub = re.match(r"^subgraph\s+(.+)$", s, flags=re.IGNORECASE)
                    if m_sub:
                        subgraph_depth += 1
                        sub_arg = m_sub.group(1).strip()
                        # Valid forms: `subgraph id`, `subgraph "Title"`, `subgraph id["Title"]`
                        is_id_bracket_quoted = bool(re.match(r'^[A-Za-z_][\w-]*\s*\[\s*".*"\s*\]$', sub_arg))
                        is_plain_quoted = sub_arg.startswith('"') and sub_arg.endswith('"')
                        is_simple_id = bool(re.match(r"^[A-Za-z_][\w-]*$", sub_arg))
                        if not (is_id_bracket_quoted or is_plain_quoted or is_simple_id):
                            bad_sub = re.search(r"[()\[\]{}&<>:;]", sub_arg)
                            if bad_sub:
                                errors.append(
                                    f"Line {lineno}: Mermaid 10.9.8 `subgraph {sub_arg}` contains unquoted `{bad_sub.group(0)}`. "
                                    f'Use `subgraph sg_{subgraph_depth}["{sub_arg.replace(chr(34), chr(39))}"]`.'
                                )
                        continue
                    if s.lower() == "end":
                        subgraph_depth -= 1
                        if subgraph_depth < 0:
                            errors.append(f"Line {lineno}: Unexpected `end` without matching `subgraph`.")
                        continue
                    # 1. Check edge labels `|...|`: unquoted (), [], {}, &, <, >, ; break Mermaid 10.9.8 parser
                    for m in re.finditer(r"\|([^|\n]+)\|", s):
                        lbl = m.group(1).strip()
                        if lbl.startswith('"') and lbl.endswith('"'):
                            continue
                        bad = re.search(r"[()\[\]{}&<>;]", lbl)
                        if bad:
                            errors.append(
                                f"Line {lineno}: Mermaid edge label `|{lbl}|` contains unquoted `{bad.group(0)}`. "
                                f'Wrap it in quotes `|"{lbl}"|` or remove `()` / `&` (e.g. `|Calls setup and release|`).'
                            )
                    # 2. Check square-bracket node labels `id[...]` containing unquoted (), {}, &, <, >, ;
                    for m in re.finditer(r"\b[A-Za-z_]\w*\[([^\[\]\n]+)\]", s):
                        nlbl = m.group(1).strip()
                        if nlbl.startswith('"') and nlbl.endswith('"'):
                            continue
                        bad = re.search(r"[(){}&<>;]", nlbl)
                        if bad:
                            errors.append(
                                f"Line {lineno}: Mermaid node label `[{nlbl}]` contains unquoted `{bad.group(0)}`. "
                                f'Wrap it in quotes: `["{nlbl}"]`.'
                            )
                    # 3. Check diamond/decision node labels `id{...}` containing unquoted (), [], &, <, >, ;
                    for m in re.finditer(r"\b[A-Za-z_]\w*\{([^{}\n]+)\}", s):
                        dlbl = m.group(1).strip()
                        if dlbl.startswith('"') and dlbl.endswith('"'):
                            continue
                        bad = re.search(r"[()\[\]&<>;]", dlbl)
                        if bad:
                            errors.append(
                                f"Line {lineno}: Mermaid decision label `{{{dlbl}}}` contains unquoted `{bad.group(0)}`. "
                                f'Wrap it in quotes: `{{"{dlbl}"}}`.'
                            )
                if subgraph_depth > 0:
                    errors.append(
                        f"Line {block_lines[-1][0]}: Unclosed Mermaid `subgraph` ({subgraph_depth} missing `end` statement(s))."
                    )
            elif is_seq:
                seq_depth = 0
                for lineno, s in block_lines[first_idx + 1:]:
                    if s.startswith("%%"):
                        continue
                    low_s = s.lower()
                    if re.match(r"^subgraph\b", low_s):
                        errors.append(
                            f"Line {lineno}: `subgraph` is not valid inside `sequenceDiagram` (use `box` or `rect`)."
                        )
                        continue
                    if re.match(r"^(?:alt|opt|loop|par|critical|break|rect|box)\b", low_s):
                        seq_depth += 1
                    elif low_s == "end":
                        seq_depth -= 1
                        if seq_depth < 0:
                            errors.append(f"Line {lineno}: Unexpected `end` in `sequenceDiagram` without matching block opener.")
                if seq_depth > 0:
                    errors.append(
                        f"Line {block_lines[-1][0]}: Unclosed block in `sequenceDiagram` ({seq_depth} missing `end` statement(s))."
                    )
        else:
            i += 1

    if errors:
        return (
            "[ERROR] Mermaid syntax error(s) detected in `.. mermaid::` block (file NOT saved — fix and retry):\n- "
            + "\n- ".join(errors[:6])
        )
    return None


def _validate_rst_sphinx_build(path: Path, new_text: str) -> Optional[str]:
    """Validate that writing/editing a .rst file builds cleanly with Sphinx before saving.

    Returns None if build succeeds, or an '[ERROR] ...' string describing build errors.
    """
    if path.suffix.lower() != ".rst":
        return None

    mermaid_err = _validate_rst_mermaid_blocks(new_text)
    if mermaid_err:
        return mermaid_err

    root = _repo_root().resolve()
    resolved_path = path.resolve()

    # Locate the Sphinx project directory containing this .rst file
    docs_dir: Optional[Path] = None
    active_dd = str(getattr(_CHAT_CTX, "docs_dir", "") or "").strip()
    if active_dd:
        cand_dd = Path(active_dd)
        cand_dd = (cand_dd if cand_dd.is_absolute() else (root / cand_dd)).resolve()
        if cand_dd.is_dir() and resolved_path.is_relative_to(cand_dd):
            docs_dir = cand_dd

    if docs_dir is None:
        cur = resolved_path.parent
        while cur and cur != cur.parent and cur != root.parent:
            if any((cur / marker).is_file() for marker in ("conf.py", "metadata.json", "index.rst")):
                docs_dir = cur
                break
            if cur == root:
                break
            cur = cur.parent

    try:
        with tempfile.TemporaryDirectory(prefix="telua_rst_check_") as tmp_root:
            tmp_root_path = Path(tmp_root)
            tmp_src = tmp_root_path / "src"
            tmp_out = tmp_root_path / "html"

            if docs_dir is not None and docs_dir.is_dir() and resolved_path.is_relative_to(docs_dir):
                rel_in_docs = resolved_path.relative_to(docs_dir)
                shutil.copytree(
                    docs_dir,
                    tmp_src,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("_build", ".git", ".staging", "__pycache__", "*.rst.bak"),
                )
                # Also overlay any pending staged .rst writes in the same docs_dir so
                # editing review/index.rst right after staging a new review/cl_xxx.rst validates cleanly.
                with _PENDING_WRITES_LOCK:
                    pending_snapshot = list(_PENDING_WRITES.values())
                for rec in pending_snapshot:
                    if rec.get("tool") != "write_file":
                        continue
                    rec_path_str = str(rec.get("path") or "").strip()
                    if not rec_path_str.lower().endswith(".rst"):
                        continue
                    try:
                        rec_p = Path(rec_path_str).resolve()
                        if rec_p.is_relative_to(docs_dir):
                            rec_rel = rec_p.relative_to(docs_dir)
                            rec_dst = tmp_src / rec_rel
                            rec_dst.parent.mkdir(parents=True, exist_ok=True)
                            rec_dst.write_text(str((rec.get("args") or {}).get("content") or ""), encoding="utf-8")
                    except Exception:
                        continue
            else:
                tmp_src.mkdir(parents=True, exist_ok=True)
                rel_in_docs = Path(resolved_path.name)

            staged_file = tmp_src / rel_in_docs
            staged_file.parent.mkdir(parents=True, exist_ok=True)
            staged_file.write_text(new_text, encoding="utf-8")

            # Ensure conf.py / _static / asset fallbacks match telua_web_docs._build_sphinx_docs_py
            if not (tmp_src / "conf.py").is_file():
                for candidate in (
                    root / "sphinx" / "templates" / "basic" / "conf.py",
                    root / "sphinx" / "templates" / "architecture" / "conf.py",
                    root / "sphinx" / "conf.py",
                ):
                    if candidate.is_file():
                        shutil.copy2(candidate, tmp_src / "conf.py")
                        break

            if not (tmp_src / "_static").is_dir():
                for candidate in (
                    root / "sphinx" / "templates" / "basic" / "_static",
                    root / "sphinx" / "templates" / "architecture" / "_static",
                ):
                    if candidate.is_dir():
                        shutil.copytree(candidate, tmp_src / "_static", dirs_exist_ok=True)
                        break

            if not (tmp_src / "asset").is_dir():
                for candidate in (
                    root / "sphinx" / "templates" / "basic" / "asset",
                    root / "sphinx" / "templates" / "architecture" / "asset",
                ):
                    if candidate.is_dir():
                        shutil.copytree(candidate, tmp_src / "asset", dirs_exist_ok=True)
                        break

            inject_script = root / "sphinx" / "scripts" / "inject_plantuml.py"
            if inject_script.is_file():
                subprocess.run(
                    [sys.executable, str(inject_script), str(tmp_src)],
                    capture_output=True, text=True, errors="replace", timeout=30,
                )

            merge_script = root / "sphinx" / "scripts" / "merge_docs.py"
            if (tmp_src / "metadata.json").is_file() and merge_script.is_file():
                subprocess.run(
                    [sys.executable, str(merge_script), str(tmp_src)],
                    capture_output=True, text=True, errors="replace", timeout=30,
                )

            if not (tmp_src / "index.rst").is_file():
                doc_ref = rel_in_docs.with_suffix("").as_posix()
                (tmp_src / "index.rst").write_text(
                    f"Validation Index\n================\n\n.. toctree::\n   :maxdepth: 2\n\n   {doc_ref}\n",
                    encoding="utf-8",
                )

            cmd = [sys.executable, "-m", "sphinx", "-E", "-a", "-q", "-b", "html", str(tmp_src), str(tmp_out)]
            proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, errors="replace", timeout=60)
            stderr = (proc.stderr or "").strip()
            stdout = (proc.stdout or "").strip()

            if proc.returncode != 0:
                detail = (stderr or stdout or f"exit code {proc.returncode}")[-2000:]
                return (
                    f"[ERROR] Sphinx build failed for '{path.name}' (exit={proc.returncode}). "
                    f"File was NOT saved. Fix the RST/Sphinx error and retry:\n{detail}"
                )

            # Sphinx often exits 0 on RST syntax errors/warnings unless -W is passed.
            # Flag any CRITICAL globally, or SEVERE/ERROR/WARNING touching this file.
            # Ignore 'document isn't included in any toctree' ([toc.not_included]) because
            # brand-new .rst files are created BEFORE being registered in index.rst's toctree.
            rel_posix = rel_in_docs.as_posix()
            rel_stem = rel_in_docs.with_suffix("").as_posix()
            err_lines = []
            for ln in stderr.splitlines():
                if "document isn't included in any toctree" in ln or "[toc.not_included]" in ln:
                    continue
                if any(lvl in ln for lvl in ("CRITICAL:", "SEVERE:", "ERROR:", "WARNING:")):
                    if (
                        "CRITICAL:" in ln
                        or path.name in ln
                        or rel_posix in ln
                        or f"'{rel_stem}'" in ln
                        or f"/{rel_stem}:" in ln
                    ):
                        err_lines.append(ln)
            if err_lines:
                detail = "\n".join(err_lines[:20])
                return (
                    f"[ERROR] Sphinx build reported RST errors/warnings in '{path.name}'. "
                    f"File was NOT saved. Fix these issues and retry:\n{detail}"
                )
            return None
    except subprocess.TimeoutExpired:
        return f"[ERROR] Sphinx build validation timed out for '{path.name}'. File was NOT saved."
    except Exception as exc:
        return f"[ERROR] Sphinx build validation failed for '{path.name}': {exc}"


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


def _auto_register_rst_in_toctree(path: Path) -> str:
    """Automatically register a newly written .rst file into its enclosing index.rst `.. toctree::` if missing.

    Covers nested folders like `docs/review/12-26/cl_1333622.rst` -> `docs/review/index.rst` (`12-26/cl_1333622`).
    """
    if path.suffix.lower() != ".rst" or path.name.lower() == "index.rst":
        return ""
    try:
        resolved = path.resolve()
        # Look up to 2 ancestor levels (same folder, then parent folder e.g. review/12-26 -> review/)
        cand_indices = [resolved.parent / "index.rst", resolved.parent.parent / "index.rst"]
        idx_file: Optional[Path] = None
        for cand in cand_indices:
            if cand.is_file():
                txt = cand.read_text(encoding="utf-8", errors="replace")
                if ".. toctree::" in txt:
                    idx_file = cand
                    break
        if idx_file is None:
            return ""

        entry = resolved.relative_to(idx_file.parent).with_suffix("").as_posix()
        txt = idx_file.read_text(encoding="utf-8", errors="replace")
        lines = txt.splitlines()

        # Check if entry is already registered (plain or `Title <entry>`)
        for ln in lines:
            st = ln.strip()
            if st == entry or st == f"{entry}.rst" or f"<{entry}>" in st or f"<{entry}.rst>" in st:
                return ""

        # Locate the last `.. toctree::` block and append `entry` at the end of its body
        toc_idx = -1
        for idx, ln in enumerate(lines):
            if re.match(r"^\s*\.\.\s+toctree::\s*$", ln):
                toc_idx = idx
        if toc_idx < 0:
            return ""

        toc_indent = len(lines[toc_idx]) - len(lines[toc_idx].lstrip(" \t"))
        entry_indent = " " * (toc_indent + 3)
        insert_at = toc_idx + 1
        saw_blank = False
        while insert_at < len(lines):
            ln = lines[insert_at]
            st = ln.strip()
            if not st:
                saw_blank = True
                insert_at += 1
                continue
            cur_indent = len(ln) - len(ln.lstrip(" \t"))
            if cur_indent <= toc_indent:
                break
            if not st.startswith(":"):
                entry_indent = ln[:cur_indent]
            insert_at += 1

        # Back up over trailing blank lines so entry sits cleanly at the bottom of the toctree block
        while insert_at > toc_idx + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1

        if not saw_blank:
            lines.insert(insert_at, "")
            insert_at += 1
        lines.insert(insert_at, f"{entry_indent}{entry}")
        idx_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f" (auto-registered '{entry}' in {idx_file.parent.name}/{idx_file.name})"
    except Exception:
        return ""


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


def _stage_pending_write(tool_name: str, args: dict) -> Tuple[str, Optional[dict]]:
    """Validate a write_file / edit_file call and stage it for user confirmation without touching disk."""
    rel = str(args.get("path", "")).strip()
    path, err = _resolve_workspace_or_docs_path(rel, allow_sources=True, allow_docs=True, allow_aosp_root=True)
    if err or path is None:
        return err, None

    resolved_str = path.as_posix()
    is_new = not path.is_file()
    if tool_name == "write_file":
        content = args.get("content", "")
        if content is None:
            return "[ERROR] missing 'content'", None
        old_text = None if is_new else path.read_text(encoding="utf-8", errors="replace")
        new_text = str(content)
        summary = f"Create new file ({len(new_text)} chars)" if is_new else f"Overwrite file ({len(new_text)} chars)"
    elif tool_name == "edit_file":
        target = args.get("target", "")
        replacement = args.get("replacement", "")
        if not target:
            return "[ERROR] missing 'target' snippet to replace", None
        if is_new:
            return f"[ERROR] file not found: {resolved_str}", None
        old_text = path.read_text(encoding="utf-8", errors="replace")
        if target not in old_text:
            return f"[ERROR] target snippet not found in {resolved_str}", None
        new_text = old_text.replace(target, replacement, 1)
        summary = "Edit file (replace snippet)"
    else:
        return f"[ERROR] unsupported approval tool: {tool_name}", None

    build_err = _validate_rst_sphinx_build(path, new_text)
    if build_err:
        return build_err, None

    preview = _build_write_preview(resolved_str, old_text, new_text)
    approval_id = uuid.uuid4().hex[:12]
    staged_args = dict(args)
    staged_args["path"] = resolved_str
    record = {
        "id": approval_id,
        "tool": tool_name,
        "path": resolved_str,
        "docs_dir": str(getattr(_CHAT_CTX, "docs_dir", "") or "").strip(),
        "target_dir": str(getattr(_CHAT_CTX, "target_dir", "") or "").strip(),
        "args": staged_args,
        "is_new": is_new,
        "summary": summary,
        "preview": preview,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _PENDING_WRITES_LOCK:
        if len(_PENDING_WRITES) >= _MAX_PENDING_WRITES:
            oldest_key = next(iter(_PENDING_WRITES))
            _PENDING_WRITES.pop(oldest_key, None)
        _PENDING_WRITES[approval_id] = record

    public_item = {
        "id": approval_id,
        "tool": tool_name,
        "path": resolved_str,
        "is_new": is_new,
        "summary": summary,
        "preview": preview,
    }
    llm_msg = (
        f"[PENDING USER APPROVAL id={approval_id}] Proposed {tool_name} on '{resolved_str}' was staged "
        f"and NOT written to disk yet because Auto-Apply Edits is OFF. "
        f"STOP calling search_knowledge, read_file, grep_search, or gerrit_* tools now and do NOT retry writing this file; "
        f"do NOT print (A)/(B) approve/reject options in your text (the UI already renders the Approve & Write card). "
        f"Immediately return a concise summary."
    )
    return llm_msg, public_item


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


def _tool_grep_search(args: dict) -> str:
    """Fast recursive text/regex search across files (uses ripgrep if available,
    otherwise pruned os.scandir Python fallback)."""
    import fnmatch
    import shutil

    query = str(args.get("query", "")).strip()
    if not query:
        return "[ERROR] missing 'query' parameter"

    raw_path = str(args.get("path", ".") or ".").strip()
    target, err = _resolve_grep_target(raw_path)
    if err or target is None:
        return err
    if not target.exists():
        return f"[ERROR] path not found: {raw_path}"

    is_regex = bool(args.get("is_regex", False))
    case_sensitive = bool(args.get("case_sensitive", True))
    include_glob = str(args.get("include", "") or "").strip()
    try:
        max_results = max(1, min(int(args.get("max_results", 50)), 200))
    except (TypeError, ValueError):
        max_results = 50

    # 1. Fast path: ripgrep (rg) if installed on host
    rg_bin = shutil.which("rg")
    if rg_bin:
        cmd = [
            rg_bin, "--no-heading", "--line-number", "--color=never",
            "--max-filesize=2M", "--max-count=20",
        ]
        if not is_regex:
            cmd.append("--fixed-strings")
        if not case_sensitive:
            cmd.append("--ignore-case")
        if include_glob:
            cmd.extend(["--glob", include_glob])
        for ig in _GREP_IGNORE_DIRS:
            cmd.extend(["--glob", f"!{ig}/**"])
        cmd.extend(["--", query, str(target)])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
            lines = [l for l in proc.stdout.splitlines() if l.strip()]
            if not lines:
                return f"(No matches for '{query}' in {raw_path})"
            truncated = len(lines) > max_results
            out_lines = lines[:max_results]
            # Shorten absolute prefix relative to target when searching a directory
            prefix = str(target).rstrip("\\/") + os.sep
            cleaned = [l[len(prefix):] if l.startswith(prefix) else l for l in out_lines]
            header = f"Found {len(out_lines)}{'+' if truncated else ''} match(es) for '{query}' in {raw_path}:\n"
            return header + "\n".join(cleaned)
        except Exception:
            pass  # fall through to Python walker

    # 2. Pure-Python fallback (pruned os.scandir)
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(query if is_regex else re.escape(query), flags)
    except re.error as exc:
        return f"[ERROR] invalid regex '{query}': {exc}"

    matches: List[str] = []
    files_scanned = 0
    max_file_bytes = 2 * 1024 * 1024

    def scan_file(fpath: Path, rel_label: str) -> None:
        nonlocal files_scanned
        if len(matches) >= max_results:
            return
        if fpath.suffix.lower() in _GREP_BINARY_EXTS:
            return
        if include_glob and not fnmatch.fnmatch(fpath.name, include_glob):
            return
        try:
            if fpath.stat().st_size > max_file_bytes:
                return
            files_scanned += 1
            with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                for lineno, line in enumerate(fh, 1):
                    if pattern.search(line):
                        matches.append(f"{rel_label}:{lineno}: {line.rstrip()[:240]}")
                        if len(matches) >= max_results:
                            return
        except OSError:
            return

    if target.is_file():
        scan_file(target, target.name)
    else:
        base_str = str(target)
        prefix = base_str.rstrip("\\/") + os.sep
        stack = [base_str]
        while stack and len(matches) < max_results:
            cur = stack.pop()
            try:
                it = os.scandir(cur)
            except OSError:
                continue
            with it:
                for entry in it:
                    if len(matches) >= max_results:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name not in _GREP_IGNORE_DIRS:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            rel = entry.path[len(prefix):] if entry.path.startswith(prefix) else entry.name
                            scan_file(Path(entry.path), rel.replace("\\", "/"))
                    except OSError:
                        continue

    if not matches:
        return f"(No matches for '{query}' in {raw_path}; scanned {files_scanned} files)"
    more = "+" if len(matches) >= max_results else ""
    return f"Found {len(matches)}{more} match(es) for '{query}' in {raw_path}:\n" + "\n".join(matches)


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


def _filter_rag_records(records: list, allow_private: bool, limit: int, query: str = "") -> list:
    """Filter private records, deduplicate identical/copied chunk content, and apply 0ms path/symbol boost."""
    import hashlib
    from .db.utils import strip_chunk_header

    raw = list(records or [])
    if not allow_private:
        raw = [r for r in raw if not _is_private_rag_record(r)]
    if not raw:
        return []

    # 1. Deduplicate by normalized content body (prevents sending duplicate chunks to LLM)
    unique: list = []
    seen_hashes = set()
    seen_locs = set()
    for rec in raw:
        m = rec.get("meta") or {}
        rel = str(m.get("abs_path") or m.get("rel_path") or m.get("source") or "").strip().lower()
        sl = str(m.get("start_line") or "")
        if rel and sl:
            loc_key = (rel, sl)
            if loc_key in seen_locs:
                continue
            seen_locs.add(loc_key)

        body_lines = strip_chunk_header(str(rec.get("text") or ""))
        body = "\n".join(body_lines) if isinstance(body_lines, list) else str(body_lines or "")
        norm = re.sub(r"\s+", " ", body).strip()
        if norm:
            h = hashlib.md5(norm.encode("utf-8", errors="ignore")).hexdigest()
            if h in seen_hashes:
                continue
            seen_hashes.add(h)
        unique.append(rec)

    # 2. Lightweight 0ms heuristic re-ranker: boost hits whose file/class path matches query tokens
    q_tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]{3,}", str(query or ""))]
    if q_tokens and len(unique) > 1:
        def _rank_key(pair):
            orig_idx, rec = pair
            m = rec.get("meta") or {}
            path_l = str(m.get("rel_path") or m.get("source") or "").lower()
            base_l = path_l.rsplit("/", 1)[-1]
            boost = 0
            for tok in q_tokens:
                if tok in base_l:
                    boost += 3
                elif tok in path_l:
                    boost += 1
            return (-boost, orig_idx)

        unique = [rec for _, rec in sorted(enumerate(unique), key=_rank_key)]

    return unique[:limit]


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

    def _worker() -> Tuple[str, List[str], List[Tuple[str, str, str]]]:
        try:
            for k, v in ctx_snapshot.items():
                setattr(_CHAT_CTX, k, v)
            return _tool_search_knowledge_impl_with_refs(args, sess_state)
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
        _SEARCH_DEGRADED_UNTIL = time.monotonic() + _SEARCH_DEGRADED_COOLDOWN_S
        return _run_bm25_fallback(timeout_s, via_cooldown=False)


def _tool_search_knowledge_impl(args: dict) -> str:
    """Backward-compatible wrapper returning only the formatted text."""
    out, _refs, _ckeys = _tool_search_knowledge_impl_with_refs(args, None)
    return out


def _tool_search_knowledge_impl_with_refs(
    args: dict,
    sess_state: Optional[dict] = None,
) -> Tuple[str, List[str], List[Tuple[str, str, str]]]:
    """Search sharded VectorDB knowledge base with automatic project / aosp_version(s) / source_id isolation.

    Returns (formatted_output, compact_refs, chunk_keys).
    Chunks already shown earlier in the same session are rendered as compact references (body omitted).
    """
    query = str(args.get("query", "")).strip()
    if not query:
        return "[ERROR] missing 'query' parameter", [], []
    seen_chunks = sess_state.get("chunks") if isinstance(sess_state, dict) else None

    def _render_records(recs: list) -> Tuple[str, List[str], List[Tuple[str, str, str]]]:
        s_map = _get_configured_source_dir_map()
        blocks: List[str] = []
        refs_out: List[str] = []
        ckeys_out: List[Tuple[str, str, str]] = []
        for i, rec in enumerate(recs, 1):
            ck = _knowledge_chunk_key(rec)
            ref_ln = _format_knowledge_ref(i, rec, source_dirs=s_map)
            refs_out.append(ref_ln)
            ckeys_out.append(ck)
            if seen_chunks is not None and ck in seen_chunks:
                blocks.append(f"{ref_ln}\n[ALREADY SHOWN IN SESSION — body omitted; refer to earlier context above]")
            else:
                blocks.append(_format_knowledge_hit(i, rec, source_dirs=s_map))
        return "\n\n---\n\n".join(blocks), refs_out, ckeys_out

    try:
        from .db import get_vector_db, get_vector_db_config
        from .llm_providers import get_ai_guardrails
        vdb = get_vector_db(base_dir=_effective_chroma_data_dir())
        allow_private = bool(get_ai_guardrails().get("allow_private_in_rag", False))
        embed_model = str((get_vector_db_config().get("embedding") or {}).get("model") or "all-MiniLM-L6-v2")
        is_high_res = embed_model in ("bge-m3", "gemini-embedding-2")
        default_k = 10 if is_high_res else 4
        max_k = 20 if is_high_res else 15
        raw_k = args.get("n_results")
        n_results = max(1, min(int(raw_k if raw_k is not None else default_k), max_k))
        fetch_n = n_results if allow_private else min(n_results * 3, 60 if is_high_res else 30)
        project = _clean_filter_val(args.get("project")) or _clean_filter_val(getattr(_CHAT_CTX, "project", ""))
        source_id = _clean_filter_val(args.get("source_id"))
        mode_override = str(args.get("_search_mode_override") or "").strip().lower()
        q_extra = {"search_mode": mode_override} if mode_override in ("hybrid", "vector", "keyword") else {}

        versions = _parse_version_list(args.get("aosp_versions"))
        if len(versions) >= 2:
            # Multi-version comparison mode: query each version shard independently and group results
            per_ver = max(1, min(n_results, 10 if is_high_res else 6))
            per_ver_fetch = per_ver if allow_private else min(per_ver * 3, 30 if is_high_res else 18)
            sections = []
            all_refs: List[str] = []
            all_ckeys: List[Tuple[str, str, str]] = []
            for ver in versions[:6]:
                raw_recs, _ = vdb.query(
                    query_text=query,
                    n_results=per_ver_fetch,
                    project=project,
                    aosp_version=ver,
                    source_id=source_id,
                    collection_name=CHROMA_COLLECTION_NAME,
                    **q_extra,
                )
                recs = _filter_rag_records(raw_recs, allow_private, per_ver, query=query)
                if not recs:
                    sections.append(f"=== AOSP VERSION: {ver} (0 matches) ===")
                else:
                    body, v_refs, v_ckeys = _render_records(recs)
                    all_refs.extend(f"[{ver}] {r}" for r in v_refs)
                    all_ckeys.extend(v_ckeys)
                    sections.append(f"=== AOSP VERSION: {ver} ({len(recs)} match(es)) ===\n{body}")
            return "\n\n".join(sections), all_refs, all_ckeys

        aosp_version = (
            (versions[0] if len(versions) == 1 else "")
            or _clean_filter_val(args.get("aosp_version"))
            or _clean_filter_val(getattr(_CHAT_CTX, "aosp_version", ""))
        )
        where = _build_chroma_where(project=project, aosp_version=aosp_version, source_id=source_id)

        raw_records, _queried_shards = vdb.query(
            query_text=query,
            n_results=fetch_n,
            project=project,
            aosp_version=aosp_version,
            source_id=source_id,
            collection_name=CHROMA_COLLECTION_NAME,
            **q_extra,
        )
        get_warns = getattr(vdb, "get_last_query_warnings", None)
        q_warnings = list(get_warns()) if callable(get_warns) else []
        try:
            from .telua_mcp_skill import check_matching_sources_sync_status
            src_sync_info = check_matching_sources_sync_status(
                project=project, aosp_version=aosp_version, source_id=source_id
            )
        except Exception:
            src_sync_info = {"syncing": [], "not_synced": [], "ready": [], "error": []}
        syncing_names = [x["name"] for x in src_sync_info.get("syncing") or []]
        not_synced_names = [x["name"] for x in src_sync_info.get("not_synced") or []]
        ready_names = [x["name"] for x in src_sync_info.get("ready") or []]

        records = _filter_rag_records(raw_records, allow_private, n_results, query=query)
        if not records:
            filt_str = f" with filter {where}" if where else ""
            if q_warnings:
                warn_lines = "\n".join(f"- {w}" for w in q_warnings[:6])
                return (
                    f"[DEGRADED: true | SEARCH WARNINGS] 0 results returned for '{query}'{filt_str}, "
                    "BUT one or more VectorDB shards/branches failed — do NOT conclude the code does not exist:\n"
                    f"{warn_lines}\n"
                    "Inspect the file directly (read_file / gerrit_get_file_content) or repair/re-sync the affected shard."
                ), [], []
            if syncing_names and not ready_names:
                return (
                    f"[DEGRADED: true | STATUS: IS_SYNC] Source(s) {', '.join(syncing_names[:5])} are currently syncing/regenerating "
                    "into VectorDB for the first time (status=IS_SYNC — not ready yet). "
                    "Do NOT conclude the code does not exist; use read_file / list_files / gerrit_get_file_content or retry once status is READY."
                ), [], []
            if not_synced_names and not ready_names:
                return (
                    f"[DEGRADED: true | STATUS: NOT_SYNCED] Source(s) {', '.join(not_synced_names[:5])} have not been synced "
                    "to VectorDB yet (status=NOT_SYNCED). Please run 'Sync to ChromaDB' first, or inspect files directly with read_file / list_files."
                ), [], []
            return (
                f"[NO MATCHES] 0 knowledge records matched query: '{query}'{filt_str}. "
                "Do NOT retry similar VectorDB queries in a loop — stop searching and ask the user for missing code/docs "
                "or inspect the exact file directly (gerrit_get_file_content / read_file)."
            ), [], []
        body, refs, ckeys = _render_records(records)

        # Auto-enrich with top 2 lessons from `work_experience` shard when searching another project
        # (e.g. `aosp_aaos`) so the AI Agent automatically recalls past bugfixes & review pitfalls
        # without spending an extra tool-call turn (<5ms; 0ms if `work_experience` shard is empty).
        if project and project != "work_experience" and not source_id:
            try:
                we_raw, _we_shards = vdb.query(
                    query_text=query,
                    n_results=2,
                    project="work_experience",
                    aosp_version="",
                    collection_name=CHROMA_COLLECTION_NAME,
                    **q_extra,
                )
                we_recs = _filter_rag_records(we_raw, allow_private, 2, query=query)
                if we_recs:
                    we_body, we_refs, we_ckeys = _render_records(we_recs)
                    body = (
                        f"{body}\n\n"
                        f"--- [WORK EXPERIENCE / PAST LESSONS LEARNED] ---\n"
                        f"{we_body}"
                    )
                    refs.extend(we_refs)
                    ckeys.extend(we_ckeys)
            except Exception:
                pass

        banners = []
        if q_warnings:
            warn_lines = "\n".join(f"- {w}" for w in q_warnings[:6])
            banners.append(f"[SEARCH WARNINGS — partial results; some shard(s)/branch(es) failed]:\n{warn_lines}")
        if syncing_names:
            banners.append(
                f"[SYNC_STATUS: IS_SYNC] Source(s) {', '.join(syncing_names[:5])} are currently syncing/regenerating; "
                "results may be partial until status becomes READY."
            )
        if banners:
            body = "\n\n".join(banners) + "\n\n" + body
        return body, refs, ckeys
    except Exception as exc:
        return f"[ERROR querying VectorDB] {exc}", [], []


def _tool_save_training_knowledge(args: dict) -> str:
    """Save new training knowledge / notes directly to the matching VectorDB shard."""
    content = str(args.get("content", "")).strip()
    if not content:
        return "[ERROR] missing 'content' to train/save"
    topic = str(args.get("topic", "general")).strip()
    source = str(args.get("source", "agent_train")).strip()
    project = _clean_filter_val(args.get("project")) or "work_experience"
    aosp_version = _clean_filter_val(args.get("aosp_version")) or (
        "" if project == "work_experience" else _clean_filter_val(getattr(_CHAT_CTX, "aosp_version", ""))
    )
    try:
        from .db import get_vector_db
        vdb = get_vector_db(base_dir=_effective_chroma_data_dir())
        import uuid
        import time
        doc_id = f"doc_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        meta = {
            "topic": topic,
            "source": source,
            "project": project,
            "aosp_version": aosp_version,
            "timestamp": int(time.time()),
        }
        s_key = vdb.add(
            doc_id=doc_id,
            document=content,
            metadata=meta,
            project=project,
            aosp_version=aosp_version,
            collection_name=CHROMA_COLLECTION_NAME,
        )
        invalidate_search_knowledge_cache()
        return f"✓ Successfully persisted to VectorDB ({vdb.backend_name}) shard '{s_key}': id={doc_id}, topic={topic}, {len(content)} chars."
    except Exception as exc:
        return f"[ERROR saving to VectorDB] {exc}"


def _tool_get_file_git_history(args: dict) -> str:
    """Inspect git commit history (commit, author, date, message) of a specific file."""
    root = _repo_root()
    rel = str(args.get("filepath", "") or args.get("path", "")).strip().lstrip("/")
    if not rel:
        return "[ERROR] missing 'filepath'"
    try:
        limit = max(1, min(int(args.get("limit", 10)), 30))
    except (ValueError, TypeError):
        limit = 10

    path = (root / rel).resolve()
    if not str(path).startswith(str(root.resolve())):
        return "[ERROR] path outside toolkit root is not allowed"

    cmd = [
        "git", "-C", str(root),
        "log", f"-n{limit}",
        "--pretty=format:%h | %ad | %an | %s",
        "--date=short",
        "--", rel,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        out = proc.stdout.strip()
        if not out:
            return f"Không có lịch sử commit cho file '{rel}' (hoặc file mới chưa commit)."
        return f"=== Git History: {rel} (Top {limit} commits) ===\n{out}"
    except Exception as exc:
        return f"[ERROR reading git history] {exc}"


def _tool_get_commit_diff(args: dict) -> str:
    """Inspect diff and stat of a specific git commit to see lines added/removed."""
    root = _repo_root()
    commit = str(args.get("commit_hash", "") or args.get("commit", "")).strip()
    if not commit:
        return "[ERROR] missing 'commit_hash'"

    if not re.match(r"^[a-zA-Z0-9_\-\.\^~]+$", commit):
        return "[ERROR] invalid commit hash format"

    filepath = str(args.get("filepath", "") or args.get("path", "")).strip().lstrip("/")

    cmd = ["git", "-C", str(root), "show", "--stat", "-p", commit]
    if filepath:
        path = (root / filepath).resolve()
        if not str(path).startswith(str(root.resolve())):
            return "[ERROR] filepath outside toolkit root is not allowed"
        cmd.extend(["--", filepath])

    guardrails = get_ai_guardrails()
    max_output = max(1000, min(int(guardrails.get("max_tool_output_chars", 6000)), 20000))

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        out = proc.stdout
        if proc.returncode != 0:
            err = proc.stderr.strip() or f"git show exited with code {proc.returncode}"
            return f"[ERROR] {err}"
        if len(out) > max_output:
            out = out[:max_output] + f"\n... [Diff truncated at {max_output} chars to protect token budget] ..."
        return out or "(empty diff)"
    except Exception as exc:
        return f"[ERROR reading commit diff] {exc}"


def _get_github_token() -> str:
    """Resolve GitHub token from environment or config/overlay/github_token.json."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token.strip()
    root = _repo_root()
    overlay_path = root / "config" / "overlay" / "github_token.json"
    if overlay_path.is_file():
        try:
            data = json.loads(overlay_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return str(data.get("token") or data.get("github_token") or "").strip()
        except Exception:
            pass
    return ""


def _detect_github_repo() -> str:
    """Infer 'owner/repo' from git remote origin url."""
    root = _repo_root()
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5
        )
        url = proc.stdout.strip()
        m = re.search(r"github\.com[:/]([a-zA-Z0-9_\-\.]+)/([a-zA-Z0-9_\-\.]+?)(?:\.git)?$", url)
        if m:
            return f"{m.group(1)}/{m.group(2)}"
    except Exception:
        pass
    return ""


def _tool_create_github_issue(args: dict) -> str:
    """Create an Issue on GitHub repository (e.g. when bugs or regressions are detected)."""
    title = str(args.get("title", "")).strip()
    body = str(args.get("body", "")).strip()
    if not title:
        return "[ERROR] missing 'title' parameter"
    if not body:
        return "[ERROR] missing 'body' parameter"

    token = _get_github_token()
    if not token:
        return (
            "[ERROR] GitHub token not found. Please set GITHUB_TOKEN environment variable "
            "or save {\"token\": \"ghp_...\"} into config/overlay/github_token.json (Git-ignored)."
        )

    repo = str(args.get("repo", "")).strip() or _detect_github_repo()
    if not repo:
        return "[ERROR] cannot infer repository name. Please provide 'repo' parameter (e.g. 'owner/repo')."

    labels = args.get("labels")
    if labels and not isinstance(labels, list):
        labels = [str(labels)]

    payload = {"title": title, "body": body}
    if labels:
        payload["labels"] = [str(l).strip() for l in labels if str(l).strip()]

    import urllib.request
    import urllib.error
    url = f"https://api.github.com/repos/{repo}/issues"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "Telua-AI-Agent",
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            issue_num = data.get("number")
            issue_url = data.get("html_url")
            return f"✓ [SUCCESS] GitHub Issue #{issue_num} created: {issue_url}"
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        return f"[ERROR creating GitHub Issue] HTTP {err.code}: {err.reason} - {err_body[:300]}"
    except Exception as exc:
        return f"[ERROR creating GitHub Issue] {exc}"


def _tool_create_git_fix_branch(args: dict) -> str:
    """Create a new git fix/feature branch, commit staged/modified changes, and optionally push to remote."""
    root = _repo_root()
    branch = str(args.get("branch_name", "") or args.get("branch", "")).strip()
    commit_msg = str(args.get("commit_msg", "") or args.get("message", "")).strip()
    should_push = bool(args.get("push", True))
    remote = str(args.get("remote", "origin")).strip() or "origin"

    if not branch:
        return "[ERROR] missing 'branch_name' parameter"
    if not commit_msg:
        return "[ERROR] missing 'commit_msg' parameter"

    # Security check: never allow committing/pushing directly to main or master
    cleaned_branch = branch.lstrip("/")
    if cleaned_branch.lower() in ("main", "master", "head", "origin/main", "origin/master"):
        return f"[BLOCKED] Direct commits to '{cleaned_branch}' are blocked for safety. Please use a fix branch (e.g. 'fix/...', 'patch/...')."

    if not re.match(r"^[a-zA-Z0-9_\-\./]+$", cleaned_branch):
        return f"[ERROR] invalid branch name format: '{cleaned_branch}'"

    # Step 1: Check status
    try:
        st_proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True, text=True, timeout=10
        )
        status_out = st_proc.stdout.strip()
        if not status_out:
            return "[ERROR] Working tree is clean. No modified or untracked files to commit."
    except Exception as exc:
        return f"[ERROR checking git status] {exc}"

    # Step 2: Checkout / create branch
    try:
        curr_b_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=5
        )
        curr_branch = curr_b_proc.stdout.strip()

        if curr_branch != cleaned_branch:
            co_proc = subprocess.run(
                ["git", "-C", str(root), "checkout", "-b", cleaned_branch],
                capture_output=True, text=True, timeout=10
            )
            if co_proc.returncode != 0:
                co_exist = subprocess.run(
                    ["git", "-C", str(root), "checkout", cleaned_branch],
                    capture_output=True, text=True, timeout=10
                )
                if co_exist.returncode != 0:
                    return f"[ERROR checkout branch {cleaned_branch}] {co_proc.stderr or co_exist.stderr}"

        # Step 3: Git add modified files
        subprocess.run(["git", "-C", str(root), "add", "-u"], capture_output=True, timeout=15)
        files = args.get("files")
        if files and isinstance(files, list):
            for f in files:
                subprocess.run(["git", "-C", str(root), "add", str(f)], capture_output=True, timeout=10)

        # Step 4: Commit
        commit_proc = subprocess.run(
            ["git", "-C", str(root), "commit", "-m", commit_msg],
            capture_output=True, text=True, timeout=20
        )
        if commit_proc.returncode != 0:
            return f"[ERROR git commit] {commit_proc.stderr.strip() or commit_proc.stdout.strip()}"

        # Step 5: Get commit hash
        hash_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5
        )
        commit_hash = hash_proc.stdout.strip()

        push_msg = ""
        if should_push:
            push_proc = subprocess.run(
                ["git", "-C", str(root), "push", "-u", remote, cleaned_branch],
                capture_output=True, text=True, timeout=30
            )
            if push_proc.returncode == 0:
                push_msg = f"\n✓ Pushed to {remote}/{cleaned_branch}"
            else:
                push_msg = f"\n⚠️ Commit created ({commit_hash}) but push failed: {push_proc.stderr.strip()[:200]}"

        return (
            f"✓ [SUCCESS] Created branch '{cleaned_branch}' with commit {commit_hash}: '{commit_msg}'.{push_msg}"
        )
    except Exception as exc:
        return f"[ERROR creating git fix branch] {exc}"


def _tool_bi_get_active_data(_args: dict) -> str:
    """Read active BI Studio dataset summary, column stats, sample rows, and current visuals."""
    try:
        from telua_web_bi import get_bi_ai_context
    except Exception as exc:
        return f"[ERROR] BI Studio module not available: {exc}"

    ctx = get_bi_ai_context()
    if not ctx.get("enabled"):
        return (
            "[ERROR] BI Studio '🤖 AI Analyze' is currently OFF. "
            "Please open the '📊 BI Studio' tab, load/upload a dataset, and tick the '🤖 AI Analyze' checkbox first."
        )
    if not ctx.get("columns") and not ctx.get("total_rows"):
        return "[ERROR] BI Studio '🤖 AI Analyze' is ON, but no dataset is loaded yet. Upload or select an Excel/CSV file in BI Studio."

    lines = [
        f"BI Studio Active Dataset: {ctx.get('source_name') or '(unnamed)'} | Sheet: {ctx.get('active_sheet') or 'default'}",
        f"Rows: {ctx.get('filtered_rows', 0)} filtered / {ctx.get('total_rows', 0)} total (updated {ctx.get('updated_at')})",
        "",
        "Columns & Statistics:",
    ]
    for c in (ctx.get("columns") or []):
        cname = c.get("name", "")
        ctype = c.get("type", "string")
        if ctype == "number":
            lines.append(
                f"  - {cname} (number): sum={c.get('sum')}, avg={c.get('avg')}, min={c.get('min')}, max={c.get('max')}, non_empty={c.get('count')}"
            )
        else:
            top = c.get("top_values") or []
            top_str = ", ".join(f"{t.get('value')}({t.get('count')})" for t in top[:6]) if top else ""
            lines.append(f"  - {cname} ({ctype}, unique={c.get('unique', 0)}): {top_str}")

    visuals = ctx.get("visuals") or []
    lines.append("")
    lines.append(f"Existing Charts on Dashboard ({len(visuals)}):")
    for v in visuals:
        lines.append(f"  - [{v.get('type')}] '{v.get('title')}' (x={v.get('x', '')}, y={v.get('y', '')}, agg={v.get('agg', '')})")

    samples = ctx.get("sample_rows") or []
    if samples:
        lines.append("")
        lines.append(f"Sample Rows (first {len(samples)}):")
        for i, row in enumerate(samples[:8], 1):
            lines.append(f"  {i}. {json.dumps(row, ensure_ascii=False)[:260]}")

    return "\n".join(lines)


def _tool_bi_add_chart(args: dict) -> str:
    """Create a new chart in BI Studio without overwriting existing manual charts."""
    try:
        from telua_web_bi import get_bi_ai_context, enqueue_bi_ai_visual
    except Exception as exc:
        return f"[ERROR] BI Studio module not available: {exc}"

    ctx = get_bi_ai_context()
    if not ctx.get("enabled"):
        return "[ERROR] BI Studio '🤖 AI Analyze' is OFF. Tick '🤖 AI Analyze' in the BI Studio tab first."

    col_names = [str(c.get("name") or "") for c in (ctx.get("columns") or []) if c.get("name")]
    vtype = str(args.get("type") or "bar").strip().lower()
    x_col = str(args.get("x") or "").strip()
    y_col = str(args.get("y") or "").strip()
    if vtype != "table":
        if not x_col:
            return f"[ERROR] Missing 'x' column name. Available columns: {', '.join(col_names)}"
        if col_names and x_col not in col_names:
            return f"[ERROR] Column '{x_col}' not found in BI dataset. Available columns: {', '.join(col_names)}"
        if y_col and col_names and y_col not in col_names:
            return f"[ERROR] Column '{y_col}' not found in BI dataset. Available columns: {', '.join(col_names)}"

    vis = enqueue_bi_ai_visual(args)
    return (
        f"[SUCCESS] Added new BI Studio chart '{vis['title']}' (id={vis['id']}, type={vis['type']}, "
        f"x={vis.get('x', '')}, y={vis.get('y', '')}, agg={vis.get('agg', '')}). "
        f"Switch to the '📊 BI Studio' tab to view it (all manual charts are preserved)."
    )


def _tool_vscode_get_active_file(_args: dict) -> str:
    """Return the currently open file, cursor line, selected text, and code snippet from Visual Code tab."""
    try:
        from telua_web_code import get_code_ai_context
    except Exception as exc:
        return f"[ERROR] Visual Code module not available: {exc}"

    ctx = get_code_ai_context()
    af = ctx.get("active_file")
    if not isinstance(af, dict) or not af.get("path"):
        return "[INFO] No file is currently open in the '🧩 Visual Code' tab."

    parts = [
        f"Active Visual Code File: {af['path']}",
        f"Absolute Path: {af.get('abs_path') or '(relative to workspace root)'}",
        f"Root: {af.get('root')} | Language: {af.get('language')} | Cursor: Ln {af.get('line', 1)}, Col {af.get('col', 1)} | Total Lines: {af.get('total_lines', 0)} | Unsaved: {af.get('dirty', False)}",
    ]
    open_files = ctx.get("open_files") or []
    if open_files:
        parts.append(f"Open Tabs ({len(open_files)}): {', '.join(open_files)}")
    if af.get("selected_text"):
        parts.append(f"\n--- Selected Code ---\n{af['selected_text']}")
    if af.get("content_snippet"):
        parts.append(f"\n--- File Content Snippet ---\n{af['content_snippet']}")
    return "\n".join(parts)


def _tool_get_sphinx_templates(args: dict) -> str:
    """Inspect supported Sphinx RST templates, PlantUML (.. uml::) sequence/block, and Mermaid (.. mermaid::) syntax from sphinx/templates."""
    template_name = str(args.get("template") or "").strip()
    kind = str(args.get("kind") or "all").strip()
    try:
        max_examples = int(args.get("max_examples") or 8)
    except (TypeError, ValueError):
        max_examples = 8

    try:
        from telua_web_docs import extract_sphinx_templates_catalog
    except ImportError:
        web_dir = str(_repo_root() / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from telua_web_docs import extract_sphinx_templates_catalog

    catalog = extract_sphinx_templates_catalog(
        root=_repo_root(),
        template_name=template_name,
        kind=kind,
        max_examples=max_examples,
    )

    lines = [
        f"=== Sphinx Templates Catalog ({catalog['templates_dir']}) ===",
        "Available template packs: " + ", ".join(
            f"{t['name']} ({t['rst_count']} .rst, ext={','.join(t['extensions']) or 'default'}, mermaid={t['mermaid_version'] or 'default'})"
            for t in catalog["templates"]
        ),
        "",
        "Supported Directives:",
    ]
    for d in catalog["supported_directives"]:
        lines.append(
            f"- {d['directive']} [{d['engine']}] — kinds: {', '.join(d['supported_kinds'])}. {d['notes']}"
        )

    lines.append("\nMandatory Rules:")
    for r in catalog["rules"]:
        lines.append(f"- {r}")

    # Include canonical snippets matching the requested kind
    k_low = kind.lower()
    canon = catalog.get("canonical_snippets") or {}
    selected_canon = []
    for cname, ccode in canon.items():
        if k_low in ("", "all", "diagram"):
            selected_canon.append((cname, ccode))
        elif k_low in ("uml", "plantuml") and cname.startswith("plantuml_"):
            selected_canon.append((cname, ccode))
        elif k_low == "mermaid" and cname.startswith("mermaid_"):
            selected_canon.append((cname, ccode))
        elif k_low == "sequence" and cname.endswith("_sequence"):
            selected_canon.append((cname, ccode))
        elif k_low == "block" and cname.endswith("_block"):
            selected_canon.append((cname, ccode))

    if selected_canon:
        lines.append("\nCanonical Supported Templates:")
        for cname, ccode in selected_canon:
            lines.append(f"\n--- {cname} ---\n{ccode}")

    examples = catalog.get("examples") or []
    if examples:
        lines.append(f"\nLive Examples from sphinx/templates ({len(examples)} of {catalog.get('total_matching_blocks', len(examples))}):")
        for ex in examples:
            lines.append(
                f"\n[{ex['template']} | {ex['directive']} ({ex['diagram_kind']}) | {ex['source_file']}]\n{ex['snippet']}"
            )

    return "\n".join(lines)


TOOL_EXECUTORS = {
    "run_tel": _tool_run_tel,
    "get_aosp_project_info": _tool_get_aosp_project_info,
    "get_sphinx_templates": _tool_get_sphinx_templates,
    "read_file": _tool_read_file,
    "write_file": _tool_write_file,
    "edit_file": _tool_edit_file,
    "list_files": _tool_list_files,
    "grep_search": _tool_grep_search,
    "search_knowledge": _tool_search_knowledge,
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

def _tool_list_tasks(args: dict) -> str:
    """List personal tasks or team Gerrit review tickets from the Tasks tab."""
    from .telua_web_tasks import list_tasks as _list_tasks
    horizon = str(args.get("horizon") or "current").strip()
    status = str(args.get("status") or "").strip()
    category = str(args.get("category") or "all").strip()
    year = str(args.get("year") or "").strip()
    month = str(args.get("month") or "").strip()
    today_only = bool(args.get("today_only", False))
    include_done = bool(args.get("include_done", True))
    if (year or month) and not args.get("horizon"):
        horizon = "all"
    tasks, stats = _list_tasks(
        horizon=horizon,
        status=status,
        today_only=today_only,
        include_done=include_done,
        year=year,
        month=month,
        category=category,
    )
    period_lbl = f", month={month}" if month else (f", year={year}" if year else "")
    cat_lbl = f", category={category}" if category else ""
    header = (
        f"=== TASKS SUMMARY (scope={horizon}{cat_lbl}{period_lbl}) ===\n"
        f"Today: {stats['today_done']}/{stats['today_count']} done (avg {stats['today_avg_progress']}%) | "
        f"Current Sprint (1-2w): {stats['sprint_done']}/{stats['sprint_count']} done (avg {stats['sprint_avg_progress']}%) | "
        f"3-Month Roadmap: {stats['quarter_count']} task(s) | "
        f"Review Tasks: {stats.get('review_open', 0)} open / {stats.get('review_total', 0)} total | "
        f"In-Progress: {stats['in_progress_count']} | Blocked: {stats['blocked_count']}\n"
    )
    if not tasks:
        return header + "(No tasks matched this filter.)"
    lines = []
    for t in tasks:
        cat = t.get("category") or "current"
        today_tag = " [TODAY]" if (t.get("is_today") or t.get("horizon") == "today") else ""
        due = f" due:{t['due_date']}" if t.get("due_date") else ""
        done_at = f" done:{t['completed_at'][:10]}" if t.get("completed_at") else ""
        proj = f" proj:{t['project']}" if t.get("project") else ""
        cmts = t.get("comments") or []
        cmt_info = f" comments:{len(cmts)}" if cmts else ""
        rev_info = ""
        if cat == "review":
            cl = f" CL:{t['gerrit_change_id']}" if t.get("gerrit_change_id") else ""
            owner = f" owner:{t['review_owner']}" if t.get("review_owner") else ""
            rst = f" review:{t.get('review_status', 'pending')}"
            doc = f" doc:{t['review_doc_path']}" if t.get("review_doc_path") else ""
            rev_info = f" [REVIEW{cl}{owner}{rst}{doc}]"
        notes = f" — {t['notes'][:120]}" if t.get("notes") else ""
        lines.append(
            f"- [{t['id']}]{rev_info} ({t['horizon']}{today_tag} | {t['status']} {t['progress']}% | {t['priority']}){due}{done_at}{proj}{cmt_info}: "
            f"{t['title']}{notes}"
        )
    return header + "\n".join(lines)


def _tool_create_task(args: dict) -> str:
    """Create a new task in Current Tasks or a team Review Ticket in Review Tasks."""
    from .telua_web_tasks import create_task as _create_task
    payload = dict(args or {})
    if not str(payload.get("due_date") or "").strip():
        if bool(payload.get("is_today")) or str(payload.get("horizon") or "").strip().lower() == "today":
            payload["due_date"] = datetime.now().strftime("%Y-%m-%d")
    task, err, _ = _create_task(payload, created_by="ai")
    if err or not task:
        return f"[ERROR] {err}"
    due_str = f", due_date={task['due_date']}" if task.get("due_date") else ""
    cat = task.get("category") or "current"
    rev_str = ""
    if cat == "review":
        rev_str = f", category=review, cl={task.get('gerrit_change_id') or '-'}, review_status={task.get('review_status', 'pending')}"
        if task.get("review_doc_path"):
            rev_str += f", review_doc_path={task['review_doc_path']}"
    return (
        f"[SUCCESS] Created task {task['id']}: '{task['title']}' "
        f"(horizon={task['horizon']}, is_today={task['is_today']}, status={task['status']}, "
        f"progress={task['progress']}%, priority={task['priority']}{due_str}{rev_str})"
    )


def _tool_sync_rtc_tasks(args: dict) -> str:
    """Pull work items from IBM RTC and upsert them into Tasks -> Current Tasks."""
    from .telua_web_tasks import sync_rtc_work_items_to_tasks
    query = str((args or {}).get("query") or "").strip()
    project_area = str((args or {}).get("project_area") or "").strip()
    limit = max(1, min(int((args or {}).get("limit") or 25), 50))
    ok, res, err = sync_rtc_work_items_to_tasks(query=query, limit=limit, project_area=project_area)
    if not ok:
        return f"[ERROR] IBM RTC sync failed: {err}"
    return (
        f"[SUCCESS] IBM RTC synced into Current Tasks: fetched={res.get('total_fetched', 0)}, "
        f"created={res.get('created', 0)}, updated={res.get('updated', 0)}."
    )


def _tool_sync_trello_tasks(args: dict) -> str:
    """Pull open cards from Trello and upsert them into Tasks -> Current Tasks."""
    from .telua_web_tasks import sync_trello_cards_to_tasks
    board_id = str((args or {}).get("board_id") or "").strip()
    list_id = str((args or {}).get("list_id") or "").strip()
    limit = max(1, min(int((args or {}).get("limit") or 25), 60))
    ok, res, err = sync_trello_cards_to_tasks(board_id=board_id, list_id=list_id, limit=limit)
    if not ok:
        return f"[ERROR] Trello sync failed: {err}"
    return (
        f"[SUCCESS] Trello synced into Current Tasks: fetched={res.get('total_fetched', 0)}, "
        f"created={res.get('created', 0)}, updated={res.get('updated', 0)}."
    )


def _tool_sync_gerrit_tasks(args: dict) -> str:
    """Pull open Gerrit CLs and upsert them into Tasks -> Review Tasks."""
    from .telua_web_tasks import sync_gerrit_review_tasks
    query = str((args or {}).get("query") or "reviewer:self status:open").strip()
    limit = max(1, min(int((args or {}).get("limit") or 20), 50))
    ok, res, err = sync_gerrit_review_tasks(query=query, limit=limit)
    if not ok:
        return f"[ERROR] Gerrit sync failed: {err}"
    return (
        f"[SUCCESS] Gerrit synced into Review Tasks: fetched={res.get('total_fetched', 0)}, "
        f"created={res.get('created', 0)}, updated={res.get('updated', 0)}."
    )


def _tool_sync_all_tasks(args: dict) -> str:
    """Sync all enabled external task sources (IBM RTC, Trello, Gerrit) in one call."""
    from .telua_web_tasks import sync_all_external_tasks
    sources = (args or {}).get("sources") if isinstance((args or {}).get("sources"), list) else None
    limit = max(1, min(int((args or {}).get("limit") or 25), 50))
    results = sync_all_external_tasks(sources=sources, limit=limit)
    lines = ["=== EXTERNAL TASKS SYNC RESULTS ==="]
    for src, info in results.items():
        if info.get("ok"):
            lines.append(
                f"- {src.upper()}: OK (fetched={info.get('total_fetched', 0)}, "
                f"+{info.get('created', 0)} new, {info.get('updated', 0)} updated)"
            )
        elif info.get("skipped"):
            lines.append(f"- {src.upper()}: SKIPPED ({info.get('reason', 'not configured')})")
        else:
            lines.append(f"- {src.upper()}: ERROR ({info.get('error', 'unknown')})")
    return "\n".join(lines)


def _tool_list_schedules(args: dict) -> str:
    """List all scheduled AI / sync jobs."""
    from .telua_web_schedule import list_schedules as _list_schedules
    items = _list_schedules()
    if not items:
        return "=== AI SCHEDULES (0) ===\n(No schedules configured yet.)"
    lines = [f"=== AI SCHEDULES ({len(items)}) ==="]
    for s in items:
        state = "ON" if s.get("enabled") else "OFF"
        mode = s.get("mode", "daily")
        timing = f"every {s.get('interval_minutes', 60)}m" if mode == "interval" else f"{mode} @ {s.get('time_of_day', '08:30')}"
        action = s.get("action") or "ai_prompt"
        last = f" last={s['last_status']}({s['last_run_at']})" if s.get("last_run_at") else ""
        lines.append(
            f"- [{s['id']}] ({state} | {timing} | action={action}){last}: {s.get('name', '')} — {str(s.get('prompt', ''))[:100]}"
        )
    return "\n".join(lines)


def _tool_create_schedule(args: dict) -> str:
    """Create a recurring scheduled job (AI prompt or zero-token direct sync)."""
    from .telua_web_schedule import create_schedule as _create_schedule
    item, err = _create_schedule(dict(args or {}))
    if err or not item:
        return f"[ERROR] {err}"
    mode = item.get("mode", "daily")
    timing = f"every {item.get('interval_minutes', 60)}m" if mode == "interval" else f"{mode} @ {item.get('time_of_day', '08:30')}"
    return (
        f"[SUCCESS] Created schedule {item['id']}: '{item['name']}' "
        f"(action={item.get('action', 'ai_prompt')}, timing={timing}, enabled={item.get('enabled')}, "
        f"notify_telegram={item.get('notify_telegram')})"
    )


def _tool_update_schedule(args: dict) -> str:
    """Update or enable/disable an existing scheduled job."""
    from .telua_web_schedule import update_schedule as _update_schedule
    sid = str((args or {}).get("schedule_id") or (args or {}).get("id") or "").strip()
    item, err = _update_schedule(sid, dict(args or {}))
    if err or not item:
        return f"[ERROR] {err}"
    return (
        f"[SUCCESS] Updated schedule {item['id']}: '{item['name']}' "
        f"(action={item.get('action', 'ai_prompt')}, mode={item.get('mode')}, "
        f"time={item.get('time_of_day')}, interval={item.get('interval_minutes')}m, enabled={item.get('enabled')})"
    )


def _tool_delete_schedule(args: dict) -> str:
    """Delete a scheduled job by ID."""
    from .telua_web_schedule import delete_schedule as _delete_schedule
    sid = str((args or {}).get("schedule_id") or (args or {}).get("id") or "").strip()
    ok, err = _delete_schedule(sid)
    if not ok:
        return f"[ERROR] {err}"
    return f"[SUCCESS] Deleted schedule {sid}."


def _tool_run_schedule_now(args: dict) -> str:
    """Trigger an existing scheduled job immediately in the background."""
    from .telua_web_schedule import trigger_schedule_async
    sid = str((args or {}).get("schedule_id") or (args or {}).get("id") or "").strip()
    ok, msg = trigger_schedule_async(sid)
    if not ok:
        return f"[ERROR] {msg}"
    return f"[SUCCESS] Triggered schedule {sid} immediately ({msg})."


def _tool_update_task(args: dict) -> str:
    """Update an existing task's status, progress (0-100%), is_today pin, horizon, notes, or optional comment."""
    from .telua_web_tasks import add_task_comment as _add_task_comment, update_task as _update_task
    tid = str(args.get("task_id") or args.get("id") or "").strip()
    task, err, _ = _update_task(tid, args)
    if err or not task:
        return f"[ERROR] {err}"
    cmt_text = str(args.get("comment") or "").strip()
    cmt_note = ""
    if cmt_text:
        c, _, c_err = _add_task_comment(tid, cmt_text, author="ai")
        if c and not c_err:
            cmt_note = f", added AI comment {c['id']}"
    return (
        f"[SUCCESS] Updated task {task['id']}: '{task['title']}' -> "
        f"status={task['status']}, progress={task['progress']}%, horizon={task['horizon']}, is_today={task['is_today']}{cmt_note}"
    )


def _tool_add_task_comment(args: dict) -> str:
    """Add a comment (tagged author='ai') to an existing task."""
    from .telua_web_tasks import add_task_comment as _add_task_comment
    tid = str(args.get("task_id") or args.get("id") or "").strip()
    text = str(args.get("comment") or args.get("text") or "").strip()
    comment, task, err = _add_task_comment(tid, text, author="ai")
    if err or not comment:
        return f"[ERROR] {err}"
    return f"[SUCCESS] Added AI comment ({comment['id']}) to task {tid} ('{task['title'] if task else tid}')"

_SKILL_LOOKUP_TIMEOUT_S = 5.0
_SKILL_LOOKUP_PENDING: dict = {}


def _tool_get_telua_skill(args: dict) -> str:
    """Timeout guard: report NOT READY instead of blocking while skill sources are still being scanned."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError

    key = str(args.get("name") or args.get("rel_path") or args.get("topic") or "").strip()
    fut = _SKILL_LOOKUP_PENDING.get(key)
    if fut is None:
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skill-lookup")
        fut = pool.submit(_lookup_telua_skill, dict(args))
        pool.shutdown(wait=False)
        _SKILL_LOOKUP_PENDING[key] = fut
    try:
        result = fut.result(timeout=_SKILL_LOOKUP_TIMEOUT_S)
    except FuturesTimeoutError:
        return (
            f"[NOT READY] Skill data is still loading (waited {int(_SKILL_LOOKUP_TIMEOUT_S)}s). "
            "Do NOT retry in a loop — read the rule file directly with read_file from "
            "repos/telua_skill/Java_Android/rules/, repos/telua_skill/Java_Android/examples/ "
            "or repos/claude-code-java/skills/<skill>/SKILL.md."
        )
    except Exception as exc:
        _SKILL_LOOKUP_PENDING.pop(key, None)
        return f"[ERROR] skill lookup failed: {exc}"
    _SKILL_LOOKUP_PENDING.pop(key, None)
    return result


def _lookup_telua_skill(args: dict) -> str:
    """Retrieve raw content of a specific Telua rule/skill/template (with smart keyword fallback)."""
    name = str(args.get("name") or args.get("rel_path") or args.get("topic") or "").strip()
    if not name:
        return "[ERROR] missing skill/rule 'name' or 'rel_path'"
    from .telua_mcp_skill import get_skill_content, scan_skills
    res = get_skill_content(name)
    if res:
        src_label = res.get("source_name") or res.get("source_id") or "skill"
        return f"=== SKILL/RULE: {res['name']} (Source: {src_label}, Category: {res['category']}) ===\n" + res["content"]

    # Smart fallback: match rules/skills by keyword/topic (e.g. "singleton", "method length", "Java_Android", "C++")
    tokens = [t for t in re.split(r"[\s/_-]+", name.lower()) if len(t) >= 2]
    if tokens:
        scored = []
        for s in scan_skills():
            hay = " ".join([
                str(s.get("name") or ""),
                str(s.get("rel_path") or ""),
                str(s.get("category") or ""),
                str(s.get("title") or ""),
                str(s.get("summary") or ""),
            ]).lower()
            hits = sum(1 for tok in tokens if tok in hay)
            if hits > 0:
                scored.append((hits, s))
        scored.sort(key=lambda pair: (-pair[0], pair[1].get("name") or ""))
        if len(scored) == 1:
            only = scored[0][1]
            res2 = get_skill_content(only.get("rel_path") or only.get("name") or "")
            if res2:
                src_label = res2.get("source_name") or res2.get("source_id") or "skill"
                return f"=== SKILL/RULE: {res2['name']} (Source: {src_label}, Category: {res2['category']}) ===\n" + res2["content"]
        if scored:
            lines = [
                f"- [{s.get('source_id')}:{s.get('category')}] `{s.get('name')}` (`{s.get('rel_path')}`) — {s.get('title')}"
                for _, s in scored[:15]
            ]
            return (
                f"No exact single file named '{name}', but found {len(scored)} matching Telua rules/skills. "
                f"Call `get_telua_skill(name=\"<exact_name>\")` for the specific rules/templates you need:\n"
                + "\n".join(lines)
            )
    return f"[ERROR] skill/rule not found: {name}. Call `list_telua_skills()` to see available rules and templates."

def _tool_list_telua_skills(args: dict) -> str:
    """List ALL available rules, templates, and skills grouped cleanly by source & category (no truncation)."""
    cat = str(args.get("category", "")).strip()
    src = str(args.get("source", "")).strip()
    kw = str(args.get("keyword", "")).strip().lower()
    from .telua_mcp_skill import scan_skills
    all_skills = scan_skills(source_id=src if src else None)
    skills = list(all_skills)
    fallback_note = ""
    if cat:
        cat_low = cat.lower()
        exact = [s for s in skills if s["category"].lower() == cat_low]
        if exact:
            skills = exact
        else:
            # Handle plural/substring (e.g. "rule"->"rules", "example"->"examples") or repo-level names like "Java_Android"
            fuzzy = [
                s for s in skills
                if cat_low in s["category"].lower()
                or s["category"].lower() in cat_low
                or cat_low in str(s.get("rel_path") or "").lower()
            ]
            if fuzzy:
                skills = fuzzy
            else:
                # e.g. category="Java_Android" when base dir is already repos/telua_skill/Java_Android
                fallback_note = f"(Note: no category named '{cat}' — categories are e.g. 'rules', 'examples', 'design', 'docs'. Showing all {len(all_skills)} items grouped by category.)\n"
                cat = ""
                skills = all_skills
    if kw:
        skills = [
            s for s in skills
            if kw in f"{s.get('name','')} {s.get('rel_path','')} {s.get('title','')} {s.get('summary','')}".lower()
        ]
    if not skills:
        return "No matching Telua skills/rules found."

    # Detailed listing when filtered to a specific category/keyword
    if cat or kw:
        lines = [
            f"- [{s.get('source_id')}:{s['category']}] `{s['name']}` — {s.get('title')}: {s.get('summary')}"
            for s in skills
        ]
        return f"Found {len(skills)} matching skills/rules:\n" + "\n".join(lines)

    # Full grouped overview (shows 100% of rules & examples without cutting off at [:45])
    grouped: dict = {}
    for s in skills:
        gkey = (str(s.get("source_id") or "skill"), str(s.get("category") or "other"))
        grouped.setdefault(gkey, []).append(str(s.get("name") or ""))

    def _group_order(item):
        (sid, cname), _ = item
        prio = 0 if (sid == "telua_skill" and cname == "rules") else (
            1 if (sid == "telua_skill" and cname == "examples") else (
                2 if sid == "telua_skill" else 3
            )
        )
        return (prio, sid, cname)

    out_lines = [f"{fallback_note}Found {len(skills)} skills/rules across all configured repositories (call `get_telua_skill(name=...)` to read any file):"]
    for (sid, cname), names in sorted(grouped.items(), key=_group_order):
        out_lines.append(f"- **[{sid}:{cname}] ({len(names)})**: " + ", ".join(sorted(names)))
    return "\n".join(out_lines)

# OpenAI-style tool schemas (also converted for Anthropic).
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "run_tel",
            "description": "Run a tel / telua / adb / git status command (e.g. 'tel b -y', 'tel t', 'tel dump battery', 'adb devices', 'git status'). NEVER use run_tel to search source code (grep -r/-rn/-rln, find, rg, git grep are BLOCKED because AOSP trees can be 1TB+) — ALWAYS use `search_knowledge` (VectorDB) first to find symbols/files/methods! For `tel b` (build) and `tel t` (test), pass `cwd` as the target project directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cmd": {"type": "string", "description": "The command line to run"},
                    "cwd": {"type": "string", "description": "Optional working directory (required when building/testing inside a specific AOSP module directory)"}
                },
                "required": ["cmd"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_aosp_project_info",
            "description": "Read the active AOSP tab configuration (ACTIVE_PROJECT, AOSP_ROOT_DIR, lunch target, module name/type, source path, APK/binary output, device deploy path, available profiles, and exact tel build/deploy commands).",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search sharded VectorDB knowledge base for indexed documentation, source code, troubleshooting guides, or training data. Supports filtering by project, single aosp_version, or multiple aosp_versions (e.g. ['a12', 'a14', 'a16']) to compare Android versions side-by-side in a single call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search keywords or question to look up"},
                    "n_results": {"type": "integer", "description": "Number of results to return (or per version when aosp_versions is used; default 4)"},
                    "project": {"type": "string", "description": "Optional project filter (e.g. 'aosp_aaos', 'code_skill', 'work_experience', 'car_ivi'). Searching 'aosp_aaos' automatically includes top relevant lessons from 'work_experience' if available."},
                    "aosp_version": {"type": "string", "description": "Optional single AOSP version filter (e.g. 'a12', 'a14', 'a16')"},
                    "aosp_versions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of AOSP versions to query & compare side-by-side in one call (e.g. ['a12', 'a14', 'a16'])"
                    },
                    "source_id": {"type": "string", "description": "Optional knowledge source ID filter"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_training_knowledge",
            "description": "Persist verified bugfix lessons, review pitfalls, architectural decisions, or troubleshooting notes to VectorDB (defaults to project='work_experience' shard so the AI Agent automatically recalls them in future tasks).",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "The detailed lesson learned, symptom -> root cause -> fix, code snippet, or architectural note to persist"},
                    "topic": {"type": "string", "description": "Short topic label (e.g. 'car_audio_deadlock', 'selinux_avc', 'aosp_build', 'gerrit_pitfall')"},
                    "source": {"type": "string", "description": "Source reference, document path or author"},
                    "project": {"type": "string", "description": "Target project shard (default 'work_experience'; can also be 'code_skill' or 'aosp_aaos')"}
                },
                "required": ["content", "topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_telua_skill",
            "description": "Fetch a specific Telua coding rule, skill, or template (e.g. 'method_length_and_file_structure_rule.md', 'naming_rule.md', 'singleton_thread_safety_rule.md', 'thread_safety_concurrency_rule.md', 'unit_testability_rule.md', 'SingletonTemplate.java', 'BinderServiceTemplate.java', 'double-promotion.skill') by exact name, relative path, or topic keyword.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Rule/skill filename, relative path, or topic keyword (e.g. 'method_length_and_file_structure_rule.md', 'singleton_thread_safety_rule.md', 'SingletonTemplate.java', 'clean code')"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_telua_skills",
            "description": "List ALL Telua coding rules (Java_Android/rules/*), reference templates (Java_Android/examples/*), and Claude Code Java skills without truncation. Filter by category='rules' or category='examples', source='telua_skill', or keyword.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Optional source filter: 'telua_skill' or 'claude_code_java'"},
                    "category": {"type": "string", "description": "Optional category filter: 'rules', 'examples', 'design', 'tasks', 'concurrency-review', 'spring-boot-patterns', 'security-audit', etc."},
                    "keyword": {"type": "string", "description": "Optional keyword filter across skill/rule names and summaries (e.g. 'singleton', 'handler', 'thread')"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a source code or text file in the workspace. Supports 3 modes: (1) outline=True to view all classes and methods with line numbers, (2) method='name' to extract a complete function body with class context, or (3) start_line/end_line range reading with automatic function boundary snapping.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path, e.g. src/MyService.java"},
                    "outline": {"type": "boolean", "description": "If true, returns a high-level symbol outline (classes, methods, line ranges) instead of reading full text. Use first on files > 150 lines."},
                    "method": {"type": "string", "description": "Optional name of a specific method or function to extract completely with its enclosing class context."},
                    "start_line": {"type": "integer", "description": "1-based line number to start reading from (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based line number to end reading (default start_line + 150)"},
                    "max_lines": {"type": "integer", "description": "Maximum lines to read in one call (default 150, up to 500)"}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write or create a code, configuration, or Sphinx .rst documentation file in the workspace, Active_Docs_Dir, or configured AOSP_ROOT_DIR.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path inside the workspace (e.g. 'src/MyService.java') OR exact path inside Active_Docs_Dir (e.g. '<Active_Docs_Dir>/review/cl_123.rst' or 'review/cl_123.rst'). NEVER prepend 'docs/' to an absolute path."
                    },
                    "content": {"type": "string", "description": "The full text content to write into the file"}
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Edit an existing file in the workspace, Active_Docs_Dir, or AOSP_ROOT_DIR by replacing an exact target snippet with new replacement text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path inside the workspace OR exact path inside Active_Docs_Dir (NEVER prepend 'docs/' to an absolute path)."
                    },
                    "target": {"type": "string", "description": "Exact text or code snippet in the file to be replaced"},
                    "replacement": {"type": "string", "description": "New replacement text or code snippet"}
                },
                "required": ["path", "target", "replacement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_sphinx_templates",
            "description": "Inspect supported Sphinx RST templates, PlantUML (.. uml::) sequence/block diagrams, Mermaid (.. mermaid::) diagrams, and rules from sphinx/templates/. Call this before generating or editing .rst docs or UML/Mermaid diagrams.",
            "parameters": {
                "type": "object",
                "properties": {
                    "template": {
                        "type": "string",
                        "description": "Optional template pack filter: 'architecture', 'basic', 'api', 'minimal', or '' for all (default '')."
                    },
                    "kind": {
                        "type": "string",
                        "description": "Diagram/block kind filter: 'all', 'uml', 'sequence', 'block', 'mermaid', 'class', 'state', 'table', 'admonition' (default 'all')."
                    },
                    "max_examples": {
                        "type": "integer",
                        "description": "Max live examples to return from sphinx/templates (default 8, max 50)."
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List a directory inside the toolkit workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative directory path"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "Fast text or regex search across files in the workspace or any configured knowledge source directory. Returns matching 'file:line: content' lines. Use to find symbol definitions, callers, constants, or log tags before reading full files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Exact text or regex pattern to search for"},
                    "path": {"type": "string", "description": "Directory or file path to search (relative to workspace or inside a configured source; default '.')"},
                    "is_regex": {"type": "boolean", "description": "Treat query as a regular expression (default false)"},
                    "case_sensitive": {"type": "boolean", "description": "Case-sensitive match (default true)"},
                    "include": {"type": "string", "description": "Optional filename glob filter (e.g. '*.java', '*.py', '*.aidl')"},
                    "max_results": {"type": "integer", "description": "Maximum matching lines to return (default 50, max 200)"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_file_git_history",
            "description": "View git commit history (hash, author, date, subject) of a specific file to understand previous modifications and regressions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Relative file path inside the workspace (e.g. 'web/ai/telua_web_ai.py')"},
                    "limit": {"type": "integer", "description": "Maximum number of commits to list (default 10, max 30)"}
                },
                "required": ["filepath"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_commit_diff",
            "description": "View details of lines added/deleted in a specific git commit (git show with diff and stat).",
            "parameters": {
                "type": "object",
                "properties": {
                    "commit_hash": {"type": "string", "description": "Commit hash or reference (e.g. 'a1b2c3d' or 'HEAD~1')"},
                    "filepath": {"type": "string", "description": "Optional file path filter to see only changes to this file in the commit"}
                },
                "required": ["commit_hash"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_github_issue",
            "description": "Create an Issue on GitHub repository (e.g. when bugs, crashes, or regressions are detected during code analysis or build).",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Issue title (e.g. '[AI-Bug] NullPointerException in CoreService')"},
                    "body": {"type": "string", "description": "Detailed markdown description of the bug, AST context, stack trace, and proposed fix"},
                    "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional list of labels (e.g. ['bug', 'aosp', 'ai-detected'])"},
                    "repo": {"type": "string", "description": "Optional 'owner/repo' target (defaults to repository inferred from git remote origin)"}
                },
                "required": ["title", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_git_fix_branch",
            "description": "Create a new git fix/feature branch, automatically stage and commit changes, and optionally push to private remote repository.",
            "parameters": {
                "type": "object",
                "properties": {
                    "branch_name": {"type": "string", "description": "Name of the new branch (e.g. 'fix/service-null-pointer' or 'feature/hal-property')"},
                    "commit_msg": {"type": "string", "description": "Conventional commit message (e.g. 'fix(service): handle NullPointerException in CoreService')"},
                    "push": {"type": "boolean", "description": "Whether to push the branch to remote repository (default true)"},
                    "remote": {"type": "string", "description": "Remote name (default 'origin')"}
                },
                "required": ["branch_name", "commit_msg"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List tasks from the Tasks tab (Current Tasks and/or Gerrit Review Tasks, plus archives) to check Today's plan, current 1-2w sprint, 3-month roadmap, or team review tickets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Optional sub-tab filter: 'current', 'review' (Gerrit/team review tickets), or 'all' (default)"},
                    "horizon": {"type": "string", "description": "Filter scope: 'current' (default: today + 1-2w sprint), 'today', 'sprint_2w', 'quarter_3m', or 'all'"},
                    "status": {"type": "string", "description": "Optional status filter: 'todo', 'in_progress', 'blocked', 'done'"},
                    "year": {"type": "string", "description": "Optional year filter for archive/summary (e.g. '2026')"},
                    "month": {"type": "string", "description": "Optional month filter for archive/summary (e.g. '2026-11')"},
                    "today_only": {"type": "boolean", "description": "If true, only return tasks pinned to Today"},
                    "include_done": {"type": "boolean", "description": "Whether to include completed tasks (default true)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Create a new task in Current Tasks OR a team Gerrit review ticket in Review Tasks (set category='review' and optional gerrit_change_id/gerrit_url/review_owner/review_doc_path; deduplicated automatically by gerrit_change_id).",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Concise, actionable task or review ticket title (e.g. 'CL 123456: Fix CoreService state handling')"},
                    "category": {"type": "string", "description": "'current' (default) or 'review' (places ticket in Review Tasks sub-tab)"},
                    "horizon": {"type": "string", "description": "'today', 'sprint_2w' (1-2 weeks, default), or 'quarter_3m' (3-month roadmap)"},
                    "is_today": {"type": "boolean", "description": "Pin this task to Today's focus list"},
                    "priority": {"type": "string", "description": "'high', 'medium' (default), or 'low'"},
                    "progress": {"type": "integer", "description": "Initial completion percentage 0-100 (default 0)"},
                    "status": {"type": "string", "description": "'todo' (default), 'in_progress', 'blocked', or 'done'"},
                    "due_date": {"type": "string", "description": "Optional due date (YYYY-MM-DD)"},
                    "project": {"type": "string", "description": "Optional project/module tag or Gerrit repo (e.g. 'aosp_aaos', 'platform/packages/apps/Car')"},
                    "notes": {"type": "string", "description": "Optional implementation/review notes or checklist"},
                    "gerrit_change_id": {"type": "string", "description": "Gerrit CL number (e.g. '123456') or Change-Id (auto-sets category='review')"},
                    "gerrit_url": {"type": "string", "description": "Direct HTTPS link to the Gerrit CL"},
                    "gerrit_branch": {"type": "string", "description": "Gerrit target branch"},
                    "review_owner": {"type": "string", "description": "CL author / owner name"},
                    "review_status": {"type": "string", "description": "'pending' (default), 'reviewing', 'changes_requested', or 'approved'"},
                    "review_doc_path": {"type": "string", "description": "Optional path to generated Sphinx .rst review document"}
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "Update an existing task or review ticket (progress, status, review_status, review_doc_path, notes, or AI comment).",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID from list_tasks (e.g. 'tsk_a1b2c3d4')"},
                    "category": {"type": "string", "description": "'current' or 'review'"},
                    "status": {"type": "string", "description": "'todo', 'in_progress', 'blocked', or 'done'"},
                    "progress": {"type": "integer", "description": "Completion percentage 0-100"},
                    "is_today": {"type": "boolean", "description": "Pin/unpin task for Today"},
                    "horizon": {"type": "string", "description": "'today', 'sprint_2w', or 'quarter_3m'"},
                    "priority": {"type": "string", "description": "'high', 'medium', or 'low'"},
                    "due_date": {"type": "string", "description": "Due date (YYYY-MM-DD)"},
                    "notes": {"type": "string", "description": "Updated notes"},
                    "review_status": {"type": "string", "description": "For review tickets: 'pending', 'reviewing', 'changes_requested', or 'approved'"},
                    "review_doc_path": {"type": "string", "description": "Path to generated .rst review doc inside Active_Docs_Dir (e.g. '<Active_Docs_Dir>/review/cl_123456.rst')"},
                    "gerrit_url": {"type": "string", "description": "Updated Gerrit CL URL"},
                    "comment": {"type": "string", "description": "Optional progress/review summary comment to log on this task (recorded as author='ai')"}
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_task_comment",
            "description": "Add a comment / progress log entry to an existing task in the Tasks tab (automatically recorded as comment by AI).",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID from list_tasks (e.g. 'tsk_a1b2c3d4')"},
                    "comment": {"type": "string", "description": "Comment text (findings, build result, blocker, next step)"}
                },
                "required": ["task_id", "comment"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_telegram_notify",
            "description": "Send a Telegram notification message to the user using the Telegram Bot configured in AI Config -> Notify (useful for alerting on build/test errors or long task completion).",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Notification text to send to Telegram"}
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_telegram_messages",
            "description": "Read recent incoming messages sent by the user to the configured Telegram Bot (strictly filtered to the authorized Chat ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of recent messages to fetch (default 10, max 30)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_emails",
            "description": "Read or search recent emails from the configured Gmail (or corporate Outlook once enabled) in AI Config -> Email. Useful for summarizing inbox updates or extracting action items into Tasks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "provider": {"type": "string", "description": "Email provider: 'gmail' (default) or 'outlook'"},
                    "limit": {"type": "integer", "description": "Max number of recent emails to fetch (default 10, max 25)"},
                    "unread_only": {"type": "boolean", "description": "If true, fetch only unread emails"},
                    "query": {"type": "string", "description": "Optional search keyword or Gmail query (e.g. 'from:boss', 'AOSP', 'newer_than:2d')"},
                    "folder": {"type": "string", "description": "Optional mailbox folder (default: INBOX)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_email",
            "description": "Send an email via the configured Gmail (requires 'Allow AI to send emails' enabled in AI Config -> Email; respects Safe Mode redaction).",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient email address (defaults to your own configured Gmail address if omitted)"},
                    "subject": {"type": "string", "description": "Email subject line"},
                    "body": {"type": "string", "description": "Email body text"},
                    "provider": {"type": "string", "description": "Email provider: 'gmail' (default) or 'outlook'"},
                },
                "required": ["subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_teams_messages",
            "description": "Read recent Microsoft Teams chats or messages from a specific Teams chat via Microsoft Graph API (configured in AI Config -> Notify -> MS Teams).",
            "parameters": {
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string", "description": "Optional Teams chat ID (if omitted, uses default_chat_id or lists recent chats)"},
                    "limit": {"type": "integer", "description": "Max number of chats/messages to fetch (default 10, max 25)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_teams_message",
            "description": "Send a notification or message to Microsoft Teams via Incoming Webhook / Workflow URL or Microsoft Graph API chat (requires 'Allow AI to send Teams messages' enabled; respects Safe Mode).",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Message text to send to MS Teams"},
                    "title": {"type": "string", "description": "Optional card title when sending via Webhook"},
                    "chat_id": {"type": "string", "description": "Optional Teams chat ID to send via Graph API instead of Webhook"},
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_calendar_events",
            "description": "Read upcoming Teams / Outlook Calendar meetings for today or the next N days (requires Microsoft Graph Token with Calendars.Read or Outlook Desktop COM).",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "Number of days ahead to fetch (1 = today only, default 7, max 30)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_list_changes",
            "description": "List or search Gerrit CLs via HTTPS REST API (configured in AI Config -> MCP & Knowledge -> Gerrit HTTPS). Examples: 'status:open owner:self', 'reviewer:self status:open', 'project:platform/packages/apps/Car/OemService'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Gerrit search query (default: 'status:open owner:self')"},
                    "limit": {"type": "integer", "description": "Max CLs to return (default 15, max 30)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_get_change_detail",
            "description": "Inspect a specific Gerrit CL: changed files, Code-Review/Verified labels, and inline reviewer comments (including unresolved comments).",
            "parameters": {
                "type": "object",
                "properties": {
                    "change_id": {"type": "string", "description": "Gerrit CL number (e.g. '123456') or Change-Id"},
                },
                "required": ["change_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_get_change_diff",
            "description": "Fetch unified code diff (Before/After lines with line numbers) for a Gerrit CL directly over HTTPS — cached as plain multi-line .diff under ai_agent/data/gerrit_cache/. Prefer passing file_path for large CLs, or paginate with start_line/max_lines.",
            "parameters": {
                "type": "object",
                "properties": {
                    "change_id": {"type": "string", "description": "Gerrit CL number (e.g. '123456') or Change-Id"},
                    "file_path": {"type": "string", "description": "Optional specific file path from gerrit_get_change_detail (recommended for large CLs)"},
                    "context_lines": {"type": "integer", "description": "Unchanged context lines around each hunk (default 8, max 30)"},
                    "start_line": {"type": "integer", "description": "1-based start line for paginating large cached diffs (default 1)"},
                    "max_lines": {"type": "integer", "description": "Max diff lines to return per call (default 400, max 800)"},
                },
                "required": ["change_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_get_file_content",
            "description": "Read full file content (with line numbers) directly from Gerrit over HTTPS — NO local checkout needed! Use with change_id (to see the full class/file around a CL diff, or parent=true for before-change) OR with project + branch (to inspect related unmodified files/headers in the same Gerrit repo).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Repository-relative file path (e.g. 'src/com/example/service/CoreService.java')"},
                    "change_id": {"type": "string", "description": "Gerrit CL number or Change-Id (reads file at CL current patchset)"},
                    "project": {"type": "string", "description": "Gerrit project name (used with branch when reading an unmodified related file)"},
                    "branch": {"type": "string", "description": "Branch name (used with project when reading an unmodified related file)"},
                    "parent": {"type": "boolean", "description": "If true (with change_id), read the file version BEFORE the CL change"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based end line (default 200, max 250 lines per call)"},
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_confluence",
            "description": "Search the internal Confluence corporate wiki via live CQL REST API (configured in AI Config -> MCP & Knowledge -> Confluence). Use for internal design docs, requirement specs, team guides, and troubleshooting notes that are not in the local knowledge base. Returns page titles, space keys and page ids.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search keywords or question (e.g. 'CoreService session request', 'AOSP bring up')"},
                    "limit": {"type": "integer", "description": "Max pages to return (default 10, max 25)"},
                    "cql": {"type": "string", "description": "Optional extra CQL filter (e.g. 'space=DOC', 'label=platform')"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_confluence_page",
            "description": "Read the full content of one internal Confluence page as markdown (converted from storage XHTML). Use search_confluence first to find the page id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "page_id": {"type": "string", "description": "Confluence page id (numeric, from search_confluence results)"}
                },
                "required": ["page_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bi_get_active_data",
            "description": "Read the active BI Studio dataset summary (columns, numeric sum/avg/min/max, top categories, sample rows, and existing charts) when the user has enabled '🤖 AI Analyze' in the BI Studio tab.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bi_add_chart",
            "description": "Create and add a new chart to the BI Studio dashboard (without modifying or deleting existing manual charts). Always call bi_get_active_data first to verify exact column names.",
            "parameters": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "description": "Chart type: 'combo' (Bar + Line dual Y-axis), 'grouped_bar' (compare A vs B side-by-side), 'bar', 'hbar', 'line', 'pie', or 'table'"},
                    "title": {"type": "string", "description": "Chart title"},
                    "x": {"type": "string", "description": "Exact X-axis / category column name (required for non-table charts)"},
                    "y": {"type": "string", "description": "Exact Y-axis / numeric value column name"},
                    "y2": {"type": "string", "description": "Optional second Y column for right-axis Line in 'combo' charts"},
                    "series": {"type": "string", "description": "Optional grouping/comparison column (e.g. Region A vs B) for 'grouped_bar', 'combo', 'bar', or multi-series 'line'"},
                    "agg": {"type": "string", "description": "Aggregation: 'sum' (default), 'avg', 'count', 'distinct', 'min', or 'max'"},
                    "limit": {"type": "integer", "description": "Row limit for 'table' visual (default 15)"},
                },
                "required": ["type", "title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vscode_get_active_file",
            "description": "Inspect the currently active file open in the Visual Code tab, including its exact path, language, cursor line, highlighted/selected code, open tabs, and live code snippet. Call this whenever the user asks about the file or code they currently have open.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_list_work_items",
            "description": "Query IBM RTC (Rational Team Concert / EWM) work items (tasks, defects, stories) via OSLC REST API (configured in AI Config -> MCP & Knowledge -> IBM RTC).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional OSLC where filter (e.g. 'oslc_cm:closed=false', default uses configured query)"},
                    "project_area": {"type": "string", "description": "Optional RTC Project Area UUID"},
                    "limit": {"type": "integer", "description": "Max work items to return (default 15, max 50)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_get_work_item",
            "description": "Fetch full details (title, type, status, priority, owner, description, URL, and recent comments) for a specific IBM RTC Work Item by numeric ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "work_item_id": {"type": "string", "description": "Numeric IBM RTC Work Item ID (e.g. '12345')"}
                },
                "required": ["work_item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_get_comments",
            "description": "Fetch discussion comments from an IBM RTC Work Item via OSLC-CM (/oslc/workitems/<id>/rtc_cm:comments.json).",
            "parameters": {
                "type": "object",
                "properties": {
                    "work_item_id": {"type": "string", "description": "Numeric IBM RTC Work Item ID (e.g. '12345')"},
                    "limit": {"type": "integer", "description": "Max comments to return (default 25, max 100)"}
                },
                "required": ["work_item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_add_comment",
            "description": "Post a comment directly onto an IBM RTC Work Item (requires 'Allow Comment on RTC' flag to be enabled in AI Config -> MCP & Knowledge -> IBM RTC; disabled by default).",
            "parameters": {
                "type": "object",
                "properties": {
                    "work_item_id": {"type": "string", "description": "Numeric IBM RTC Work Item ID (e.g. '12345')"},
                    "comment": {"type": "string", "description": "Comment text to post on the IBM RTC work item"}
                },
                "required": ["work_item_id", "comment"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bug_read_context",
            "description": "Read a Bug-Fix & Integration Triage workspace (evidence.md, triage.md, root_cause.md, fix.md, verify.md, stage states, reject note) plus its stage template from the 🐛 Bugs tab.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Bug workspace slug (omit to list all bug workspaces)"},
                    "stage": {"type": "string", "enum": ["evidence", "triage", "root_cause", "fix", "verify"], "description": "Optional target stage to include its standard template"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bug_write_artifact",
            "description": "Write or update a Bug-Fix Markdown artifact ('evidence', 'triage', 'root_cause', 'fix', or 'verify') in the 🐛 Bugs tab workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Bug workspace slug"},
                    "stage": {"type": "string", "enum": ["evidence", "triage", "root_cause", "fix", "verify"], "description": "Target bug stage artifact"},
                    "content": {"type": "string", "description": "Full Markdown content to save"}
                },
                "required": ["slug", "stage", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speckit_read_context",
            "description": "Read the active Spec-Kit feature workspace (constitution.md, spec.md, plan.md, tasks.md, stage states, outdated flags) plus the active Design/Stage Template for the requested stage from the Flow · Spec-Kit tab.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Optional feature slug (defaults to the currently active feature in the Flow tab)"},
                    "stage": {"type": "string", "enum": ["spec", "plan", "tasks"], "description": "Optional target stage ('spec', 'plan', or 'tasks') to load its exact Design/Stage Template"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speckit_write_artifact",
            "description": "Write or update a Spec-Kit Markdown artifact ('constitution', 'spec', 'plan', 'tasks', or 'verify') in the Flow · Spec-Kit workspace. For very large documents, write part 1 normally and append part 2 with append=true to avoid max_tokens JSON truncation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Feature slug (defaults to active feature if omitted; optional when stage='constitution')"},
                    "stage": {"type": "string", "enum": ["constitution", "spec", "plan", "tasks", "verify"], "description": "Target Spec-Kit artifact: 'constitution' (constitution.md), 'spec' (spec.md), 'plan' (plan.md), 'tasks' (tasks.md), or 'verify' (verify.md)"},
                    "content": {"type": "string", "description": "Markdown content to write (or append when append=true) into the artifact"},
                    "append": {"type": "boolean", "description": "Optional. If true, appends `content` to the end of the existing artifact instead of overwriting (default false). Useful for splitting large artifacts."}
                },
                "required": ["stage", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speckit_check_task",
            "description": "Check or uncheck a specific checklist item (0-based index) in a Spec-Kit feature's tasks.md. STRICT: ONLY call with done=true AFTER that task's file changes have actually succeeded on disk ([SUCCESS]) — NEVER pre-check tasks before finishing them, and NEVER mark done=true if write_file/edit_file returned [PENDING USER APPROVAL] or [ERROR].",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Feature slug (defaults to active feature if omitted)"},
                    "task_index": {"type": "integer", "description": "0-based index of the checklist item in tasks.md"},
                    "done": {"type": "boolean", "description": "True to mark [x] done, False to mark [ ] todo (default True)"}
                },
                "required": ["task_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trello_list_cards",
            "description": "List open Trello cards from the configured Board or List (configured in AI Config -> MCP & Knowledge -> Trello).",
            "parameters": {
                "type": "object",
                "properties": {
                    "board_id": {"type": "string", "description": "Optional Trello Board ID or shortLink (defaults to configured Board)"},
                    "list_id": {"type": "string", "description": "Optional Trello List ID to filter a single column"},
                    "limit": {"type": "integer", "description": "Max cards to return (default 20, max 60)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trello_create_card",
            "description": "Create a new Trello card in the configured Default List (requires 'Allow AI to create Trello cards' enabled in AI Config -> MCP -> Trello).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Card title"},
                    "desc": {"type": "string", "description": "Optional card description / checklist notes"},
                    "list_id": {"type": "string", "description": "Optional target List ID (defaults to configured Default List ID)"},
                    "due": {"type": "string", "description": "Optional due date (YYYY-MM-DD)"}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_rtc_tasks",
            "description": "Pull IBM RTC work items and upsert them directly into Tasks -> Current Tasks (deduplicated by RTC ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional OSLC query (defaults to configured default_query)"},
                    "project_area": {"type": "string", "description": "Optional RTC Project Area UUID"},
                    "limit": {"type": "integer", "description": "Max work items to sync (default 25, max 50)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_trello_tasks",
            "description": "Pull open Trello cards from the configured Board/List and upsert them directly into Tasks -> Current Tasks (deduplicated by Trello ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "board_id": {"type": "string", "description": "Optional Trello Board ID or shortLink"},
                    "list_id": {"type": "string", "description": "Optional Trello List ID"},
                    "limit": {"type": "integer", "description": "Max cards to sync (default 25, max 60)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_gerrit_tasks",
            "description": "Pull open Gerrit CLs and upsert them directly into Tasks -> Review Tasks (deduplicated by Change ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Gerrit query (default: 'reviewer:self status:open')"},
                    "limit": {"type": "integer", "description": "Max CLs to sync (default 20, max 50)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_all_tasks",
            "description": "Sync all currently enabled external task sources (IBM RTC, Trello, Gerrit) into the Tasks tab in one call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sources": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["rtc", "trello", "gerrit"]},
                        "description": "Optional subset of sources to sync (defaults to all enabled)"
                    },
                    "limit": {"type": "integer", "description": "Max items per source (default 25)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_schedules",
            "description": "List all configured recurring AI / task-sync schedules in Telua Web.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_schedule",
            "description": (
                "Create a recurring scheduled job in Telua Web. Supports zero-token direct sync actions "
                "('sync_rtc', 'sync_trello', 'sync_gerrit', 'sync_all') OR full AI Agent headless runs ('ai_prompt')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short human-readable schedule name (e.g. 'Morning RTC & Trello Sync')"},
                    "action": {
                        "type": "string",
                        "enum": ["ai_prompt", "sync_rtc", "sync_trello", "sync_gerrit", "sync_all"],
                        "description": "Job type: 'ai_prompt' (default, runs AI Agent with prompt) or direct zero-token sync action"
                    },
                    "prompt": {"type": "string", "description": "Instruction for the AI Agent (required when action='ai_prompt', optional for direct sync actions)"},
                    "mode": {"type": "string", "enum": ["daily", "weekdays", "interval"], "description": "Recurrence mode (default 'daily')"},
                    "time_of_day": {"type": "string", "description": "HH:MM (24h, e.g. '08:30') for daily/weekdays mode"},
                    "interval_minutes": {"type": "integer", "description": "Repeat every N minutes (5..1440) for interval mode"},
                    "enabled": {"type": "boolean", "description": "Whether schedule is active (default true)"},
                    "notify_telegram": {"type": "boolean", "description": "Send completion summary to Telegram (default true)"}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_schedule",
            "description": "Update an existing schedule (enable/disable, change time/interval, action, or prompt).",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule_id": {"type": "string", "description": "Schedule ID (e.g. sch_1234abcd)"},
                    "name": {"type": "string"},
                    "action": {"type": "string", "enum": ["ai_prompt", "sync_rtc", "sync_trello", "sync_gerrit", "sync_all"]},
                    "prompt": {"type": "string"},
                    "mode": {"type": "string", "enum": ["daily", "weekdays", "interval"]},
                    "time_of_day": {"type": "string"},
                    "interval_minutes": {"type": "integer"},
                    "enabled": {"type": "boolean"},
                    "notify_telegram": {"type": "boolean"}
                },
                "required": ["schedule_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_schedule",
            "description": "Delete a scheduled job by its schedule_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule_id": {"type": "string", "description": "Schedule ID to delete"}
                },
                "required": ["schedule_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_schedule_now",
            "description": "Trigger an existing scheduled job immediately in the background.",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule_id": {"type": "string", "description": "Schedule ID to trigger now"}
                },
                "required": ["schedule_id"],
            },
        },
    },
]


