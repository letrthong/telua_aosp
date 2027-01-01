#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
#
# telua_web_docs.py — Sphinx Doc-as-Code helpers & RST <-> HTML converter engine
# Handles:
#   - Scanning .rst files in docs/ and sphinx/templates/
#   - Two-way conversion: rst_to_html and html_to_rst
#   - Sphinx build & live preview helpers

import base64
import html as _html
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import urllib.parse
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    from docutils.core import publish_parts
except ImportError:  # pragma: no cover
    publish_parts = None

try:
    from bs4 import BeautifulSoup, NavigableString, Tag
except ImportError:  # pragma: no cover
    BeautifulSoup = None


def scan_docs_files(root: Path, custom_dir: Optional[str] = None) -> Tuple[List[Dict], str]:
    """Scan root/docs, root/sphinx/templates, or a custom directory for .rst files.
    Returns (files_list, effective_dir_path).
    """
    results = []
    seen = set()
    effective_dir = ""

    if custom_dir and custom_dir.strip():
        raw_path = Path(custom_dir.strip())
        target_dir = raw_path if raw_path.is_absolute() else (root / raw_path).resolve()
        if target_dir.is_dir():
            effective_dir = target_dir.as_posix()
            for p in sorted(target_dir.rglob("*.rst")):
                if not p.is_file() or any(part in ("_build", ".staging", ".git") for part in p.parts):
                    continue
                try:
                    rel = p.relative_to(target_dir).as_posix()
                except ValueError:
                    rel = p.as_posix()
                if rel in seen:
                    continue
                seen.add(rel)

                title = _extract_rst_title(p)
                try:
                    stat = p.stat()
                    mtime = int(stat.st_mtime)
                    size = stat.st_size
                except OSError:
                    mtime = 0
                    size = 0

                results.append({
                    "name": rel,
                    "full_path": p.as_posix(),
                    "title": title or p.name,
                    "category": target_dir.name or "custom",
                    "size": size,
                    "mtime": mtime,
                })
            return results, effective_dir

    search_dirs = [
        root / "docs",
        root / "sphinx" / "templates",
        root / "sphinx",
    ]
    effective_dir = (root / "docs").as_posix() if (root / "docs").is_dir() else root.as_posix()

    for base in search_dirs:
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.rst")):
            if not p.is_file() or any(part in ("_build", ".staging", ".git") for part in p.parts):
                continue
            rel = p.relative_to(root).as_posix()
            if rel in seen:
                continue
            seen.add(rel)

            title = _extract_rst_title(p)
            try:
                stat = p.stat()
                mtime = int(stat.st_mtime)
                size = stat.st_size
            except OSError:
                mtime = 0
                size = 0

            # Determine category / template
            parts = Path(rel).parts
            category = "docs"
            if len(parts) > 2 and parts[0] == "sphinx" and parts[1] == "templates":
                category = parts[2]  # e.g. architecture, basic, api, minimal
            elif parts[0] == "docs":
                category = "project"

            results.append({
                "name": rel,
                "full_path": p.as_posix(),
                "title": title or Path(rel).name,
                "category": category,
                "size": size,
                "mtime": mtime,
            })

    return results, effective_dir


def resolve_rst_target(name: str, root: Path, custom_dir: Optional[str] = None) -> Tuple[Path, str]:
    """Resolve a .rst file name either inside custom_dir or relative to root."""
    name = name.strip().replace("\\", "/")

    # 1. If name is already an absolute path that exists
    p_name = Path(name)
    if p_name.is_absolute() and p_name.is_file():
        return p_name.resolve(), p_name.resolve().as_posix()

    # 2. If custom_dir is provided
    if custom_dir and custom_dir.strip():
        raw_base = Path(custom_dir.strip())
        target_base = raw_base if raw_base.is_absolute() else (root / raw_base).resolve()

        # Deduplicate prefix if name already starts with custom_dir
        clean_custom = custom_dir.strip().replace("\\", "/").rstrip("/")
        if name.startswith(clean_custom + "/"):
            name = name[len(clean_custom) + 1:]
        elif target_base.as_posix() != "/" and name.startswith(target_base.as_posix() + "/"):
            name = name[len(target_base.as_posix()) + 1:]

        target = (target_base / name).resolve()

        # Guard: if target does not exist, but (root / name) exists as an actual file,
        # it means the user selected a root-relative file from a different directory
        if not target.is_file() and (root / name).is_file():
            return (root / name).resolve(), name

        return target, target.as_posix()

    # 3. No custom_dir:
    # If the file exists directly under root / name
    if (root / name).is_file():
        return (root / name).resolve(), name

    # If single filename without directory, check root / docs
    if "/" not in name:
        docs_dir = root / "docs"
        if docs_dir.is_dir() or not (root / name).is_file():
            target = (docs_dir / name).resolve()
            return target, f"docs/{name}"

    target = (root / name).resolve()
    return target, name


def detect_docs_project_dir(current_file: Optional[str] = None, custom_dir: Optional[str] = None, root: Optional[Path] = None) -> Path:
    """Detect the documentation project root directory from custom_dir, current_file, or project templates."""
    if root is None:
        root = Path(__file__).resolve().parent.parent

    def _has_sphinx_markers(d: Path) -> bool:
        return d.is_dir() and any((d / m).is_file() for m in ("metadata.json", "conf.py", "index.rst"))

    # 1. Custom directory explicitly provided
    if custom_dir and custom_dir.strip():
        raw = Path(custom_dir.strip())
        base = (raw if raw.is_absolute() else (root / raw)).resolve()
        if _has_sphinx_markers(base):
            return base
        # User may have selected a repo root (e.g. /home/user/tel_doc) whose docs live in base/docs/
        if current_file and current_file.strip():
            clean_cf = current_file.replace("\\", "/").strip()
            cf_path = Path(clean_cf)
            if not cf_path.is_absolute():
                cf_path = (base / clean_cf).resolve()
            cur = cf_path if cf_path.is_dir() else cf_path.parent
            while cur and cur != cur.parent and cur != base.parent:
                if _has_sphinx_markers(cur):
                    return cur
                if cur == base:
                    break
                cur = cur.parent
        if _has_sphinx_markers(base / "docs"):
            return (base / "docs").resolve()
        return base

    # 2. Derive from active/current file path (e.g. sphinx/templates/basic/... or docs/...)
    if current_file and current_file.strip():
        clean_file = current_file.replace("\\", "/").strip()
        fpath = Path(clean_file)
        if not fpath.is_absolute():
            if (root / clean_file).is_file():
                fpath = (root / clean_file).resolve()
            else:
                for cand in [
                    root / "sphinx" / "templates" / "architecture" / clean_file,
                    root / "sphinx" / "templates" / "basic" / clean_file,
                    root / "docs" / clean_file,
                ]:
                    if cand.is_file():
                        fpath = cand.resolve()
                        break
                else:
                    fpath = (root / clean_file).resolve()
        cur = fpath if fpath.is_dir() else fpath.parent
        root_resolved = root.resolve()
        while cur and cur != cur.parent and cur != root_resolved:
            if (cur / "metadata.json").is_file() or (cur / "conf.py").is_file() or (cur / "index.rst").is_file():
                return cur
            cur = cur.parent

    # 3. Default fallback order
    if (root / "docs").is_dir():
        return (root / "docs").resolve()
    if (root / "sphinx" / "templates" / "architecture").is_dir():
        return (root / "sphinx" / "templates" / "architecture").resolve()
    if (root / "sphinx" / "templates" / "basic").is_dir():
        return (root / "sphinx" / "templates" / "basic").resolve()
    return root.resolve()


def _extract_rst_title(file_path: Path) -> Optional[str]:
    """Quickly extract top-level title from an .rst file without full parse."""
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = [line.rstrip() for line in f.readlines()[:15]]
            for i in range(len(lines) - 1):
                cur = lines[i].strip()
                nxt = lines[i + 1].strip()
                if cur and nxt and len(nxt) >= len(cur):
                    # Check if next line is underline with =, -, ~, ^, #, *
                    if all(ch == nxt[0] for ch in nxt) and nxt[0] in "=~-^#*":
                        return cur
            for line in lines:
                if line.strip() and not line.startswith("..") and not line.startswith(":"):
                    return line.strip()
    except OSError:
        pass
    return None


PLANTUML_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"
STANDARD_BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
TRANSLATE_TO_PLANTUML = str.maketrans(STANDARD_BASE64_ALPHABET, PLANTUML_ALPHABET)


def encode_plantuml(text: str) -> str:
    """Encode PlantUML text into official PlantUML URL format."""
    clean_text = text.strip()
    if not clean_text:
        return ""
    if not clean_text.startswith("@startuml"):
        clean_text = f"@startuml\n{clean_text}\n@enduml"
    utf8_bytes = clean_text.encode("utf-8")
    compressed = zlib.compress(utf8_bytes, level=9)[2:-4]
    b64 = base64.b64encode(compressed).decode("ascii").rstrip("=")
    return b64.translate(TRANSLATE_TO_PLANTUML)


def get_plantuml_url(text: str) -> str:
    """Get public PlantUML server SVG URL for a diagram text."""
    encoded = encode_plantuml(text)
    if not encoded:
        return ""
    return f"https://www.plantuml.com/plantuml/svg/{encoded}"


def _is_within_allowed_docs_roots(target: Path, root: Path, custom_dir: Optional[str] = None) -> bool:
    """Return True iff `target` resolves inside `root` or the explicitly selected `custom_dir`."""
    try:
        t_res = target.resolve()
    except OSError:
        return False
    allowed = [root.resolve()]
    if custom_dir and str(custom_dir).strip():
        raw_base = Path(str(custom_dir).strip())
        base = (raw_base if raw_base.is_absolute() else (root / raw_base)).resolve()
        if base.is_dir():
            allowed.append(base)
    for base in allowed:
        try:
            t_res.relative_to(base)
            return True
        except ValueError:
            continue
    return False


def _protect_rst_directives(rst_text: str) -> str:
    """Transform Sphinx-specific directives (like .. mermaid::, .. uml::, .. plantuml::, .. toctree::)
    into raw HTML blocks so docutils preserves them without throwing parse errors.
    Also neutralizes user-authored `.. raw:: html` blocks into `.. code-block:: html` to prevent XSS.
    """
    # Neutralize user-authored `.. raw:: html` BEFORE inserting our own trusted widget blocks
    rst_text = re.sub(r'^(\.\.\s+)raw::\s*html\b', r'\1code-block:: html', rst_text, flags=re.MULTILINE | re.IGNORECASE)
    mermaid_pattern = re.compile(r'^\.\.\s+mermaid::\s*\n((?:[ \t]+.*\n|\n)*)', re.MULTILINE)
    def repl_mermaid(match):
        code = textwrap.dedent(match.group(1)).strip()
        escaped_code = code.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
        html_block = f'<div class="mermaid-block" data-mermaid="{escaped_code}"><div class="mermaid-label">📊 Mermaid Architecture Diagram</div><pre class="mermaid">{escaped_code}</pre></div>'
        indented = "\n".join("   " + line for line in html_block.splitlines())
        raw_block = [
            "",
            ".. raw:: html",
            "",
            indented,
            "",
        ]
        return "\n".join(raw_block) + "\n"
    rst_text = mermaid_pattern.sub(repl_mermaid, rst_text)

    plantuml_pattern = re.compile(r'^\.\.\s+(?:plantuml|uml)::\s*\n((?:[ \t]+.*\n|\n)*)', re.MULTILINE)
    def repl_plantuml(match):
        code = textwrap.dedent(match.group(1)).strip()
        escaped_code = code.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
        uml_url = f"/api/docs/plantuml/svg?code={urllib.parse.quote(code)}" if code else ""
        html_block = (
            f'<div class="plantuml-block" data-plantuml="{escaped_code}">'
            f'<div class="plantuml-header" contenteditable="false">'
            f'<div class="plantuml-title-wrap">'
            f'<span class="plantuml-label">📐 PlantUML Architecture Diagram</span>'
            f'<span class="plantuml-chip">.. uml::</span>'
            f'</div>'
            f'<div class="plantuml-actions">'
            f'<button type="button" class="plantuml-btn btn-view-diag active" title="Show Rendered Diagram">👁 Diagram</button>'
            f'<button type="button" class="plantuml-btn btn-view-code" title="View / Edit Diagram Code">📝 Code</button>'
            f'<button type="button" class="plantuml-btn btn-copy-uml" title="Copy PlantUML Syntax">📋 Copy</button>'
            f'<button type="button" class="plantuml-btn btn-del-uml danger" title="Delete Diagram">🗑</button>'
            f'</div>'
            f'</div>'
            f'<div class="plantuml-diagram-wrap" contenteditable="false">'
            f'<img class="plantuml-svg-img" src="{uml_url}" alt="PlantUML Diagram" loading="lazy" />'
            f'</div>'
            f'<textarea class="plantuml-code-input" spellcheck="false" style="display:none;" placeholder="Type PlantUML syntax here…">{escaped_code}</textarea>'
            f'</div>'
        )
        indented = "\n".join("   " + line for line in html_block.splitlines())
        raw_block = [
            "",
            ".. raw:: html",
            "",
            indented,
            "",
        ]
        return "\n".join(raw_block) + "\n"
    rst_text = plantuml_pattern.sub(repl_plantuml, rst_text)

    # Protect Sphinx .. toctree:: directives so plain docutils does not silently drop them
    toctree_pattern = re.compile(r'^\.\.\s+toctree::(.*?)\n((?:[ \t]+.*\n|\n)*)', re.MULTILINE)
    def repl_toctree(match):
        raw_toc = match.group(0).rstrip()
        escaped_toc = raw_toc.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
        html_block = (
            f'<div class="toctree-block" contenteditable="false" data-toctree="{escaped_toc}">'
            f'<div class="toctree-label">📑 Sphinx Table of Contents (.. toctree::)</div>'
            f'<pre class="toctree-code">{escaped_toc}</pre>'
            f'</div>'
        )
        indented = "\n".join("   " + line for line in html_block.splitlines())
        return "\n" + "\n".join(["", ".. raw:: html", "", indented, ""]) + "\n"
    rst_text = toctree_pattern.sub(repl_toctree, rst_text)

    return rst_text


def rst_to_html(rst_text: str) -> str:
    """Convert reStructuredText (RST) to HTML using docutils."""
    if not rst_text or not rst_text.strip():
        return "<p></p>"
    if publish_parts is None:
        return f"<pre>{_html.escape(rst_text)}</pre>"

    try:
        protected_text = _protect_rst_directives(rst_text)
        settings = {
            "report_level": 5,      # suppress warnings/errors in output HTML
            "halt_level": 6,
            "raw_enabled": True,
            "file_insertion_enabled": False,
        }
        parts = publish_parts(source=protected_text, writer_name="html5", settings_overrides=settings)
        body = parts.get("html_body", "").strip()
        # Remove outermost <main ...> and </main> if present to let Quill edit smoothly
        body = re.sub(r"^<main[^>]*>\s*", "", body, flags=re.IGNORECASE)
        body = re.sub(r"\s*</main>$", "", body, flags=re.IGNORECASE)
        return body or "<p></p>"
    except Exception as exc:
        return (
            f'<div class="admonition warning"><p class="admonition-title">RST Parse Warning</p>'
            f'<p>{_html.escape(str(exc))}</p></div><pre>{_html.escape(rst_text)}</pre>'
        )


def _inline_to_rst(node) -> str:
    """Recursively convert inline HTML nodes (bold, italic, code, link) to RST markup."""
    if isinstance(node, NavigableString):
        return str(node)

    if not isinstance(node, Tag):
        return ""

    tag = node.name.lower()
    inner = "".join(_inline_to_rst(child) for child in node.children)

    if tag in ("strong", "b"):
        inner = inner.strip()
        return f" **{inner}** " if inner else ""
    elif tag in ("em", "i"):
        inner = inner.strip()
        return f" *{inner}* " if inner else ""
    elif tag == "code":
        inner = inner.strip()
        return f" ``{inner}`` " if inner else ""
    elif tag == "a":
        href = node.get("href", "").strip()
        inner = inner.strip()
        if href and inner:
            return f" `{inner} <{href}>`_ "
        return inner
    elif tag == "br":
        return "\n"
    elif tag == "span":
        return inner
    return inner


def _clean_rst_spacing(text: str) -> str:
    """Clean inline spacing around RST bold, code, links, and punctuation."""
    if not text:
        return ""
    # Collapse multiple tabs/spaces
    text = re.sub(r"[ \t]+", " ", text)
    # Remove space before punctuation: , . : ; ? ! ) ]
    text = re.sub(r"\s+([,.:;?!)\]])", r"\1", text)
    # Remove space after opening brackets: ( [
    text = re.sub(r"([(\[])\s+", r"\1", text)
    # Fix link syntax: `text <url>` _ -> `text <url>`_
    text = re.sub(r"`\s+_", "`_", text)
    return text.strip()


def _convert_table_to_rst(table_elem, caption_txt: str, rst_lines: list):
    caption_txt = _clean_rst_spacing(caption_txt)
    if caption_txt:
        rst_lines.append(f".. list-table:: {caption_txt}")
    else:
        rst_lines.append(".. list-table::")

    cols = table_elem.find_all("col")
    widths = []
    for col in cols:
        style = col.get("style", "")
        m = re.search(r"width:\s*(\d+(?:\.\d+)?)%", style)
        if m:
            widths.append(str(int(round(float(m.group(1))))))
    if widths:
        rst_lines.append(f"   :widths: {' '.join(widths)}")

    rst_lines.append("   :header-rows: 1")
    rst_lines.append("")
    for row in table_elem.find_all("tr"):
        cells = row.find_all(["th", "td"])
        if not cells:
            continue
        for c_idx, cell in enumerate(cells):
            cell_txt = "".join(_inline_to_rst(c) for c in cell.children)
            cell_txt = _clean_rst_spacing(cell_txt)
            if c_idx == 0:
                rst_lines.append(f"   * - {cell_txt}")
            else:
                rst_lines.append(f"     - {cell_txt}")
    rst_lines.append("")


def html_to_rst(html_text: str, file_name: Optional[str] = None) -> str:
    """Convert HTML from Quill.js back to clean, valid reStructuredText (RST)
    matching the exact Sphinx architecture template conventions."""
    if not html_text or not html_text.strip():
        return ""

    if BeautifulSoup is None:
        # Fallback if bs4 is missing
        clean = re.sub(r"<[^>]+>", "", html_text)
        return clean.strip()

    soup = BeautifulSoup(html_text, "html.parser")
    rst_lines = []

    # Detect if target is a section file (e.g. chapterX_sectionY.rst or title starts with X.Y)
    is_section = False
    if file_name:
        fn_clean = file_name.replace("\\", "/").lower()
        base_name = fn_clean.split("/")[-1]
        # index.rst and chapterX.rst are root/chapter files, never section files
        if base_name in ("index.rst", "conf.py") or re.match(r"^chapter\d+\.rst$", base_name):
            is_section = False
        elif "section" in base_name or re.search(r"chapter\d+/", fn_clean):
            is_section = True
    if not is_section:
        first_h = soup.find(["h1", "h2", "h3"])
        if first_h and re.match(r"^\d+\.\d+", first_h.get_text().strip()):
            is_section = True

    def add_heading(text: str, level: int):
        text = _clean_rst_spacing(text)
        if not text:
            return
        if is_section:
            # Section file (e.g. chapterX_sectionY.rst):
            # Level 1 = section title (hyphen underline, 90 chars in architecture template)
            # Level 2 = subsection (tilde underline, matching text length)
            # Level 3 = sub-subsection (caret underline)
            if level == 1:
                underline = "-" * max(len(text), 90)
            elif level == 2:
                underline = "~" * len(text)
            elif level == 3:
                underline = "^" * len(text)
            else:
                underline = '"' * len(text)
        else:
            # Root or chapter file (e.g. index.rst, chapter1.rst):
            if level == 1:
                underline = "=" * max(len(text), 4)
            elif level == 2:
                underline = "-" * max(len(text), 4)
            elif level == 3:
                underline = "~" * len(text)
            else:
                underline = "^" * len(text)

        rst_lines.append(text)
        rst_lines.append(underline)
        rst_lines.append("")

    def add_code_block(code_text: str, lang: str = "text"):
        rst_lines.append(f".. code-block:: {lang}")
        rst_lines.append("")
        for line in code_text.splitlines():
            if line.strip():
                rst_lines.append(f"    {line}")
            else:
                rst_lines.append("")
        rst_lines.append("")

    def add_admonition(kind: str, title: str, content: str):
        indent = "   " if is_section else "    "
        if title and title.lower() != kind.lower():
            rst_lines.append(f".. admonition:: {title}")
        else:
            rst_lines.append(f".. {kind}::")
        rst_lines.append("")
        for line in content.splitlines():
            line_str = _clean_rst_spacing(line)
            if line_str:
                rst_lines.append(f"{indent}{line_str}")
            else:
                rst_lines.append("")
        rst_lines.append("")

    def _detect_code_lang(pre_elem) -> str:
        """Extract code language from docutils/Sphinx/Quill <pre>/<code> classes."""
        candidates = []
        raw_cls = pre_elem.get("class") or []
        if isinstance(raw_cls, str):
            raw_cls = raw_cls.split()
        candidates.extend(raw_cls)
        if pre_elem.get("data-lang"):
            candidates.insert(0, str(pre_elem.get("data-lang")))
        code_child = pre_elem.find("code")
        if code_child:
            c_cls = code_child.get("class") or []
            if isinstance(c_cls, str):
                c_cls = c_cls.split()
            candidates.extend(c_cls)
            if code_child.get("data-lang"):
                candidates.insert(0, str(code_child.get("data-lang")))
        skip = {"code", "literal-block", "ql-syntax", "highlight", "docutils", "literal", "notranslate"}
        for tok in candidates:
            t = str(tok).strip()
            if not t:
                continue
            if t.startswith("language-"):
                return t[len("language-"):] or "text"
            if t.startswith("lang-"):
                return t[len("lang-"):] or "text"
            if t not in skip and re.match(r"^[A-Za-z0-9_+#.-]+$", t):
                return t
        return "text"

    def _convert_list_to_rst(list_elem, ordered: bool, depth: int = 0):
        """Recursively convert <ul>/<ol> including nested sub-lists with proper RST indentation."""
        indent = "   " * depth
        bullet = "- " if (is_section or depth > 0) else "* "
        for idx, li in enumerate(list_elem.find_all("li", recursive=False)):
            nested_lists = []
            inline_parts = []
            for child in li.children:
                if isinstance(child, Tag) and child.name and child.name.lower() in ("ul", "ol"):
                    nested_lists.append(child)
                else:
                    inline_parts.append(_inline_to_rst(child))
            item_txt = _clean_rst_spacing("".join(inline_parts))
            prefix = (f"{idx + 1}. " if is_section else "#. ") if ordered else bullet
            if item_txt:
                rst_lines.append(f"{indent}{prefix}{item_txt}")
            for sub in nested_lists:
                rst_lines.append("")
                _convert_list_to_rst(sub, ordered=(sub.name.lower() == "ol"), depth=depth + 1)
        if depth == 0:
            rst_lines.append("")

    def process_element(element):
        if isinstance(element, NavigableString):
            txt = _clean_rst_spacing(str(element))
            if txt:
                rst_lines.append(txt)
                rst_lines.append("")
            return

        if not isinstance(element, Tag):
            return

        tag = element.name.lower()
        classes = element.get("class", [])

        # Unpack nested section or container div unless it's a special block
        if tag == "section" or (tag == "div" and "admonition" not in classes and "mermaid-block" not in classes and "plantuml-block" not in classes and "doc-table-block" not in classes and "toctree-block" not in classes):
            for child in element.children:
                process_element(child)
            return

        if tag == "h1":
            text = "".join(_inline_to_rst(c) for c in element.children)
            add_heading(text, 1)
        elif tag == "h2":
            text = "".join(_inline_to_rst(c) for c in element.children)
            add_heading(text, 2)
        elif tag == "h3":
            text = "".join(_inline_to_rst(c) for c in element.children)
            add_heading(text, 3)
        elif tag in ("h4", "h5", "h6"):
            text = "".join(_inline_to_rst(c) for c in element.children)
            add_heading(text, 4)
        elif tag == "pre":
            if "mermaid" in classes:
                code = element.get_text().strip()
                rst_lines.append(".. mermaid::")
                rst_lines.append("")
                for line in code.splitlines():
                    if line.strip():
                        rst_lines.append(f"   {line}")
                    else:
                        rst_lines.append("")
                rst_lines.append("")
            elif "plantuml" in classes or "uml" in classes:
                code = element.get_text().strip()
                rst_lines.append(".. uml::")
                rst_lines.append("")
                for line in code.splitlines():
                    if line.strip():
                        rst_lines.append(f"   {line}")
                    else:
                        rst_lines.append("")
                rst_lines.append("")
            else:
                code = element.get_text()
                add_code_block(code, lang=_detect_code_lang(element))
        elif "toctree-block" in classes:
            raw_toc = element.get("data-toctree", "").strip()
            if not raw_toc:
                pre_el = element.find("pre")
                raw_toc = pre_el.get_text().strip() if pre_el else ""
            if raw_toc:
                rst_lines.append(raw_toc)
                rst_lines.append("")
        elif "mermaid-block" in classes:
            code = element.get("data-mermaid", "").strip()
            if not code:
                elem = element.find("textarea") or element.find("pre")
                code = elem.get_text().strip() if elem else element.get_text().strip()
            rst_lines.append(".. mermaid::")
            rst_lines.append("")
            for line in code.splitlines():
                if line.strip():
                    rst_lines.append(f"   {line}")
                else:
                    rst_lines.append("")
            rst_lines.append("")
        elif "plantuml-block" in classes:
            code = element.get("data-plantuml", "").strip()
            if not code:
                elem = element.find("textarea") or element.find("pre")
                code = elem.get_text().strip() if elem else element.get_text().strip()
            rst_lines.append(".. uml::")
            rst_lines.append("")
            for line in code.splitlines():
                if line.strip():
                    rst_lines.append(f"   {line}")
                else:
                    rst_lines.append("")
            rst_lines.append("")
        elif "doc-table-block" in classes:
            table_elem = element.find("table")
            if not table_elem:
                return
            caption_input = element.find("input", class_="doc-table-caption-input")
            caption_txt = caption_input.get("value", "").strip() if caption_input else ""
            if not caption_txt:
                caption_node = table_elem.find("caption")
                if caption_node:
                    caption_txt = "".join(_inline_to_rst(c) for c in caption_node.children).strip()
            _convert_table_to_rst(table_elem, caption_txt, rst_lines)
        elif tag == "table":
            caption_node = element.find("caption")
            caption_txt = "".join(_inline_to_rst(c) for c in caption_node.children).strip() if caption_node else ""
            _convert_table_to_rst(element, caption_txt, rst_lines)
        elif tag == "img":
            src = element.get("src", "").strip()
            alt = element.get("alt", "").strip()
            if src:
                rst_lines.append(f".. image:: {src}")
                if alt:
                    rst_lines.append(f"   :alt: {alt}")
                rst_lines.append("")
        elif tag in ("div", "aside") and "admonition" in classes:
            kind = "note"
            for k in ("note", "warning", "tip", "important", "caution", "danger", "attention"):
                if k in classes:
                    kind = k
                    break
            title_node = element.find(class_="admonition-title")
            title = title_node.get_text().strip() if title_node else ""
            if title_node:
                title_node.decompose()
            body_text = "\n".join(
                "".join(_inline_to_rst(c) for c in p.children).strip()
                for p in element.find_all(["p", "div"])
            ) or element.get_text().strip()
            add_admonition(kind, title, body_text)
        elif tag == "blockquote":
            inner_blocks = [
                _clean_rst_spacing("".join(_inline_to_rst(c) for c in p.children))
                for p in element.find_all(["p", "div"], recursive=False)
            ]
            bq_text = "\n\n".join(b for b in inner_blocks if b)
            if not bq_text:
                bq_text = _clean_rst_spacing("".join(_inline_to_rst(c) for c in element.children))
            if bq_text:
                rst_lines.append("\n".join(("   " + line) if line else "" for line in bq_text.splitlines()))
                rst_lines.append("")
        elif tag == "ul":
            _convert_list_to_rst(element, ordered=False, depth=0)
        elif tag == "ol":
            _convert_list_to_rst(element, ordered=True, depth=0)
        elif tag == "p":
            text = "".join(_inline_to_rst(c) for c in element.children)
            text = _clean_rst_spacing(text)
            if text:
                rst_lines.append(text)
                rst_lines.append("")
        else:
            text = "".join(_inline_to_rst(c) for c in element.children)
            text = _clean_rst_spacing(text)
            if text:
                rst_lines.append(text)
                rst_lines.append("")

    # Traverse top-level blocks recursively
    for element in soup.children:
        process_element(element)

    result = "\n".join(rst_lines)
    # Collapse 3+ consecutive newlines to 2
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip() + "\n"


# ==============================================================================
# Docs REST API & Sphinx Preview Server (Flask Blueprint)
# ==============================================================================
from flask import Blueprint, Response, abort, jsonify, request

docs_bp = Blueprint("docs", __name__)


def get_root() -> Path:
    """Dynamically get ROOT from telua_web if loaded, else fallback to toolkit root."""
    import sys
    if "telua_web" in sys.modules:
        tw = sys.modules["telua_web"]
        if hasattr(tw, "ROOT"):
            return tw.ROOT
    return Path(__file__).resolve().parent.parent


def open_browser(url: str):
    import webbrowser
    try:
        webbrowser.open(url)
    except Exception:
        pass


@docs_bp.get("/api/docs/files")
def api_docs_files():
    """List all discoverable .rst documentation files."""
    root = get_root()
    custom_dir = request.args.get("dir", "").strip()
    files, effective_dir = scan_docs_files(root, custom_dir=custom_dir or None)
    return jsonify({"ok": True, "files": files, "dir": effective_dir})


_DOCS_TREE_SKIP = {"_build", ".staging", ".git", "__pycache__", ".doctrees", "node_modules", ".venv"}


def _resolve_docs_root_dir(root: Path, custom_dir: Optional[str] = None) -> Tuple[Optional[Path], str]:
    """Resolve the active Docs Root Directory from `custom_dir` (Select Docs Root Directory) or default `docs/`."""
    if custom_dir and str(custom_dir).strip():
        raw_path = Path(str(custom_dir).strip())
        target = raw_path if raw_path.is_absolute() else (root / raw_path)
        target = target.resolve()
        if target.is_dir():
            return target, ""
        return None, f"Docs directory does not exist: {target.as_posix()}"
    default_docs = (root / "docs").resolve()
    if default_docs.is_dir():
        return default_docs, ""
    return root.resolve(), ""


def _safe_docs_subpath(base_dir: Path, rel_path: str) -> Tuple[Optional[Path], str]:
    """Validate and resolve a relative path strictly inside `base_dir` (blocks path traversal)."""
    cleaned = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not cleaned:
        return None, "Path cannot be empty."
    if "\x00" in cleaned:
        return None, "Invalid path."
    base_res = base_dir.resolve()
    target = (base_res / cleaned).resolve()
    try:
        target.relative_to(base_res)
    except ValueError:
        return None, "Path escapes Docs Root Directory."
    if target == base_res:
        return None, "Operation on Docs Root Directory itself is not allowed."
    return target, ""


def _build_docs_tree_nodes(base_dir: Path, cur_dir: Path, depth: int = 0, max_depth: int = 8) -> List[Dict]:
    if depth > max_depth:
        return []
    entries = []
    try:
        children = list(cur_dir.iterdir())
    except OSError:
        return []
    # Sort folders first, then files (case-insensitive)
    children.sort(key=lambda p: (0 if p.is_dir() else 1, p.name.lower()))
    for p in children:
        if p.name in _DOCS_TREE_SKIP or (p.name.startswith(".") and p.is_dir()):
            continue
        try:
            rel = p.relative_to(base_dir).as_posix()
        except ValueError:
            continue
        if p.is_dir():
            entries.append({
                "name": p.name,
                "path": rel,
                "kind": "dir",
                "children": _build_docs_tree_nodes(base_dir, p, depth + 1, max_depth),
            })
        elif p.is_file():
            entries.append({
                "name": p.name,
                "path": rel,
                "kind": "file",
                "ext": p.suffix.lower(),
            })
    return entries


@docs_bp.get("/api/docs/tree")
def api_docs_tree():
    """Return nested folder/file tree rooted at the selected Docs Root Directory."""
    root = get_root()
    custom_dir = request.args.get("dir", "").strip()
    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400
    tree = _build_docs_tree_nodes(base_dir, base_dir)
    return jsonify({
        "ok": True,
        "dir": base_dir.as_posix(),
        "name": base_dir.name or base_dir.as_posix(),
        "tree": tree,
    })


@docs_bp.post("/api/docs/create")
def api_docs_create():
    """Create a new file (default .rst) or folder inside the selected Docs Root Directory."""
    root = get_root()
    data = request.get_json(silent=True) or {}
    custom_dir = str(data.get("dir") or "").strip()
    rel_path = str(data.get("path") or "").strip()
    kind = str(data.get("kind") or "file").strip().lower()
    if kind not in ("file", "folder"):
        return jsonify({"ok": False, "error": "Invalid kind (expected 'file' or 'folder')."}), 400

    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400

    if kind == "file" and rel_path and "." not in Path(rel_path).name:
        rel_path = rel_path + ".rst"

    target, perr = _safe_docs_subpath(base_dir, rel_path)
    if perr or target is None:
        return jsonify({"ok": False, "error": perr or "Invalid path."}), 400

    try:
        if kind == "folder":
            target.mkdir(parents=True, exist_ok=True)
        else:
            if target.exists():
                return jsonify({"ok": False, "error": f"File already exists: {rel_path}"}), 409
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.suffix.lower() == ".rst":
                stem_title = target.stem.replace("_", " ").replace("-", " ").strip().title() or "New Document"
                underline = "=" * max(len(stem_title), 12)
                target.write_text(f"{stem_title}\n{underline}\n\n", encoding="utf-8")
            else:
                target.write_text("", encoding="utf-8")
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Failed to create {kind}: {exc}"}), 500

    rel_out = target.relative_to(base_dir.resolve()).as_posix()
    return jsonify({
        "ok": True,
        "kind": kind,
        "path": rel_out,
        "full_path": target.as_posix(),
        "dir": base_dir.as_posix(),
    })


@docs_bp.post("/api/docs/delete")
def api_docs_delete():
    """Delete a file or folder inside the selected Docs Root Directory."""
    root = get_root()
    data = request.get_json(silent=True) or {}
    custom_dir = str(data.get("dir") or "").strip()
    rel_path = str(data.get("path") or "").strip()

    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400

    target, perr = _safe_docs_subpath(base_dir, rel_path)
    if perr or target is None:
        return jsonify({"ok": False, "error": perr or "Invalid path."}), 400

    if not target.exists():
        return jsonify({"ok": False, "error": f"Not found: {rel_path}"}), 404

    try:
        kind = "folder" if target.is_dir() else "file"
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Failed to delete: {exc}"}), 500

    return jsonify({
        "ok": True,
        "deleted": target.relative_to(base_dir.resolve()).as_posix(),
        "kind": kind,
    })


@docs_bp.post("/api/docs/rename")
def api_docs_rename():
    """Rename a file or folder inside the selected Docs Root Directory."""
    root = get_root()
    data = request.get_json(silent=True) or {}
    custom_dir = str(data.get("dir") or "").strip()
    rel_path = str(data.get("path") or "").strip()
    new_name = str(data.get("new_name") or "").strip().replace("\\", "/")

    if not new_name or "/" in new_name or new_name in (".", ".."):
        return jsonify({"ok": False, "error": "Invalid new name (must be a single file/folder name)."}), 400

    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400

    src, perr = _safe_docs_subpath(base_dir, rel_path)
    if perr or src is None:
        return jsonify({"ok": False, "error": perr or "Invalid source path."}), 400
    if not src.exists():
        return jsonify({"ok": False, "error": f"Not found: {rel_path}"}), 404

    parent_rel = src.parent.relative_to(base_dir.resolve()).as_posix()
    dst_rel = f"{parent_rel}/{new_name}" if parent_rel and parent_rel != "." else new_name
    dst, derr = _safe_docs_subpath(base_dir, dst_rel)
    if derr or dst is None:
        return jsonify({"ok": False, "error": derr or "Invalid target name."}), 400
    if dst.exists():
        return jsonify({"ok": False, "error": f"Target already exists: {dst_rel}"}), 409

    try:
        kind = "folder" if src.is_dir() else "file"
        src.rename(dst)
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Failed to rename: {exc}"}), 500

    return jsonify({
        "ok": True,
        "kind": kind,
        "old_path": src.relative_to(base_dir.resolve()).as_posix(),
        "new_path": dst.relative_to(base_dir.resolve()).as_posix(),
    })


def _classify_uml_diagram(code: str) -> str:
    """Classify a PlantUML block body into a diagram kind (sequence, block, class, activity, state, etc.)."""
    low = code.lower()
    if any(k in low for k in ("participant ", "actor ", "autonumber", "->", "-->")) and not any(
        k in low for k in ("component ", "package ", "node ", "rectangle ", "class ", "interface ")
    ):
        return "sequence"
    if any(k in low for k in ("component ", "package ", "node ", "rectangle ", "cloud ", "database ", "frame ")):
        return "block"
    if any(k in low for k in ("class ", "interface ", "abstract class ", "enum ")):
        return "class"
    if any(k in low for k in ("[*] -->", "state ")):
        return "state"
    if any(k in low for k in ("start\n", ": ", "if (", "endif", "stop")):
        return "activity"
    return "uml"


def _classify_mermaid_diagram(code: str) -> str:
    """Classify a Mermaid block body into a diagram kind."""
    for ln in code.splitlines():
        s = ln.strip().lower()
        if not s or s.startswith("%%"):
            continue
        if s.startswith("sequencediagram"):
            return "sequence"
        if s.startswith(("flowchart", "graph ", "block-beta")):
            return "block"
        if s.startswith("classdiagram"):
            return "class"
        if s.startswith("statediagram"):
            return "state"
        if s.startswith("erdiagram"):
            return "er"
        if s.startswith("gantt"):
            return "gantt"
        if s.startswith("xychart"):
            return "xychart"
        break
    return "mermaid"


def _extract_rst_directive_blocks(rst_text: str) -> List[Dict]:
    """Extract .. uml::, .. plantuml::, .. mermaid::, .. list-table::, and admonition blocks from RST."""
    blocks: List[Dict] = []
    pattern = re.compile(
        r"^\.\.\s+(uml|plantuml|mermaid|list-table|note|tip|warning|toctree)::(.*?)\n((?:[ \t]+.*\n|\n)*)",
        re.MULTILINE,
    )
    for m in pattern.finditer(rst_text):
        directive = m.group(1).strip().lower()
        arg = m.group(2).strip()
        body = textwrap.dedent(m.group(3)).strip()
        if not body:
            continue
        raw_snippet = m.group(0).strip()
        if directive in ("uml", "plantuml"):
            sub_kind = _classify_uml_diagram(body)
            category = "uml"
        elif directive == "mermaid":
            sub_kind = _classify_mermaid_diagram(body)
            category = "mermaid"
        elif directive == "list-table":
            sub_kind = "table"
            category = "table"
        elif directive == "toctree":
            sub_kind = "toctree"
            category = "toctree"
        else:
            sub_kind = directive
            category = "admonition"
        blocks.append({
            "directive": f".. {directive}::",
            "category": category,
            "diagram_kind": sub_kind,
            "argument": arg,
            "snippet": raw_snippet,
            "body": body,
        })
    return blocks


def extract_sphinx_templates_catalog(
    root: Optional[Path] = None,
    template_name: str = "",
    kind: str = "all",
    max_examples: int = 12,
) -> Dict:
    """Scan sphinx/templates and return supported directives, rules, template metadata, and diagram examples.

    Supports filtering by:
      - template_name: 'architecture', 'basic', 'api', 'minimal', or '' (all)
      - kind: 'all', 'uml', 'plantuml', 'mermaid', 'sequence', 'block', 'class', 'state', 'table', 'admonition'
    """
    if root is None:
        root = Path(__file__).resolve().parent.parent
    templates_root = (root / "sphinx" / "templates").resolve()
    tpl_filter = (template_name or "").strip().lower()
    kind_filter = (kind or "all").strip().lower()
    if kind_filter == "plantuml":
        kind_filter = "uml"
    limit = max(1, min(int(max_examples or 12), 50))

    templates_info: List[Dict] = []
    examples: List[Dict] = []

    if templates_root.is_dir():
        for tpl_dir in sorted(templates_root.iterdir(), key=lambda p: p.name.lower()):
            if not tpl_dir.is_dir() or tpl_dir.name.startswith("."):
                continue
            if tpl_filter and tpl_dir.name.lower() != tpl_filter:
                continue

            rst_files = [
                p for p in sorted(tpl_dir.rglob("*.rst"))
                if p.is_file() and not any(part in ("_build", ".staging", ".git") for part in p.parts)
            ]

            extensions: List[str] = []
            mermaid_version = ""
            conf_path = tpl_dir / "conf.py"
            if conf_path.is_file():
                try:
                    conf_txt = conf_path.read_text(encoding="utf-8", errors="replace")
                    extensions = re.findall(r"'(sphinxcontrib\.[a-zA-Z0-9_]+|sphinx_[a-zA-Z0-9_]+)'", conf_txt)
                    mv = re.search(r"mermaid_version\s*=\s*['\"]([^'\"]+)['\"]", conf_txt)
                    if mv:
                        mermaid_version = mv.group(1)
                except OSError:
                    pass

            templates_info.append({
                "name": tpl_dir.name,
                "path": tpl_dir.as_posix(),
                "rst_count": len(rst_files),
                "has_conf_py": conf_path.is_file(),
                "has_metadata_json": (tpl_dir / "metadata.json").is_file(),
                "extensions": sorted(set(extensions)),
                "mermaid_version": mermaid_version,
                "files": [p.relative_to(tpl_dir).as_posix() for p in rst_files[:40]],
            })

            for rst_p in rst_files:
                try:
                    content = rst_p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                rel_from_root = rst_p.relative_to(root).as_posix()
                for blk in _extract_rst_directive_blocks(content):
                    cat = blk["category"]
                    dk = blk["diagram_kind"]
                    matched = (
                        kind_filter in ("", "all")
                        or kind_filter == cat
                        or kind_filter == dk
                        or (kind_filter == "diagram" and cat in ("uml", "mermaid"))
                    )
                    if not matched:
                        continue
                    examples.append({
                        "template": tpl_dir.name,
                        "source_file": rel_from_root,
                        "directive": blk["directive"],
                        "category": cat,
                        "diagram_kind": dk,
                        "snippet": blk["snippet"],
                    })

    # Canonical built-in PlantUML / Mermaid snippets for quick reference
    canonical_snippets = {
        "plantuml_sequence": (
            ".. uml::\n\n"
            "   @startuml\n"
            "   autonumber\n"
            "   actor User\n"
            "   participant \"Frontend\" as UI\n"
            "   participant \"Backend\" as API\n"
            "   database \"Database\" as DB\n\n"
            "   User -> UI : Submit Action / Request\n"
            "   activate UI\n"
            "   UI -> API : API Call\n"
            "   activate API\n"
            "   API -> DB : Query\n"
            "   activate DB\n"
            "   DB --> API : Result\n"
            "   deactivate DB\n"
            "   API --> UI : Response\n"
            "   deactivate API\n"
            "   UI --> User : Render Result\n"
            "   deactivate UI\n"
            "   @enduml"
        ),
        "plantuml_block": (
            ".. uml::\n\n"
            "   @startuml\n"
            "   title System Block Architecture\n"
            "   left to right direction\n"
            "   package \"Application Layer\" {\n"
            "     component \"ClientManager\" as CM\n"
            "   }\n"
            "   package \"Service Layer\" {\n"
            "     component \"CoreService\" as CS\n"
            "     component \"PolicyService\" as PS\n"
            "   }\n"
            "   package \"HAL Layer\" {\n"
            "     component \"ISystemControl HAL\" as HAL\n"
            "   }\n"
            "   CM --> CS : AIDL IPC\n"
            "   CS --> PS : Policy Eval\n"
            "   CS --> HAL : Control / State\n"
            "   @enduml"
        ),
        "mermaid_sequence": (
            ".. mermaid::\n\n"
            "   sequenceDiagram\n"
            "       autonumber\n"
            "       actor User\n"
            "       participant App as Client App\n"
            "       participant Svc as CoreService\n"
            "       User->>App: Start Action\n"
            "       App->>Svc: requestSession()\n"
            "       Svc-->>App: SESSION_REQUEST_GRANTED"
        ),
        "mermaid_block": (
            ".. mermaid::\n\n"
            "   flowchart LR\n"
            "       A[Client App] --> B[CoreService]\n"
            "       B --> C[PolicyService]\n"
            "       B --> D[System HAL]"
        ),
    }

    supported_directives = [
        {
            "directive": ".. uml::",
            "engine": "PlantUML (sphinxcontrib.plantuml -> svg_img)",
            "supported_kinds": ["sequence", "block (component/package/rectangle)", "class", "state", "activity"],
            "notes": "Wrap diagram body strictly in @startuml ... @enduml. Do NOT place :caption: directly under .. uml::.",
        },
        {
            "directive": ".. mermaid::",
            "engine": "Mermaid.js 10.9.3 (sphinxcontrib.mermaid)",
            "supported_kinds": ["sequenceDiagram", "flowchart / graph", "classDiagram", "stateDiagram-v2", "erDiagram", "gantt", "xychart-beta"],
            "notes": "Preferred for interactive zoom/pan architecture diagrams in Sphinx HTML.",
        },
        {
            "directive": ".. list-table::",
            "engine": "docutils / Sphinx",
            "supported_kinds": ["table"],
            "notes": "Use :widths: and :header-rows: 1 for structured matrices and review tables.",
        },
        {
            "directive": ".. note:: / .. tip:: / .. warning::",
            "engine": "docutils / Sphinx",
            "supported_kinds": ["admonition"],
            "notes": "Use for callouts, constraints, and warnings.",
        },
    ]

    rules = [
        "Always use `.. uml::` (with `@startuml` ... `@enduml`) instead of `.. code-block:: text` for PlantUML sequence/block/activity diagrams.",
        "NEVER put `:caption:` directly underneath `.. uml::` (causes syntax/rendering conflicts with sphinxcontrib-plantuml); use an RST heading above or `title <Name>` inside `@startuml`.",
        "Supported Mermaid version in templates is 10.9.3 (`sequenceDiagram`, `flowchart`, `graph TB/LR`, `classDiagram`, `stateDiagram-v2`, `erDiagram`, `xychart-beta`).",
        "After creating a new `.rst` file (e.g. `review/cl_<id>.rst`), register it in the parent `index.rst` `.. toctree::`.",
    ]

    # Prioritize diverse examples (uml sequence, uml block, mermaid sequence, mermaid block)
    seen_keys = set()
    curated: List[Dict] = []
    for ex in examples:
        key = (ex["template"], ex["category"], ex["diagram_kind"], ex["source_file"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        curated.append(ex)
        if len(curated) >= limit:
            break

    return {
        "templates_dir": templates_root.as_posix(),
        "templates": templates_info,
        "supported_directives": supported_directives,
        "rules": rules,
        "canonical_snippets": canonical_snippets,
        "examples": curated,
        "total_matching_blocks": len(examples),
    }


@docs_bp.get("/api/docs/templates")
def api_docs_templates():
    """Return Sphinx template catalog, supported UML/Mermaid directives, rules, and live examples from sphinx/templates."""
    root = get_root()
    template_name = request.args.get("template", "").strip()
    kind = request.args.get("kind", "all").strip()
    try:
        max_examples = int(request.args.get("max_examples", 12))
    except (TypeError, ValueError):
        max_examples = 12
    catalog = extract_sphinx_templates_catalog(
        root=root,
        template_name=template_name,
        kind=kind,
        max_examples=max_examples,
    )
    return jsonify({"ok": True, **catalog})


@docs_bp.post("/api/docs/validate-dir")
def api_docs_validate_dir():
    """Validate a user-entered Docs Root Directory before saving it."""
    root = get_root()
    payload = request.get_json(silent=True) or {}
    raw_dir = str(payload.get("dir") or "").strip()

    if not raw_dir:
        files, effective_dir = scan_docs_files(root, custom_dir=None)
        return jsonify({
            "ok": True,
            "resolved_dir": "",
            "effective_dir": effective_dir,
            "rst_count": len(files),
            "has_sphinx_project": True,
        })

    cand = Path(raw_dir)
    target = (cand if cand.is_absolute() else (root / cand)).resolve()
    if not target.exists():
        return jsonify({"ok": False, "error": f"Thư mục không tồn tại: {target}"}), 400
    if not target.is_dir():
        return jsonify({"ok": False, "error": f"Đường dẫn không phải thư mục: {target}"}), 400

    def _has_markers(d: Path) -> bool:
        return d.is_dir() and any((d / m).is_file() for m in ("metadata.json", "conf.py", "index.rst"))

    resolved = target
    auto_resolved = False
    if not _has_markers(target) and _has_markers(target / "docs"):
        resolved = (target / "docs").resolve()
        auto_resolved = True

    rst_files = [
        p for p in resolved.rglob("*.rst")
        if p.is_file() and not any(part in ("_build", ".staging", ".git") for part in p.parts)
    ]
    has_markers = _has_markers(resolved)

    if not rst_files and not has_markers:
        return jsonify({
            "ok": False,
            "error": f"Không tìm thấy file .rst hoặc Sphinx project (index.rst / conf.py / metadata.json) trong: {resolved}",
        }), 400

    warning = ""
    if not has_markers:
        warning = "Thư mục có file .rst nhưng thiếu index.rst / conf.py / metadata.json (có thể cần 'telua docs init' để build Sphinx)."

    return jsonify({
        "ok": True,
        "resolved_dir": resolved.as_posix(),
        "auto_resolved": auto_resolved,
        "rst_count": len(rst_files),
        "has_sphinx_project": has_markers,
        "warning": warning,
    })


@docs_bp.get("/api/docs/file")
def api_docs_file_read():
    """Read a specific .rst file, returning both raw RST and converted HTML."""
    root = get_root()
    name = request.args.get("name", "").strip()
    custom_dir = request.args.get("dir", "").strip()
    if not name or ".." in name or not name.endswith(".rst"):
        abort(400, description="Invalid .rst file name.")
    target, full_name = resolve_rst_target(name, root, custom_dir=custom_dir or None)
    if not _is_within_allowed_docs_roots(target, root, custom_dir=custom_dir or None):
        abort(400, description="File path escapes allowed Docs directory.")
    if not target.is_file():
        abort(404, description=f"File '{name}' not found.")
    try:
        raw_bytes = target.read_bytes()
        non_utf8 = False
        try:
            content = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            content = raw_bytes.decode("utf-8", errors="replace")
            non_utf8 = True
        stat = target.stat()
        mtime = float(stat.st_mtime)
    except OSError as exc:
        abort(500, description=f"Failed to read file: {exc}")

    return jsonify({
        "ok": True,
        "name": name,
        "full_path": full_name,
        "rst": content,
        "html": rst_to_html(content),
        "mtime": mtime,
        "non_utf8": non_utf8,
        "readonly": non_utf8 or (not os.access(str(target), os.W_OK)),
    })


@docs_bp.post("/api/docs/file")
def api_docs_file_write():
    """Write/save a .rst file from either raw RST or Quill.js HTML."""
    root = get_root()
    payload = request.get_json(silent=True) or {}
    name = payload.get("name", "").strip()
    custom_dir = payload.get("dir", "").strip()
    content = payload.get("content", "")
    fmt = payload.get("format", "rst").lower()
    force = bool(payload.get("force", False))
    expected_mtime = payload.get("expected_mtime")

    if not name or ".." in name or not name.endswith(".rst"):
        abort(400, description="Invalid .rst file name.")
    target, full_name = resolve_rst_target(name, root, custom_dir=custom_dir or None)
    if not _is_within_allowed_docs_roots(target, root, custom_dir=custom_dir or None):
        abort(400, description="File path escapes allowed Docs directory.")

    if target.is_file() and expected_mtime is not None and not force:
        try:
            exp_val = float(expected_mtime)
            disk_mtime = float(target.stat().st_mtime)
            if abs(disk_mtime - exp_val) > 0.01:
                return jsonify({
                    "ok": False,
                    "conflict": True,
                    "disk_mtime": disk_mtime,
                    "error": "Document changed on disk since it was opened. Reload or force overwrite.",
                }), 409
        except (TypeError, ValueError, OSError):
            pass

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        abort(500, description=f"Failed to create directory: {exc}")

    # If incoming format is HTML, convert to RST first
    if fmt == "html":
        rst_content = html_to_rst(content, file_name=name)
    else:
        rst_content = content

    # Create backup .bak if target exists
    if target.is_file():
        try:
            bak = target.with_suffix(".rst.bak")
            shutil.copyfile(str(target), str(bak))
        except OSError:
            pass

    try:
        raw = str(rst_content).encode("utf-8")
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp", delete=False
            ) as tf:
                tmp_path = tf.name
                tf.write(raw)
                tf.flush()
                os.fsync(tf.fileno())
            if target.exists():
                try:
                    shutil.copymode(str(target), tmp_path)
                except OSError:
                    pass
            elif os.name != "nt":
                try:
                    umask = os.umask(0)
                    os.umask(umask)
                    os.chmod(tmp_path, 0o666 & ~umask)
                except OSError:
                    pass
            os.replace(tmp_path, str(target))
            tmp_path = None
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        stat = target.stat()
    except OSError as exc:
        abort(500, description=f"Failed to write file: {exc}")

    return jsonify({
        "ok": True,
        "name": name,
        "full_path": full_name,
        "rst": rst_content,
        "html": rst_to_html(rst_content),
        "mtime": float(stat.st_mtime),
    })


@docs_bp.post("/api/docs/convert")
def api_docs_convert():
    """Convert on-the-fly between RST and HTML."""
    payload = request.get_json(silent=True) or {}
    content = payload.get("content", "")
    direction = payload.get("direction", "rst2html").lower()

    if direction in ("rst2html", "rst_to_html"):
        return jsonify({"ok": True, "html": rst_to_html(content)})
    elif direction in ("html2rst", "html_to_rst"):
        file_name = payload.get("name", "")
        return jsonify({"ok": True, "rst": html_to_rst(content, file_name=file_name)})
    abort(400, description="Unknown conversion direction. Use 'rst2html' or 'html2rst'.")


_PLANTUML_CACHE: Dict[str, str] = {}
_PLANTUML_CACHE_MAX = 128


def _plantuml_cache_set(key: str, svg: str) -> None:
    if len(_PLANTUML_CACHE) >= _PLANTUML_CACHE_MAX and key not in _PLANTUML_CACHE:
        try:
            _PLANTUML_CACHE.pop(next(iter(_PLANTUML_CACHE)))
        except StopIteration:
            pass
    _PLANTUML_CACHE[key] = svg


@docs_bp.route("/api/docs/plantuml/svg", methods=["GET", "POST"])
def api_docs_plantuml_svg():
    """Render PlantUML code to SVG using local plantuml, jar, or server proxy with cache."""
    import urllib.request

    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        code = payload.get("code", "")
    else:
        code = request.args.get("code", "")

    code = (code or "").strip()
    if not code:
        return Response('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="30"></svg>', mimetype="image/svg+xml")

    if code in _PLANTUML_CACHE:
        return Response(_PLANTUML_CACHE[code], mimetype="image/svg+xml")

    # 1. Local plantuml or jar if available
    plantuml_bin = shutil.which("plantuml")
    if plantuml_bin:
        try:
            p = subprocess.run([plantuml_bin, "-tsvg", "-pipe"], input=code.encode("utf-8"), capture_output=True, timeout=10)
            if p.returncode == 0 and p.stdout and b"<svg" in p.stdout:
                svg_text = p.stdout.decode("utf-8", errors="replace")
                _plantuml_cache_set(code, svg_text)
                return Response(svg_text, mimetype="image/svg+xml")
        except Exception:
            pass

    # 2. Online plantuml server via backend proxy (avoids client-side hotlink/referer blocking)
    try:
        url = get_plantuml_url(code)
        if url:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                    "Accept": "image/svg+xml,image/*,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                svg_data = resp.read().decode("utf-8", errors="replace")
                if "<svg" in svg_data and "HUFFMAN" not in svg_data and "bad URL" not in svg_data:
                    _plantuml_cache_set(code, svg_data)
                    return Response(svg_data, mimetype="image/svg+xml")
    except Exception:
        pass

    # 3. Fallback SVG: generate clean vector diagram
    lines = [l.strip() for l in code.splitlines() if l.strip() and not l.strip().startswith("@")]
    h = max(120, 60 + len(lines) * 24)
    escaped_lines = "\n".join(
        f'<text x="24" y="{45 + idx * 24}" fill="#e2e8f0" font-family="monospace" font-size="12">{l.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}</text>'
        for idx, l in enumerate(lines[:20])
    )
    fallback_svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="600" height="{h}">'
        f'<rect width="100%" height="100%" fill="#1e1e2e" stroke="#a855f7" stroke-width="2" rx="8"/>'
        f'<rect x="0" y="0" width="100%" height="28" fill="#2d1b4e" rx="8"/>'
        f'<text x="14" y="19" fill="#c084fc" font-family="sans-serif" font-size="12" font-weight="bold">📐 PlantUML Architecture Diagram</text>'
        f'{escaped_lines}'
        f'</svg>'
    )
    return Response(fallback_svg, mimetype="image/svg+xml")


@docs_bp.route("/api/docs/plantuml/url", methods=["GET", "POST"])
def api_docs_plantuml_url():
    """Generate PlantUML SVG URL from code."""
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        code = payload.get("code", "")
    else:
        code = request.args.get("code", "")
    if not code:
        return jsonify({"ok": False, "error": "No PlantUML code provided"}), 400
    url = get_plantuml_url(code)
    return jsonify({"ok": True, "url": url})


_DOCS_SERVER_PROC = None
_DOCS_SERVER_DIR = None
_DOCS_SERVER_PORT = None


def _build_sphinx_docs_py(target_dir: Path):
    """Compile Sphinx documentation into target_dir/_build/html with staging, merge, and fallbacks."""
    import sys
    root = get_root()
    out_html = target_dir / "_build" / "html"
    staging_dir = target_dir / "_build" / ".staging"
    merge_script = root / "sphinx" / "scripts" / "merge_docs.py"

    if staging_dir.is_dir():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    for item in target_dir.iterdir():
        if item.name not in ("_build", ".git"):
            dest = staging_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dest)

    # Fallback conf.py if missing in staging
    if not (staging_dir / "conf.py").is_file():
        for candidate in [
            root / "sphinx" / "templates" / "basic" / "conf.py",
            root / "sphinx" / "templates" / "architecture" / "conf.py",
            root / "sphinx" / "conf.py",
        ]:
            if candidate.is_file():
                shutil.copy2(candidate, staging_dir / "conf.py")
                break

    # Fallback _static if missing in staging
    if not (staging_dir / "_static").is_dir():
        for candidate in [
            root / "sphinx" / "templates" / "basic" / "_static",
            root / "sphinx" / "templates" / "architecture" / "_static",
        ]:
            if candidate.is_dir():
                shutil.copytree(candidate, staging_dir / "_static", dirs_exist_ok=True)
                break

    # Fallback asset directory if missing in staging
    if not (staging_dir / "asset").is_dir():
        for candidate in [
            root / "sphinx" / "templates" / "basic" / "asset",
            root / "sphinx" / "templates" / "architecture" / "asset",
        ]:
            if candidate.is_dir():
                shutil.copytree(candidate, staging_dir / "asset", dirs_exist_ok=True)
                break

    # Ensure PlantUML support in staging (auto-upgrades legacy conf.py; source untouched)
    inject_script = root / "sphinx" / "scripts" / "inject_plantuml.py"
    if inject_script.is_file():
        subprocess.run([sys.executable, str(inject_script), str(staging_dir)], capture_output=True, timeout=30)

    if (staging_dir / "metadata.json").is_file() and merge_script.is_file():
        subprocess.run([sys.executable, str(merge_script), str(staging_dir)], capture_output=True, timeout=30)

    cmd = [sys.executable, "-m", "sphinx", "-E", "-a", "-b", "html", str(staging_dir), str(out_html)]
    proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=60)
    return (proc.returncode == 0, proc.returncode, proc.stdout, proc.stderr, target_dir, out_html)


@docs_bp.post("/api/docs/build")
def api_docs_build():
    """Trigger Sphinx build for target docs directory."""
    import sys
    root = get_root()
    payload = request.get_json(silent=True) or {}
    custom_dir = payload.get("dir", "").strip()
    current_file = payload.get("current_file", "").strip()

    target_dir = detect_docs_project_dir(current_file=current_file, custom_dir=custom_dir, root=root)

    if not target_dir.is_dir():
        return jsonify({"ok": False, "error": f"Documentation directory '{target_dir}' does not exist"}), 404

    # On Linux/macOS with build_apk.sh, delegate to bash build_apk.sh docs build <target_dir>
    if (root / "build_apk.sh").is_file() and not sys.platform.startswith("win"):
        cmd = ["bash", "build_apk.sh", "docs", "build", str(target_dir)]
        try:
            proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=60)
            return jsonify({
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "target_dir": str(target_dir),
                "html_dir": str(target_dir / "_build" / "html"),
            })
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    # Cross-platform / Windows fallback
    try:
        ok, ret, stdout, stderr, tdir, ohtml = _build_sphinx_docs_py(target_dir)
        return jsonify({
            "ok": ok,
            "exit_code": ret,
            "stdout": stdout,
            "stderr": stderr,
            "target_dir": str(tdir),
            "html_dir": str(ohtml),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@docs_bp.post("/api/docs/clean")
def api_docs_clean():
    """Remove _build directory and cached doctrees for target docs project."""
    root = get_root()
    payload = request.get_json(silent=True) or {}
    custom_dir = payload.get("dir", "").strip()
    current_file = payload.get("current_file", "").strip()

    target_dir = detect_docs_project_dir(current_file=current_file, custom_dir=custom_dir, root=root)
    if not target_dir.is_dir():
        return jsonify({"ok": False, "error": f"Documentation directory '{target_dir}' does not exist"}), 404

    build_dir = target_dir / "_build"
    cleaned = False
    if build_dir.is_dir():
        try:
            shutil.rmtree(build_dir, ignore_errors=True)
            cleaned = True
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Failed to clean _build: {exc}"}), 500

    return jsonify({
        "ok": True,
        "target_dir": str(target_dir),
        "cleaned_dir": str(build_dir),
        "was_present": cleaned,
    })


def _kill_docs_server(target_dir: Optional[Path] = None, port: int = 8789):
    """Terminate only the tracked docs preview server subprocess started by Telua.

    Avoids running `fuser -k` / `taskkill` by port or `kill -9` on unverified PID files
    so unrelated user processes or Telua itself can never be killed.
    """
    global _DOCS_SERVER_PROC
    import telua_web
    proc = _DOCS_SERVER_PROC or getattr(telua_web, "_DOCS_SERVER_PROC", None)
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        except Exception:
            pass
        _DOCS_SERVER_PROC = None
        telua_web._DOCS_SERVER_PROC = None

    if target_dir is not None:
        pid_file = target_dir / ".telua_docs.pid"
        if pid_file.is_file():
            try:
                pid_file.unlink(missing_ok=True)
            except OSError:
                pass


@docs_bp.post("/api/docs/start")
def api_docs_start():
    """Launch Sphinx HTTP preview server (telua docs start) and open in browser."""
    import sys
    import time
    global _DOCS_SERVER_PROC, _DOCS_SERVER_DIR, _DOCS_SERVER_PORT
    import telua_web
    root = get_root()
    payload = request.get_json(silent=True) or {}
    custom_dir = payload.get("dir", "").strip()
    current_file = payload.get("current_file", "").strip()
    try:
        port = int(payload.get("port", 8789))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid port number."}), 400
    if not (1024 <= port <= 65535):
        return jsonify({"ok": False, "error": "Port must be between 1024 and 65535."}), 400
    clean_requested = bool(payload.get("clean", False))

    target_dir = detect_docs_project_dir(current_file=current_file, custom_dir=custom_dir, root=root)
    if not target_dir.is_dir():
        return jsonify({"ok": False, "error": f"Documentation directory '{target_dir}' does not exist"}), 404
    html_dir = target_dir / "_build" / "html"

    # If clean requested, wipe _build completely
    if clean_requested:
        build_dir = target_dir / "_build"
        if build_dir.is_dir():
            shutil.rmtree(build_dir, ignore_errors=True)

    # Always restart: terminate running server process or port occupier
    _kill_docs_server(target_dir=target_dir, port=port)

    # Always re-compile docs to ensure http://localhost:8789 serves 100% fresh content
    build_ok = True
    build_err_msg = ""
    if (root / "build_apk.sh").is_file() and not sys.platform.startswith("win"):
        try:
            proc = subprocess.run(
                ["bash", "build_apk.sh", "docs", "build", str(target_dir)],
                cwd=str(root), capture_output=True, text=True, errors="replace", timeout=60,
            )
            if proc.returncode != 0:
                build_ok = False
                raw_err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
                build_err_msg = re.sub(r"\x1b\[[0-9;]*m", "", raw_err)[-500:]
        except Exception as exc:
            build_ok = False
            build_err_msg = str(exc)
    else:
        try:
            ok, ret, stdout, stderr, _, _ = _build_sphinx_docs_py(target_dir)
            if not ok:
                build_ok = False
                build_err_msg = (stderr or stdout or f"exit code {ret}").strip()[-500:]
        except Exception as exc:
            build_ok = False
            build_err_msg = str(exc)

    if not build_ok:
        return jsonify({
            "ok": False,
            "error": build_err_msg or f"Sphinx build failed for '{target_dir}'",
            "target_dir": str(target_dir),
        }), 400

    if not html_dir.is_dir():
        html_dir.mkdir(parents=True, exist_ok=True)
        (html_dir / "index.html").write_text("<h1>Sphinx Docs Preview</h1><p>Ready to build.</p>", encoding="utf-8")

    url = f"http://localhost:{port}"

    try:
        server_script = (
            "import http.server, sys, os, mimetypes\n"
            "mimetypes.add_type('image/svg+xml', '.svg')\n"
            "port = int(sys.argv[1])\n"
            "directory = os.path.abspath(sys.argv[2])\n"
            "class NoCacheHandler(http.server.SimpleHTTPRequestHandler):\n"
            "    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, '.svg': 'image/svg+xml'}\n"
            "    def __init__(self, *args, **kwargs):\n"
            "        super().__init__(*args, directory=directory, **kwargs)\n"
            "    def end_headers(self):\n"
            "        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate, max-age=0')\n"
            "        self.send_header('Pragma', 'no-cache')\n"
            "        self.send_header('Expires', '0')\n"
            "        super().end_headers()\n"
            "    def send_head(self):\n"
            "        if 'If-Modified-Since' in self.headers:\n"
            "            del self.headers['If-Modified-Since']\n"
            "        if 'If-None-Match' in self.headers:\n"
            "            del self.headers['If-None-Match']\n"
            "        return super().send_head()\n"
            "server = http.server.ThreadingHTTPServer(('', port), NoCacheHandler)\n"
            "server.serve_forever()\n"
        )
        _DOCS_SERVER_PROC = subprocess.Popen(
            [sys.executable, "-c", server_script, str(port), str(html_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        telua_web._DOCS_SERVER_PROC = _DOCS_SERVER_PROC
        _DOCS_SERVER_DIR = str(html_dir)
        _DOCS_SERVER_PORT = port
    except Exception as exc:
        abort(500, description=f"Failed to start docs server: {exc}")

    cache_bust_url = f"{url}/?_t={int(time.time())}"
    open_browser(cache_bust_url)

    return jsonify({
        "ok": True,
        "url": url,
        "cache_bust_url": cache_bust_url,
        "port": port,
        "pid": _DOCS_SERVER_PROC.pid if _DOCS_SERVER_PROC else None,
        "target_dir": str(target_dir),
        "html_dir": str(html_dir),
    })
