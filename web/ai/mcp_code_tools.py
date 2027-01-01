"""Read-only code navigation & debugging tools exposed via Telua HTTP MCP Server (`/mcp`).

Implements the 5 prioritized MCP tools:
  1. `read_file_chunk`      — Read actual source lines around `file:line` (or `start_line..end_line`)
  2. `find_references`      — Fast usage search for fields, constants, and methods (rg + Python fallback)
  3. `git_history`          — `git log` and/or `git blame` for a file (or line range)
  4. `list_symbols_in_file` — Compact file outline (classes, methods, fields) before deep reading
  5. `search_by_error`      — Map a logcat/error message directly to source code + surrounding context

All filesystem access is strictly bounded to allowed workspace / configured Knowledge Source roots
via `ai_path.collect_allowed_roots` + `is_path_allowed`, and all subprocess calls use `shell=False`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv",
    "_build", "build", "dist", "out", ".gradle", ".idea",
}

_SEARCH_EXTS = {
    ".java", ".kt", ".kts", ".aidl", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp",
    ".py", ".js", ".ts", ".mjs", ".xml", ".bp", ".mk", ".sh", ".json", ".config",
}

_LOGCAT_PREFIX_RE = re.compile(
    r"^\s*(?:\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+)?"
    r"(?:\d+\s+\d+\s+)?"
    r"(?:[VDIWEFA](?:/|\s+)[^\s:(]+(?:\(\s*\d+\))?\s*:\s*)?"
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _get_configured_sources() -> List[dict]:
    try:
        from .telua_mcp_skill import get_all_configured_sources
        return list(get_all_configured_sources() or [])
    except Exception:
        try:
            from ai.telua_mcp_skill import get_all_configured_sources
            return list(get_all_configured_sources() or [])
        except Exception:
            return []


def _get_allowed_roots() -> List[Path]:
    root = _repo_root().resolve()
    extra_dirs = [str(s["dir"]) for s in _get_configured_sources() if s.get("dir")]
    try:
        from .ai_path import collect_allowed_roots
    except ImportError:
        from ai.ai_path import collect_allowed_roots
    return collect_allowed_roots(root, extra_dirs=extra_dirs, allow_docs=True, allow_aosp_root=True)


def _is_allowed(target: Path, allowed: List[Path]) -> bool:
    try:
        from .ai_path import is_path_allowed
    except ImportError:
        from ai.ai_path import is_path_allowed
    return is_path_allowed(target, allowed)


def resolve_mcp_file_path(raw_path: str, source_id: str = "") -> Tuple[Optional[Path], str]:
    """Resolve an absolute or relative path strictly within allowed workspace/source roots."""
    p_str = str(raw_path or "").strip()
    if not p_str:
        return None, "Missing required 'path' parameter."

    allowed = _get_allowed_roots()
    sources = _get_configured_sources()
    cand_paths: List[Path] = []

    p_obj = Path(p_str)
    if p_obj.is_absolute():
        cand_paths.append(p_obj)
    else:
        rel_clean = p_str.replace("\\", "/").lstrip("/")
        if source_id:
            for s in sources:
                if str(s.get("id") or "") == source_id and s.get("dir"):
                    cand_paths.append(Path(str(s["dir"])) / rel_clean)
        cand_paths.append(_repo_root() / rel_clean)
        for s in sources:
            if s.get("dir"):
                cand_paths.append(Path(str(s["dir"])) / rel_clean)

    for cand in cand_paths:
        try:
            res = cand.resolve()
        except OSError:
            continue
        if res.exists():
            if not _is_allowed(res, allowed):
                return None, f"Access denied: path '{p_str}' is outside allowed workspace/source roots."
            return res, ""

    return None, f"Path not found in allowed workspace/sources: '{p_str}'."


def _resolve_search_roots(path_filter: str = "", source_id: str = "") -> Tuple[List[Path], str]:
    if path_filter:
        resolved, err = resolve_mcp_file_path(path_filter, source_id=source_id)
        if err or resolved is None:
            return [], err
        return [resolved], ""

    sources = _get_configured_sources()
    roots: List[Path] = []
    seen = set()
    for s in sources:
        if not s.get("enabled", True) or not s.get("dir"):
            continue
        if source_id and str(s.get("id") or "") != source_id:
            continue
        p = Path(str(s["dir"]))
        if p.is_dir():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                roots.append(rp)
    if not roots and not source_id:
        roots.append(_repo_root().resolve())
    if not roots:
        return [], f"No enabled source directory found for source_id='{source_id}'."
    return roots, ""


# ==============================================================================
# 1. read_file_chunk (get_code_snippet)
# ==============================================================================

def exec_read_file_chunk(args: Dict[str, Any]) -> str:
    """Read real on-disk source lines around `line` or within `start_line..end_line`."""
    raw_path = str(args.get("path") or "").strip()
    source_id = str(args.get("source_id") or "").strip()
    fp, err = resolve_mcp_file_path(raw_path, source_id=source_id)
    if err or fp is None:
        raise ValueError(err or "File not found.")
    if not fp.is_file():
        raise ValueError(f"Not a regular file: '{raw_path}'.")

    text = fp.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return f"File: {fp.as_posix()} (0 lines — empty file)"

    center = args.get("line")
    s_arg = args.get("start_line")
    e_arg = args.get("end_line")
    try:
        ctx = max(1, min(120, int(args.get("context_lines", 25) or 25)))
    except (TypeError, ValueError):
        ctx = 25

    highlight_line: Optional[int] = None
    if s_arg is not None or e_arg is not None:
        try:
            start = max(1, int(s_arg or 1))
        except (TypeError, ValueError):
            start = 1
        try:
            end = int(e_arg) if e_arg is not None else (start + 80 - 1)
        except (TypeError, ValueError):
            end = start + 80 - 1
    elif center is not None:
        try:
            c = max(1, min(total, int(center)))
        except (TypeError, ValueError):
            c = 1
        highlight_line = c
        start = max(1, c - ctx)
        end = min(total, c + ctx)
    else:
        start = 1
        end = min(total, 80)

    # Cap max chunk size to 250 lines to protect token budget
    if end - start + 1 > 250:
        end = start + 249
    end = min(total, max(start, end))

    width = len(str(end))
    out = [f"File: {fp.as_posix()} (lines {start}-{end} of {total})"]
    out.append("```")
    for ln_no in range(start, end + 1):
        prefix = ">>>" if highlight_line == ln_no else "   "
        out.append(f"{prefix} {str(ln_no).rjust(width)} | {lines[ln_no - 1]}")
    out.append("```")
    return "\n".join(out)


# ==============================================================================
# 2. find_references (usage search for fields, constants, methods)
# ==============================================================================

def _python_find_matches(
    roots: List[Path],
    pattern: re.Pattern,
    max_results: int,
) -> List[Tuple[Path, int, str]]:
    hits: List[Tuple[Path, int, str]] = []
    for root in roots:
        files_iter: List[Path] = []
        if root.is_file():
            files_iter = [root]
        else:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
                for fn in sorted(filenames):
                    p = Path(dirpath) / fn
                    if p.suffix.lower() in _SEARCH_EXTS:
                        files_iter.append(p)
        for fp in files_iter:
            try:
                if fp.stat().st_size > 1_500_000:
                    continue
                content = fp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, ln in enumerate(content.splitlines(), start=1):
                if pattern.search(ln):
                    hits.append((fp, idx, ln.strip()[:200]))
                    if len(hits) >= max_results:
                        return hits
    return hits


def _rg_find_matches(
    roots: List[Path],
    query: str,
    *,
    whole_word: bool,
    fixed_string: bool,
    ignore_case: bool,
    max_results: int,
) -> Optional[List[Tuple[Path, int, str]]]:
    rg_bin = shutil.which("rg")
    if not rg_bin:
        return None
    cmd = [
        rg_bin,
        "--no-heading",
        "--with-filename",
        "--line-number",
        "--color", "never",
        "--max-filesize", "1500K",
        "--glob", "!.git/*",
        "--glob", "!out/*",
        "--glob", "!build/*",
        "--glob", "!node_modules/*",
        "--glob", "!__pycache__/*",
    ]
    if fixed_string:
        cmd.append("-F")
    if whole_word:
        cmd.append("-w")
    if ignore_case:
        cmd.append("-i")
    cmd.extend(["--", query, *[str(r) for r in roots]])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=15, shell=False)
    except Exception:
        return None
    if res.returncode not in (0, 1):
        return None
    hits: List[Tuple[Path, int, str]] = []
    for raw_ln in (res.stdout or "").splitlines():
        # Match Windows (`C:\path:12:text`) and POSIX (`/path:12:text`)
        m = re.match(r"^((?:[A-Za-z]:)?[^:]+):(\d+):(.*)$", raw_ln)
        if not m:
            continue
        hits.append((Path(m.group(1)), int(m.group(2)), m.group(3).strip()[:200]))
        if len(hits) >= max_results:
            break
    return hits


def exec_find_references(args: Dict[str, Any]) -> str:
    """Find references/usages of a field, constant, class, or method across configured sources."""
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("Missing required 'symbol' parameter.")
    path_filter = str(args.get("path") or "").strip()
    source_id = str(args.get("source_id") or "").strip()
    whole_word = bool(args.get("whole_word", True))
    ignore_case = bool(args.get("ignore_case", False))
    try:
        max_results = max(1, min(100, int(args.get("max_results", 40) or 40)))
    except (TypeError, ValueError):
        max_results = 40

    roots, err = _resolve_search_roots(path_filter=path_filter, source_id=source_id)
    if err:
        raise ValueError(err)

    hits = _rg_find_matches(
        roots,
        symbol,
        whole_word=whole_word,
        fixed_string=True,
        ignore_case=ignore_case,
        max_results=max_results,
    )
    if hits is None:
        esc = re.escape(symbol)
        pat_str = rf"\b{esc}\b" if whole_word else esc
        pat = re.compile(pat_str, re.IGNORECASE if ignore_case else 0)
        hits = _python_find_matches(roots, pat, max_results)

    if not hits:
        return f"No references found for `{symbol}` across {len(roots)} search root(s)."

    lines = [f"### References for `{symbol}` ({len(hits)} match(es))"]
    for fp, ln, text in hits:
        lines.append(f"- `{fp.as_posix()}:{ln}` — `{text}`")
    return "\n".join(lines)


# ==============================================================================
# 3. git_history (git log + optional git blame)
# ==============================================================================

def exec_git_history(args: Dict[str, Any]) -> str:
    """Show `git log` and/or `git blame` for a file (with optional line range)."""
    raw_path = str(args.get("path") or "").strip()
    source_id = str(args.get("source_id") or "").strip()
    fp, err = resolve_mcp_file_path(raw_path, source_id=source_id)
    if err or fp is None:
        raise ValueError(err or "File not found.")
    if not fp.is_file():
        raise ValueError(f"Not a regular file: '{raw_path}'.")

    mode = str(args.get("mode") or "log").strip().lower()
    if mode not in ("log", "blame", "both"):
        mode = "log"
    try:
        max_commits = max(1, min(30, int(args.get("max_commits", 10) or 10)))
    except (TypeError, ValueError):
        max_commits = 10

    start_line = args.get("start_line")
    end_line = args.get("end_line")
    line_range: Optional[Tuple[int, int]] = None
    if start_line is not None:
        try:
            sl = max(1, int(start_line))
            el = max(sl, int(end_line)) if end_line is not None else (sl + 30)
            if el - sl > 120:
                el = sl + 120
            line_range = (sl, el)
        except (TypeError, ValueError):
            line_range = None

    git_cwd = str(fp.parent)
    fname = fp.name
    sections: List[str] = [f"### Git History: `{fp.as_posix()}`"]

    if mode in ("log", "both"):
        cmd = [
            "git", "-C", git_cwd, "log",
            f"-n{max_commits}",
            "--date=short",
            "--pretty=format:%h | %ad | %an | %s",
            "--", fname,
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=15, shell=False)
            if res.returncode != 0:
                sections.append(f"**git log error:** {(res.stderr or res.stdout).strip()[:300]}")
            else:
                out = (res.stdout or "").strip()
                sections.append("**Commits:**")
                sections.append(out if out else "_(No commits found — untracked or not in a git repo)_")
        except Exception as exc:
            sections.append(f"**git log failed:** {exc}")

    if mode in ("blame", "both"):
        cmd = ["git", "-C", git_cwd, "blame", "--date=short"]
        if line_range:
            cmd.extend(["-L", f"{line_range[0]},{line_range[1]}"])
        else:
            cmd.extend(["-L", "1,60"])
        cmd.extend(["--", fname])
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=15, shell=False)
            if res.returncode != 0:
                sections.append(f"**git blame error:** {(res.stderr or res.stdout).strip()[:300]}")
            else:
                out = (res.stdout or "").strip()
                sections.append("**Blame:**\n```text\n" + (out[:6000] if out else "(empty)") + "\n```")
        except Exception as exc:
            sections.append(f"**git blame failed:** {exc}")

    return "\n".join(sections)


# ==============================================================================
# 4. list_symbols_in_file (compact file outline)
# ==============================================================================

def exec_list_symbols_in_file(args: Dict[str, Any]) -> str:
    """List classes, interfaces, methods/functions, and fields in a file with line numbers."""
    raw_path = str(args.get("path") or "").strip()
    source_id = str(args.get("source_id") or "").strip()
    fp, err = resolve_mcp_file_path(raw_path, source_id=source_id)
    if err or fp is None:
        raise ValueError(err or "File not found.")
    if not fp.is_file():
        raise ValueError(f"Not a regular file: '{raw_path}'.")

    text = fp.read_text(encoding="utf-8", errors="replace")
    try:
        from .db.code_graph import extract_file_graph
    except ImportError:
        from ai.db.code_graph import extract_file_graph

    nodes, edges = extract_file_graph(fp.name, text)
    sym_nodes = [n for n in nodes if n[2] != "file"]
    field_edges = [e for e in edges if e[2] == "USES_TYPE"]

    lines = [f"### Symbols in `{fp.as_posix()}` ({len(text.splitlines())} lines)"]
    if not sym_nodes:
        lines.append("- _(No classes or methods parsed for this file type)_")
    else:
        for name, qname, kind, _f, ln, _end_ln, sig in sym_nodes[:120]:
            label = sig or qname
            lines.append(f"- `L{ln}` `[{kind}]` `{label}`")
    if field_edges:
        lines.append(f"**Field / Type Dependencies ({len(field_edges)}):**")
        for src_q, dst_t, _k, _f, ln in field_edges[:40]:
            owner = src_q.split("::")[-1]
            lines.append(f"- `L{ln}` `{owner}` uses `{dst_t}`")
    return "\n".join(lines)


# ==============================================================================
# 5. search_by_error (logcat / error message -> code + context)
# ==============================================================================

def _extract_error_phrases(raw_msg: str) -> List[str]:
    """Extract clean searchable literal phrases from a logcat or exception message."""
    cleaned = _LOGCAT_PREFIX_RE.sub("", str(raw_msg or "").strip()).strip()
    if not cleaned:
        return []
    phrases: List[str] = []
    # Split around dynamic values (`=123`, `: 42`, hex `0x...`, UUIDs) to get stable literal fragments
    segments = re.split(r"(?:\b0x[0-9a-fA-F]+\b|=\s*-?\d+|\b\d{2,}\b|\s+\|\s+)", cleaned)
    for seg in segments:
        s = seg.strip(" :;,.-()[]{}\"'")
        if len(s) >= 6:
            phrases.append(s)
    # Also try right side of `:` (e.g. `onVolumeAdjustment: no valid volume group` -> `no valid volume group`)
    if ":" in cleaned:
        rhs = cleaned.split(":", 1)[1].strip(" :;,.-()[]{}\"'")
        if len(rhs) >= 6 and rhs not in phrases:
            phrases.append(rhs)
    phrases.sort(key=len, reverse=True)
    return list(dict.fromkeys(phrases))[:4]


def exec_search_by_error(args: Dict[str, Any]) -> str:
    """Locate source code producing a given logcat/error message and attach surrounding code context."""
    raw_msg = str(args.get("error_message") or args.get("error") or "").strip()
    if not raw_msg:
        raise ValueError("Missing required 'error_message' parameter.")
    source_id = str(args.get("source_id") or "").strip()
    path_filter = str(args.get("path") or "").strip()
    try:
        ctx = max(2, min(25, int(args.get("context_lines", 6) or 6)))
    except (TypeError, ValueError):
        ctx = 6

    roots, err = _resolve_search_roots(path_filter=path_filter, source_id=source_id)
    if err:
        raise ValueError(err)

    phrases = _extract_error_phrases(raw_msg)
    matched_phrase = ""
    hits: List[Tuple[Path, int, str]] = []

    for ph in phrases:
        found = _rg_find_matches(
            roots,
            ph,
            whole_word=False,
            fixed_string=True,
            ignore_case=True,
            max_results=8,
        )
        if found is None:
            pat = re.compile(re.escape(ph), re.IGNORECASE)
            found = _python_find_matches(roots, pat, max_results=8)
        if found:
            matched_phrase = ph
            hits = found
            break

    if hits:
        out = [f"### Error Match for `{matched_phrase}` ({len(hits)} hit(s))"]
        for fp, ln, _txt in hits[:3]:
            out.append("")
            out.append(exec_read_file_chunk({"path": str(fp), "line": ln, "context_lines": ctx}))
        if len(hits) > 3:
            out.append("\n**Other matches:**")
            for fp, ln, txt in hits[3:]:
                out.append(f"- `{fp.as_posix()}:{ln}` — `{txt}`")
        return "\n".join(out)

    # Fallback: semantic/BM25 VectorDB search when log message uses format specifiers (%s / %d)
    try:
        from .telua_vectordb_mcp import _exec_search_vectordb
        vdb_out = _exec_search_vectordb({"query": phrases[0] if phrases else raw_msg, "search_mode": "hybrid", "n_results": 3})
        return f"### No exact literal match for `{raw_msg}` — VectorDB Hybrid Fallback:\n\n{vdb_out}"
    except Exception:
        return f"No exact literal match found for `{raw_msg}` (phrases tried: {phrases})."
