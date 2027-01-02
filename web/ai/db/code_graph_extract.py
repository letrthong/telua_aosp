"""Python AST and scanner-backed brace-language extractors for Telua Code Graph."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, List, Tuple

from .code_graph_common import _CONTROL_KEYWORDS, _PRIMITIVE_TYPES
from .code_graph_scanner import mask_source, scan_declarations

_JAVA_CLASS_RE = re.compile(
    r"^\s*(?:public|private|protected|abstract|final|static|sealed|open|data|internal|\s)*"
    r"(class|interface|enum|@interface)\s+([A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\s*<[^>]*>)?(?:\s+extends\s+([A-Za-z0-9_.,\s<>]+?))?"
    r"(?:\s+implements\s+([A-Za-z0-9_.,\s<>]+?))?\s*\{"
)
_JAVA_METHOD_RE = re.compile(
    r"^\s*(?:public|private|protected|static|final|synchronized|abstract|native|override|suspend|inline|@Override\s+)*"
    r"(?:<[^>]+>\s+)?(?:[A-Za-z_][A-Za-z0-9_.<>\[\],\s?]*\s+)?"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*\(([^;{}]*)\)\s*(?:throws\s+[A-Za-z0-9_.,\s]+)?\{"
)
_KT_FUN_RE = re.compile(
    r"^\s*(?:public|private|protected|internal|override|suspend|inline|open|final|\s)*"
    r"fun\s+(?:<[^>]+>\s+)?(?:[A-Za-z_][A-Za-z0-9_.]*\.)?([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)"
)
_CPP_CLASS_RE = re.compile(
    r"^\s*(?:template\s*<[^>]*>\s*)?(class|struct)\s+(?:[A-Z0-9_]+\s+)*"
    r"([A-Za-z_][A-Za-z0-9_]*)(?:\s+final)?"
    r"(?:\s*:\s*([^{]+?))?\s*\{"
)
_CPP_FUNC_RE = re.compile(
    r"^\s*(?:virtual|static|inline|explicit|constexpr|\s)*"
    r"(?:[A-Za-z_][A-Za-z0-9_:*&<>\s]+\s+)?"
    r"(?:([A-Za-z_][A-Za-z0-9_]*)::)?([A-Za-z_~][A-Za-z0-9_]*)\s*\(([^;{}]*)\)\s*(?:const|override|noexcept|\s)*\{"
)
_CPP_DECL_RE = re.compile(
    r"^\s*(?:(?:virtual|static|inline|explicit|constexpr|friend)\s+)*"
    r"(?:(?:const\s+)?[A-Za-z_][A-Za-z0-9_:*&<>\s]*\s+)?"
    r"([A-Za-z_~][A-Za-z0-9_]*)\s*\(([^;{}]*)\)\s*"
    r"(?:(?:const|override|final|noexcept)\s*)*(?:=\s*(?:0|default|delete)\s*)?;\s*$"
)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^)]*)\)\s*\{"
)
_JAVA_DECL_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|abstract|static|default|final|native|synchronized)\s+)*"
    r"[A-Za-z_][A-Za-z0-9_.<>\[\],\s?]*\s+[A-Za-z_][A-Za-z0-9_]*\s*\([^;{}]*\)\s*"
    r"(?:throws\s+[A-Za-z0-9_.,\s]+)?;\s*$"
)
_JAVA_FIELD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|static|final|volatile|transient)\s+)*"
    r"([A-Za-z_][A-Za-z0-9_.]*)(?:\[\])*\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:=[^;]*)?;\s*$"
)
_KT_FIELD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|override|lateinit|const|open|final)\s+)*"
    r"(?:val|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z_][A-Za-z0-9_.]*)"
)
_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:\s*(?:\.|->)\s*[A-Za-z_][A-Za-z0-9_]*)?)\s*\(")
_CPP_FIELD_RE = re.compile(
    r"^\s*(?:(?:mutable|static|const|constexpr|extern|inline)\s+)*"
    r"([A-Za-z_][A-Za-z0-9_:<>,\s*&]+?)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*(?:=[^;]*)?;\s*$"
)
_CPP_WRAPPER_TYPE_RE = re.compile(r"<([^<>]+)>")
_IMPORT_RE = re.compile(r"^\s*(?:import|from|#include)\s+[\"<]?([A-Za-z0-9_./\\-]+)")

_STRING_LITERAL_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`')
_INLINE_COMMENT_RE = re.compile(r"//.*$|/\*.*?\*/")


def _strip_strings_and_comments(line: str) -> str:
    """Remove string literals and inline comments so text like `"skip init()"` never creates fake CALLS edges."""
    s = _STRING_LITERAL_RE.sub('""', str(line or ""))
    return _INLINE_COMMENT_RE.sub("", s)


def _extract_python_graph(
    rel_path: str, text: str
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    """Extract Python classes, functions/methods, imports, inheritance, and call edges via `ast`."""
    nodes: List[Tuple[str, str, str, str, int, int, str]] = []
    edges: List[Tuple[str, str, str, str, int]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return nodes, edges

    file_qname = rel_path
    nodes.append((Path(rel_path).stem, file_qname, "file", rel_path, 1, max(1, len(text.splitlines())), ""))

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                edges.append((file_qname, alias.name, "IMPORTS", rel_path, getattr(node, "lineno", 1)))
        elif isinstance(node, ast.ImportFrom) and node.module:
            edges.append((file_qname, node.module, "IMPORTS", rel_path, getattr(node, "lineno", 1)))

    def _visit_calls(fn_node: ast.AST, owner_qname: str) -> None:
        for sub in ast.walk(fn_node):
            if isinstance(sub, ast.Call):
                callee = ""
                if isinstance(sub.func, ast.Name):
                    callee = sub.func.id
                elif isinstance(sub.func, ast.Attribute):
                    if isinstance(sub.func.value, ast.Name) and sub.func.value.id not in ("self", "cls"):
                        callee = f"{sub.func.value.id}.{sub.func.attr}"
                    else:
                        callee = sub.func.attr
                if callee and callee.split(".")[-1] not in _CONTROL_KEYWORDS:
                    call_line = getattr(sub.func, "end_lineno", None) or getattr(sub, "lineno", 1)
                    edges.append((owner_qname, callee, "CALLS", rel_path, call_line))

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            cq = f"{rel_path}::{node.name}"
            nodes.append((
                node.name, cq, "class", rel_path, node.lineno,
                getattr(node, "end_lineno", node.lineno) or node.lineno,
                f"class {node.name}",
            ))
            for base in node.bases:
                bname = getattr(base, "id", None) or getattr(base, "attr", None)
                if bname:
                    edges.append((cq, bname, "EXTENDS", rel_path, node.lineno))
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    mq = f"{node.name}.{item.name}"
                    args = [a.arg for a in item.args.args if a.arg != "self"][:6]
                    nodes.append((
                        item.name, mq, "method", rel_path, item.lineno,
                        getattr(item, "end_lineno", item.lineno) or item.lineno,
                        f"{item.name}({', '.join(args)})",
                    ))
                    _visit_calls(item, mq)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fq = f"{Path(rel_path).stem}.{node.name}"
            args = [a.arg for a in node.args.args][:6]
            nodes.append((
                node.name, fq, "function", rel_path, node.lineno,
                getattr(node, "end_lineno", node.lineno) or node.lineno,
                f"{node.name}({', '.join(args)})",
            ))
            _visit_calls(node, fq)

    return nodes, edges


def extract_cpp_header_field_types(text: str) -> Dict[str, str]:
    """Extract C++ member field name -> core class type mappings from a paired .h/.hpp header."""
    out: Dict[str, str] = {}
    if not text:
        return out
    masked = mask_source(text, ".h")
    decls = scan_declarations(masked, ".h")
    class_stack: List[Tuple[str, int, int]] = []
    for decl in decls:
        while class_stack and decl.depth <= class_stack[-1][1]:
            class_stack.pop()
        ln_text = decl.text.strip()
        if not ln_text:
            continue
        stmt = f"{ln_text} {{" if decl.has_body else (f"{ln_text};" if decl.terminator == ";" else ln_text)
        if decl.has_body:
            m_ccls = _CPP_CLASS_RE.match(stmt)
            if m_ccls:
                class_stack.append((m_ccls.group(2), decl.depth, max(decl.line, decl.end_line)))
            continue
        if class_stack and not ln_text.startswith(("return ", "using ", "typedef ", "friend ")):
            m_cfld = _CPP_FIELD_RE.match(stmt)
            if m_cfld:
                raw_t, fname = m_cfld.group(1).strip(), m_cfld.group(2).strip()
                m_inner = _CPP_WRAPPER_TYPE_RE.search(raw_t)
                core_t = m_inner.group(1).split(",")[0].strip() if m_inner else raw_t
                core_t = re.sub(r"\b(?:const|volatile|struct|class)\b", "", core_t).strip().rstrip("*&").strip()
                ftype = core_t.split("::")[-1].strip()
                if ftype and ftype not in _PRIMITIVE_TYPES and ftype[0].isupper() and fname not in _CONTROL_KEYWORDS:
                    out[fname] = ftype
    return out


_INLINE_ANNOTATION_RE = re.compile(r"@(?!interface\b)[\w.]+(?:\s*\([^()]*\))?\s*")


def _strip_balanced_generics(stmt: str) -> str:
    """Remove balanced `<...>` generic arguments (including nested `Map<K, List<V>>`) before field regexes."""
    if "<" not in stmt:
        return stmt
    out: List[str] = []
    depth = 0
    for ch in stmt:
        if ch == "<":
            depth += 1
        elif ch == ">" and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _strip_annotations(stmt: str) -> str:
    """Drop annotations (`@Nullable`, `@GuardedBy("mLock")`) and nested generics before field matching."""
    return _strip_balanced_generics(_INLINE_ANNOTATION_RE.sub("", stmt))


def _match_java_or_kt_field(stmt: str, ext: str) -> Optional[Tuple[str, str]]:
    """Return `(short_type, field_name)` for a Java/Kotlin field or local variable declaration."""
    clean = _strip_annotations(stmt)
    if ext in (".kt", ".kts"):
        m_kt = _KT_FIELD_RE.match(clean)
        if m_kt:
            fname, raw_t = m_kt.group(1), m_kt.group(2)
            ftype = raw_t.split(".")[-1].strip()
            if ftype and ftype not in _PRIMITIVE_TYPES and ftype[0].isupper():
                return ftype, fname
    m_fld = _JAVA_FIELD_RE.match(clean)
    if m_fld:
        raw_t, fname = m_fld.group(1), m_fld.group(2)
        ftype = raw_t.split(".")[-1].strip()
        if ftype and ftype not in _PRIMITIVE_TYPES and ftype[0].isupper():
            return ftype, fname
    return None


def _collect_java_field_types(decls: list, ext: str = ".java") -> Dict[Tuple[str, ...], Dict[str, str]]:
    """Map each class scope (outer-to-inner names) to its field types, before calls are resolved."""
    scopes: Dict[Tuple[str, ...], Dict[str, str]] = {}
    stack: List[Tuple[str, int]] = []
    for decl in decls:
        while stack and decl.depth <= stack[-1][1]:
            stack.pop()
        text = decl.text.strip()
        if decl.has_body:
            m_cls = _JAVA_CLASS_RE.match(f"{text} {{")
            if m_cls:
                stack.append((m_cls.group(2), decl.depth))
            continue
        # Only direct class members: deeper declarations are method or block locals.
        if not stack or decl.depth != stack[-1][1] + 1:
            continue
        if ext not in (".kt", ".kts") and decl.terminator != ";":
            continue
        stmt = f"{text};" if decl.terminator == ";" else text
        matched = _match_java_or_kt_field(stmt, ext)
        if matched:
            ftype, fname = matched
            scopes.setdefault(tuple(name for name, _ in stack), {})[fname] = ftype
    return scopes


def _visible_field_types(
    scopes: Dict[Tuple[str, ...], Dict[str, str]], class_stack: List[Tuple[str, int, int]]
) -> Dict[str, str]:
    """Merge field types visible from the current class; inner classes shadow outer ones."""
    names = tuple(entry[0] for entry in class_stack)
    visible: Dict[str, str] = {}
    for size in range(1, len(names) + 1):
        visible.update(scopes.get(names[:size], {}))
    return visible


def _extract_brace_lang_graph(
    rel_path: str,
    text: str,
    ext: str,
    extra_field_types: Optional[Dict[str, str]] = None,
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    """Scanner-backed structural extractor for Java, Kotlin, AIDL, C/C++, and JS/TS.

    Uses `code_graph_scanner.mask_source` + `scan_declarations` so strings/comments
    are masked without shifting line numbers, multi-line declarations are joined,
    and every class/method/overload node gets its real closing `end_line`.
    """
    lines = text.splitlines()
    file_qname = rel_path
    nodes: List[Tuple[str, str, str, str, int, int, str]] = [
        (Path(rel_path).stem, file_qname, "file", rel_path, 1, max(1, len(lines)), "")
    ]
    edges: List[Tuple[str, str, str, str, int]] = []

    for idx, raw_ln in enumerate(lines, start=1):
        m_imp = _IMPORT_RE.match(raw_ln.strip())
        if m_imp:
            edges.append((file_qname, m_imp.group(1), "IMPORTS", rel_path, idx))

    class_stack: List[Tuple[str, int, int]] = []
    method_stack: List[Tuple[str, int, int, Dict[str, str]]] = []
    field_types: Dict[str, str] = dict(extra_field_types or {})

    def _parse_param_types(params_str: str) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for part in str(params_str or "").split(","):
            seg = part.strip()
            if not seg:
                continue
            seg = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", seg)
            seg = re.sub(r"\b(?:final|val|var|const|override|in|out)\b\s*", "", seg).strip()
            if ":" in seg:
                pname, _, ptype_raw = seg.partition(":")
                pname = pname.strip().split()[-1] if pname.strip() else ""
                ptype = ptype_raw.strip().split("<")[0].split("?")[0].split("=")[0].strip().split(".")[-1]
                if pname and ptype and ptype not in _PRIMITIVE_TYPES and ptype[0].isupper():
                    out[pname] = ptype
                continue
            toks = seg.split()
            if len(toks) >= 2:
                ptype = toks[-2].split("<")[0].rstrip("[]*&").split(".")[-1]
                pname = toks[-1].strip().lstrip("*&")
                if ptype and ptype not in _PRIMITIVE_TYPES and ptype[0].isupper():
                    out[pname] = ptype
        return out

    masked = mask_source(text, ext)
    decls = scan_declarations(masked, ext)
    scoped_fields = _collect_java_field_types(decls, ext=ext) if ext in (".java", ".kt", ".kts") else {}

    for decl in decls:
        while class_stack and decl.depth <= class_stack[-1][1]:
            class_stack.pop()
        while method_stack and decl.depth <= method_stack[-1][1]:
            method_stack.pop()

        ln_text = decl.text.strip()
        if not ln_text:
            continue
        stmt = f"{ln_text} {{" if decl.has_body else (f"{ln_text};" if decl.terminator == ";" else ln_text)
        idx = decl.line
        end_idx = max(decl.line, decl.end_line)

        if _IMPORT_RE.match(ln_text):
            continue

        # Class / interface / AIDL detection
        if decl.has_body and ext in (".java", ".kt", ".kts", ".aidl", ".ts", ".js", ".mjs"):
            m_cls = _JAVA_CLASS_RE.match(stmt)
            if m_cls:
                kind_kw, cname, ext_cls, impl_cls = m_cls.groups()
                kind = "interface" if "interface" in kind_kw else ("aidl" if ext == ".aidl" else "class")
                cq = f"{rel_path}::{cname}"
                nodes.append((cname, cq, kind, rel_path, idx, end_idx, f"{kind_kw} {cname}"))
                if ext_cls:
                    for p in ext_cls.split(","):
                        raw_p = p.strip().split("<")[0].strip()
                        if not raw_p:
                            continue
                        is_stub = raw_p.endswith(".Stub")
                        if is_stub:
                            parts_p = [x for x in raw_p.split(".") if x]
                            pn = ".".join(parts_p[-2:]) if len(parts_p) >= 2 else raw_p
                        else:
                            pn = raw_p.split(".")[-1]
                        if pn:
                            ekind = "AIDL_IMPL" if is_stub else "EXTENDS"
                            edges.append((cq, pn, ekind, rel_path, idx))
                if impl_cls:
                    for p in impl_cls.split(","):
                        raw_p = p.strip().split("<")[0].strip()
                        if not raw_p:
                            continue
                        is_stub = raw_p.endswith(".Stub")
                        if is_stub:
                            parts_p = [x for x in raw_p.split(".") if x]
                            pn = ".".join(parts_p[-2:]) if len(parts_p) >= 2 else raw_p
                        else:
                            pn = raw_p.split(".")[-1]
                        if pn:
                            ekind = "AIDL_IMPL" if is_stub else "IMPLEMENTS"
                            edges.append((cq, pn, ekind, rel_path, idx))
                class_stack.append((cname, decl.depth, end_idx))
                continue

        if decl.has_body and ext in (".cpp", ".cc", ".cxx", ".c", ".h", ".hpp"):
            m_ccls = _CPP_CLASS_RE.match(stmt)
            if m_ccls:
                kind_kw, cname, bases_raw = m_ccls.groups()
                cq = f"{rel_path}::{cname}"
                nodes.append((cname, cq, "class", rel_path, idx, end_idx, f"{kind_kw} {cname}"))
                if bases_raw:
                    for b in bases_raw.split(","):
                        b_clean = re.sub(r"\b(?:public|private|protected|virtual)\b", "", b).strip()
                        b_clean = b_clean.split("<")[0].strip()
                        pn = b_clean.split("::")[-1].strip() if b_clean else ""
                        if pn:
                            edges.append((cq, pn, "EXTENDS", rel_path, idx))
                class_stack.append((cname, decl.depth, end_idx))
                continue

        # Method / function detection
        matched_fn = None
        cls_override = ""
        if decl.has_body:
            if ext in (".java", ".aidl"):
                m_m = _JAVA_METHOD_RE.match(stmt)
                if m_m and m_m.group(1) not in _CONTROL_KEYWORDS:
                    matched_fn = (m_m.group(1), m_m.group(2).strip())
            elif ext in (".kt", ".kts"):
                m_k = _KT_FUN_RE.match(stmt)
                if m_k and m_k.group(1) not in _CONTROL_KEYWORDS:
                    matched_fn = (m_k.group(1), m_k.group(2).strip())
            elif ext in (".cpp", ".cc", ".cxx", ".c", ".h", ".hpp"):
                m_c = _CPP_FUNC_RE.match(stmt)
                if m_c and m_c.group(2) not in _CONTROL_KEYWORDS:
                    cls_override = m_c.group(1) or ""
                    matched_fn = (m_c.group(2), m_c.group(3).strip())
            elif ext in (".js", ".ts", ".mjs"):
                m_j = _JS_FUNC_RE.match(stmt)
                if m_j and m_j.group(1) not in _CONTROL_KEYWORDS:
                    matched_fn = (m_j.group(1), m_j.group(2).strip())
        elif ext in (".kt", ".kts"):
            m_k = _KT_FUN_RE.match(stmt)
            if m_k and m_k.group(1) not in _CONTROL_KEYWORDS:
                matched_fn = (m_k.group(1), m_k.group(2).strip())

        if matched_fn:
            fn_name, params = matched_fn
            owner = cls_override or (class_stack[-1][0] if class_stack else Path(rel_path).stem)
            mq = f"{owner}.{fn_name}"
            nodes.append((fn_name, mq, "method", rel_path, idx, end_idx, f"{fn_name}({params[:80]})"))
            ptypes = _parse_param_types(params)
            if decl.has_body:
                method_stack.append((mq, decl.depth, end_idx, ptypes))
            elif "=" in ln_text:
                raw_decl = masked[decl.start:decl.stop]
                eq_pos = raw_decl.find("=")
                if eq_pos >= 0:
                    visible_expr_fields = {**field_types, **_visible_field_types(scoped_fields, class_stack)}
                    for m_call in _CALL_RE.finditer(raw_decl, eq_pos + 1):
                        callee = re.sub(r"\s*\.\s*", ".", m_call.group(1))
                        if callee.split(".")[-1] not in _CONTROL_KEYWORDS:
                            if "." in callee:
                                recv, meth = callee.split(".", 1)
                                rtype = ptypes.get(recv) or visible_expr_fields.get(recv)
                                if rtype:
                                    callee = f"{rtype}.{meth}"
                            call_line = decl.line + raw_decl.count("\n", 0, m_call.end(1))
                            edges.append((mq, callee, "CALLS", rel_path, call_line))
            continue

        # Interface / abstract / C++ header method declarations ending with ';'
        if not decl.has_body and ext in (".java", ".aidl"):
            m_decl = _JAVA_DECL_RE.match(stmt)
            if m_decl and not ln_text.startswith(("return ", "throw ", "new ")):
                m_sig = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(([^;{}]*)\)", stmt)
                if m_sig and m_sig.group(1) not in _CONTROL_KEYWORDS:
                    fn_name = m_sig.group(1)
                    owner = class_stack[-1][0] if class_stack else Path(rel_path).stem
                    mq = f"{owner}.{fn_name}"
                    nodes.append((fn_name, mq, "method", rel_path, idx, end_idx, f"{fn_name}({m_sig.group(2).strip()[:80]})"))
                continue

        if not decl.has_body and ext in (".cpp", ".cc", ".cxx", ".c", ".h", ".hpp") and not method_stack:
            m_cdecl = _CPP_DECL_RE.match(stmt)
            if m_cdecl and not ln_text.startswith(("return ", "throw ", "new ")):
                fn_name = m_cdecl.group(1)
                if fn_name not in _CONTROL_KEYWORDS:
                    owner = class_stack[-1][0] if class_stack else Path(rel_path).stem
                    mq = f"{owner}.{fn_name}"
                    nodes.append((fn_name, mq, "method", rel_path, idx, end_idx, f"{fn_name}({m_cdecl.group(2).strip()[:80]})"))
                continue

        # Field type declarations inside a class (not inside a method)
        if not decl.has_body and ext in (".java", ".kt", ".kts") and class_stack and not method_stack:
            matched_fld = _match_java_or_kt_field(stmt, ext)
            if matched_fld:
                ftype, _fname = matched_fld
                edges.append((f"{rel_path}::{class_stack[-1][0]}", ftype, "USES_TYPE", rel_path, idx))

        if not decl.has_body and ext in (".cpp", ".cc", ".cxx", ".c", ".h", ".hpp") and class_stack and not method_stack:
            m_cfld = _CPP_FIELD_RE.match(stmt)
            if m_cfld and not ln_text.startswith(("return ", "using ", "typedef ", "friend ")):
                raw_t, fname = m_cfld.group(1).strip(), m_cfld.group(2).strip()
                # Unwrap smart pointers / containers like std::shared_ptr<vhal::VhalPropertyClient>
                m_inner = _CPP_WRAPPER_TYPE_RE.search(raw_t)
                core_t = m_inner.group(1).split(",")[0].strip() if m_inner else raw_t
                core_t = re.sub(r"\b(?:const|volatile|struct|class)\b", "", core_t).strip().rstrip("*&").strip()
                ftype = core_t.split("::")[-1].strip()
                if ftype and ftype not in _PRIMITIVE_TYPES and ftype[0].isupper() and fname not in _CONTROL_KEYWORDS:
                    field_types[fname] = ftype
                    edges.append((f"{rel_path}::{class_stack[-1][0]}", ftype, "USES_TYPE", rel_path, idx))

        # Local variable type declarations inside a method
        local_types = method_stack[-1][3] if method_stack else {}
        if not decl.has_body and ext in (".java", ".kt", ".kts") and method_stack:
            matched_loc = _match_java_or_kt_field(stmt, ext)
            if matched_loc:
                ltype, lname = matched_loc
                local_types[lname] = ltype

        # Call edges inside current method (or class/file) — scan masked raw slice to preserve exact call lines
        caller_q = (
            method_stack[-1][0]
            if method_stack
            else (f"{rel_path}::{class_stack[-1][0]}" if class_stack else file_qname)
        )
        raw_decl = masked[decl.start:decl.stop]
        visible_fields = {**field_types, **_visible_field_types(scoped_fields, class_stack)}
        for m_call in _CALL_RE.finditer(raw_decl):
            callee = re.sub(r"\s*(?:\.|->)\s*", ".", m_call.group(1))
            short = callee.split(".")[-1]
            if short not in _CONTROL_KEYWORDS:
                if "." in callee:
                    recv, meth = callee.split(".", 1)
                    rtype = local_types.get(recv) or visible_fields.get(recv)
                    if rtype:
                        callee = f"{rtype}.{meth}"
                call_line = decl.line + raw_decl.count("\n", 0, m_call.end(1))
                edges.append((caller_q, callee, "CALLS", rel_path, call_line))

    return nodes, edges


def extract_file_graph(
    rel_path: str,
    text: str,
    parser_mode: str = "",
    extra_field_types: Optional[Dict[str, str]] = None,
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    """Extract (nodes, edges) from a single source file.

    When configured parser mode is ``"tree_sitter"``, tries `code_graph_treesitter` first and
    falls back cleanly to the built-in Python AST / brace-language scanner if `tree-sitter`
    or that language's grammar is not installed.
    """
    mode = str(parser_mode or "").strip().lower()
    if not mode:
        try:
            from . import get_code_graph_parser_mode
            mode = get_code_graph_parser_mode()
        except Exception:
            mode = "ast"

    if mode == "tree_sitter":
        try:
            from .code_graph_treesitter import extract_file_graph_treesitter
            ts_res = extract_file_graph_treesitter(rel_path, text)
            if ts_res is not None:
                return ts_res
        except Exception:
            pass

    ext = Path(rel_path).suffix.lower()
    if ext == ".py":
        return _extract_python_graph(rel_path, text)
    return _extract_brace_lang_graph(rel_path, text, ext, extra_field_types=extra_field_types)
