"""Shard resolution and graph queries (definitions, callers, callees, inheritance) for Code Graph."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote as _url_quote

from .code_graph_common import CODE_GRAPH_EXTENSIONS, _GENERIC_METHOD_NAMES, _cg_logger
from .code_graph_render import format_code_graph_markdown


def _connect_ro(dbp: Path, timeout: float = 10.0) -> sqlite3.Connection:
    """Open `code_graph.db` strictly read-only so queries/status never create an empty DB file."""
    uri = f"file:{_url_quote(str(Path(dbp).resolve()))}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=timeout)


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
    members: List[Dict[str, Any]] = []
    callers: List[Dict[str, Any]] = []
    callees: List[Dict[str, Any]] = []
    impls: List[Dict[str, Any]] = []
    type_usages: List[Dict[str, Any]] = []

    seen_def: Set[Tuple[str, int, str]] = set()
    seen_member: Set[Tuple[str, str]] = set()
    seen_caller: Set[Tuple[str, int, str]] = set()
    seen_callee: Set[Tuple[str, int, str]] = set()
    seen_impl: Set[Tuple[str, int, str]] = set()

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

    abs_cache: Dict[Tuple[str, str], str] = {}

    def _abs_for(sid_val: str, rel_f: str) -> str:
        key = (str(sid_val or ""), str(rel_f or ""))
        if key not in abs_cache:
            abs_cache[key] = _find_abs(sid_val, rel_f)
        return abs_cache[key]

    def _find_abs(sid_val: str, rel_f: str) -> str:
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
            conn = _connect_ro(dbp, timeout=10.0)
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

            # Roll up member methods when querying a class/interface/aidl
            # (also include PascalCase short_sym in case file_hint pointed to .cpp while class is in .h)
            if not class_names and short_sym and short_sym[0].isupper():
                class_names.append(short_sym)
            member_targets: List[Tuple[str, str]] = []
            for cname in list(dict.fromkeys(class_names))[:5]:
                m_rows = conn.execute(
                    "SELECT id, source_id, name, qname, kind, file, line, sig FROM nodes "
                    "WHERE kind IN ('method', 'function') AND qname LIKE ? LIMIT 30",
                    (f"{cname}.%",),
                ).fetchall()
                for mr in m_rows:
                    mid = int(mr["id"])
                    if mid not in matched_ids:
                        matched_ids.append(mid)
                    if mr["qname"]:
                        member_targets.append((str(mr["qname"]), str(mr["file"] or "")))
                        mk = (shard_key, str(mr["qname"]))
                        if mk not in seen_member:
                            seen_member.add(mk)
                            members.append({
                                "shard": shard_key,
                                "name": mr["name"],
                                "qname": mr["qname"],
                                "kind": mr["kind"],
                                "file": mr["file"],
                                "abs_path": _abs_for(mr["source_id"], mr["file"]),
                                "line": int(mr["line"]),
                                "sig": mr["sig"],
                            })

            # 2. Callers
            if dir_mode in ("callers", "both"):
                base_types_cache: Dict[str, Set[str]] = {}

                def _get_base_types(cls_name: str) -> Set[str]:
                    if cls_name in base_types_cache:
                        return base_types_cache[cls_name]
                    b_rows = conn.execute(
                        "SELECT e.dst_name FROM edges e JOIN nodes n ON e.src_id = n.id "
                        "WHERE e.kind IN ('EXTENDS', 'IMPLEMENTS', 'AIDL_IMPL') AND n.name = ? LIMIT 10",
                        (cls_name,),
                    ).fetchall()
                    bases = {
                        str(r["dst_name"] or "").replace(".Stub", "").strip()
                        for r in b_rows
                        if r["dst_name"]
                    }
                    base_types_cache[cls_name] = bases
                    return bases

                frontier: List[Tuple[str, str]] = []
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
                        tgt_short = tgt.split(".")[-1].split("::")[-1]
                        # Use indexed lookups on idx_edges_dst_short(kind, dst_short) and idx_edges_dst(dst_name)
                        # instead of leading-wildcard `LIKE '%.name'` (which forces a full table scan).
                        c_rows = conn.execute(
                            "SELECT e.source_id, e.kind, e.file, e.line, e.dst_name, n.name AS caller_name, "
                            "n.qname AS caller_qname, n.kind AS caller_kind "
                            "FROM edges e LEFT JOIN nodes n ON e.src_id = n.id "
                            # `kind` is repeated per branch so each one can use its own index;
                            # unary `+` keeps SQLite from picking the low-selectivity `kind` index.
                            "WHERE (e.kind = 'CALLS' AND e.dst_short = ?) "
                            "  OR (+e.kind = 'CALLS' AND e.dst_name = ?) "
                            "  OR (+e.kind = 'CALLS' AND e.dst_name >= ? AND e.dst_name < ?) "
                            "LIMIT ?",
                            (tgt_short, tgt, f"{tgt}.", f"{tgt}/", cap),
                        ).fetchall()
                        for cr in c_rows:
                            dst_val = str(cr["dst_name"] or "")
                            if "." in tgt:
                                owner_cls = tgt.split(".", 1)[0]
                                base_types = _get_base_types(owner_cls) if (owner_cls and owner_cls[0].isupper()) else set()
                                if "." in dst_val:
                                    dst_owner = dst_val.split(".", 1)[0]
                                    if (
                                        dst_owner
                                        and dst_owner[0].isupper()
                                        and dst_owner != owner_cls
                                        and dst_owner not in base_types
                                        and not dst_val.endswith(f".{tgt}")
                                    ):
                                        continue
                                same_file = bool(tgt_file) and (cr["file"] == tgt_file or (fhint and fhint in str(cr["file"] or "")))
                                qual_match = (
                                    dst_val.startswith(f"{owner_cls}.")
                                    or dst_val.endswith(f".{tgt}")
                                    or any(dst_val.startswith(f"{bt}.") for bt in base_types)
                                )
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
                                if tgt_short.lower() in _GENERIC_METHOD_NAMES:
                                    continue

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

            # 3. Callees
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
                                dst_raw = str(er["dst_name"] or "")
                                dst_short = dst_raw.split(".")[-1].split("::")[-1]
                                if hop < max_depth and dst_short:
                                    d_nodes = []
                                    if "." in dst_raw or "::" in dst_raw:
                                        dst_owner = dst_raw.split(".", 1)[0] if "." in dst_raw else dst_raw.split("::", 1)[0]
                                        if dst_owner and dst_owner[0].isupper():
                                            d_nodes = conn.execute(
                                                "SELECT id FROM nodes WHERE qname = ? OR qname LIKE ? OR qname LIKE ? LIMIT 5",
                                                (dst_raw, f"%.{dst_raw}", f"%::{dst_raw}"),
                                            ).fetchall()
                                        else:
                                            # Unresolved instance receiver (e.g. `mHelper.foo`) — prefer same file first
                                            d_nodes = conn.execute(
                                                "SELECT id FROM nodes WHERE file = ? AND name = ? LIMIT 5",
                                                (er["file"], dst_short),
                                            ).fetchall()
                                            if not d_nodes and dst_short.lower() not in _GENERIC_METHOD_NAMES:
                                                d_nodes = conn.execute(
                                                    "SELECT id FROM nodes WHERE name = ? LIMIT 5", (dst_short,)
                                                ).fetchall()
                                    else:
                                        # Unqualified call: resolve in caller's file first; don't fan out generic names cross-file
                                        d_nodes = conn.execute(
                                            "SELECT id FROM nodes WHERE file = ? AND name = ? LIMIT 5",
                                            (er["file"], dst_short),
                                        ).fetchall()
                                        if not d_nodes and dst_short.lower() not in _GENERIC_METHOD_NAMES:
                                            d_nodes = conn.execute(
                                                "SELECT id FROM nodes WHERE name = ? LIMIT 5", (dst_short,)
                                            ).fetchall()
                                    next_ids.extend(int(dn["id"]) for dn in d_nodes)
                    if not next_ids or len(callees) >= cap:
                        break
                    frontier_ids = next_ids[:15]

            # 4. Extends / Implements / AIDL_IMPL / USES_TYPE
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

            # 4b. At depth >= 2, also pull EXTENDS/IMPLEMENTS/AIDL_IMPL for related classes in type_usages
            # (e.g. querying OrderService also surfaces BaseController <|-- OrderApiController & OrderRepository <|.. SqlOrderRepository)
            if max_depth >= 2 and type_usages:
                rel_classes: List[str] = []
                for tu in type_usages:
                    for cand in (tu.get("sub"), tu.get("base")):
                        c = str(cand or "").strip()
                        if c and c != short_sym and c[0].isupper() and c not in rel_classes:
                            rel_classes.append(c)
                if rel_classes:
                    rel_batch = rel_classes[:10]
                    ph = ",".join("?" for _ in rel_batch)
                    r_rows = conn.execute(
                        "SELECT e.source_id, e.kind, e.dst_name, e.file, e.line, n.name AS sub_name, n.qname AS sub_qname "
                        "FROM edges e LEFT JOIN nodes n ON e.src_id = n.id "
                        f"WHERE e.kind IN ('EXTENDS', 'IMPLEMENTS', 'AIDL_IMPL') "
                        f"AND (e.dst_name IN ({ph}) OR n.name IN ({ph})) LIMIT ?",
                        (*rel_batch, *rel_batch, cap),
                    ).fetchall()
                    for ir in r_rows:
                        abs_p = _abs_for(ir["source_id"], ir["file"])
                        ik = (abs_p or ir["file"], int(ir["line"]), f"{ir['sub_name']}->{ir['dst_name']}")
                        if ik not in seen_impl:
                            seen_impl.add(ik)
                            impls.append({
                                "shard": shard_key,
                                "kind": ir["kind"],
                                "sub": ir["sub_name"] or ir["file"],
                                "base": ir["dst_name"],
                                "file": ir["file"],
                                "abs_path": abs_p,
                                "line": int(ir["line"]),
                            })

            # 4c. Symmetrically at depth >= 2, pull USES_TYPE for base/sub classes in impls
            # (e.g. querying CanBusTelemetrySink -> ITelemetrySink also surfaces TelemetryCollector --> ITelemetrySink : uses)
            if max_depth >= 2 and impls:
                impl_classes: List[str] = []
                for im in impls:
                    for cand in (im.get("base"), im.get("sub")):
                        c = str(cand or "").replace(".Stub", "").strip()
                        if c and c != short_sym and c[0].isupper() and c not in impl_classes:
                            impl_classes.append(c)
                if impl_classes:
                    ib = impl_classes[:10]
                    ph = ",".join("?" for _ in ib)
                    u_rows = conn.execute(
                        "SELECT e.source_id, e.kind, e.dst_name, e.file, e.line, n.name AS sub_name, n.qname AS sub_qname "
                        "FROM edges e LEFT JOIN nodes n ON e.src_id = n.id "
                        f"WHERE e.kind = 'USES_TYPE' AND (e.dst_name IN ({ph}) OR n.name IN ({ph})) LIMIT ?",
                        (*ib, *ib, cap),
                    ).fetchall()
                    for ir in u_rows:
                        abs_p = _abs_for(ir["source_id"], ir["file"])
                        ik = (abs_p or ir["file"], int(ir["line"]), f"{ir['sub_name']}->{ir['dst_name']}")
                        if ik not in seen_impl:
                            seen_impl.add(ik)
                            type_usages.append({
                                "shard": shard_key,
                                "kind": ir["kind"],
                                "sub": ir["sub_name"] or ir["file"],
                                "base": ir["dst_name"],
                                "file": ir["file"],
                                "abs_path": abs_p,
                                "line": int(ir["line"]),
                            })
        except Exception as exc:
            _cg_logger().error("[Telua CodeGraph] QUERY_ERROR shard=%s sym=%s err=%s", shard_key, sym, exc, exc_info=True)
            shard_warnings.append(f"{shard_key}: {exc}")
        finally:
            if conn is not None:
                conn.close()

    if not (definitions or callers or callees or impls) and len(short_sym) >= 2:
        like_pat = f"%{short_sym}%"
        for shard_key, dbp in dbs:
            conn = None
            try:
                conn = _connect_ro(dbp, timeout=10.0)
                conn.row_factory = sqlite3.Row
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
                msg = f"{shard_key}: {exc}"
                if msg not in shard_warnings:
                    shard_warnings.append(msg)
            finally:
                if conn is not None:
                    conn.close()

    shard_keys = [k for k, _ in dbs]
    markdown = format_code_graph_markdown(
        sym, shard_keys, definitions, callers, callees, impls, type_usages, warnings=shard_warnings
    )

    return {
        "ok": True,
        "warnings": shard_warnings,
        "symbol": sym,
        "shards_searched": shard_keys,
        "definitions": definitions[:cap],
        "members": members[:cap],
        "callers": callers[:cap],
        "callees": callees[:cap],
        "impls": impls[:cap],
        "type_usages": type_usages[:cap],
        "markdown": markdown,
    }


def lookup_code_graph_for_location(
    rel_path: str,
    start_line: int,
    end_line: int,
    *,
    source_id: str = "",
    shard: str = "",
    project: str = "",
    aosp_version: str = "",
    base_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
    max_callers: int = 5,
    max_callees: int = 5,
    max_methods: int = 4,
) -> Dict[str, Any]:
    """Look up direct callers, possible callers, and callees for methods overlapping `rel_path:start_line..end_line`.

    Designed for fast (<3ms) read-only enrichment of top VectorDB/BM25 code search hits.
    Never raises; returns `{"ok": False, "methods": []}` on locked/corrupt DB so search results still succeed.
    """
    rel = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not rel or Path(rel).suffix.lower() not in CODE_GRAPH_EXTENSIONS:
        return {"ok": True, "skipped": True, "methods": [], "text": ""}

    try:
        s_ln = max(1, int(start_line or 1))
        e_ln = max(s_ln, int(end_line or s_ln))
    except (TypeError, ValueError):
        return {"ok": True, "skipped": True, "methods": [], "text": ""}

    target_db: Optional[Path] = None
    if db_path is not None:
        cand = Path(db_path)
        if cand.is_file():
            target_db = cand
    else:
        if base_dir is None:
            try:
                from . import get_vector_db
                vdb = get_vector_db()
                base_dir = Path(getattr(vdb, "base_dir", Path("ai_agent/vectordb")))
            except Exception:
                base_dir = Path("ai_agent/vectordb")
        sh = str(shard or "").strip()
        if sh:
            # Strip optional shard-part suffix (e.g. `aosp_aaos__a15__p1` -> `aosp_aaos__a15`)
            base_sh = re.sub(r"__p\d+$", "", sh)
            cand = Path(base_dir) / "shards" / base_sh / "code_graph.db"
            if cand.is_file():
                target_db = cand
        if target_db is None:
            dbs = _resolve_shard_dbs(base_dir=base_dir, project=project, aosp_version=aosp_version)
            if not dbs and aosp_version and project:
                dbs = _resolve_shard_dbs(base_dir=base_dir, project=project, aosp_version="shared")
            if dbs:
                target_db = dbs[0][1]

    if target_db is None or not target_db.is_file():
        return {"ok": True, "methods": [], "text": ""}

    sid = str(source_id or "").strip()
    conn = None
    try:
        conn = _connect_ro(target_db, timeout=1.5)
        conn.row_factory = sqlite3.Row

        m_rows = []
        if sid:
            m_rows = conn.execute(
                "SELECT id, name, qname, kind, file, line, end_line FROM nodes "
                "WHERE source_id = ? AND file = ? AND kind IN ('method', 'function') "
                "AND line <= ? AND end_line >= ? ORDER BY line ASC LIMIT ?",
                (sid, rel, e_ln, s_ln, max_methods),
            ).fetchall()
        if not m_rows:
            m_rows = conn.execute(
                "SELECT id, name, qname, kind, file, line, end_line FROM nodes "
                "WHERE file = ? AND kind IN ('method', 'function') "
                "AND line <= ? AND end_line >= ? ORDER BY line ASC LIMIT ?",
                (rel, e_ln, s_ln, max_methods),
            ).fetchall()

        if not m_rows:
            return {"ok": True, "methods": [], "text": ""}

        methods_out: List[Dict[str, Any]] = []
        text_blocks: List[str] = []

        for mr in m_rows:
            mid = int(mr["id"])
            m_name = str(mr["name"] or "")
            m_qname = str(mr["qname"] or m_name)
            m_file = str(mr["file"] or rel)
            owner_cls = m_qname.split(".", 1)[0] if "." in m_qname else ""

            # 1. Direct callees
            callee_rows = conn.execute(
                "SELECT dst_name, line FROM edges WHERE src_id = ? AND kind = 'CALLS' ORDER BY line ASC LIMIT ?",
                (mid, max_callees * 2),
            ).fetchall()
            seen_ce: Set[str] = set()
            callees: List[str] = []
            for cr in callee_rows:
                dn = str(cr["dst_name"] or "").strip()
                if dn and dn not in seen_ce:
                    seen_ce.add(dn)
                    callees.append(dn)
                    if len(callees) >= max_callees:
                        break

            # 2. Direct callers vs possible (short-name-only) callers
            caller_rows = conn.execute(
                "SELECT e.dst_name, e.file, e.line, n.qname AS caller_qname, n.name AS caller_name "
                "FROM edges e LEFT JOIN nodes n ON e.src_id = n.id "
                "WHERE e.kind = 'CALLS' AND (e.dst_short = ? OR e.dst_name = ?) LIMIT ?",
                (m_name, m_qname, max(20, max_callers * 4)),
            ).fetchall()

            direct_callers: List[Dict[str, Any]] = []
            possible_callers: List[Dict[str, Any]] = []
            seen_cl: Set[Tuple[str, int, str]] = set()
            is_generic = m_name.lower() in _GENERIC_METHOD_NAMES

            for cr in caller_rows:
                cq = str(cr["caller_qname"] or cr["caller_name"] or cr["file"] or "").strip()
                cfile = str(cr["file"] or "")
                cline = int(cr["line"] or 0)
                if not cq:
                    continue
                ck = (cfile, cline, cq)
                if ck in seen_cl:
                    continue
                dst_val = str(cr["dst_name"] or "")
                same_file = (cfile == m_file)
                qual_match = bool(
                    dst_val == m_qname
                    or dst_val.endswith(f".{m_qname}")
                    or (owner_cls and dst_val.startswith(f"{owner_cls}."))
                )
                # Reject explicit qualification on a DIFFERENT uppercase class (e.g. `B.init` for `A.init`)
                if "." in dst_val and owner_cls:
                    dst_owner = dst_val.split(".", 1)[0]
                    if dst_owner and dst_owner[0].isupper() and dst_owner != owner_cls and not dst_val.endswith(f".{m_qname}"):
                        continue

                seen_cl.add(ck)
                item = {"caller": cq, "file": cfile, "line": cline}
                if qual_match or same_file:
                    if len(direct_callers) < max_callers:
                        direct_callers.append(item)
                elif not is_generic:
                    if len(possible_callers) < max_callers:
                        possible_callers.append(item)

            # Cap combined callers to max_callers
            rem = max(0, max_callers - len(direct_callers))
            possible_callers = possible_callers[:rem]

            methods_out.append({
                "qname": m_qname,
                "line": int(mr["line"]),
                "end_line": int(mr["end_line"]),
                "callers": direct_callers,
                "possible_callers": possible_callers,
                "callees": callees,
            })

            lines_fmt = [f"Code Graph ({m_qname}):"]
            if direct_callers:
                lines_fmt.append(
                    "  Callers: " + ", ".join(f"{c['caller']} ({Path(c['file']).name}:{c['line']})" for c in direct_callers)
                )
            if possible_callers:
                lines_fmt.append(
                    "  Possible callers: " + ", ".join(f"{c['caller']} ({Path(c['file']).name}:{c['line']})" for c in possible_callers)
                )
            if not direct_callers and not possible_callers:
                lines_fmt.append("  Callers: none found in graph")
            if callees:
                lines_fmt.append("  Callees: " + ", ".join(callees))
            text_blocks.append("\n".join(lines_fmt))

        return {"ok": True, "methods": methods_out, "text": "\n".join(text_blocks)}
    except Exception as exc:
        _cg_logger().warning("[Telua CodeGraph] LOCATION_LOOKUP_ERROR db=%s file=%s err=%s", target_db, rel, exc)
        return {"ok": False, "error": str(exc), "methods": [], "text": ""}
    finally:
        if conn is not None:
            conn.close()
