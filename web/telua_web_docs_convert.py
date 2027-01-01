"""RST <-> HTML two-way converter and PlantUML URL encoder for Telua Docs tab."""

import base64
import html as _html
import re
import sys
import textwrap
import urllib.parse
import zlib
from typing import Optional

try:
    from docutils.core import publish_parts
except ImportError:  # pragma: no cover
    publish_parts = None

try:
    from bs4 import BeautifulSoup, NavigableString, Tag
except ImportError:  # pragma: no cover
    BeautifulSoup = None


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


def _protect_rst_directives(rst_text: str) -> str:
    """Transform Sphinx-specific directives (like .. mermaid::, .. uml::, .. plantuml::, .. toctree::)
    into raw HTML blocks so docutils preserves them without throwing parse errors.
    Also neutralizes user-authored `.. raw:: html` blocks into `.. code-block:: html` to prevent XSS.
    """
    # Neutralize user-authored `.. raw:: html` (including indented or multi-format like `.. raw:: latex html`)
    # BEFORE inserting our own trusted widget blocks
    rst_text = re.sub(
        r'^([ \t]*\.\.\s+)raw::\s*[^\n]*\bhtml\b[^\n]*',
        r'\1code-block:: html',
        rst_text,
        flags=re.MULTILINE | re.IGNORECASE,
    )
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
    # (also handles a toctree at EOF with no trailing newline)
    toctree_pattern = re.compile(r'^\.\.\s+toctree::(.*?)(?:\n((?:[ \t]+.*(?:\n|$)|\n)*))', re.MULTILINE)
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


_SAFE_HTML_TAGS = {
    "p", "br", "hr", "div", "span", "section", "aside", "article", "main", "header", "footer",
    "h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "em", "i", "u", "s", "del", "ins",
    "sub", "sup", "small", "mark", "abbr", "cite", "code", "pre", "kbd", "samp", "var",
    "blockquote", "ul", "ol", "li", "dl", "dt", "dd",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "colgroup", "col", "caption",
    "figure", "figcaption", "a", "img", "button", "textarea", "input", "label",
}
_SAFE_HTML_ATTRS = {
    "class", "id", "title", "contenteditable", "spellcheck", "placeholder",
    "colspan", "rowspan", "scope", "width", "height", "loading", "alt",
    "type", "value", "name", "readonly", "disabled", "start",
    "data-mermaid", "data-plantuml", "data-toctree", "data-lang", "data-caption",
    "href", "src", "style",
}


def _is_safe_url(url: str) -> bool:
    u = str(url or "").strip()
    if not u:
        return True
    # Strip ASCII control characters / whitespace that browsers ignore inside schemes
    norm = re.sub(r"[\x00-\x20]+", "", u).lower()
    if norm.startswith(("#", "/", "./", "../", "http://", "https://", "mailto:")):
        return True
    # Relative path with no scheme colon (or colon only after '/')
    colon = norm.find(":")
    slash = norm.find("/")
    if colon == -1 or (slash != -1 and slash < colon):
        return True
    return False


def _sanitize_rendered_html(html_str: str) -> str:
    """Allow-list HTML sanitizer for rst_to_html output (closes all raw:: html / role / data: URI bypasses)."""
    if not html_str or BeautifulSoup is None:
        return html_str
    soup = BeautifulSoup(html_str, "html.parser")
    for tag in list(soup.find_all(True)):
        name = (tag.name or "").lower()
        if name not in _SAFE_HTML_TAGS:
            tag.decompose()
            continue
        for attr in list(tag.attrs.keys()):
            alow = attr.lower()
            if alow not in _SAFE_HTML_ATTRS or alow.startswith("on"):
                del tag.attrs[attr]
                continue
            val = tag.attrs.get(attr)
            if alow in ("href", "src"):
                sval = " ".join(val) if isinstance(val, list) else str(val or "")
                if not _is_safe_url(sval):
                    if alow == "href":
                        tag.attrs[attr] = "#"
                    else:
                        del tag.attrs[attr]
            elif alow == "style":
                sval = " ".join(val) if isinstance(val, list) else str(val or "")
                if re.search(r"url\s*\(|expression\s*\(|javascript:|vbscript:|behavior\s*:", sval, re.IGNORECASE):
                    del tag.attrs[attr]
    return str(soup)


def rst_to_html(rst_text: str) -> str:
    """Convert reStructuredText (RST) to HTML using docutils."""
    if not rst_text or not rst_text.strip():
        return "<p></p>"
    _pub = publish_parts
    for _mn in ("telua_web_docs", "web.telua_web_docs"):
        _m = sys.modules.get(_mn)
        if _m is not None and hasattr(_m, "publish_parts"):
            _pub = getattr(_m, "publish_parts")
            break
    if _pub is None:
        return f"<pre>{_html.escape(rst_text)}</pre>"

    try:
        protected_text = _protect_rst_directives(rst_text)
        settings = {
            "report_level": 5,      # suppress warnings/errors in output HTML
            "halt_level": 6,
            "raw_enabled": True,
            "file_insertion_enabled": False,
        }
        parts = _pub(source=protected_text, writer_name="html5", settings_overrides=settings)
        body = parts.get("html_body", "").strip()
        # Remove outermost <main ...> and </main> if present to let Quill edit smoothly
        body = re.sub(r"^<main[^>]*>\s*", "", body, flags=re.IGNORECASE)
        body = re.sub(r"\s*</main>$", "", body, flags=re.IGNORECASE)
        body = _sanitize_rendered_html(body)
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
    # Remove space before punctuation: , . ; ? ! ) ] (and ':' except before Sphinx roles like :ref:, :doc:)
    text = re.sub(r"\s+([,.;?!)\]])", r"\1", text)
    text = re.sub(r"\s+:(?![a-zA-Z_][a-zA-Z0-9_-]*:)", ":", text)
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
