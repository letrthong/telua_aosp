"""Per-shard SQLite Code Graph (Call / Dependency / Inheritance Graph) for Telua AI & Visual Code.

Runs incrementally after BM25s sync finishes (`sync_code_graph_after_bm25`) and
exposes `query_code_graph()` for both the AI Agent tool and Visual Code UI.

Storage layout (alongside `chroma.sqlite3` and `bm25s/`):
  <db_dir>/shards/<project>__<aosp_version>/code_graph.db
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

CODE_GRAPH_EXTENSIONS: Set[str] = {
    ".py",
    ".java",
    ".kt",
    ".kts",
    ".aidl",
    ".cpp",
    ".cc",
    ".cxx",
    ".c",
    ".h",
    ".hpp",
    ".js",
    ".ts",
    ".mjs",
}

_SKIP_DIR_NAMES: Set[str] = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "_build",
    "build",
    "dist",
    ".gradle",
    ".idea",
    "out",
}

_GRAPH_SYNC_LOCK = threading.Lock()
_GRAPH_SYNC_STATE: Dict[str, Any] = {"running": False, "last_run": "", "last_summary": {}}


def _cg_logger():
    """Return central rotating logger (`logs/telua_ai_debug.log`) for Code Graph."""
    try:
        from ..ai_log import get_logger as _get_ai_logger
        return _get_ai_logger("code_graph")
    except Exception:
        import logging
        return logging.getLogger("telua.ai.code_graph")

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
_CPP_FUNC_RE = re.compile(
    r"^\s*(?:virtual|static|inline|explicit|constexpr|\s)*"
    r"(?:[A-Za-z_][A-Za-z0-9_:*&<>\s]+\s+)?"
    r"(?:([A-Za-z_][A-Za-z0-9_]*)::)?([A-Za-z_~][A-Za-z0-9_]*)\s*\(([^;{}]*)\)\s*(?:const|override|noexcept|\s)*\{"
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
    r"([A-Za-z_][A-Za-z0-9_]*)(?:<[^>]*>)?(?:\[\])*\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:=[^;]*)?;\s*$"
)
_PRIMITIVE_TYPES = {
    "int", "long", "float", "double", "boolean", "byte", "short", "char", "void",
    "String", "Object", "List", "Map", "Set", "Optional", "Handler", "Context", "Intent",
    "var", "return", "throw", "package", "import",
}
_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\s*\(")
_IMPORT_RE = re.compile(r"^\s*(?:import|from|#include)\s+[\"<]?([A-Za-z0-9_./\\-]+)")

_CONTROL_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "synchronized", "return", "throw",
    "new", "sizeof", "typeof", "super", "this", "else", "try", "when", "assert",
    "print", "len", "range", "str", "int", "float", "bool", "list", "dict", "set",
}

_GENERIC_METHOD_NAMES = {
    "init", "start", "stop", "run", "release", "close", "reset", "clear",
    "build", "create", "update", "setup", "teardown", "dispose", "destroy",
    "oncreate", "ondestroy", "onresume", "onpause", "tostring", "equals",
    "hashcode", "getinstance", "log", "d", "i", "w", "e", "v",
}

_STRING_LITERAL_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`')
_INLINE_COMMENT_RE = re.compile(r"//.*$|/\*.*?\*/")


def _strip_strings_and_comments(line: str) -> str:
    """Remove string literals and inline comments so text like `"skip init()"` never creates fake CALLS edges."""
    s = _STRING_LITERAL_RE.sub('""', str(line or ""))
    return _INLINE_COMMENT_RE.sub("", s)


_SCHEMA_VERSION = 6


def _init_schema(conn: sqlite3.Connection) -> None:
    # Migrate legacy/outdated schema cleanly since code_graph.db is a derived cache
    cols = {row[1] for row in conn.execute("PRAGMA table_info(files)")}
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    if (cols and "source_id" not in cols) or (cols and ver < _SCHEMA_VERSION):
        conn.executescript(
            "DROP TABLE IF EXISTS edges; DROP TABLE IF EXISTS nodes; DROP TABLE IF EXISTS files;"
        )
    conn.executescript(
        f"""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        PRAGMA user_version={_SCHEMA_VERSION};
        CREATE TABLE IF NOT EXISTS files (
            source_id TEXT NOT NULL DEFAULT '',
            path      TEXT NOT NULL,
            mtime     REAL NOT NULL,
            size      INTEGER NOT NULL,
            sha256    TEXT NOT NULL,
            PRIMARY KEY (source_id, path)
        );
        CREATE TABLE IF NOT EXISTS nodes (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL DEFAULT '',
            name      TEXT NOT NULL,
            qname     TEXT NOT NULL,
            kind      TEXT NOT NULL,
            file      TEXT NOT NULL,
            line      INTEGER NOT NULL,
            end_line  INTEGER NOT NULL,
            sig       TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS edges (
            source_id TEXT NOT NULL DEFAULT '',
            src_id    INTEGER NOT NULL,
            dst_name  TEXT NOT NULL,
            kind      TEXT NOT NULL,
            file      TEXT NOT NULL,
            line      INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_nodes_name  ON nodes(name);
        CREATE INDEX IF NOT EXISTS idx_nodes_qname ON nodes(qname);
        CREATE INDEX IF NOT EXISTS idx_nodes_file  ON nodes(source_id, file);
        CREATE INDEX IF NOT EXISTS idx_edges_src   ON edges(src_id);
        CREATE INDEX IF NOT EXISTS idx_edges_dst   ON edges(dst_name);
        CREATE INDEX IF NOT EXISTS idx_edges_file  ON edges(source_id, file);
        """
    )


def _extract_python_graph(
    rel_path: str, text: str
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    """Extract Python classes, functions/methods, imports, inheritance, and call edges via `ast`."""
    nodes: List[Tuple[str, str, str, str, int, int, str]] = []
    # edge tuple uses caller qname: (src_qname, dst_name, kind, file, line)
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
                    edges.append((owner_qname, callee, "CALLS", rel_path, getattr(sub, "lineno", 1)))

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


def _extract_brace_lang_graph(
    rel_path: str, text: str, ext: str
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    """Scanner-backed structural extractor for Java, Kotlin, AIDL, C/C++, and JS/TS.

    Uses `code_graph_scanner.mask_source` + `scan_declarations` so strings/comments
    are masked without shifting line numbers, multi-line declarations are joined,
    and every class/method/overload node gets its real closing `end_line`.
    """
    from .code_graph_scanner import mask_source, scan_declarations

    lines = text.splitlines()
    file_qname = rel_path
    nodes: List[Tuple[str, str, str, str, int, int, str]] = [
        (Path(rel_path).stem, file_qname, "file", rel_path, 1, max(1, len(lines)), "")
    ]
    edges: List[Tuple[str, str, str, str, int]] = []

    # Read imports / C++ #include from the original source (mask_source blanks #directives).
    for idx, raw_ln in enumerate(lines, start=1):
        m_imp = _IMPORT_RE.match(raw_ln.strip())
        if m_imp:
            edges.append((file_qname, m_imp.group(1), "IMPORTS", rel_path, idx))

    # Scopes tracked by scanner block depth:
    # class_stack: [(class_name, decl_depth, end_line)]
    # method_stack: [(method_qname, decl_depth, end_line, local_types_dict)]
    class_stack: List[Tuple[str, int, int]] = []
    method_stack: List[Tuple[str, int, int, Dict[str, str]]] = []
    field_types: Dict[str, str] = {}

    def _parse_param_types(params_str: str) -> Dict[str, str]:
        """Extract parameter receiver types: e.g. `TrackInfo newTrack` or `val track: TrackInfo` -> {'newTrack': 'TrackInfo'}."""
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

        # Method / function detection (block declarations, or Kotlin expression-body `fun foo() = ...`)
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
                rhs = ln_text.split("=", 1)[1]
                for m_call in _CALL_RE.finditer(rhs):
                    callee = m_call.group(1)
                    if callee.split(".")[-1] not in _CONTROL_KEYWORDS:
                        if "." in callee:
                            recv, meth = callee.split(".", 1)
                            rtype = ptypes.get(recv) or field_types.get(recv)
                            if rtype:
                                callee = f"{rtype}.{meth}"
                        edges.append((mq, callee, "CALLS", rel_path, idx))
            continue

        # Interface / abstract method declarations ending with ';' (e.g. `boolean isVhalConnected();`)
        # are method definition nodes, NOT runtime CALLS edges.
        if not decl.has_body and ext in (".java", ".aidl", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp"):
            m_decl = _JAVA_DECL_RE.match(stmt)
            if m_decl and not ln_text.startswith(("return ", "throw ", "new ")):
                m_sig = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(([^;{}]*)\)", stmt)
                if m_sig and m_sig.group(1) not in _CONTROL_KEYWORDS:
                    fn_name = m_sig.group(1)
                    owner = class_stack[-1][0] if class_stack else Path(rel_path).stem
                    mq = f"{owner}.{fn_name}"
                    nodes.append((fn_name, mq, "method", rel_path, idx, end_idx, f"{fn_name}({m_sig.group(2).strip()[:80]})"))
                continue

        # Field type declarations inside a class (not inside a method):
        # e.g. `private final VehicleServiceLocator mServiceLocator;` -> USES_TYPE edge + receiver type map
        if not decl.has_body and ext in (".java", ".kt", ".kts") and class_stack and not method_stack:
            m_fld = _JAVA_FIELD_RE.match(stmt)
            if m_fld:
                ftype, fname = m_fld.group(1), m_fld.group(2)
                if ftype not in _PRIMITIVE_TYPES and ftype[0].isupper():
                    field_types[fname] = ftype
                    edges.append((f"{rel_path}::{class_stack[-1][0]}", ftype, "USES_TYPE", rel_path, idx))

        # Local variable type declarations inside a method (e.g. `TrackInfo snapshot = mCurrentTrack;`)
        local_types = method_stack[-1][3] if method_stack else {}
        if not decl.has_body and ext in (".java", ".kt", ".kts") and method_stack:
            m_loc = _JAVA_FIELD_RE.match(stmt)
            if m_loc:
                ltype, lname = m_loc.group(1), m_loc.group(2)
                if ltype not in _PRIMITIVE_TYPES and ltype[0].isupper():
                    local_types[lname] = ltype

        # Call edges inside current method (or class/file) — text is already string/comment-masked
        caller_q = (
            method_stack[-1][0]
            if method_stack
            else (f"{rel_path}::{class_stack[-1][0]}" if class_stack else file_qname)
        )
        for m_call in _CALL_RE.finditer(ln_text):
            callee = m_call.group(1)
            short = callee.split(".")[-1]
            if short not in _CONTROL_KEYWORDS:
                if "." in callee:
                    recv, meth = callee.split(".", 1)
                    rtype = local_types.get(recv) or field_types.get(recv)
                    if rtype:
                        callee = f"{rtype}.{meth}"
                edges.append((caller_q, callee, "CALLS", rel_path, idx))

    return nodes, edges


def extract_file_graph(
    rel_path: str, text: str
) -> Tuple[List[Tuple[str, str, str, str, int, int, str]], List[Tuple[str, str, str, str, int]]]:
    ext = Path(rel_path).suffix.lower()
    if ext == ".py":
        return _extract_python_graph(rel_path, text)
    return _extract_brace_lang_graph(rel_path, text, ext)


def _iter_code_files(root_dir: Path, max_files: int = 15000) -> Iterable[Tuple[str, Path, float, int]]:
    count = 0
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES and not d.startswith("."))
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() not in CODE_GRAPH_EXTENSIONS:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_size > 1_500_000:
                continue
            rel = p.relative_to(root_dir).as_posix()
            yield rel, p, float(st.st_mtime), int(st.st_size)
            count += 1
            if count >= max_files:
                return


def index_directory_to_code_graph(
    root_dir: Path,
    db_path: Path,
    *,
    source_id: str = "",
    max_files: int = 15000,
    batch_size: int = 250,
) -> Dict[str, Any]:
    """Incrementally scan `root_dir` and update SQLite `db_path` (scoped by `source_id`)."""
    t0 = time.monotonic()
    root = Path(root_dir)
    if not root.is_dir():
        return {"ok": False, "error": f"Directory not found: {root}", "indexed": 0, "skipped": 0, "deleted": 0}

    sid = str(source_id or "")
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        _init_schema(conn)
        existing_files: Dict[str, Tuple[float, int, str]] = {
            row[0]: (row[1], row[2], row[3])
            for row in conn.execute("SELECT path, mtime, size, sha256 FROM files WHERE source_id=?", (sid,))
        }

        seen_paths: Set[str] = set()
        indexed = 0
        skipped = 0
        pending_ops = 0
        truncated = False
        scan_count = 0

        for rel, full_p, mtime, size in _iter_code_files(root, max_files=max_files + 1):
            scan_count += 1
            if scan_count > max_files:
                truncated = True
                _cg_logger().warning(
                    "[Telua CodeGraph] File limit reached (%d files) in %s — remaining files were skipped.",
                    max_files,
                    root,
                )
                break
            seen_paths.add(rel)
            prev = existing_files.get(rel)
            if prev and abs(prev[0] - mtime) < 1e-6 and prev[1] == size:
                skipped += 1
                continue

            try:
                raw_bytes = full_p.read_bytes()
            except OSError:
                continue
            sha = hashlib.sha256(raw_bytes).hexdigest()
            if prev and prev[2] == sha:
                conn.execute("UPDATE files SET mtime=?, size=? WHERE source_id=? AND path=?", (mtime, size, sid, rel))
                skipped += 1
                pending_ops += 1
                if pending_ops >= batch_size:
                    conn.commit()
                    pending_ops = 0
                continue

            text = raw_bytes.decode("utf-8", errors="replace")
            try:
                nodes, edges = extract_file_graph(rel, text)
            except Exception as parse_exc:
                _cg_logger().error("[Telua CodeGraph] PARSE_ERROR file=%s err=%s", rel, parse_exc, exc_info=True)
                continue

            # Remove stale nodes/edges for this file within this source_id
            conn.execute("DELETE FROM edges WHERE source_id=? AND file=?", (sid, rel))
            conn.execute("DELETE FROM nodes WHERE source_id=? AND file=?", (sid, rel))

            # Overloads share a qname, so keep every (line, end_line, id) per qname.
            qname_to_spans: Dict[str, List[Tuple[int, int, int]]] = {}
            fallback_id = 0
            cur = conn.cursor()
            for name, qname, kind, fpath, ln, end_ln, sig in nodes:
                cur.execute(
                    "INSERT INTO nodes (source_id, name, qname, kind, file, line, end_line, sig) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (sid, name, qname, kind, fpath, ln, end_ln, sig),
                )
                node_id = int(cur.lastrowid)
                fallback_id = fallback_id or node_id
                qname_to_spans.setdefault(qname, []).append((ln, end_ln, node_id))

            edge_rows: List[Tuple[str, int, str, str, str, int]] = []
            for src_qname, dst_name, ekind, fpath, ln in edges:
                spans = qname_to_spans.get(src_qname, [])
                # Prefer the innermost (latest starting) overload that contains the call line.
                containing = [s for s in spans if s[0] <= ln <= s[1]]
                if containing:
                    src_id = max(containing)[2]
                else:
                    src_id = spans[-1][2] if spans else fallback_id
                if src_id:
                    edge_rows.append((sid, src_id, dst_name, ekind, fpath, ln))
            if edge_rows:
                conn.executemany(
                    "INSERT INTO edges (source_id, src_id, dst_name, kind, file, line) VALUES (?, ?, ?, ?, ?, ?)",
                    edge_rows,
                )

            conn.execute(
                "INSERT OR REPLACE INTO files (source_id, path, mtime, size, sha256) VALUES (?, ?, ?, ?, ?)",
                (sid, rel, mtime, size, sha),
            )
            indexed += 1
            pending_ops += 1
            if pending_ops >= batch_size:
                conn.commit()
                pending_ops = 0

        # Delete removed files only within this source_id
        removed = [p for p in existing_files.keys() if p not in seen_paths]
        if removed:
            for rpath in removed:
                conn.execute("DELETE FROM edges WHERE source_id=? AND file=?", (sid, rpath))
                conn.execute("DELETE FROM nodes WHERE source_id=? AND file=?", (sid, rpath))
                conn.execute("DELETE FROM files WHERE source_id=? AND path=?", (sid, rpath))

        conn.commit()
        tot_nodes = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        tot_edges = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        tot_files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        res_out: Dict[str, Any] = {
            "ok": True,
            "db_path": str(db_path),
            "indexed": indexed,
            "skipped": skipped,
            "deleted": len(removed),
            "files": tot_files,
            "nodes": tot_nodes,
            "edges": tot_edges,
            "truncated": truncated,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
        if truncated:
            res_out["warning"] = (
                f"Code Graph hit max_files limit ({max_files}) in '{root}'; remaining files were skipped."
            )
        return res_out
    except Exception as exc:
        _cg_logger().error("[Telua CodeGraph] INDEX_ERROR db=%s err=%s", db_path, exc, exc_info=True)
        return {
            "ok": False,
            "db_path": str(db_path),
            "error": f"{type(exc).__name__}: {exc}",
            "indexed": 0,
            "skipped": 0,
            "deleted": 0,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
    finally:
        conn.close()


def _resolve_shard_dbs(
    base_dir: Optional[Path] = None,
    project: str = "",
    aosp_version: str = "",
) -> List[Tuple[str, Path]]:
    """Find existing `code_graph.db` files across shards (optionally filtered by project/version)."""
    if base_dir is None:
        from . import get_vector_db
        vdb = get_vector_db()
        base_dir = Path(getattr(vdb, "base_dir", Path("ai_agent/vectordb")))

    shards_root = Path(base_dir) / "shards"
    if not shards_root.is_dir():
        return []

    proj_f = str(project or "").strip().lower()
    ver_f = str(aosp_version or "").strip().lower()
    out: List[Tuple[str, Path]] = []
    for sd in sorted(shards_root.iterdir()):
        if not sd.is_dir():
            continue
        key = sd.name
        if key.startswith("ws__"):
            # Legacy Visual-Code ad-hoc shard (superseded by Sync DB shards)
            continue
        if proj_f and not key.lower().startswith(f"{proj_f}__"):
            continue
        if ver_f and not key.lower().endswith(f"__{ver_f}"):
            continue
        dbp = sd / "code_graph.db"
        if dbp.is_file():
            out.append((key, dbp))
    return out


def query_code_graph(
    symbol: str,
    *,
    direction: str = "both",
    depth: int = 2,
    project: str = "",
    aosp_version: str = "",
    file_hint: str = "",
    limit: int = 35,
    base_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Query definitions, callers, callees, and inheritance/AIDL edges for `symbol`."""
    sym = str(symbol or "").strip()
    if not sym:
        return {"ok": False, "error": "symbol is required."}

    dir_mode = str(direction or "both").strip().lower()
    if dir_mode not in ("callers", "callees", "both"):
        dir_mode = "both"
    max_depth = max(1, min(3, int(depth or 2)))
    cap = max(5, min(100, int(limit or 35)))
    short_sym = sym.split(".")[-1].split("::")[-1]
    is_qualified = ("." in sym) or ("::" in sym)
    fhint = str(file_hint or "").strip().replace("\\", "/")

    dbs: List[Tuple[str, Path]]
    if db_path is not None:
        dbs = [("custom", Path(db_path))] if Path(db_path).is_file() else []
    else:
        dbs = _resolve_shard_dbs(base_dir=base_dir, project=project, aosp_version=aosp_version)
        # If an explicit aosp_version was requested and no exact shard matched, check the
        # project's `__shared` shard (cross-version docs/skills), but NEVER silently search
        # unrelated AOSP versions!
        if not dbs and aosp_version and project:
            dbs = _resolve_shard_dbs(base_dir=base_dir, project=project, aosp_version="shared")
        elif not dbs and not aosp_version and project:
            dbs = _resolve_shard_dbs(base_dir=base_dir, project=project)

    if not dbs:
        return {
            "ok": True,
            "symbol": sym,
            "definitions": [],
            "callers": [],
            "callees": [],
            "impls": [],
            "shards_searched": [],
            "markdown": (
                f"No `code_graph.db` found yet for symbol `{sym}`. "
                "Run VectorDB/BM25 sync or click `⚡ Index Graph` first."
            ),
        }

    definitions: List[Dict[str, Any]] = []
    callers: List[Dict[str, Any]] = []
    callees: List[Dict[str, Any]] = []
    impls: List[Dict[str, Any]] = []
    type_usages: List[Dict[str, Any]] = []

    seen_def: Set[Tuple[str, int, str]] = set()
    seen_caller: Set[Tuple[str, int, str]] = set()
    seen_callee: Set[Tuple[str, int, str]] = set()
    seen_impl: Set[Tuple[str, int, str]] = set()

    # Map source_id -> source root dir so results carry `abs_path` for Visual Code jump-to-line
    src_dir_map: Dict[str, Path] = {}
    try:
        from ..telua_mcp_skill import get_all_configured_sources
        for s in get_all_configured_sources():
            sid_k = str(s.get("id") or s.get("uuid") or "")
            sdir_v = str(s.get("dir") or "")
            if sid_k and sdir_v:
                src_dir_map[sid_k] = Path(sdir_v)
    except Exception as exc:
        _cg_logger().debug("src_dir_map unavailable in query_code_graph: %s", exc, exc_info=True)

    def _abs_for(sid_val: str, rel_f: str) -> str:
        if not rel_f:
            return ""
        base_s = src_dir_map.get(str(sid_val or ""))
        if base_s:
            cand = base_s / rel_f
            if cand.is_file():
                return cand.resolve().as_posix()
        for cand_base in src_dir_map.values():
            cand = cand_base / rel_f
            if cand.is_file():
                return cand.resolve().as_posix()
        return ""

    shard_warnings: List[str] = []
    for shard_key, dbp in dbs:
        conn = None
        try:
            conn = sqlite3.connect(str(dbp), timeout=10.0)
            conn.row_factory = sqlite3.Row
            # 1. Definitions
            file_clause = " AND file LIKE ?" if fhint else ""
            file_params: Tuple[Any, ...] = (f"%{fhint}%",) if fhint else ()
            if is_qualified:
                rows = conn.execute(
                    "SELECT id, source_id, name, qname, kind, file, line, end_line, sig FROM nodes "
                    f"WHERE (qname = ? OR qname LIKE ? OR qname LIKE ?){file_clause} LIMIT ?",
                    (sym, f"%.{sym}", f"%::{sym}", *file_params, cap),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, source_id, name, qname, kind, file, line, end_line, sig FROM nodes "
                    f"WHERE (name = ? OR qname = ? OR qname LIKE ?){file_clause} LIMIT ?",
                    (short_sym, sym, f"%.{short_sym}", *file_params, cap),
                ).fetchall()
            matched_ids: List[int] = []
            matched_files: List[str] = []
            class_names: List[str] = []
            for r in rows:
                matched_ids.append(int(r["id"]))
                if r["file"] and str(r["file"]) not in matched_files:
                    matched_files.append(str(r["file"]))
                if r["kind"] in ("class", "interface", "aidl") and r["name"]:
                    class_names.append(str(r["name"]))
                abs_p = _abs_for(r["source_id"], r["file"])
                dk = (abs_p or r["file"], int(r["line"]), r["qname"])
                if dk not in seen_def:
                    seen_def.add(dk)
                    definitions.append({
                        "shard": shard_key,
                        "name": r["name"],
                        "qname": r["qname"],
                        "kind": r["kind"],
                        "file": r["file"],
                        "abs_path": abs_p,
                        "line": int(r["line"]),
                        "sig": r["sig"],
                    })

            # Roll up member methods when querying a class/interface/aidl so callers & callees link across classes
            member_targets: List[Tuple[str, str]] = []
            for cname in list(dict.fromkeys(class_names))[:5]:
                m_rows = conn.execute(
                    f"SELECT id, qname, file FROM nodes WHERE kind IN ('method', 'function') AND qname LIKE ?{file_clause} LIMIT 30",
                    (f"{cname}.%", *file_params),
                ).fetchall()
                for mr in m_rows:
                    mid = int(mr["id"])
                    if mid not in matched_ids:
                        matched_ids.append(mid)
                    if mr["qname"]:
                        member_targets.append((str(mr["qname"]), str(mr["file"] or "")))

            # 2. Callers (edges whose dst_name matches short_sym, Class.short_sym, or scoped member methods)
            # Track qualified caller (`Class.method`, file) at ALL hops so generic names like `init` do NOT fan out
            # into unrelated templates.
            if dir_mode in ("callers", "both"):
                # Each frontier item: (target_qname_or_sym, target_file_or_empty)
                frontier: List[Tuple[str, str]] = []
                if is_qualified:
                    if matched_files:
                        for mf in matched_files[:5]:
                            frontier.append((sym, mf))
                    else:
                        frontier.append((sym, fhint))
                else:
                    if matched_files:
                        for mf in matched_files[:5]:
                            frontier.append((sym, mf))
                    else:
                        frontier.append((sym, fhint))
                for mq, mfile in member_targets[:15]:
                    if not any(f[0] == mq and f[1] == mfile for f in frontier):
                        frontier.append((mq, mfile))
                visited_targets: Set[Tuple[str, str]] = set()
                for hop in range(1, max_depth + 1):
                    next_frontier: List[Tuple[str, str]] = []
                    for tgt, tgt_file in frontier:
                        fkey = (tgt, tgt_file)
                        if fkey in visited_targets:
                            continue
                        visited_targets.add(fkey)
                        tgt_short = tgt.split(".")[-1]
                        c_rows = conn.execute(
                            "SELECT e.source_id, e.kind, e.file, e.line, e.dst_name, n.name AS caller_name, "
                            "n.qname AS caller_qname, n.kind AS caller_kind "
                            "FROM edges e LEFT JOIN nodes n ON e.src_id = n.id "
                            "WHERE e.kind = 'CALLS' AND (e.dst_name = ? OR e.dst_name = ? OR e.dst_name LIKE ? OR e.dst_name LIKE ?) LIMIT ?",
                            (tgt, tgt_short, f"%.{tgt_short}", f"{tgt}.%", cap),
                        ).fetchall()
                        for cr in c_rows:
                            dst_val = str(cr["dst_name"] or "")
                            if "." in tgt:
                                owner_cls = tgt.split(".", 1)[0]
                                # Reject calls explicitly qualified on a DIFFERENT class (e.g. `B.init` when querying `A.init`)
                                if "." in dst_val:
                                    dst_owner = dst_val.split(".", 1)[0]
                                    if dst_owner and dst_owner[0].isupper() and dst_owner != owner_cls and not dst_val.endswith(f".{tgt}"):
                                        continue
                                same_file = bool(tgt_file) and (cr["file"] == tgt_file or (fhint and fhint in str(cr["file"] or "")))
                                qual_match = dst_val.startswith(f"{owner_cls}.") or dst_val.endswith(f".{tgt}")
                                if not (same_file or qual_match):
                                    if tgt_short.lower() in _GENERIC_METHOD_NAMES:
                                        continue
                                    own_def = conn.execute(
                                        "SELECT 1 FROM nodes WHERE file = ? AND name = ? AND kind IN ('method','function','interface','class') LIMIT 1",
                                        (cr["file"], tgt_short),
                                    ).fetchone()
                                    if own_def:
                                        continue
                            elif fhint and fhint not in str(cr["file"] or "") and dst_val == tgt_short:
                                # When caller explicitly passed file_hint for an unqualified generic name,
                                # skip unrelated files defining their own method with the same name.
                                if tgt_short.lower() in _GENERIC_METHOD_NAMES:
                                    continue

                            cname = cr["caller_name"] or cr["file"]
                            cq = cr["caller_qname"] or cr["file"]
                            abs_p = _abs_for(cr["source_id"], cr["file"])
                            ck = (abs_p or cr["file"], int(cr["line"]), cq)
                            if ck not in seen_caller:
                                seen_caller.add(ck)
                                callers.append({
                                    "shard": shard_key,
                                    "hop": hop,
                                    "caller": cq,
                                    "callee": cr["dst_name"],
                                    "file": cr["file"],
                                    "abs_path": abs_p,
                                    "line": int(cr["line"]),
                                })
                                next_key = (cq, cr["file"])
                                if cq and next_key not in visited_targets:
                                    next_frontier.append(next_key)
                    if not next_frontier or len(callers) >= cap:
                        break
                    frontier = next_frontier[:15]

            # 3. Callees (edges originating from matched node IDs)
            if dir_mode in ("callees", "both") and matched_ids:
                frontier_ids = matched_ids[:30]
                visited_ids: Set[int] = set()
                for hop in range(1, max_depth + 1):
                    next_ids: List[int] = []
                    for sid in frontier_ids:
                        if sid in visited_ids:
                            continue
                        visited_ids.add(sid)
                        e_rows = conn.execute(
                            "SELECT e.source_id, e.dst_name, e.kind, e.file, e.line, src.qname AS src_qname "
                            "FROM edges e JOIN nodes src ON e.src_id = src.id "
                            "WHERE e.src_id = ? AND e.kind = 'CALLS' LIMIT ?",
                            (sid, cap),
                        ).fetchall()
                        for er in e_rows:
                            abs_p = _abs_for(er["source_id"], er["file"])
                            ek = (abs_p or er["file"], int(er["line"]), f"{er['src_qname']}->{er['dst_name']}")
                            if ek not in seen_callee:
                                seen_callee.add(ek)
                                callees.append({
                                    "shard": shard_key,
                                    "hop": hop,
                                    "caller": er["src_qname"],
                                    "callee": er["dst_name"],
                                    "file": er["file"],
                                    "abs_path": abs_p,
                                    "line": int(er["line"]),
                                })
                                dst_short = er["dst_name"].split(".")[-1]
                                if hop < max_depth:
                                    d_nodes = conn.execute(
                                        "SELECT id FROM nodes WHERE name = ? LIMIT 5", (dst_short,)
                                    ).fetchall()
                                    next_ids.extend(int(dn["id"]) for dn in d_nodes)
                    if not next_ids or len(callees) >= cap:
                        break
                    frontier_ids = next_ids[:15]

            # 4. Extends / Implements / AIDL_IMPL / USES_TYPE (field dependencies)
            i_rows = conn.execute(
                "SELECT e.source_id, e.kind, e.dst_name, e.file, e.line, n.name AS sub_name, n.qname AS sub_qname "
                "FROM edges e LEFT JOIN nodes n ON e.src_id = n.id "
                "WHERE e.kind IN ('EXTENDS', 'IMPLEMENTS', 'AIDL_IMPL', 'USES_TYPE') "
                "AND (e.dst_name = ? OR e.dst_name LIKE ? OR n.name = ?) LIMIT ?",
                (short_sym, f"{short_sym}%", short_sym, cap),
            ).fetchall()
            for ir in i_rows:
                abs_p = _abs_for(ir["source_id"], ir["file"])
                ik = (abs_p or ir["file"], int(ir["line"]), f"{ir['sub_name']}->{ir['dst_name']}")
                if ik not in seen_impl:
                    seen_impl.add(ik)
                    entry = {
                        "shard": shard_key,
                        "kind": ir["kind"],
                        "sub": ir["sub_name"] or ir["file"],
                        "base": ir["dst_name"],
                        "file": ir["file"],
                        "abs_path": abs_p,
                        "line": int(ir["line"]),
                    }
                    if ir["kind"] == "USES_TYPE":
                        type_usages.append(entry)
                    else:
                        impls.append(entry)
        except Exception as exc:
            _cg_logger().error("[Telua CodeGraph] QUERY_ERROR shard=%s sym=%s err=%s", shard_key, sym, exc, exc_info=True)
            shard_warnings.append(f"{shard_key}: {exc}")
        finally:
            if conn is not None:
                conn.close()

    if not (definitions or callers or callees or impls) and len(short_sym) >= 2:
        # Fallback: case-insensitive partial symbol match (e.g. "audio" -> CarAudioService, onAudioFocusChange)
        like_pat = f"%{short_sym}%"
        for shard_key, dbp in dbs:
            conn = sqlite3.connect(str(dbp), timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                f_rows = conn.execute(
                    "SELECT source_id, name, qname, kind, file, line, sig FROM nodes "
                    "WHERE kind != 'file' AND (name LIKE ? OR qname LIKE ?) "
                    "ORDER BY CASE WHEN kind IN ('class','interface','aidl') THEN 0 ELSE 1 END, length(name) LIMIT ?",
                    (like_pat, like_pat, min(cap, 20)),
                ).fetchall()
                for r in f_rows:
                    abs_p = _abs_for(r["source_id"], r["file"])
                    dk = (abs_p or r["file"], int(r["line"]), r["qname"])
                    if dk not in seen_def:
                        seen_def.add(dk)
                        definitions.append({
                            "shard": shard_key,
                            "name": r["name"],
                            "qname": r["qname"],
                            "kind": r["kind"],
                            "file": r["file"],
                            "abs_path": abs_p,
                            "line": int(r["line"]),
                            "sig": r["sig"],
                        })
            except Exception as exc:
                _cg_logger().error("[Telua CodeGraph] QUERY_ERROR shard=%s sym=%s err=%s", shard_key, sym, exc, exc_info=True)
            finally:
                conn.close()

    # Format concise Markdown for AI Agent
    md = [f"### Code Graph: `{sym}` (shards: {', '.join(k for k, _ in dbs)})"]
    if definitions:
        md.append("**Definitions:**")
        for d in definitions[:10]:
            md.append(f"- `{d['kind']}` `{d['qname']}` — `{d['file']}:{d['line']}`")
    if callers:
        md.append(f"**Callers ({len(callers)}):**")
        for c in callers[:15]:
            md.append(f"- [hop {c['hop']}] `{c['caller']}` -> `{c['callee']}` (`{c['file']}:{c['line']}`)")
    if callees:
        md.append(f"**Callees ({len(callees)}):**")
        for c in callees[:15]:
            md.append(f"- [hop {c['hop']}] `{c['caller']}` -> `{c['callee']}` (`{c['file']}:{c['line']}`)")
    if impls:
        md.append(f"**Inheritance / AIDL ({len(impls)}):**")
        for im in impls[:10]:
            md.append(f"- `{im['sub']}` --({im['kind']})--> `{im['base']}` (`{im['file']}:{im['line']}`)")
    if type_usages:
        md.append(f"**Type Usage ({len(type_usages)}):**")
        for tu in type_usages[:15]:
            md.append(f"- `{tu['sub']}` uses `{tu['base']}` (`{tu['file']}:{tu['line']}`)")
    if not (definitions or callers or callees or impls or type_usages):
        md.append("- _(No matching symbols or edges found)_")

    return {
        "ok": True,
        "warnings": shard_warnings,
        "symbol": sym,
        "shards_searched": [k for k, _ in dbs],
        "definitions": definitions[:cap],
        "callers": callers[:cap],
        "callees": callees[:cap],
        "impls": impls[:cap],
        "type_usages": type_usages[:cap],
        "markdown": "\n".join(md),
    }


def get_code_graph_status(base_dir: Optional[Path] = None) -> Dict[str, Any]:
    shards = []
    tot_f = tot_n = tot_e = tot_b = 0
    for key, dbp in _resolve_shard_dbs(base_dir=base_dir):
        conn = sqlite3.connect(str(dbp), timeout=5.0)
        try:
            f_cnt = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            n_cnt = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            e_cnt = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        except Exception as exc:
            _cg_logger().error("[Telua CodeGraph] STATUS_ERROR db=%s err=%s", dbp, exc, exc_info=True)
            f_cnt = n_cnt = e_cnt = 0
        finally:
            conn.close()
        sz = dbp.stat().st_size if dbp.is_file() else 0
        shards.append({"shard": key, "files": f_cnt, "nodes": n_cnt, "edges": e_cnt, "size_bytes": sz})
        tot_f += f_cnt
        tot_n += n_cnt
        tot_e += e_cnt
        tot_b += sz
    with _GRAPH_SYNC_LOCK:
        running = bool(_GRAPH_SYNC_STATE.get("running"))
        last_run = _GRAPH_SYNC_STATE.get("last_run", "")
    return {
        "ok": True,
        "running": running,
        "last_run": last_run,
        "shards": shards,
        "total_files": tot_f,
        "total_nodes": tot_n,
        "total_edges": tot_e,
        "total_size_bytes": tot_b,
    }


def sync_code_graph_after_bm25(
    vdb: Any = None,
    *,
    shard_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Incrementally sync `code_graph.db` for enabled MCP sources matching `shard_keys`.

    Designed to run right after BM25s post-sync warmup completes. Never raises.
    """
    with _GRAPH_SYNC_LOCK:
        if _GRAPH_SYNC_STATE.get("running"):
            return {"ok": True, "skipped": True, "reason": "already_running"}
        _GRAPH_SYNC_STATE["running"] = True

    def _emit_ui(msg: str) -> None:
        print(msg, flush=True)
        try:
            emit_fn = getattr(vdb, "_emit_bm25_ui_event", None)
            if callable(emit_fn):
                emit_fn(msg, running=None)
        except Exception:
            pass

    try:
        from ..ai_log import get_logger as _get_ai_logger
        _cg_log = _get_ai_logger("code_graph")
    except Exception:
        _cg_log = None

    results: List[Dict[str, Any]] = []
    try:
        from . import get_vector_db, shard_key as _shard_key
        from ..telua_mcp_skill import get_all_configured_sources
        sources = [s for s in get_all_configured_sources() if s.get("enabled", True) and s.get("dir")]
        base_dir = Path(getattr(vdb, "base_dir", Path("ai_agent/vectordb"))) if vdb is not None else None
        if base_dir is None:
            base_dir = Path(getattr(get_vector_db(), "base_dir", Path("ai_agent/vectordb")))

        key_filter = {str(k).strip() for k in (shard_keys or []) if str(k).strip()}
        tag = ",".join(sorted(key_filter)[:3]) if key_filter else "all shards"
        _emit_ui(f"🕸️ Code Graph syncing ({tag})…")
        if _cg_log is not None:
            _cg_log.info("[Telua CodeGraph] START (%s)", tag)

        for s in sources:
            sdir = Path(str(s.get("dir") or ""))
            if not sdir.is_dir():
                continue
            sk = _shard_key(s.get("project"), s.get("aosp_version"))
            if key_filter and sk not in key_filter:
                continue
            db_path = base_dir / "shards" / sk / "code_graph.db"
            sid = str(s.get("id") or s.get("uuid") or "")
            res = index_directory_to_code_graph(sdir, db_path, source_id=sid)
            res["shard"] = sk
            res["source_id"] = sid
            results.append(res)
            if _cg_log is not None:
                _cg_log.info(
                    "[Telua CodeGraph] shard=%s src=%s indexed=%s skipped=%s deleted=%s nodes=%s edges=%s (%sms)",
                    sk, res["source_id"], res.get("indexed"), res.get("skipped"),
                    res.get("deleted"), res.get("nodes"), res.get("edges"), res.get("elapsed_ms"),
                )

        tot_idx = sum(int(r.get("indexed") or 0) for r in results)
        tot_n = sum(int(r.get("nodes") or 0) for r in results)
        tot_e = sum(int(r.get("edges") or 0) for r in results)
        tot_ms = sum(int(r.get("elapsed_ms") or 0) for r in results)
        _emit_ui(
            f"✅ Code Graph ({tag}) done: {len(results)} source(s), {tot_idx} updated · {tot_n} nodes · {tot_e} edges ({tot_ms / 1000.0:.1f}s)"
        )

        with _GRAPH_SYNC_LOCK:
            _GRAPH_SYNC_STATE["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _GRAPH_SYNC_STATE["last_summary"] = {"shards": len(results)}
        return {"ok": True, "shards": results}
    except Exception as exc:
        if _cg_log is not None:
            _cg_log.error("[Telua CodeGraph] ERROR %s: %s", type(exc).__name__, exc, exc_info=True)
        _emit_ui(f"❌ Code Graph error: {type(exc).__name__}: {str(exc)[:140]}")
        return {"ok": False, "error": str(exc), "shards": results}
    finally:
        with _GRAPH_SYNC_LOCK:
            _GRAPH_SYNC_STATE["running"] = False
