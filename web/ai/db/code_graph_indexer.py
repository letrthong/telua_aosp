"""Directory scanner and incremental SQLite indexer for Telua Code Graph."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .code_graph_common import CODE_GRAPH_EXTENSIONS, _SKIP_DIR_NAMES, _cg_logger
from .code_graph_schema import _init_schema

_DB_LOCKS_GUARD = threading.Lock()
_DB_LOCKS: Dict[str, threading.RLock] = {}
_COMMIT_INTERVAL_S = 2.0


def _get_db_lock(db_path: Path) -> threading.RLock:
    """Return a per-DB-path RLock so concurrent syncs/root_dir calls serialize cleanly."""
    key = str(Path(db_path).resolve())
    with _DB_LOCKS_GUARD:
        lk = _DB_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _DB_LOCKS[key] = lk
        return lk


def _iter_code_files(
    root_dir: Path,
    max_files: int = 15000,
    scan_errors: Optional[List[str]] = None,
) -> Iterable[Tuple[str, Path, float, int]]:
    count = 0

    def _on_walk_error(exc: OSError) -> None:
        msg = f"walk error: {exc}"
        _cg_logger().warning("[Telua CodeGraph] SCAN_ERROR %s", msg)
        if scan_errors is not None:
            scan_errors.append(msg)

    for dirpath, dirnames, filenames in os.walk(root_dir, onerror=_on_walk_error):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES and not d.startswith("."))
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() not in CODE_GRAPH_EXTENSIONS:
                continue
            try:
                st = p.stat()
            except OSError as exc:
                msg = f"stat error ({p}): {exc}"
                _cg_logger().warning("[Telua CodeGraph] SCAN_ERROR %s", msg)
                if scan_errors is not None:
                    scan_errors.append(msg)
                continue
            if st.st_size > 1_500_000:
                continue
            rel = p.relative_to(root_dir).as_posix()
            yield rel, p, float(st.st_mtime), int(st.st_size)
            count += 1
            if count >= max_files:
                return


def _resolve_extractor():
    """Late lookup via code_graph facade so unittest patches on code_graph.extract_file_graph apply."""
    try:
        from . import code_graph as _cg
        fn = getattr(_cg, "extract_file_graph", None)
        if callable(fn):
            return fn
    except Exception:
        pass
    from .code_graph_extract import extract_file_graph
    return extract_file_graph


def index_directory_to_code_graph(
    root_dir: Path,
    db_path: Path,
    *,
    source_id: str = "",
    scan_dir: Optional[Path] = None,
    max_files: int = 15000,
    batch_size: int = 250,
    lock_timeout_s: Optional[float] = None,
) -> Dict[str, Any]:
    """Incrementally scan `root_dir` (or `scan_dir` inside `root_dir`) and update SQLite `db_path`.

    When `scan_dir` is a subfolder of `root_dir`, all stored file paths remain relative to `root_dir`,
    and stale-file deletion is scoped strictly to files under that subfolder so sibling files
    elsewhere in the same `source_id` are never wiped.
    """
    t0 = time.monotonic()
    root = Path(root_dir).resolve()
    sid = str(source_id or "").strip()
    if not root.is_dir():
        return {"ok": False, "error": f"Directory not found: {root}", "indexed": 0, "skipped": 0}

    scan_root = Path(scan_dir).resolve() if scan_dir is not None else root
    if not scan_root.is_dir():
        return {"ok": False, "error": f"Directory not found: {scan_root}", "indexed": 0, "skipped": 0}
    try:
        rel_sub = scan_root.relative_to(root).as_posix()
    except ValueError:
        return {"ok": False, "error": f"scan_dir '{scan_root}' is not inside root_dir '{root}'", "indexed": 0, "skipped": 0}
    sub_prefix = "" if rel_sub in ("", ".") else f"{rel_sub.rstrip('/')}/"

    db_path = Path(db_path)
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "ok": False,
            "error": f"Cannot create Code Graph directory '{db_path.parent}': {exc}",
            "db_path": str(db_path),
            "indexed": 0,
            "skipped": 0,
        }
    db_lock = _get_db_lock(db_path)
    acquired = db_lock.acquire(timeout=lock_timeout_s) if lock_timeout_s is not None else db_lock.acquire()
    if not acquired:
        return {
            "ok": False,
            "busy": True,
            "db_path": str(db_path),
            "error": f"Code Graph DB busy (another sync is running): {db_path.name}",
            "indexed": 0,
            "skipped": 0,
        }
    try:
        return _index_directory_locked(
            root=root,
            scan_root=scan_root,
            sub_prefix=sub_prefix,
            db_path=db_path,
            sid=sid,
            max_files=max_files,
            batch_size=batch_size,
            t0=t0,
        )
    finally:
        db_lock.release()


def _index_directory_locked(
    *,
    root: Path,
    scan_root: Path,
    sub_prefix: str,
    db_path: Path,
    sid: str,
    max_files: int,
    batch_size: int,
    t0: float,
) -> Dict[str, Any]:
    conn = None
    last_commit_t = time.monotonic()

    def _maybe_commit(pending_ops: int) -> int:
        nonlocal last_commit_t
        if pending_ops >= batch_size or (pending_ops > 0 and (time.monotonic() - last_commit_t) >= _COMMIT_INTERVAL_S):
            conn.commit()
            last_commit_t = time.monotonic()
            return 0
        return pending_ops

    try:
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        schema_migrated = bool(_init_schema(conn))
        if sub_prefix:
            # Exact binary prefix match (avoid SQL LIKE where `_`/`%` are wildcards and ASCII case is ignored)
            existing_rows = conn.execute(
                "SELECT path, mtime, size, sha256 FROM files WHERE source_id=? AND substr(path, 1, length(?)) = ?",
                (sid, sub_prefix, sub_prefix),
            )
        else:
            existing_rows = conn.execute(
                "SELECT path, mtime, size, sha256 FROM files WHERE source_id=?",
                (sid,),
            )
        existing_files: Dict[str, Tuple[float, int, str]] = {
            row[0]: (row[1], row[2], row[3]) for row in existing_rows
        }

        seen_paths: Set[str] = set()
        indexed = 0
        skipped = 0
        pending_ops = 0
        truncated = False
        scan_count = 0
        scan_errors: List[str] = []
        extract_fn = _resolve_extractor()

        for _sub_rel, full_p, mtime, size in _iter_code_files(
            scan_root, max_files=max_files + 1, scan_errors=scan_errors
        ):
            scan_count += 1
            if scan_count > max_files:
                truncated = True
                _cg_logger().warning(
                    "[Telua CodeGraph] File limit reached (%d files) in %s — remaining files were skipped.",
                    max_files,
                    scan_root,
                )
                break
            rel = f"{sub_prefix}{_sub_rel}" if sub_prefix else _sub_rel
            seen_paths.add(rel)
            prev = existing_files.get(rel)
            if prev and abs(prev[0] - mtime) < 1e-6 and prev[1] == size:
                skipped += 1
                pending_ops = _maybe_commit(pending_ops)
                continue

            try:
                raw_bytes = full_p.read_bytes()
            except OSError as exc:
                msg = f"read error ({full_p}): {exc}"
                _cg_logger().warning("[Telua CodeGraph] SCAN_ERROR %s", msg)
                scan_errors.append(msg)
                continue
            sha = hashlib.sha256(raw_bytes).hexdigest()
            if prev and prev[2] == sha:
                conn.execute("UPDATE files SET mtime=?, size=? WHERE source_id=? AND path=?", (mtime, size, sid, rel))
                skipped += 1
                pending_ops = _maybe_commit(pending_ops + 1)
                continue

            text = raw_bytes.decode("utf-8", errors="replace")
            extra_ft: Optional[Dict[str, str]] = None
            if full_p.suffix.lower() in (".cpp", ".cc", ".cxx", ".c"):
                from .code_graph_extract import (
                    extract_cpp_header_field_types,
                    extract_file_graph as _default_extract_file_graph,
                )
                if extract_fn is _default_extract_file_graph:
                    for hdr_ext in (".h", ".hpp"):
                        hdr_p = full_p.with_suffix(hdr_ext)
                        try:
                            if hdr_p.is_file() and hdr_p.stat().st_size <= 256 * 1024:
                                extra_ft = extract_cpp_header_field_types(
                                    hdr_p.read_bytes().decode("utf-8", errors="replace")
                                )
                                break
                        except OSError:
                            pass
            try:
                nodes, edges = (
                    extract_fn(rel, text, extra_field_types=extra_ft)
                    if extra_ft
                    else extract_fn(rel, text)
                )
            except Exception as parse_exc:
                _cg_logger().error("[Telua CodeGraph] PARSE_ERROR file=%s err=%s", rel, parse_exc, exc_info=True)
                # Record file metadata so an unchanged unparseable file is not re-parsed on every sync
                conn.execute("DELETE FROM edges WHERE source_id=? AND file=?", (sid, rel))
                conn.execute("DELETE FROM nodes WHERE source_id=? AND file=?", (sid, rel))
                conn.execute(
                    "INSERT OR REPLACE INTO files (source_id, path, mtime, size, sha256) VALUES (?, ?, ?, ?, ?)",
                    (sid, rel, mtime, size, sha),
                )
                pending_ops = _maybe_commit(pending_ops + 1)
                continue

            conn.execute("DELETE FROM edges WHERE source_id=? AND file=?", (sid, rel))
            conn.execute("DELETE FROM nodes WHERE source_id=? AND file=?", (sid, rel))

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

            edge_rows: List[Tuple[str, int, str, str, str, str, int]] = []
            for src_qname, dst_name, ekind, fpath, ln in edges:
                spans = qname_to_spans.get(src_qname, [])
                containing = [s for s in spans if s[0] <= ln <= s[1]]
                if containing:
                    src_id = max(containing)[2]
                else:
                    src_id = spans[-1][2] if spans else fallback_id
                if src_id:
                    dst_short = str(dst_name or "").split(".")[-1].split("::")[-1]
                    edge_rows.append((sid, src_id, dst_name, dst_short, ekind, fpath, ln))
            if edge_rows:
                conn.executemany(
                    "INSERT INTO edges (source_id, src_id, dst_name, dst_short, kind, file, line) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    edge_rows,
                )

            conn.execute(
                "INSERT OR REPLACE INTO files (source_id, path, mtime, size, sha256) VALUES (?, ?, ?, ?, ?)",
                (sid, rel, mtime, size, sha),
            )
            indexed += 1
            pending_ops = _maybe_commit(pending_ops + 1)

        # When truncated by `max_files` OR when any walk/stat/read error occurred,
        # `seen_paths` is incomplete — only delete files we can positively confirm
        # no longer exist on disk, so unreadable folders never wipe existing graph data.
        incomplete_scan = truncated or bool(scan_errors)
        removed: List[str] = []
        for p in existing_files.keys():
            if p in seen_paths:
                continue
            if incomplete_scan:
                try:
                    if (root / p).exists():
                        continue
                except OSError:
                    continue
            removed.append(p)
        if removed:
            for rpath in removed:
                conn.execute("DELETE FROM edges WHERE source_id=? AND file=?", (sid, rpath))
                conn.execute("DELETE FROM nodes WHERE source_id=? AND file=?", (sid, rpath))
                conn.execute("DELETE FROM files WHERE source_id=? AND path=?", (sid, rpath))

        conn.commit()
        if indexed > 0 or removed:
            try:
                from ..agent_tools import invalidate_search_knowledge_cache
                invalidate_search_knowledge_cache()
            except Exception:
                pass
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
            "schema_migrated": schema_migrated,
            "scan_errors": scan_errors[:10],
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
        warn_parts: List[str] = []
        if truncated:
            warn_parts.append(
                f"Code Graph hit max_files limit ({max_files}) in '{root}'; remaining files were skipped."
            )
        if scan_errors:
            warn_parts.append(
                f"Code Graph encountered {len(scan_errors)} scan/read error(s) (preserving unseen files)."
            )
        if warn_parts:
            res_out["warning"] = " ".join(warn_parts)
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
        if conn is not None:
            conn.close()
