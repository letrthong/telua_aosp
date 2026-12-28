"""CLI execution, file reading, staging writes, and grep tools extracted from agent_tools.py."""

from datetime import datetime
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _tools_facade():
    """Late import of agent_tools so unittest mock.patch on agent_tools always applies."""
    try:
        from .. import agent_tools as at
    except ImportError:
        import agent_tools as at
    return at


def _tool_run_tel(args: dict) -> str:
    _at = _tools_facade()
    DEFAULT_MAX_TOOL_OUTPUT = _at.DEFAULT_MAX_TOOL_OUTPUT
    _ANSI_ESCAPE_RE = _at._ANSI_ESCAPE_RE
    _CHAT_CTX = _at._CHAT_CTX
    _SLOW_SHELL_SEARCH_RE = _at._SLOW_SHELL_SEARCH_RE
    _TEL_NEEDS_PROJECT_CWD_RE = _at._TEL_NEEDS_PROJECT_CWD_RE
    _cmd_is_blocked = _at._cmd_is_blocked
    _emit_tool_log = _at._emit_tool_log
    _get_aosp_build_info = _at._get_aosp_build_info
    _kill_proc_tree = _at._kill_proc_tree
    _repo_root = _at._repo_root
    _resolve_aosp_source_dir = _at._resolve_aosp_source_dir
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
        from ..ai_executors import register_subprocess, unregister_subprocess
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


def _tool_read_file(args: dict) -> str:
    """Read file content with line numbers, constrained by guardrails to prevent token burning."""
    _at = _tools_facade()
    _resolve_workspace_or_docs_path = _at._resolve_workspace_or_docs_path
    get_ai_guardrails = _at.get_ai_guardrails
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
    from ..code_structure_engine import CodeStructureEngine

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


def _stage_pending_write(tool_name: str, args: dict) -> Tuple[str, Optional[dict]]:
    """Validate a write_file / edit_file call and stage it for user confirmation without touching disk."""
    _at = _tools_facade()
    _CHAT_CTX = _at._CHAT_CTX
    _MAX_PENDING_WRITES = _at._MAX_PENDING_WRITES
    _PENDING_WRITES = _at._PENDING_WRITES
    _PENDING_WRITES_LOCK = _at._PENDING_WRITES_LOCK
    _build_write_preview = _at._build_write_preview
    _resolve_workspace_or_docs_path = _at._resolve_workspace_or_docs_path
    _validate_rst_sphinx_build = _at._validate_rst_sphinx_build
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


def _tool_grep_search(args: dict) -> str:
    """Fast recursive text/regex search across files (uses ripgrep if available,
    otherwise pruned os.scandir Python fallback)."""
    _at = _tools_facade()
    _GREP_BINARY_EXTS = _at._GREP_BINARY_EXTS
    _GREP_IGNORE_DIRS = _at._GREP_IGNORE_DIRS
    _resolve_grep_target = _at._resolve_grep_target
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

