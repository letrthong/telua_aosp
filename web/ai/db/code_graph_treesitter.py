"""Optional py-tree-sitter AST extractor for Telua Code Graph.

Supports `tree-sitter` (>= 0.22) with either:
  - individual grammar packages (`tree_sitter_java`, `tree_sitter_cpp`,
    `tree_sitter_kotlin`, `tree_sitter_python`, `tree_sitter_javascript`,
    `tree_sitter_typescript`), or
  - `tree_sitter_language_pack` (`get_language`).

If `tree-sitter` or a language's grammar is not installed, `extract_file_graph_treesitter`
returns `None` so `code_graph_extract.extract_file_graph` transparently falls back to
the built-in AST / scanner extractor.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .code_graph_common import _CONTROL_KEYWORDS, _PRIMITIVE_TYPES, _cg_logger

_EXT_TO_LANG = {
    ".java": "java",
    ".aidl": "java",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".c": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
}

_LANG_PACKAGES = {
    "java": ("tree_sitter_java", "language"),
    "cpp": ("tree_sitter_cpp", "language"),
    "kotlin": ("tree_sitter_kotlin", "language"),
    "python": ("tree_sitter_python", "language"),
    "javascript": ("tree_sitter_javascript", "language"),
    "typescript": ("tree_sitter_typescript", "language_typescript"),
}

_PARSER_CACHE: Dict[str, Any] = {}
_STATUS_CACHE: Optional[Dict[str, Any]] = None


def _load_ts_language(lang_name: str) -> Any:
    """Load a tree_sitter.Language for *lang_name*, or return None if unavailable."""
    try:
        import tree_sitter as ts
    except ImportError:
        return None

    try:
        import tree_sitter_language_pack as tslp
        lang = tslp.get_language(lang_name)
        if lang is not None:
            return lang
    except Exception:
        pass

    spec = _LANG_PACKAGES.get(lang_name)
    if not spec:
        return None
    pkg_name, fn_name = spec
    try:
        mod = importlib.import_module(pkg_name)
        fn = getattr(mod, fn_name, None) or getattr(mod, "language", None)
        if callable(fn):
            raw_lang = fn()
            if isinstance(raw_lang, ts.Language):
                return raw_lang
            return ts.Language(raw_lang)
    except Exception:
        return None
    return None


def _get_parser(lang_name: str) -> Any:
    if lang_name in _PARSER_CACHE:
        return _PARSER_CACHE[lang_name]
    try:
        import tree_sitter as ts
    except ImportError:
        _PARSER_CACHE[lang_name] = None
        return None

    lang = _load_ts_language(lang_name)
    if lang is None:
        _PARSER_CACHE[lang_name] = None
        return None

    try:
        parser = ts.Parser(lang)
    except TypeError:
        parser = ts.Parser()
        parser.set_language(lang)
    _PARSER_CACHE[lang_name] = parser
    return parser


def reset_treesitter_cache() -> None:
    """Clear cached availability & parsers (used in unit tests)."""
    global _STATUS_CACHE
    _PARSER_CACHE.clear()
    _STATUS_CACHE = None


def get_treesitter_status(force_refresh: bool = False) -> Dict[str, Any]:
    """Report whether `tree-sitter` and which language grammars are installed."""
    global _STATUS_CACHE
    if _STATUS_CACHE is not None and not force_refresh:
        return dict(_STATUS_CACHE)
    try:
        import tree_sitter  # noqa: F401
        has_core = True
    except ImportError:
        has_core = False

    available_langs: List[str] = []
    if has_core:
        for lname in ("java", "cpp", "kotlin", "python", "javascript", "typescript"):
            if _load_ts_language(lname) is not None:
                available_langs.append(lname)

    status = {
        "installed": has_core and len(available_langs) > 0,
        "core_installed": has_core,
        "languages": available_langs,
        "install_hint": "pip install tree-sitter tree-sitter-java tree-sitter-cpp tree-sitter-python",
    }
    _STATUS_CACHE = status
    return dict(status)


def _node_text(node: Any, src_bytes: bytes) -> str:
    return src_bytes[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _child_by_type(node: Any, *types: str) -> Any:
    for ch in getattr(node, "children", ()) or ():
        if ch.type in types:
            return ch
    return None


def _extract_java_ts(
    rel_path: str, src_bytes: bytes, root: Any
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    nodes: List[Tuple[str, str, str, str, int, int, str]] = []
    edges: List[Tuple[str, str, str, str, int]] = []
    file_qname = rel_path
    total_lines = max(1, src_bytes.count(b"\n") + 1)
    nodes.append((Path(rel_path).stem, file_qname, "file", rel_path, 1, total_lines, ""))
    # Pass 1: collect per-class field types so fields declared after methods (and same-named fields
    # in sibling classes) resolve accurately without leaking across class boundaries.
    scoped_fields: Dict[Tuple[str, ...], Dict[str, str]] = {}

    def _collect_fields(node: Any, cstack: List[str]) -> None:
        ntype = node.type
        if ntype in ("class_declaration", "interface_declaration", "enum_declaration", "record_declaration"):
            name_node = node.child_by_field_name("name") or _child_by_type(node, "identifier")
            cname = _node_text(name_node, src_bytes).strip() if name_node else ""
            if cname:
                cstack.append(cname)
                for ch in node.children:
                    _collect_fields(ch, cstack)
                cstack.pop()
                return
        if ntype == "field_declaration" and cstack:
            t_node = node.child_by_field_name("type")
            ftype = _node_text(t_node, src_bytes).split("<")[0].rstrip("[]").split(".")[-1].strip() if t_node else ""
            if ftype and ftype not in _PRIMITIVE_TYPES and ftype[0].isupper():
                scope_map = scoped_fields.setdefault(tuple(cstack), {})
                for ch in node.children:
                    if ch.type == "variable_declarator":
                        v_node = ch.child_by_field_name("name") or _child_by_type(ch, "identifier")
                        if v_node:
                            scope_map[_node_text(v_node, src_bytes).strip()] = ftype
            return
        if ntype in ("method_declaration", "constructor_declaration"):
            return
        for ch in node.children:
            _collect_fields(ch, cstack)

    def _visible_ts_fields(cstack: List[str]) -> Dict[str, str]:
        vis: Dict[str, str] = {}
        for sz in range(1, len(cstack) + 1):
            vis.update(scoped_fields.get(tuple(cstack[:sz]), {}))
        return vis

    _collect_fields(root, [])

    def _walk(node: Any, class_stack: List[str], method_q: str, local_types: Dict[str, str]) -> None:
        ntype = node.type
        ln = node.start_point[0] + 1
        end_ln = max(ln, node.end_point[0] + 1)

        if ntype == "import_declaration":
            txt = _node_text(node, src_bytes).replace("import", "").replace("static", "").strip().rstrip(";").strip()
            if txt:
                edges.append((file_qname, txt, "IMPORTS", rel_path, ln))
            return

        if ntype in ("class_declaration", "interface_declaration", "enum_declaration", "record_declaration"):
            name_node = node.child_by_field_name("name") or _child_by_type(node, "identifier")
            cname = _node_text(name_node, src_bytes).strip() if name_node else ""
            if cname:
                kind = "interface" if ntype == "interface_declaration" else "class"
                cq = f"{rel_path}::{cname}"
                nodes.append((cname, cq, kind, rel_path, ln, end_ln, f"{kind} {cname}"))
                sc = _child_by_type(node, "superclass")
                if sc:
                    raw_p = _node_text(sc, src_bytes).replace("extends", "").strip().split("<")[0].strip()
                    if raw_p:
                        is_stub = raw_p.endswith(".Stub")
                        parts_p = [x for x in raw_p.split(".") if x]
                        pn = ".".join(parts_p[-2:]) if (is_stub and len(parts_p) >= 2) else raw_p.split(".")[-1]
                        if pn:
                            edges.append((cq, pn, "AIDL_IMPL" if is_stub else "EXTENDS", rel_path, ln))
                ifaces = _child_by_type(node, "super_interfaces", "extends_interfaces")
                if ifaces:
                    raw_i = _node_text(ifaces, src_bytes).replace("implements", "").replace("extends", "").strip()
                    for p in raw_i.split(","):
                        rp = p.strip().split("<")[0].strip()
                        if not rp:
                            continue
                        is_stub = rp.endswith(".Stub")
                        parts_p = [x for x in rp.split(".") if x]
                        pn = ".".join(parts_p[-2:]) if (is_stub and len(parts_p) >= 2) else rp.split(".")[-1]
                        if pn:
                            edges.append((cq, pn, "AIDL_IMPL" if is_stub else "IMPLEMENTS", rel_path, ln))
                class_stack.append(cname)
                for ch in node.children:
                    _walk(ch, class_stack, "", {})
                class_stack.pop()
                return

        if ntype == "field_declaration" and class_stack and not method_q:
            t_node = node.child_by_field_name("type")
            ftype = _node_text(t_node, src_bytes).split("<")[0].rstrip("[]").split(".")[-1].strip() if t_node else ""
            if ftype and ftype not in _PRIMITIVE_TYPES and ftype[0].isupper():
                edges.append((f"{rel_path}::{class_stack[-1]}", ftype, "USES_TYPE", rel_path, ln))
            return

        if ntype in ("method_declaration", "constructor_declaration"):
            name_node = node.child_by_field_name("name") or _child_by_type(node, "identifier")
            params_node = node.child_by_field_name("parameters") or _child_by_type(node, "formal_parameters")
            fn_name = _node_text(name_node, src_bytes).strip() if name_node else ""
            params_txt = _node_text(params_node, src_bytes).strip("() ") if params_node else ""
            if fn_name and fn_name not in _CONTROL_KEYWORDS:
                owner = class_stack[-1] if class_stack else Path(rel_path).stem
                mq = f"{owner}.{fn_name}"
                nodes.append((fn_name, mq, "method", rel_path, ln, end_ln, f"{fn_name}({params_txt[:80]})"))
                ptypes: Dict[str, str] = {}
                if params_node:
                    for pch in params_node.children:
                        if pch.type in ("formal_parameter", "spread_parameter"):
                            pt = pch.child_by_field_name("type")
                            pn = pch.child_by_field_name("name")
                            if pt and pn:
                                tname = _node_text(pt, src_bytes).split("<")[0].rstrip("[]").split(".")[-1].strip()
                                if tname and tname not in _PRIMITIVE_TYPES and tname[0].isupper():
                                    ptypes[_node_text(pn, src_bytes).strip()] = tname
                for ch in node.children:
                    _walk(ch, class_stack, mq, ptypes)
                return

        if ntype == "local_variable_declaration" and method_q:
            t_node = node.child_by_field_name("type")
            ltype = _node_text(t_node, src_bytes).split("<")[0].rstrip("[]").split(".")[-1].strip() if t_node else ""
            if ltype and ltype not in _PRIMITIVE_TYPES and ltype[0].isupper():
                for ch in node.children:
                    if ch.type == "variable_declarator":
                        v_node = ch.child_by_field_name("name") or _child_by_type(ch, "identifier")
                        if v_node:
                            local_types[_node_text(v_node, src_bytes).strip()] = ltype

        if ntype == "method_invocation":
            name_node = node.child_by_field_name("name")
            obj_node = node.child_by_field_name("object")
            meth = _node_text(name_node, src_bytes).strip() if name_node else ""
            if meth and meth not in _CONTROL_KEYWORDS:
                call_ln = (name_node.end_point[0] + 1) if name_node else ln
                callee = meth
                if obj_node is not None and obj_node.type == "identifier":
                    recv = _node_text(obj_node, src_bytes).strip()
                    vis_fields = _visible_ts_fields(class_stack)
                    rtype = local_types.get(recv) or vis_fields.get(recv)
                    callee = f"{rtype}.{meth}" if rtype else f"{recv}.{meth}"
                caller = method_q or (f"{rel_path}::{class_stack[-1]}" if class_stack else file_qname)
                edges.append((caller, callee, "CALLS", rel_path, call_ln))

        for ch in node.children:
            _walk(ch, class_stack, method_q, local_types)

    _walk(root, [], "", {})
    return nodes, edges


def _extract_cpp_ts(
    rel_path: str, src_bytes: bytes, root: Any
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    nodes: List[Tuple[str, str, str, str, int, int, str]] = []
    edges: List[Tuple[str, str, str, str, int]] = []
    file_qname = rel_path
    total_lines = max(1, src_bytes.count(b"\n") + 1)
    nodes.append((Path(rel_path).stem, file_qname, "file", rel_path, 1, total_lines, ""))

    def _walk(node: Any, class_stack: List[str], method_q: str) -> None:
        ntype = node.type
        ln = node.start_point[0] + 1
        end_ln = max(ln, node.end_point[0] + 1)

        if ntype == "preproc_include":
            p_node = node.child_by_field_name("path")
            if p_node:
                inc = _node_text(p_node, src_bytes).strip().strip('"<>')
                if inc:
                    edges.append((file_qname, inc, "IMPORTS", rel_path, ln))
            return

        if ntype in ("class_specifier", "struct_specifier"):
            name_node = node.child_by_field_name("name") or _child_by_type(node, "type_identifier")
            body_node = node.child_by_field_name("body") or _child_by_type(node, "field_declaration_list")
            cname = _node_text(name_node, src_bytes).strip() if name_node else ""
            if cname and body_node is not None:
                cq = f"{rel_path}::{cname}"
                kind_kw = "struct" if ntype == "struct_specifier" else "class"
                nodes.append((cname, cq, "class", rel_path, ln, end_ln, f"{kind_kw} {cname}"))
                bc = _child_by_type(node, "base_class_clause")
                if bc:
                    for ch in bc.children:
                        if ch.type in ("type_identifier", "qualified_identifier"):
                            pn = _node_text(ch, src_bytes).split("::")[-1].strip()
                            if pn:
                                edges.append((cq, pn, "EXTENDS", rel_path, ln))
                class_stack.append(cname)
                for ch in body_node.children:
                    _walk(ch, class_stack, "")
                class_stack.pop()
                return

        if ntype == "function_definition":
            decl = node.child_by_field_name("declarator")
            raw_decl = _node_text(decl, src_bytes).strip() if decl else ""
            head = raw_decl.split("(", 1)[0].strip().lstrip("*&")
            params = raw_decl.split("(", 1)[1].rsplit(")", 1)[0].strip() if "(" in raw_decl else ""
            if "::" in head:
                cls_part, fn_name = head.rsplit("::", 1)
                owner = cls_part.split("::")[-1].strip()
            else:
                fn_name = head.strip()
                owner = class_stack[-1] if class_stack else Path(rel_path).stem
            fn_name = fn_name.strip()
            if fn_name and fn_name not in _CONTROL_KEYWORDS:
                mq = f"{owner}.{fn_name}"
                nodes.append((fn_name, mq, "method", rel_path, ln, end_ln, f"{fn_name}({params[:80]})"))
                body = node.child_by_field_name("body")
                if body is not None:
                    _walk(body, class_stack, mq)
                return

        if ntype == "call_expression":
            fn_node = node.child_by_field_name("function")
            if fn_node is not None:
                raw_fn = _node_text(fn_node, src_bytes).strip()
                short = raw_fn.split("->")[-1].split(".")[-1].split("::")[-1].strip()
                if short and short not in _CONTROL_KEYWORDS:
                    call_ln = fn_node.end_point[0] + 1
                    caller = method_q or (f"{rel_path}::{class_stack[-1]}" if class_stack else file_qname)
                    edges.append((caller, short, "CALLS", rel_path, call_ln))

        for ch in node.children:
            _walk(ch, class_stack, method_q)

    _walk(root, [], "")
    return nodes, edges


def extract_file_graph_treesitter(
    rel_path: str, text: str
) -> Optional[Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]]:
    """Extract (nodes, edges) using py-tree-sitter if available for *rel_path*'s language."""
    ext = Path(rel_path).suffix.lower()
    lang_name = _EXT_TO_LANG.get(ext)
    if not lang_name:
        return None
    parser = _get_parser(lang_name)
    if parser is None:
        return None
    try:
        src_bytes = text.encode("utf-8", errors="replace")
        tree = parser.parse(src_bytes)
        if tree is None or tree.root_node is None:
            return None
        if lang_name == "java":
            return _extract_java_ts(rel_path, src_bytes, tree.root_node)
        if lang_name == "cpp":
            return _extract_cpp_ts(rel_path, src_bytes, tree.root_node)
        return None
    except Exception as exc:
        _cg_logger().warning("[Telua CodeGraph] tree-sitter failed on %s (%s) — falling back to built-in", rel_path, exc)
        return None
