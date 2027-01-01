#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# web/ai/db/chroma/store.py — Sharded ChromaDB implementation of VectorDB.
#
# Layout under <base_dir> (default: ai_agent/data/):
#   shards/<project>__<aosp_version>/chroma.sqlite3   (isolated per project+version)
#   chroma.sqlite3                                    (legacy root fallback, read-only)
# ==============================================================================

import atexit
import contextlib
import gc
import logging
import os
import shutil
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote as _url_quote

try:
    from ...ai_log import get_logger as _get_ai_logger
    _log = _get_ai_logger("chroma_store")
except Exception:
    _log = logging.getLogger("telua.chroma_store")

from ..base import (
    DEFAULT_COLLECTION_NAME,
    VectorDB,
    clean_tag,
    parse_shard_key,
    shard_key,
)
from ..bm25_index import (
    ShardBM25Index,
    merge_bm25_shard_hits,
    merge_hybrid_rrf,
)
from ..reranker import candidate_pool_size, rerank_hits
from ..utils import (
    VDB_SQL_BATCH_SIZE,
    resolve_search_params,
)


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
        # Chroma >= 0.4 schema: collections -> segments -> embeddings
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
        # Fallback for older/minimal Chroma schemas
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
    """Pause a background sync writer while any VectorDB query() is in flight.

    Returns True once no queries are active, or False if timed out / cancelled.
    """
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


_BM25_POOL_LOCK = threading.Lock()
_BM25_POOL: Optional[ThreadPoolExecutor] = None
_BM25_WARMUP_LOCK = threading.Lock()
_BM25_WARMUP_STATE: Dict[str, bool] = {"running": False}


def _get_bm25_pool() -> ThreadPoolExecutor:
    """Return a dedicated, bounded ThreadPoolExecutor exclusively for BM25 snapshot rebuilds."""
    global _BM25_POOL
    with _BM25_POOL_LOCK:
        if _BM25_POOL is None:
            _BM25_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="telua-bm25")
            atexit.register(_shutdown_bm25_pool)
        return _BM25_POOL


def _shutdown_bm25_pool() -> None:
    global _BM25_POOL
    with _BM25_POOL_LOCK:
        pool = _BM25_POOL
        _BM25_POOL = None
    if pool is not None:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            pool.shutdown(wait=False)
        except Exception as _exc:
            _log.debug("_shutdown_bm25_pool ignored error: %s", _exc, exc_info=True)


_QUERY_EMB_CACHE_LOCK = threading.Lock()
_QUERY_EMB_CACHE: "OrderedDict[Tuple[str, str, str], List[float]]" = OrderedDict()
_QUERY_EMB_CACHE_MAX = 256


def clear_query_embedding_cache() -> None:
    """Clear the in-memory LRU cache of query embeddings."""
    with _QUERY_EMB_CACHE_LOCK:
        _QUERY_EMB_CACHE.clear()


def _stop_chroma_client(client: Any) -> None:
    """Stop a ChromaDB client's Rust/SQLite system AND evict it from SharedSystemClient's global cache.

    In ChromaDB >= 1.0, calling ``_system.stop()`` without evicting the entry from
    ``SharedSystemClient._identifier_to_system`` leaves a dead singleton in the global
    registry, causing ``ValueError: Could not connect to tenant default_tenant`` when a
    shard at the same path is recreated (e.g. after Wipe, Drop, Auto-Repair, or Model Switch).
    """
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


class ChromaVectorDB(VectorDB):
    """Persistent, sharded ChromaDB backend."""

    backend_name = "chroma"

    def __init__(self, base_dir: Optional[Path] = None, config: Optional[Dict[str, Any]] = None):
        super().__init__(base_dir=base_dir, config=config)
        self._lock = threading.Lock()
        self._clients: Dict[str, object] = {}
        self._bm25_indices: Dict[str, ShardBM25Index] = {}
        self._shard_locks: Dict[str, threading.RLock] = {}
        self._auto_recovered_shards: set = set()

    def consume_recovered_shards(self) -> set:
        """Return and clear shard keys that were auto-dropped & recreated due to HNSW corruption."""
        with self._lock:
            out = set(self._auto_recovered_shards)
            self._auto_recovered_shards.clear()
            return out

    def _auto_recover_corrupted_shard(
        self,
        project: str,
        aosp_version: str,
        collection_name: str,
        shard_part: int,
        exc: BaseException,
    ):
        """Quarantine a corrupted re-syncable ChromaDB shard (rename, never delete) and recreate cleanly.

        Preserves `code_graph.db` and refuses to touch non-resyncable shards (e.g. `work_experience`).
        """
        proj_tag = clean_tag(project, "")
        sk = shard_key(project, aosp_version, part=shard_part)
        if proj_tag in _NON_RESYNCABLE_PROJECTS:
            _log.warning(
                "ChromaDB corruption on non-resyncable shard '%s' (%s) — refusing auto-quarantine to protect manual notes.",
                sk,
                exc,
            )
            raise exc

        target = (self.shards_dir / sk).resolve()
        with self._lock:
            client = self._clients.pop(str(target), None)
            self._bm25_indices.pop(str(target), None)
        if client is not None:
            _stop_chroma_client(client)
            del client
            gc.collect()

        ts = time.strftime("%Y%m%d-%H%M%S")
        quarantine = self.shards_dir / f"{sk}.corrupt-{ts}"
        suffix = 1
        while quarantine.exists():
            quarantine = self.shards_dir / f"{sk}.corrupt-{ts}-{suffix}"
            suffix += 1

        if target.is_dir():
            try:
                target.rename(quarantine)
            except OSError as rename_exc:
                _log.error(
                    "Failed to quarantine corrupted shard '%s' -> '%s': %s",
                    target,
                    quarantine,
                    rename_exc,
                )
                raise exc from rename_exc

            # Preserve code_graph.db inside the recreated shard directory if present
            old_cg = quarantine / "code_graph.db"
            if old_cg.is_file():
                target.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(old_cg), str(target / "code_graph.db"))
                except OSError:
                    pass

        _log.warning(
            "ChromaDB HNSW corruption on shard '%s' (%s) — quarantined to '%s' & recreating clean shard.",
            sk,
            exc,
            quarantine.name,
        )
        with self._lock:
            self._auto_recovered_shards.add(sk)
        self._emit_bm25_ui_event(
            f"🩹 Quarantined corrupted ChromaDB shard [{sk}] → {quarantine.name} & recreated cleanly"
        )
        return self._get_collection(project, aosp_version, collection_name, shard_part=shard_part)

    def _get_shard_lock(self, key: str) -> threading.RLock:
        k = str(key or "default")
        with self._lock:
            lk = self._shard_locks.get(k)
            if lk is None:
                lk = threading.RLock()
                self._shard_locks[k] = lk
            return lk

    def _open_collection(self, db_path: Path, collection_name: str):
        client = self._get_client(db_path)
        ef = self._get_embedding_fn()
        if ef is not None:
            return client.get_or_create_collection(name=collection_name, embedding_function=ef)
        return client.get_or_create_collection(name=collection_name)

    def _get_bm25_index(self, db_path: Path, shard_name: str) -> ShardBM25Index:
        key = str(db_path.resolve())
        with self._lock:
            idx = self._bm25_indices.get(key)
            if idx is None:
                idx = ShardBM25Index(db_path, shard_name)
                self._bm25_indices[key] = idx
            return idx

    def _invalidate_bm25(self, db_path: Path) -> None:
        name = "legacy" if db_path.resolve() == self.base_dir.resolve() else db_path.name
        self._get_bm25_index(db_path, name).invalidate()

    def _emit_bm25_ui_event(self, msg: str, running: Optional[bool] = None) -> None:
        """Push a concise BM25s progress line into the Web UI live BM25s & sync activity feed."""
        try:
            from ...telua_mcp_skill import _prog_bm25_event
            _prog_bm25_event(msg, running=running)
        except Exception as _exc:
            _log.debug("_emit_bm25_ui_event ignored error: %s", _exc, exc_info=True)

    def _warmup_single_shard(self, key: str, path: Path, collection_name: str) -> Tuple[str, int]:
        col = self._open_collection(path, collection_name)
        cnt = int(col.count())
        if cnt <= 0:
            # Removes any snapshot left over from before the shard was emptied
            self._get_bm25_index(path, key).ensure_synced_with_collection(col)
            return "skipped", 0
        self._emit_bm25_ui_event(f"⚡ BM25s building [{key}] ({cnt:,} docs)…", running=True)
        idx = self._get_bm25_index(path, key)
        idx.ensure_synced_with_collection(col)
        self._emit_bm25_ui_event(f"⚡ BM25s READY [{key}] ({cnt:,} docs)")
        return "rebuilt", cnt

    def warmup_bm25_snapshots(
        self,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        per_shard_timeout_s: float = 120.0,
        shard_keys: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Rebuild/verify the BM25 sidecar snapshot of existing shards on a dedicated bounded thread pool.

        When `shard_keys` is provided, warms only those matching shards (used right after each
        individual source finishes syncing so BM25s is ready immediately without waiting for
        remaining large sources). Never raises.
        """
        summary: Dict[str, Any] = {"rebuilt": 0, "skipped": 0, "failed": 0, "timed_out": 0, "shards": []}
        key_filter = {str(k).strip() for k in (shard_keys or []) if str(k).strip()}
        pool = _get_bm25_pool()
        # Submit matching shards up front so both BM25 workers stay busy
        futures = [
            (key, pool.submit(self._warmup_single_shard, key, path, collection_name))
            for key, path, _is_legacy in self._iter_existing_shards()
            if not key_filter or key in key_filter
        ]
        for key, fut in futures:
            try:
                status, cnt = fut.result(timeout=max(5.0, float(per_shard_timeout_s)))
                if status == "skipped":
                    summary["skipped"] += 1
                else:
                    summary["rebuilt"] += 1
                    summary["shards"].append({"shard": key, "docs": cnt})
            except FutureTimeoutError:
                summary["failed"] += 1
                summary["timed_out"] += 1
                msg = f"{key}: TimeoutError: exceeded {int(per_shard_timeout_s)}s per-shard BM25 warmup limit"
                summary.setdefault("errors", []).append(msg)
                self._emit_bm25_ui_event(f"⚠️ BM25s timeout [{key}] (>{int(per_shard_timeout_s)}s)")
            except Exception as exc:
                summary["failed"] += 1
                summary.setdefault("errors", []).append(f"{key}: {type(exc).__name__}: {exc}")
                self._emit_bm25_ui_event(f"❌ BM25s failed [{key}]: {str(exc)[:120]}")
        return summary

    def warmup_bm25_snapshots_async(
        self,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        per_shard_timeout_s: float = 120.0,
        shard_keys: Optional[List[str]] = None,
        is_final: Optional[bool] = None,
    ) -> bool:
        """Schedule BM25 warmup asynchronously on the dedicated BM25 thread pool.

        Targeted per-source calls (`shard_keys=[...]`, `is_final=False`) run immediately on
        the BM25 pool without blocking the final post-sync warmup. Final post-sync calls
        (`is_final=True`, or `shard_keys=None`) clear `bm25_running=False` when done.
        """
        targeted = bool(shard_keys)
        final_run = (not targeted) if is_final is None else bool(is_final)
        if final_run:
            with _BM25_WARMUP_LOCK:
                if _BM25_WARMUP_STATE["running"]:
                    return False
                _BM25_WARMUP_STATE["running"] = True
        # Mark bm25_running=True synchronously BEFORE returning so frontend keeps polling
        # until BM25s finishes writing to disk and refreshes db_usage sizes.
        tag_start = f"({','.join(shard_keys[:3])})" if targeted else "(all shards)"
        self._emit_bm25_ui_event(f"⚡ BM25s warmup queued {tag_start}…", running=True)
        try:
            from ...ai_log import get_logger as _get_ai_logger
            _bm25_log = _get_ai_logger("bm25s")
        except Exception:
            _bm25_log = None
        if _bm25_log is not None:
            _bm25_log.info("[Telua BM25s] START %s final=%s", tag_start, final_run)

        def _bg() -> None:
            t0 = time.monotonic()
            try:
                res = self.warmup_bm25_snapshots(
                    collection_name=collection_name,
                    per_shard_timeout_s=per_shard_timeout_s,
                    shard_keys=shard_keys,
                )
                elapsed_s = round(time.monotonic() - t0, 1)
                tag = f"post-sync({','.join(shard_keys[:3])})" if (targeted and final_run) else (
                    f"per-source({','.join(shard_keys[:3])})" if targeted else "post-sync"
                )
                print(f"[Telua BM25s] {tag} warmup done ({elapsed_s}s): {res}", flush=True)
                if _bm25_log is not None:
                    _bm25_log.info("[Telua BM25s] DONE %s elapsed=%.1fs res=%s", tag, elapsed_s, res)
                # Refresh & persist disk usage BEFORE flipping bm25_running=False so the
                # frontend's post-warmup loadAIMcpStatus() immediately sees real BM25s sizes.
                try:
                    from ...telua_mcp_skill import get_vectordb_disk_usage
                    get_vectordb_disk_usage(refresh=True)
                except Exception as _exc:
                    _log.debug("_bg ignored error: %s", _exc, exc_info=True)
                self._emit_bm25_ui_event(
                    f"✅ BM25s {tag} done: {res.get('rebuilt', 0)} rebuilt, {res.get('skipped', 0)} skipped"
                    + (f", {res.get('failed', 0)} failed" if res.get("failed") else ""),
                    running=None,
                )
                # Sync Code Graph incrementally right after final BM25s warmup finishes
                # (keep UI polling alive until ✅ Code Graph ... done is emitted).
                if final_run:
                    try:
                        from ..code_graph import sync_code_graph_after_bm25
                        sync_code_graph_after_bm25(vdb=self, shard_keys=shard_keys)
                    except Exception as _cg_exc:
                        _log.error("[Telua CodeGraph] post-bm25 hook error: %s", _cg_exc, exc_info=True)
                        if _bm25_log is not None:
                            _bm25_log.error("[Telua CodeGraph] post-bm25 hook error: %s", _cg_exc, exc_info=True)
                        self._emit_bm25_ui_event(f"❌ Code Graph hook error: {type(_cg_exc).__name__}: {str(_cg_exc)[:120]}", running=None)
                    finally:
                        self._emit_bm25_ui_event("🏁 Post-sync indexing finished.", running=False)
            except Exception as exc:
                print(f"[Telua BM25s] warmup error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                if _bm25_log is not None:
                    _bm25_log.error("[Telua BM25s] ERROR %s: %s", type(exc).__name__, exc)
                self._emit_bm25_ui_event(f"❌ BM25s warmup error: {str(exc)[:140]}", running=False if final_run else None)
            finally:
                if final_run:
                    with _BM25_WARMUP_LOCK:
                        _BM25_WARMUP_STATE["running"] = False

        threading.Thread(target=_bg, name="telua-bm25-coord", daemon=True).start()
        return True

    @property
    def shards_dir(self) -> Path:
        return self.base_dir / "shards"

    def is_available(self) -> Tuple[bool, str]:
        try:
            import chromadb  # noqa: F401
            return True, ""
        except ImportError:
            return False, "chromadb package not installed. Run: pip install chromadb"

    def _get_client(self, db_path: Path):
        key = str(db_path.resolve())
        with self._lock:
            client = self._clients.get(key)
            if client is not None:
                return client
            healthy, warn = _inspect_shard_health(db_path)
            if not healthy:
                raise RuntimeError(f"Refusing to open corrupted ChromaDB shard '{db_path.name}': {warn}")
            import chromadb
            db_path.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(path=str(db_path))
            self._clients[key] = client
            return client

    def _get_embedding_fn(self):
        cfg = self.config if isinstance(self.config, dict) else {}
        embed_cfg = cfg.get("embedding") if isinstance(cfg.get("embedding"), dict) else None
        if not embed_cfg:
            return None
        from ..embeddings import get_chroma_embedding_function
        return get_chroma_embedding_function(embed_cfg)

    def _get_collection(self, project: str, aosp_version: str, collection_name: str, shard_part: int = 0):
        sk = shard_key(project, aosp_version, part=shard_part)
        client = self._get_client(self.shards_dir / sk)
        ef = self._get_embedding_fn()
        kwargs: Dict[str, Any] = {
            "name": collection_name,
            "metadata": {
                "description": f"Telua Sharded Knowledge Base ({sk})",
                "project": clean_tag(project, "aosp_aaos"),
                "aosp_version": clean_tag(aosp_version, ""),
            },
        }
        if ef is not None:
            kwargs["embedding_function"] = ef
        return client.get_or_create_collection(**kwargs)

    def _iter_existing_shards(self) -> List[Tuple[str, Path, bool]]:
        out: List[Tuple[str, Path, bool]] = []
        if self.shards_dir.is_dir():
            for child in sorted(self.shards_dir.iterdir()):
                if ".corrupt-" in child.name:
                    continue
                if child.is_dir() and (child / "chroma.sqlite3").is_file():
                    out.append((child.name, child, False))
        if (self.base_dir / "chroma.sqlite3").is_file():
            out.append(("legacy", self.base_dir, True))
        return out

    def _matching_shards(self, project: str = "", aosp_version: str = "") -> List[Tuple[str, Path, bool]]:
        p = clean_tag(project, "")
        v = clean_tag(aosp_version, "")
        all_dbs = self._iter_existing_shards()
        if not p and not v:
            return all_dbs

        matched: List[Tuple[str, Path, bool]] = []
        for key, path, is_legacy in all_dbs:
            if is_legacy:
                matched.append((key, path, True))
                continue
            sp, sv = parse_shard_key(key)
            if p and sp != p:
                continue
            if v and sv != v:
                continue
            matched.append((key, path, False))
        return matched

    def _query_embedding_cache_key(self, query_text: str, col: Any = None) -> Tuple[str, str, str]:
        cfg = self.config if isinstance(self.config, dict) else {}
        emb = cfg.get("embedding") if isinstance(cfg.get("embedding"), dict) else {}
        model = str(emb.get("model") or "").strip().lower()
        if not model and col is not None:
            ef = getattr(col, "_embedding_function", None)
            if ef is not None:
                ef_name = getattr(ef, "name", None)
                try:
                    model = str(ef_name() if callable(ef_name) else type(ef).__name__).strip().lower()
                except Exception:
                    model = type(ef).__name__.lower()
        if not model:
            model = "default"
        variant = ""
        if "gemini" in model:
            variant = f"{emb.get('gemini_model_id') or ''}:{emb.get('gemini_dims') or ''}"
        elif "bge" in model:
            variant = str(emb.get("bge_runtime") or "")
        return (model, variant, query_text)

    def _get_or_compute_query_embedding(self, query_text: str, col: Any = None) -> Optional[List[float]]:
        """Return cached query embedding for (model, variant, query_text), or compute & cache it off-lock."""
        key = self._query_embedding_cache_key(query_text, col=col)
        with _QUERY_EMB_CACHE_LOCK:
            hit = _QUERY_EMB_CACHE.get(key)
            if hit is not None:
                _QUERY_EMB_CACHE.move_to_end(key)
                return hit
        pre_embs = self._compute_embeddings_off_lock([query_text], col=col)
        if not pre_embs:
            return None
        vec = pre_embs[0]
        with _QUERY_EMB_CACHE_LOCK:
            _QUERY_EMB_CACHE[key] = vec
            _QUERY_EMB_CACHE.move_to_end(key)
            while len(_QUERY_EMB_CACHE) > _QUERY_EMB_CACHE_MAX:
                _QUERY_EMB_CACHE.popitem(last=False)
        return vec

    def _compute_embeddings_off_lock(self, texts: List[str], col: Any = None) -> Optional[List[List[float]]]:
        """Compute embeddings OUTSIDE per-shard RLock so CPU/API embedding never blocks concurrent queries."""
        if not texts:
            return None
        ef = self._get_embedding_fn()
        if ef is None and col is not None:
            ef = getattr(col, "_embedding_function", None)
        if not callable(ef):
            return None
        try:
            raw = ef(texts)
            if raw is None or len(raw) != len(texts):
                return None
            return [e.tolist() if hasattr(e, "tolist") else list(e) for e in raw]
        except Exception:
            return None

    def upsert(
        self,
        ids: List[str],
        documents: List[str],
        metadatas: List[Dict],
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        embeddings: Optional[List[List[float]]] = None,
        shard_part: int = 0,
    ) -> None:
        if not ids:
            return
        sk = shard_key(project, aosp_version, part=shard_part)
        # Pre-compute embeddings OUTSIDE the shard lock so heavy ONNX/API embedding (1-30s)
        # never blocks concurrent AI Agent query() calls on this shard.
        try:
            col = self._get_collection(project, aosp_version, collection_name, shard_part=shard_part)
        except Exception as exc:
            if not is_hnsw_corruption_error(exc):
                raise
            with self._get_shard_lock(sk):
                col = self._auto_recover_corrupted_shard(project, aosp_version, collection_name, shard_part, exc)
        if embeddings is None:
            embeddings = self._compute_embeddings_off_lock(documents, col=col)
        kwargs: Dict[str, Any] = {"ids": ids, "documents": documents, "metadatas": metadatas}
        if embeddings is not None:
            kwargs["embeddings"] = embeddings
        with self._get_shard_lock(sk):
            try:
                _with_sqlite_retry(lambda: col.upsert(**kwargs))
            except Exception as exc:
                if not is_hnsw_corruption_error(exc):
                    raise
                col = self._auto_recover_corrupted_shard(project, aosp_version, collection_name, shard_part, exc)
                _with_sqlite_retry(lambda: col.upsert(**kwargs))
            self._invalidate_bm25(self.shards_dir / sk)

    def add(
        self,
        doc_id: str,
        document: str,
        metadata: Dict,
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        embedding: Optional[List[float]] = None,
    ) -> str:
        sk = shard_key(project, aosp_version)
        col = self._get_collection(project, aosp_version, collection_name)
        embs = [embedding] if embedding is not None else self._compute_embeddings_off_lock([document], col=col)
        kwargs: Dict[str, Any] = {"ids": [doc_id], "documents": [document], "metadatas": [metadata]}
        if embs is not None:
            kwargs["embeddings"] = embs
        with self._get_shard_lock(sk):
            _with_sqlite_retry(lambda: col.add(**kwargs))
            self._invalidate_bm25(self.shards_dir / sk)
        return sk

    def query(
        self,
        query_text: str,
        n_results: int = 4,
        project: str = "",
        aosp_version: str = "",
        source_id: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        search_mode: str = "hybrid",
        alpha: float = 0.5,
        query_embedding: Optional[List[float]] = None,
    ) -> Tuple[List[dict], List[str]]:
        """Query matching ChromaDB shard(s) using Hybrid (parallel Vector + BM25s RRF), Vector, or Keyword mode."""
        with _active_query_guard():
            return self._query_impl(
                query_text=query_text,
                n_results=n_results,
                project=project,
                aosp_version=aosp_version,
                source_id=source_id,
                collection_name=collection_name,
                search_mode=search_mode,
                alpha=alpha,
                query_embedding=query_embedding,
            )

    def get_last_query_warnings(self) -> List[str]:
        """Return per-shard/branch warnings captured during this thread's most recent query()."""
        tl = getattr(self, "_last_query_warnings", None)
        return list(getattr(tl, "items", []) or []) if tl is not None else []

    def _set_last_query_warnings(self, items: List[str]) -> None:
        tl = getattr(self, "_last_query_warnings", None)
        if tl is None:
            tl = threading.local()
            self._last_query_warnings = tl
        tl.items = list(items)

    def _query_impl(
        self,
        query_text: str,
        n_results: int = 4,
        project: str = "",
        aosp_version: str = "",
        source_id: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        search_mode: str = "hybrid",
        alpha: float = 0.5,
        query_embedding: Optional[List[float]] = None,
    ) -> Tuple[List[dict], List[str]]:
        dbs = self._matching_shards(project=project, aosp_version=aosp_version)
        if not dbs:
            return [], []

        _mode, eff_alpha, use_vector, use_bm25 = resolve_search_params(search_mode, alpha, query_text)
        fetch_k = max(candidate_pool_size(n_results), n_results * 2, 8) if (use_vector and use_bm25) else n_results

        warnings: List[str] = []
        warn_lock = threading.Lock()

        def _record_warning(msg: str) -> None:
            with warn_lock:
                warnings.append(msg)

        self._set_last_query_warnings([])

        sync_active = _is_vectordb_sync_running()
        _sync_lock_timeout_s = 0.25

        queried: List[str] = []
        shard_cols: List[Tuple[str, Path, bool, Any, int]] = []
        for key, path, is_legacy in dbs:
            try:
                # Fast read-only SQLite pre-check skips empty shards in <1ms without touching locks or HNSW
                fast_cnt = _sqlite_collection_count(path, collection_name)
                if fast_cnt == 0:
                    continue
                slock = self._get_shard_lock(key)
                acquired = slock.acquire(timeout=_sync_lock_timeout_s) if sync_active else slock.acquire()
                if not acquired:
                    _record_warning(f"shard '{key}' busy (sync writing) — skipped; other parts queried")
                    continue
                try:
                    col = self._open_collection(path, collection_name)
                    cnt = fast_cnt if (fast_cnt is not None and fast_cnt > 0) else int(_with_sqlite_retry(lambda: col.count()))
                finally:
                    slock.release()
                if cnt <= 0:
                    continue
                queried.append(key)
                shard_cols.append((key, path, is_legacy, col, cnt))
            except Exception as exc:
                w = f"shard open failed on '{key}': {type(exc).__name__}: {exc}"
                _record_warning(w)
                print(f"[Telua ChromaDB] {w}", file=sys.stderr, flush=True)
                continue

        if not shard_cols:
            self._set_last_query_warnings(warnings)
            return [], []

        # Pre-compute query embedding ONCE outside per-shard locks (with LRU cache keyed by model + query)
        # so repeated queries skip redundant ONNX CPU work or Gemini Embedding API calls.
        eff_query_embedding = query_embedding
        if use_vector and eff_query_embedding is None:
            eff_query_embedding = self._get_or_compute_query_embedding(query_text, col=shard_cols[0][3])

        def _query_one_vector_shard(entry: Tuple[str, Path, bool, Any, int]) -> List[dict]:
            key, _path, is_legacy, col, cnt = entry
            hits: List[dict] = []
            try:
                where = _chroma_where(
                    project=project if is_legacy else "",
                    aosp_version=aosp_version if is_legacy else "",
                    source_id=source_id,
                )
                q_kwargs: Dict[str, Any] = {"n_results": min(fetch_k, cnt)}
                if eff_query_embedding is not None:
                    q_kwargs["query_embeddings"] = [eff_query_embedding]
                else:
                    q_kwargs["query_texts"] = [query_text]
                if where:
                    q_kwargs["where"] = where
                slock = self._get_shard_lock(key)
                acquired = slock.acquire(timeout=_sync_lock_timeout_s) if sync_active else slock.acquire()
                if not acquired:
                    _record_warning(f"shard '{key}' busy (sync writing) — skipped; other parts queried")
                    return []
                try:
                    res = _with_sqlite_retry(lambda: col.query(**q_kwargs))
                finally:
                    slock.release()
                ids_out = (res.get("ids") or [[]])[0]
                docs = (res.get("documents") or [[]])[0]
                metas = (res.get("metadatas") or [[]])[0]
                dists = (res.get("distances") or [[]])[0]
                for idx, (doc, meta) in enumerate(zip(docs, metas)):
                    dist = float(dists[idx]) if idx < len(dists) and dists[idx] is not None else 0.0
                    doc_id = str(ids_out[idx]) if idx < len(ids_out) else ""
                    hits.append({
                        "id": doc_id,
                        "text": doc,
                        "meta": meta or {},
                        "distance": dist,
                        "shard": key,
                        "search_engine": "vector",
                    })
            except Exception as exc:
                w = f"vector failed on shard '{key}': {type(exc).__name__}: {exc}"
                _record_warning(w)
                print(f"[Telua ChromaDB] {w}", file=sys.stderr, flush=True)
            return hits

        def _run_vector_search() -> List[dict]:
            v_hits: List[dict] = []
            if len(shard_cols) >= 3:
                with ThreadPoolExecutor(max_workers=min(4, len(shard_cols)), thread_name_prefix="telua-vec-sh") as vex:
                    for part_hits in vex.map(_query_one_vector_shard, shard_cols):
                        v_hits.extend(part_hits)
            else:
                for entry in shard_cols:
                    v_hits.extend(_query_one_vector_shard(entry))
            v_hits.sort(key=lambda h: h["distance"])
            return v_hits

        def _query_one_bm25_shard(entry: Tuple[str, Path, bool, Any, int]) -> List[dict]:
            key, path, is_legacy, col, _cnt = entry
            try:
                bm25_idx = self._get_bm25_index(path, key)
                # Avoid a heavy BM25s rebuild while sync is writing batches: serve the
                # in-memory snapshot, or load the last saved one (possibly outdated).
                if sync_active:
                    bm25_idx.load_stale_snapshot()
                else:
                    # ShardBM25Index builds snapshots off-lock; allow async rebuild so live queries
                    # serve the existing snapshot immediately instead of blocking on a rebuild.
                    bm25_idx.ensure_synced_with_collection(col, allow_async_rebuild=True)
                return list(
                    bm25_idx.query(
                        query_text=query_text,
                        n_results=fetch_k,
                        source_id=source_id,
                        project=project if is_legacy else "",
                        aosp_version=aosp_version if is_legacy else "",
                    )
                )
            except Exception as exc:
                w = f"bm25 failed on shard '{key}': {type(exc).__name__}: {exc}"
                _record_warning(w)
                print(f"[Telua BM25s] {w}", file=sys.stderr, flush=True)
                return []

        def _run_bm25_search() -> List[dict]:
            per_shard_hits: List[List[dict]] = []
            if len(shard_cols) >= 3:
                with ThreadPoolExecutor(max_workers=min(4, len(shard_cols)), thread_name_prefix="telua-bm25-sh") as bex:
                    for part_hits in bex.map(_query_one_bm25_shard, shard_cols):
                        if part_hits:
                            per_shard_hits.append(part_hits)
            else:
                for entry in shard_cols:
                    part_hits = _query_one_bm25_shard(entry)
                    if part_hits:
                        per_shard_hits.append(part_hits)
            return merge_bm25_shard_hits(per_shard_hits)

        if use_vector and use_bm25:
            # Parallel 2-thread execution: VectorDB + BM25s sidecar, then Weighted RRF merge
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="telua-hybrid") as ex:
                fut_vec = ex.submit(_run_vector_search)
                fut_bm25 = ex.submit(_run_bm25_search)
                vec_hits = fut_vec.result()
                bm25_hits = fut_bm25.result()
            self._set_last_query_warnings(warnings)
            if bm25_hits and vec_hits:
                # Wide RRF pool -> second-stage rerank -> top-N (TELUA_RERANK=off keeps pure RRF)
                pool = candidate_pool_size(n_results)
                merged = merge_hybrid_rrf(vec_hits, bm25_hits, alpha=eff_alpha, n_results=pool)
                return rerank_hits(query_text, merged, n_results), queried
            if bm25_hits:
                return bm25_hits[:n_results], queried
            return vec_hits[:n_results], queried

        if use_bm25:
            res_bm25 = _run_bm25_search()[:n_results]
            self._set_last_query_warnings(warnings)
            return res_bm25, queried

        res_vec = _run_vector_search()[:n_results]
        self._set_last_query_warnings(warnings)
        return res_vec, queried

    def delete_ids(
        self,
        ids: List[str],
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        shard_part: int = 0,
    ) -> int:
        if not ids:
            return 0
        sk = shard_key(project, aosp_version, part=shard_part)
        db_path = self.shards_dir / sk
        if not (db_path / "chroma.sqlite3").is_file():
            return 0
        # Errors propagate so the sync writer can keep these files queued for retry
        with self._get_shard_lock(sk):
            col = self._get_collection(project, aosp_version, collection_name, shard_part=shard_part)
            before = int(_with_sqlite_retry(lambda: col.count()))
            unique_ids = list(dict.fromkeys(ids))
            # Chunked delete (shared VDB_SQL_BATCH_SIZE define): huge id lists
            # overflow SQLite's bind-variable limit just like giant get() calls.
            try:
                for i in range(0, len(unique_ids), VDB_SQL_BATCH_SIZE):
                    batch = unique_ids[i:i + VDB_SQL_BATCH_SIZE]
                    _with_sqlite_retry(lambda b=batch: col.delete(ids=b))
            finally:
                # A partial delete still changes the collection
                self._invalidate_bm25(db_path)
            after = int(_with_sqlite_retry(lambda: col.count()))
            if after == 0:
                self._get_bm25_index(db_path, sk).invalidate(drop_snapshot=True)
            return max(0, before - after)

    def delete_by_source(
        self,
        source_id: str,
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> int:
        sid = clean_tag(source_id, "")
        if not sid:
            return 0
        deleted = 0
        errors: List[str] = []
        for _key, path, _is_legacy in self._matching_shards(project=project, aosp_version=aosp_version):
            try:
                with self._get_shard_lock(_key):
                    col = self._open_collection(path, collection_name)
                    before = int(_with_sqlite_retry(lambda: col.count()))
                    try:
                        _with_sqlite_retry(lambda: col.delete(where={"source_id": sid}))
                    finally:
                        self._invalidate_bm25(path)
                    after = int(_with_sqlite_retry(lambda: col.count()))
                    if after == 0:
                        self._get_bm25_index(path, _key).invalidate(drop_snapshot=True)
                    deleted += max(0, before - after)
            except Exception as exc:
                _log.warning("delete_by_source('%s') failed on shard '%s': %s", sid, _key, exc)
                errors.append(f"{_key}: {exc}")
        if errors:
            raise RuntimeError(
                f"delete_by_source('{sid}') failed on {len(errors)} shard(s): {'; '.join(errors)}"
            )
        return deleted

    def drop_shard(
        self,
        project: str,
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        shard_part: int = 0,
    ) -> bool:
        import gc
        sk = shard_key(project, aosp_version, part=shard_part)
        target = (self.shards_dir / sk).resolve()
        with self._lock:
            client = self._clients.pop(str(target), None)
            self._bm25_indices.pop(str(target), None)
        if client is not None:
            _stop_chroma_client(client)
            del client
            gc.collect()
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            return not target.exists()
        return False

    def status(self, collection_name: str = DEFAULT_COLLECTION_NAME) -> dict:
        ok, err = self.is_available()
        if not ok:
            return {
                "ok": True,
                "backend": self.backend_name,
                "installed": False,
                "error": err,
                "doc_count": 0,
                "shards": [],
                "shard_count": 0,
                "collections": [],
                "path": str(self.shards_dir),
            }

        shards_info = []
        corrupted_shards = []
        total_docs = 0
        for key, path, is_legacy in self._iter_existing_shards():
            healthy, warn = _inspect_shard_health(path)
            # Fast, non-blocking count directly via read-only SQLite (never mmaps HNSW link_lists.bin)
            cnt = _sqlite_collection_count(path, collection_name)
            if cnt is None:
                cnt = 0
                if healthy:
                    try:
                        client = self._get_client(path)
                        ef = self._get_embedding_fn()
                        col = client.get_or_create_collection(name=collection_name, embedding_function=ef) if ef is not None else client.get_or_create_collection(name=collection_name)
                        cnt = int(col.count())
                    except Exception:
                        cnt = 0
            sp, sv = ("legacy", "") if is_legacy else parse_shard_key(key)
            total_docs += cnt
            if not healthy:
                corrupted_shards.append({"key": key, "warning": warn})
            shards_info.append({
                "key": key,
                "project": sp,
                "aosp_version": sv,
                "doc_count": cnt,
                "path": str(path),
                "is_legacy": is_legacy,
                "corrupted": not healthy,
                "warning": warn,
            })

        return {
            "ok": True,
            "backend": self.backend_name,
            "installed": True,
            "collection": collection_name,
            "collections": [collection_name],
            "doc_count": total_docs,
            "shards": shards_info,
            "shard_count": len(shards_info),
            "corrupted_shards": corrupted_shards,
            "path": str(self.shards_dir),
        }

    def close(self) -> None:
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            _stop_chroma_client(client)
        gc.collect()
