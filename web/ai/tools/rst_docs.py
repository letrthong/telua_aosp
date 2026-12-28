"""Sphinx / reST / Mermaid validation and template tools extracted from agent_tools.py."""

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
    _at = _tools_facade()
    _CHAT_CTX = _at._CHAT_CTX
    _PENDING_WRITES = _at._PENDING_WRITES
    _PENDING_WRITES_LOCK = _at._PENDING_WRITES_LOCK
    _repo_root = _at._repo_root
    _validate_rst_mermaid_blocks = _at._validate_rst_mermaid_blocks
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


def _tool_get_sphinx_templates(args: dict) -> str:
    """Inspect supported Sphinx RST templates, PlantUML (.. uml::) sequence/block, and Mermaid (.. mermaid::) syntax from sphinx/templates."""
    _at = _tools_facade()
    _repo_root = _at._repo_root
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

