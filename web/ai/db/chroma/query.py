"""Parallel Hybrid Vector + BM25s query execution and RRF/reranker pipeline for ChromaVectorDB."""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..base import DEFAULT_COLLECTION_NAME
from ..bm25_index import merge_bm25_shard_hits, merge_hybrid_rrf
from ..reranker import candidate_pool_size, rerank_hits
from ..timing import timed
from ..utils import resolve_search_params
from .health import (
    _chroma_where,
    _is_vectordb_sync_running,
    _sqlite_collection_count,
    _with_sqlite_retry,
)


def execute_chroma_query(
    store: Any,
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
    """Run sharded Hybrid (Vector + BM25s), Vector-only, or Keyword-only query on *store*."""
    dbs = store._matching_shards(project=project, aosp_version=aosp_version)
    if not dbs:
        return [], []

    _mode, eff_alpha, use_vector, use_bm25 = resolve_search_params(search_mode, alpha, query_text)
    fetch_k = max(candidate_pool_size(n_results), n_results * 2, 8) if (use_vector and use_bm25) else n_results

    warnings: List[str] = []
    warn_lock = threading.Lock()

    def _record_warning(msg: str) -> None:
        with warn_lock:
            warnings.append(msg)

    store._set_last_query_warnings([])

    # Respect patches on chroma.store._is_vectordb_sync_running in unit tests
    try:
        from . import store as _store_mod
        sync_fn = getattr(_store_mod, "_is_vectordb_sync_running", _is_vectordb_sync_running)
    except Exception:
        sync_fn = _is_vectordb_sync_running
    sync_active = bool(sync_fn())
    lock_timeout_s = 0.25 if sync_active else 5.0

    queried: List[str] = []
    shard_cols: List[Tuple[str, Path, bool, Any, int]] = []
    for key, path, is_legacy in dbs:
        try:
            fast_cnt = _sqlite_collection_count(path, collection_name)
            if fast_cnt == 0:
                continue
            slock = store._get_shard_lock(key)
            acquired = slock.acquire(timeout=lock_timeout_s)
            if not acquired:
                _record_warning(f"shard '{key}' busy (lock timeout {lock_timeout_s:.2f}s) — skipped; other parts queried")
                continue
            try:
                with timed(f"shard open [{key}]"):
                    col = store._open_collection(path, collection_name)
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
        store._set_last_query_warnings(warnings)
        return [], []

    eff_query_embedding = query_embedding
    if use_vector and eff_query_embedding is None:
        with timed("query embedding (includes model load)"):
            eff_query_embedding = store._get_or_compute_query_embedding(query_text, col=shard_cols[0][3])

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
            slock = store._get_shard_lock(key)
            acquired = slock.acquire(timeout=lock_timeout_s)
            if not acquired:
                _record_warning(f"shard '{key}' busy (lock timeout {lock_timeout_s:.2f}s) — skipped; other parts queried")
                return []
            try:
                with timed(f"vector query [{key}]"):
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
            bm25_idx = store._get_bm25_index(path, key)
            if sync_active:
                bm25_idx.load_stale_snapshot()
            else:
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
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="telua-hybrid") as ex:
            fut_vec = ex.submit(_run_vector_search)
            fut_bm25 = ex.submit(_run_bm25_search)
            vec_hits = fut_vec.result()
            bm25_hits = fut_bm25.result()
        store._set_last_query_warnings(warnings)
        if bm25_hits and vec_hits:
            pool = candidate_pool_size(n_results)
            merged = merge_hybrid_rrf(vec_hits, bm25_hits, alpha=eff_alpha, n_results=pool)
            return rerank_hits(query_text, merged, n_results), queried
        if bm25_hits:
            return bm25_hits[:n_results], queried
        return vec_hits[:n_results], queried

    if use_bm25:
        res_bm25 = _run_bm25_search()[:n_results]
        store._set_last_query_warnings(warnings)
        return res_bm25, queried

    res_vec = _run_vector_search()[:n_results]
    store._set_last_query_warnings(warnings)
    return res_vec, queried
