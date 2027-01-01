"""Shard health inspection, HNSW corruption detection, SQLite retry, and reader-priority guards for ChromaDB."""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, List, Optional, Tuple
from urllib.parse import quote as _url_quote

from ..base import clean_tag

try:
    from ...ai_log import get_logger as _get_ai_logger
    _log = _get_ai_logger("chroma_store")
except Exception:
    _log = logging.getLogger("telua.chroma_store")

_HNSW_BIN_NAMES = ("link_lists.bin", "data_level0.bin", "header.bin", "length.bin")
_HNSW_CORRUPT_LOGICAL_BYTES = 32 * 1024 * 1024 * 1024  # 32 GB logical size guard (catches sparse TB corruption)
_HNSW_CORRUPTION_MARKERS = (
    "hnsw segment writer",
    "failed to apply logs",
    "error in compaction",
    "backfill request to compactor",
    "corrupted/bloated hnsw segment",
    "database disk image is malformed",
)
_NON_RESYNCABLE_PROJECTS = frozenset({"work_experience"})


def is_hnsw_corruption_error(exc: BaseException) -> bool:
    """Return True if *exc* indicates fatal ChromaDB HNSW/compactor corruption that requires shard rebuild."""
    msg = str(exc or "").lower()
    return any(marker in msg for marker in _HNSW_CORRUPTION_MARKERS)


def _inspect_shard_health(db_path: Path) -> Tuple[bool, str]:
    """Fast non-invasive check for bloated/corrupted HNSW binary files before opening hnswlib.

    Never opens or mmaps the files — only inspects stat() metadata so a corrupted 425 GB / 8.4 TB
    sparse `link_lists.bin` can never OOM-kill or hang the Flask server.
    Returns (is_healthy, warning_message).
    """
    if not db_path.is_dir():
        return True, ""
    try:
        with os.scandir(str(db_path)) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False) or entry.name == "bm25s":
                    continue
                try:
                    with os.scandir(entry.path) as sub_it:
                        for f in sub_it:
                            if f.name not in _HNSW_BIN_NAMES or not f.is_file(follow_symlinks=False):
                                continue
                            st = f.stat(follow_symlinks=False)
                            logical = st.st_size
                            blocks_b = getattr(st, "st_blocks", 0) * 512
                            is_huge_logical = logical > _HNSW_CORRUPT_LOGICAL_BYTES
                            is_insane_sparse = (
                                logical > (1024 ** 3)
                                and blocks_b > 0
                                and logical > blocks_b * 8
                            )
                            if is_huge_logical or is_insane_sparse:
                                gb_log = logical / (1024 ** 3)
                                gb_disk = (blocks_b / (1024 ** 3)) if blocks_b > 0 else gb_log
                                return (
                                    False,
                                    f"Corrupted/bloated HNSW segment '{f.name}' "
                                    f"(logical {gb_log:.1f} GB, disk {gb_disk:.1f} GB) — drop & re-sync this shard.",
                                )
                except OSError:
                    continue
    except OSError as _exc:
        _log.debug("_inspect_shard_health ignored error: %s", _exc, exc_info=True)
    return True, ""


def _sqlite_collection_count(db_path: Path, collection_name: str) -> Optional[int]:
    """Read document count directly from chroma.sqlite3 in read-only mode (<1ms, never loads HNSW)."""
    sqlite_file = db_path / "chroma.sqlite3"
    if not sqlite_file.is_file():
        return 0
    conn = None
    try:
        uri = f"file:{_url_quote(str(sqlite_file.resolve()))}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        cur = conn.cursor()
        try:
            row = cur.execute(
                """
                SELECT COUNT(e.id)
                FROM embeddings e
                JOIN segments s ON e.segment_id = s.id
                JOIN collections c ON s.collection = c.id
                WHERE c.name = ?
                """,
                (collection_name,),
            ).fetchone()
            if row is not None and row[0] is not None:
                return int(row[0])
        except sqlite3.OperationalError as _exc:
            _log.debug("_sqlite_collection_count ignored error: %s", _exc, exc_info=True)
        try:
            row = cur.execute("SELECT COUNT(*) FROM embeddings").fetchone()
            if row is not None and row[0] is not None:
                return int(row[0])
        except sqlite3.OperationalError as _exc:
            _log.debug("_sqlite_collection_count ignored error: %s", _exc, exc_info=True)
        return 0
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception as _exc:
                _log.debug("_sqlite_collection_count ignored error: %s", _exc, exc_info=True)


def _with_sqlite_retry(fn, retries: int = 4, base_delay: float = 0.15):
    """Retry transient SQLite 'database is locked' / 'busy' errors during concurrent VectorDB sync."""
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:
            msg = str(exc).lower()
            is_busy = any(tok in msg for tok in ("database is locked", "sqlite_busy", "locked", "busy"))
            if not is_busy or attempt >= retries:
                raise
            time.sleep(base_delay * (2 ** attempt))


def _is_vectordb_sync_running() -> bool:
    try:
        from ...telua_mcp_skill import get_sync_progress
        return bool(get_sync_progress().get("running"))
    except Exception:
        return False


_QUERY_ACTIVE_COND = threading.Condition()
_QUERY_ACTIVE_COUNT = 0


@contextlib.contextmanager
def _active_query_guard():
    """Mark a VectorDB query as active so background sync yields between batches (reader-priority)."""
    global _QUERY_ACTIVE_COUNT
    with _QUERY_ACTIVE_COND:
        _QUERY_ACTIVE_COUNT += 1
    try:
        yield
    finally:
        with _QUERY_ACTIVE_COND:
            _QUERY_ACTIVE_COUNT = max(0, _QUERY_ACTIVE_COUNT - 1)
            if _QUERY_ACTIVE_COUNT == 0:
                _QUERY_ACTIVE_COND.notify_all()


def active_query_count() -> int:
    with _QUERY_ACTIVE_COND:
        return _QUERY_ACTIVE_COUNT


def wait_for_active_queries(timeout_s: float = 5.0, should_stop=None) -> bool:
    """Pause a background sync writer while any VectorDB query() is in flight."""
    deadline = time.monotonic() + max(0.05, float(timeout_s))
    with _QUERY_ACTIVE_COND:
        while _QUERY_ACTIVE_COUNT > 0:
            if should_stop is not None and should_stop():
                return False
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            _QUERY_ACTIVE_COND.wait(timeout=min(0.1, rem))
        return True


def _chroma_where(project: str = "", aosp_version: str = "", source_id: str = "") -> Optional[dict]:
    """Translate neutral filter arguments into ChromaDB's `$and` where-dict syntax."""
    conds = []
    p = clean_tag(project, "")
    v = clean_tag(aosp_version, "")
    s = clean_tag(source_id, "")
    if p:
        conds.append({"project": p})
    if v:
        conds.append({"aosp_version": v})
    if s:
        conds.append({"source_id": s})
    if not conds:
        return None
    return conds[0] if len(conds) == 1 else {"$and": conds}


_QUERY_EMB_CACHE_LOCK = threading.Lock()
_QUERY_EMB_CACHE: "OrderedDict[Tuple[str, str, str], List[float]]" = OrderedDict()
_QUERY_EMB_CACHE_MAX = 256


def clear_query_embedding_cache() -> None:
    """Clear the in-memory LRU cache of query embeddings."""
    with _QUERY_EMB_CACHE_LOCK:
        _QUERY_EMB_CACHE.clear()


def _stop_chroma_client(client: Any) -> None:
    """Stop a ChromaDB client's Rust/SQLite system AND evict it from SharedSystemClient's global cache."""
    if client is None:
        return
    sys_obj = getattr(client, "_system", None)
    ident = getattr(client, "_identifier", None)
    try:
        if sys_obj is not None and hasattr(sys_obj, "stop"):
            sys_obj.stop()
    except Exception as _exc:
        _log.debug("_stop_chroma_client ignored error: %s", _exc, exc_info=True)
    try:
        from chromadb.api.shared_system_client import SharedSystemClient
        cache = getattr(SharedSystemClient, "_identifier_to_system", None)
        if isinstance(cache, dict):
            if ident is not None:
                cache.pop(ident, None)
            if sys_obj is not None:
                for k in [ck for ck, cv in list(cache.items()) if cv is sys_obj]:
                    cache.pop(k, None)
    except Exception as _exc:
        _log.debug("_stop_chroma_client ignored error: %s", _exc, exc_info=True)
