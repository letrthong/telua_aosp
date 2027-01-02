"""Deterministic zero-token Markdown -> Sphinx .rst exporter for Spec-Kit features."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Optional, Tuple

from . import storage as _st


def _md_inline_to_rst(text: str) -> str:
    s = str(text or "")
    # Inline code `code` -> ``code`` FIRST (before creating RST external links `label <url>`_!)
    s = re.sub(r"(?<!`)`([^`\n]+)`(?!`)", r"``\1``", s)
    # Markdown links [label](url) -> `label <url>`_
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"`\1 <\2>`_", s)
    return s


def _sanitize_mermaid_block_lines(block_lines: List[str]) -> List[str]:
    """Auto-quote unquoted Mermaid graph/flowchart edge & node labels containing (), [], {}, &, <, >."""
    non_empty = [bl.strip().lower() for bl in block_lines if bl.strip() and not bl.strip().startswith("%%")]
    if not non_empty:
        return block_lines
    is_graph = non_empty[0].startswith("graph ") or non_empty[0].startswith("flowchart ")
    if not is_graph:
        return block_lines

    def _fix_edge(m: re.Match) -> str:
        lbl = m.group(1).strip()
        if (lbl.startswith('"') and lbl.endswith('"')) or not re.search(r"[()\[\]{}&<>]", lbl):
            return m.group(0)
        safe = lbl.replace('"', "'")
        return f'|"{safe}"|'

    def _fix_node(m: re.Match) -> str:
        prefix = m.group(1)
        nlbl = m.group(2).strip()
        if (nlbl.startswith('"') and nlbl.endswith('"')) or not re.search(r"[(){}&<>]", nlbl):
            return m.group(0)
        safe = nlbl.replace('"', "'")
        return f'{prefix}["{safe}"]'

    cleaned: List[str] = []
    first_seen = False
    for bl in block_lines:
        st = bl.strip()
        if not st or st.startswith("%%"):
            cleaned.append(bl)
            continue
        if not first_seen:
            first_seen = True
            cleaned.append(bl)
            continue
        line_fixed = re.sub(r"\|([^|\n]+)\|", _fix_edge, bl)
        line_fixed = re.sub(r"(\b[A-Za-z_]\w*)\[([^\[\]\n]+)\]", _fix_node, line_fixed)
        cleaned.append(line_fixed)
    return cleaned


def _markdown_to_rst_body(md_text: str) -> str:
    """Convert Spec-Kit Markdown (headings, mermaid/code blocks, tables, checklists) into valid Sphinx RST."""
    lines = str(md_text or "").splitlines()
    out: List[str] = []
    i = 0
    heading_chars = {1: "=", 2: "-", 3: "~", 4: "^"}

    while i < len(lines):
        ln = lines[i]
        stripped = ln.strip()

        m_fence = re.match(r"^```(\S*)\s*$", stripped)
        if m_fence:
            lang = m_fence.group(1).strip().lower()
            i += 1
            block_lines: List[str] = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block_lines.append(lines[i])
                i += 1
            if i < len(lines):
                i += 1
            if lang == "mermaid":
                out.append(".. mermaid::")
                out.append("")
                for bl in _sanitize_mermaid_block_lines(block_lines):
                    out.append(f"   {bl}" if bl.strip() else "")
                out.append("")
            else:
                cb_lang = lang if lang and lang not in ("tex", "ascii") else "text"
                out.append(f".. code-block:: {cb_lang}")
                out.append("")
                for bl in block_lines:
                    out.append(f"   {bl}" if bl.strip() else "")
                out.append("")
            continue

        m_head = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", stripped)
        if m_head:
            lvl = len(m_head.group(1))
            title = m_head.group(2).strip()
            ch = heading_chars.get(lvl, "~")
            out.append(title)
            out.append(ch * max(len(title), 6))
            out.append("")
            i += 1
            continue

        if stripped.startswith("|") and "|" in stripped[1:] and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            headers = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2
            rows: List[List[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cols = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                while len(cols) < len(headers):
                    cols.append("")
                rows.append(cols[:len(headers)])
                i += 1
            out.append(".. list-table::")
            out.append("   :header-rows: 1")
            out.append("")
            for row in [headers] + rows:
                for c_idx, cell in enumerate(row):
                    prefix = "   * - " if c_idx == 0 else "     - "
                    out.append(f"{prefix}{_md_inline_to_rst(cell)}")
            out.append("")
            continue

        m_chk = re.match(r"^(\s*)[-*]\s+\[([ xX])\]\s+(.*)$", ln)
        if m_chk:
            indent = m_chk.group(1)
            mark = "✅" if m_chk.group(2).lower() == "x" else "☐"
            out.append(f"{indent}- {mark} {_md_inline_to_rst(m_chk.group(3))}")
            i += 1
            continue

        if stripped.startswith(">"):
            out.append("   " + _md_inline_to_rst(stripped.lstrip(">").strip()))
            i += 1
            continue

        out.append(_md_inline_to_rst(ln))
        i += 1

    return "\n".join(out).strip() + "\n"


def _ensure_toctree_entry(index_path: Path, entry: str, title: str) -> None:
    if not index_path.is_file():
        index_path.parent.mkdir(parents=True, exist_ok=True)
        underline = "=" * max(len(title), 10)
        index_path.write_text(
            f"{title}\n{underline}\n\n.. toctree::\n   :maxdepth: 2\n\n   {entry}\n",
            encoding="utf-8",
        )
        return
    txt = index_path.read_text(encoding="utf-8", errors="replace")
    if re.search(rf"^\s*{re.escape(entry)}\s*$", txt, flags=re.MULTILINE):
        return
    m = re.search(r"(^\.\.\s+toctree::.*(?:\n[ \t]+:[^\n]+)*\n)", txt, flags=re.MULTILINE)
    if m:
        pos = m.end()
        new_txt = txt[:pos] + f"\n   {entry}\n" + txt[pos:].lstrip("\n")
    else:
        new_txt = txt.rstrip() + f"\n\n.. toctree::\n   :maxdepth: 2\n\n   {entry}\n"
    index_path.write_text(new_txt, encoding="utf-8")


def _is_allowed_export_docs_dir(base_docs: Path, repo_root: Path) -> bool:
    """Ensure export target docs_dir is inside repo docs/ or a configured Docs root."""
    resolved = base_docs.resolve()
    allowed_roots: List[Path] = [(repo_root / "docs").resolve()]
    try:
        try:
            from ...telua_web_docs_paths import _is_within_allowed_docs_roots
        except ImportError:
            from telua_web_docs_paths import _is_within_allowed_docs_roots
        if _is_within_allowed_docs_roots(resolved):
            return True
    except Exception:
        pass
    for root in allowed_roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def export_feature_to_rst(
    slug: str,
    docs_dir: Optional[str] = None,
    mark_report_done: Optional[bool] = None,
) -> Tuple[Optional[dict], str]:
    """Deterministically compile spec.md + plan.md + tasks.md + verify.md into Sphinx .rst."""
    data, err = _st.get_feature(slug)
    if err or not data:
        return None, err

    cfg = _st.get_flow_config()
    subdir = str(cfg.get("docs_export_subdir") or "specs").strip("/") or "specs"

    root = _st._repo_root()
    if docs_dir and str(docs_dir).strip():
        raw_d = Path(str(docs_dir).strip())
        base_docs = raw_d if raw_d.is_absolute() else (root / raw_d)
    else:
        base_docs = root / "docs"
    base_docs = base_docs.resolve()
    if not base_docs.is_dir():
        return None, f"Active Docs Directory does not exist: {base_docs.as_posix()}"
    if not _is_allowed_export_docs_dir(base_docs, root):
        return None, f"Export Docs Directory is outside allowed docs roots: {base_docs.as_posix()}"

    meta = data["meta"]
    arts = data["artifacts"]
    title = str(meta.get("title") or slug)
    underline = "=" * max(len(title), 12)

    sections = [
        f"{title}\n{underline}\n",
        ".. list-table:: Spec-Kit Metadata\n"
        "   :widths: 24 76\n"
        "   :header-rows: 1\n\n"
        "   * - Field\n"
        "     - Value\n"
        f"   * - **Feature Slug**\n     - ``{slug}``\n"
        f"   * - **Project / Target**\n     - ``{meta.get('project') or '-'}`` / ``{meta.get('aosp_version') or '-'}``\n"
        f"   * - **IBM RTC / Gerrit**\n     - ``RTC {meta.get('rtc_id') or '-'}`` · ``CL #{meta.get('gerrit_cl') or '-'}``\n"
        f"   * - **Tasks Progress**\n     - ``{meta.get('tasks_done', 0)}/{meta.get('tasks_total', 0)}``\n"
        f"   * - **Exported At**\n     - ``{_st._now_iso()}``\n",
    ]

    for sec_title, key in (
        ("Specification (What & Why)", "spec"),
        ("Technical Plan (Architecture & Impact)", "plan"),
        ("Execution Checklist (Tasks)", "tasks"),
        ("Build & Verification Report", "verify"),
    ):
        body = (arts.get(key) or "").strip()
        if not body:
            continue
        body_demoted = re.sub(r"^#\s+", "## ", body, flags=re.MULTILINE)
        sections.append(f"{sec_title}\n{'-' * len(sec_title)}\n\n{_markdown_to_rst_body(body_demoted)}")

    rst_text = "\n\n".join(sections).strip() + "\n"

    try:
        from ..agent_tools import _validate_rst_mermaid_blocks
        m_err = _validate_rst_mermaid_blocks(rst_text)
        if m_err:
            return None, m_err
    except Exception:
        pass

    target_rst = base_docs / subdir / f"{slug}.rst"
    _st._atomic_write_text(target_rst, rst_text)

    _ensure_toctree_entry(base_docs / subdir / "index.rst", slug, "Spec-Kit Specifications")
    root_idx = base_docs / "index.rst"
    if root_idx.is_file():
        _ensure_toctree_entry(root_idx, f"{subdir}/index", "Documentation")

    rel_rst = target_rst.relative_to(base_docs).as_posix()
    now = _st._now_iso()
    fdir, _ = _st._safe_feature_dir(slug)
    if fdir:
        with _st._FLOW_LOCK:
            mf = fdir / "meta.json"
            if mf.is_file():
                m_obj = json.loads(mf.read_text(encoding="utf-8"))
                m_obj["exported_rst_path"] = target_rst.as_posix()
                m_obj["exported_rst_rel"] = rel_rst
                m_obj["exported_rst_at"] = now
                states = m_obj.setdefault("stage_states", {})
                # Only mark Step 07 (report) done when verify is already done/approved or explicitly requested;
                # exporting a draft from Step 03 (plan) must NOT prematurely mark the feature Done.
                should_mark_done = (
                    bool(mark_report_done)
                    if mark_report_done is not None
                    else states.get("verify") in ("done", "approved")
                )
                if should_mark_done:
                    states["report"] = "done"
                _st._atomic_write_text(mf, json.dumps(m_obj, indent=2, ensure_ascii=False) + "\n")

    return {
        "rst_path": target_rst.as_posix(),
        "rst_rel": rel_rst,
        "docs_dir": base_docs.as_posix(),
        "exported_at": now,
    }, ""
