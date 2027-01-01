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
# Modular layout under web/ai/db/chroma/:
#   - health.py : HNSW health check, corruption detection, SQLite retry, reader-priority guard
#   - warmup.py : Dedicated BM25s warmup pool & post-sync Code Graph coordinator
#   - query.py  : Parallel Hybrid Vector + BM25s RRF query & reranking pipeline
#   - store.py  : ChromaVectorDB CRUD, HNSW quarantine recovery, status & backward-compatible exports
# ==============================================================================

import gc
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..base import (
    DEFAULT_COLLECTION_NAME,
    VectorDB,
    clean_tag,
    parse_shard_key,
    shard_key,
)
from ..bm25_index import ShardBM25Index
from ..utils import VDB_SQL_BATCH_SIZE
from .health import (  # noqa: F401
    _HNSW_BIN_NAMES,
    _HNSW_CORRUPT_LOGICAL_BYTES,
    _HNSW_CORRUPTION_MARKERS,
    _NON_RESYNCABLE_PROJECTS,
    _QUERY_ACTIVE_COND,
    _QUERY_ACTIVE_COUNT,
    _QUERY_EMB_CACHE,
    _QUERY_EMB_CACHE_LOCK,
    _QUERY_EMB_CACHE_MAX,
    _active_query_guard,
    _chroma_where,
    _inspect_shard_health,
    _is_vectordb_sync_running,
    _log,
    _sqlite_collection_count,
    _stop_chroma_client,
    _with_sqlite_retry,
    active_query_count,
    clear_query_embedding_cache,
    is_hnsw_corruption_error,
    wait_for_active_queries,
)
from .query import execute_chroma_query
from .warmup import (  # noqa: F401
    _BM25_POOL_LOCK,
    _BM25_WARMUP_LOCK,
    _BM25_WARMUP_STATE,
    _get_bm25_pool,
    _shutdown_bm25_pool,
    emit_bm25_ui_event,
    warmup_bm25_snapshots as _warmup_bm25_snapshots_fn,
    warmup_bm25_snapshots_async as _warmup_bm25_snapshots_async_fn,
    warmup_single_shard as _warmup_single_shard_fn,
)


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
        """Return and clear shard keys that were auto-quarantined & recreated due to HNSW corruption."""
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
        emit_bm25_ui_event(msg, running=running)

    def _warmup_single_shard(self, key: str, path: Path, collection_name: str) -> Tuple[str, int]:
        return _warmup_single_shard_fn(self, key, path, collection_name)

    def warmup_bm25_snapshots(
        self,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        per_shard_timeout_s: float = 120.0,
        shard_keys: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        return _warmup_bm25_snapshots_fn(
            self,
            collection_name=collection_name,
            per_shard_timeout_s=per_shard_timeout_s,
            shard_keys=shard_keys,
        )

    def warmup_bm25_snapshots_async(
        self,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        per_shard_timeout_s: float = 120.0,
        shard_keys: Optional[List[str]] = None,
        is_final: Optional[bool] = None,
    ) -> bool:
        return _warmup_bm25_snapshots_async_fn(
            self,
            collection_name=collection_name,
            per_shard_timeout_s=per_shard_timeout_s,
            shard_keys=shard_keys,
            is_final=is_final,
        )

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
        # Serialize open per-shard (not under global self._lock) so slow HNSW/SQLite init
        # on one shard never blocks concurrent operations on other shards.
        shard_lbl = "legacy" if db_path.resolve() == self.base_dir.resolve() else db_path.name
        with self._get_shard_lock(shard_lbl):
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
            with self._lock:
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
        return execute_chroma_query(
            self,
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
        with self._get_shard_lock(sk):
            col = self._get_collection(project, aosp_version, collection_name, shard_part=shard_part)
            before = int(_with_sqlite_retry(lambda: col.count()))
            unique_ids = list(dict.fromkeys(ids))
            try:
                for i in range(0, len(unique_ids), VDB_SQL_BATCH_SIZE):
                    batch = unique_ids[i:i + VDB_SQL_BATCH_SIZE]
                    _with_sqlite_retry(lambda b=batch: col.delete(ids=b))
            finally:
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
        sk = shard_key(project, aosp_version, part=shard_part)
        target = (self.shards_dir / sk).resolve()
        cg_lock = None
        try:
            from ..code_graph_indexer import _get_db_lock
            cg_lock = _get_db_lock(target / "code_graph.db")
        except Exception:
            cg_lock = None
        with self._get_shard_lock(sk):
            if cg_lock is not None:
                cg_lock.acquire()
            try:
                with self._lock:
                    client = self._clients.pop(str(target), None)
                    self._bm25_indices.pop(str(target), None)
                if client is not None:
                    _stop_chroma_client(client)
                    del client
                    gc.collect()
                if target.is_dir():
                    try:
                        shutil.rmtree(target)
                    except OSError as exc:
                        _log.warning("drop_shard('%s') failed to delete '%s': %s", sk, target, exc)
                        return False
                    return not target.exists()
                return False
            finally:
                if cg_lock is not None:
                    cg_lock.release()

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
            items = list(self._clients.items())
            self._clients.clear()
        base_res = self.base_dir.resolve()
        for path_str, client in items:
            p_res = Path(path_str).resolve()
            shard_lbl = "legacy" if p_res == base_res else p_res.name
            slock = self._get_shard_lock(shard_lbl)
            acquired = slock.acquire(timeout=2.0)
            if not acquired:
                _log.warning("close(): timed out waiting for shard lock '%s'; stopping client anyway.", shard_lbl)
            try:
                _stop_chroma_client(client)
            finally:
                if acquired:
                    slock.release()
        gc.collect()
