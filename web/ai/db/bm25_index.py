#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-12: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-12: Antigravity AI - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# web/ai/db/bm25_index.py — Per-shard BM25s lexical index & Weighted RRF merger.
#
# Layout inside each ChromaDB shard directory (1-to-1 isolation per project+version):
#   ai_agent/data/shards/<project>__<aosp_version>/
#       ├── chroma.sqlite3
#       └── bm25s/
#           ├── docs_meta.json         # ids, documents, metadatas + fingerprint
#           └── index/                 # native bm25s index files (when bm25s installed)
#
# - Automatically uses `bm25s` (ultra-fast vectorized BM25) when installed.
# - Transparently falls back to a zero-dependency pure-Python Okapi BM25 engine
#   with the exact same code-aware tokenizer so environments without `bm25s`
#   still get fast exact-symbol hybrid search.
# ==============================================================================

import json
import math
import re
import shutil
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .timing import timed
from .utils import iter_collection_documents, is_symbol_like_query, matches_meta_filters

import logging
_log = logging.getLogger("telua.ai.bm25_index")

try:
    import bm25s as _bm25s  # type: ignore
    HAS_BM25S = True
except Exception:
    _bm25s = None
    HAS_BM25S = False

_TOKEN_SPLIT_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def tokenize_code(text: str) -> List[str]:
    """Code-aware tokenizer that preserves exact identifiers AND splits CamelCase / snake_case.

    Example:
      'SynthesizeTTSAbortStatusUpdate' ->
      ['synthesizettsabortstatusupdate', 'synthesize', 'tts', 'abort', 'status', 'update']
    """
    raw = str(text or "")
    if not raw:
        return []
    tokens: List[str] = []
    for word in _TOKEN_SPLIT_RE.findall(raw):
        low = word.lower()
        if len(low) >= 2:
            tokens.append(low)
        # Split snake_case and CamelCase sub-parts for partial symbol matches
        if "_" in word or (any(c.isupper() for c in word) and any(c.islower() for c in word)):
            for part in word.split("_"):
                if not part:
                    continue
                for sub in _CAMEL_BOUNDARY_RE.split(part):
                    sub_low = sub.lower()
                    if len(sub_low) >= 2 and sub_low != low:
                        tokens.append(sub_low)
    return tokens


class _PurePythonBM25:
    """Zero-dependency Okapi BM25 fallback used when `bm25s` package is not installed."""

    def __init__(self, tokenized_corpus: List[List[str]], k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.n_docs = len(tokenized_corpus)
        self.doc_freqs: List[Counter] = []
        self.doc_lens: List[int] = []
        df: Counter = Counter()
        total_len = 0
        for toks in tokenized_corpus:
            c = Counter(toks)
            self.doc_freqs.append(c)
            dl = len(toks)
            self.doc_lens.append(dl)
            total_len += dl
            for term in c.keys():
                df[term] += 1
        self.avgdl = (total_len / self.n_docs) if self.n_docs else 1.0
        self.idf: Dict[str, float] = {}
        for term, freq in df.items():
            self.idf[term] = math.log(1.0 + (self.n_docs - freq + 0.5) / (freq + 0.5))

    def search(self, query_tokens: List[str], top_k: int) -> List[Tuple[int, float]]:
        if not self.n_docs or not query_tokens or top_k <= 0:
            return []
        q_terms = list(dict.fromkeys(query_tokens))
        scores: List[Tuple[int, float]] = []
        k1 = self.k1
        b = self.b
        avgdl = self.avgdl or 1.0
        for idx, tf_map in enumerate(self.doc_freqs):
            score = 0.0
            dl = self.doc_lens[idx]
            denom_base = k1 * (1.0 - b + b * (dl / avgdl))
            for term in q_terms:
                tf = tf_map.get(term, 0)
                if tf <= 0:
                    continue
                idf = self.idf.get(term, 0.0)
                score += idf * (tf * (k1 + 1.0)) / (tf + denom_base)
            if score > 0.0:
                scores.append((idx, score))
        scores.sort(key=lambda pair: -pair[1])
        return scores[:top_k]


class ShardBM25Index:
    """Per-shard BM25s (or fallback Okapi BM25) lexical index stored at `<shard_dir>/bm25s/`."""

    def __init__(self, shard_dir: Path, shard_name: str):
        self.shard_dir = Path(shard_dir)
        self.shard_name = shard_name
        self.bm25_dir = self.shard_dir / "bm25s"
        self.meta_file = self.bm25_dir / "docs_meta.json"
        self.index_dir = self.bm25_dir / "index"
        # Present while the on-disk snapshot is older than the collection
        self.stale_file = self.bm25_dir / "stale"
        self._generation: int = 0
        # Bumped on every drop so an in-flight rebuild cannot republish deleted chunks
        self._drop_generation: int = 0
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._dirty: bool = True
        self._doc_count: int = -1
        self._ids: List[str] = []
        self._docs: List[str] = []
        self._metas: List[Dict[str, Any]] = []
        self._retriever: Any = None
        self._engine: str = "none"

    def invalidate(self, drop_snapshot: bool = False) -> None:
        """Mark index dirty so next idle rebuild refreshes it WITHOUT blocking active AI Agent queries.

        When `drop_snapshot=False` (default during VectorDB upsert/sync), the previous in-memory
        BM25 snapshot remains readable at 0 ms while sync writes batches.
        """
        with self._lock:
            self._dirty = True
            self._generation += 1
            if drop_snapshot:
                self._drop_snapshot_locked()
            elif self.bm25_dir.exists():
                self._mark_disk_stale()

    def _drop_snapshot_locked(self) -> None:
        """Forget the snapshot in memory and on disk. The caller must hold self._lock."""
        self._drop_generation += 1
        self._doc_count = -1
        self._ids, self._docs, self._metas = [], [], []
        self._retriever = None
        self._engine = "none"
        shutil.rmtree(self.bm25_dir, ignore_errors=True)

    def _mark_disk_stale(self) -> None:
        """Flag the on-disk snapshot as outdated; delete it if it cannot be flagged."""
        try:
            self.bm25_dir.mkdir(parents=True, exist_ok=True)
            self.stale_file.touch()
        except OSError as exc:
            print(f"[Telua BM25s] cannot flag snapshot of '{self.shard_name}' as stale: {exc}", flush=True)
            shutil.rmtree(self.bm25_dir, ignore_errors=True)

    def load_stale_snapshot(self) -> None:
        """Load the last saved snapshot, even if outdated, when nothing is in memory."""
        with self._lock:
            need_load = self._retriever is None
        if need_load:
            self._try_load_from_disk(None)

    def _build_snapshot_off_lock(
        self,
        ids: List[str],
        docs: List[str],
        metas: List[Dict[str, Any]],
        persist: bool = True,
    ) -> Tuple[List[str], List[str], List[Dict[str, Any]], Any, str]:
        """Build BM25 index completely outside self._lock so concurrent queries never block."""
        new_ids = list(ids)
        new_docs = list(docs)
        new_metas = [m or {} for m in metas]
        cnt = len(new_ids)
        if cnt == 0:
            return new_ids, new_docs, new_metas, None, "empty"

        tokenized = [tokenize_code(d) for d in new_docs]
        if HAS_BM25S and _bm25s is not None:
            try:
                retriever = _bm25s.BM25()
                retriever.index(tokenized, show_progress=False)
                if persist:
                    self._save_snapshot_to_disk(new_ids, new_docs, new_metas, retriever, "bm25s")
                return new_ids, new_docs, new_metas, retriever, "bm25s"
            except Exception as _exc:
                _log.debug("_build_snapshot_off_lock ignored error: %s", _exc, exc_info=True)

        retriever = _PurePythonBM25(tokenized)
        if persist:
            self._save_snapshot_to_disk(new_ids, new_docs, new_metas, None, "pure_bm25")
        return new_ids, new_docs, new_metas, retriever, "pure_bm25"

    def _save_snapshot_to_disk(
        self,
        ids: List[str],
        docs: List[str],
        metas: List[Dict[str, Any]],
        retriever: Any,
        engine: str,
    ) -> bool:
        try:
            self.bm25_dir.mkdir(parents=True, exist_ok=True)
            # Never leave an old native index next to new metadata
            shutil.rmtree(self.index_dir, ignore_errors=True)
            payload = {
                "count": len(ids),
                "engine": engine,
                "ids": ids,
                "docs": docs,
                "metas": metas,
            }
            tmp_meta = self.meta_file.with_suffix(".json.tmp")
            tmp_meta.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp_meta.replace(self.meta_file)
            if retriever is not None and engine == "bm25s":
                self.index_dir.mkdir(parents=True, exist_ok=True)
                retriever.save(str(self.index_dir))
            return True
        except Exception as exc:
            print(f"[Telua BM25s] snapshot save failed on '{self.shard_name}': {exc}", flush=True)
            return False

    def _save_meta_only(self) -> None:
        try:
            self.bm25_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "count": self._doc_count,
                "engine": self._engine,
                "ids": self._ids,
                "docs": self._docs,
                "metas": self._metas,
            }
            tmp = self.meta_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.meta_file)
        except Exception as _exc:
            _log.debug("_save_meta_only ignored error: %s", _exc, exc_info=True)

    def _save_to_disk(self, retriever: Any) -> None:
        try:
            self.bm25_dir.mkdir(parents=True, exist_ok=True)
            if self.index_dir.exists():
                shutil.rmtree(self.index_dir, ignore_errors=True)
            retriever.save(str(self.index_dir))
            self._save_meta_only()
        except Exception as _exc:
            _log.debug("_save_to_disk ignored error: %s", _exc, exc_info=True)

    def _read_snapshot_from_disk_off_lock(
        self, expected_count: Optional[int]
    ) -> Optional[Tuple[List[str], List[str], List[Dict[str, Any]], int, Any, str]]:
        """Read and deserialize the saved snapshot WITHOUT holding self._lock."""
        if not self.meta_file.is_file():
            return None
        if expected_count is not None and self.stale_file.exists():
            return None
        try:
            payload = json.loads(self.meta_file.read_text(encoding="utf-8"))
            if expected_count is None:
                expected_count = int(payload.get("count", -1))
            if int(payload.get("count", -1)) != expected_count:
                return None
            ids = payload.get("ids") or []
            docs = payload.get("docs") or []
            metas = payload.get("metas") or []
            if len(ids) != expected_count or len(docs) != expected_count:
                return None
            if HAS_BM25S and _bm25s is not None and self.index_dir.is_dir():
                try:
                    retriever = _bm25s.BM25.load(str(self.index_dir), load_corpus=False)
                    return (ids, docs, metas, expected_count, retriever, "bm25s")
                except Exception as _exc:
                    _log.debug("_read_snapshot_from_disk_off_lock ignored error: %s", _exc, exc_info=True)
            tokenized = [tokenize_code(d) for d in docs]
            return (ids, docs, metas, expected_count, _PurePythonBM25(tokenized), "pure_bm25")
        except Exception:
            return None

    def _try_load_from_disk(self, expected_count: Optional[int]) -> bool:
        """Load the saved snapshot off-lock, then publish under self._lock."""
        with self._lock:
            start_drop_gen = self._drop_generation
        with timed(f"bm25 load [{self.shard_name}]"):
            loaded = self._read_snapshot_from_disk_off_lock(expected_count)
        if loaded is None:
            return False
        ids, docs, metas, count, retriever, engine = loaded
        with self._lock:
            if self._drop_generation != start_drop_gen:
                return False
            self._ids = ids
            self._docs = docs
            self._metas = metas
            self._doc_count = count
            self._retriever = retriever
            self._engine = engine
            return True

    def ensure_synced_with_collection(self, collection: Any, *, allow_async_rebuild: bool = False) -> None:
        """Ensure this shard's BM25 index matches the ChromaDB collection without blocking queries."""
        try:
            with timed(f"bm25 count [{self.shard_name}]"):
                cnt = int(collection.count())
        except Exception:
            return
        with self._lock:
            has_snapshot = self._retriever is not None and self._doc_count > 0
            if cnt == 0:
                self._drop_snapshot_locked()
                self._doc_count = 0
                self._dirty = False
                return
            if not self._dirty and has_snapshot and self._doc_count == cnt:
                return

        # If another thread is already rebuilding AND we have a valid live snapshot,
        # return immediately so AI Agent queries never block!
        acquired = self._build_lock.acquire(blocking=(not has_snapshot))
        if not acquired:
            return
        bg_started = False
        try:
            with self._lock:
                has_snapshot = self._retriever is not None and self._doc_count > 0
                if not self._dirty and has_snapshot and self._doc_count == cnt:
                    return
            # Load exact snapshot JSON/BM25 from disk OUTSIDE self._lock so concurrent queries never block
            if self._try_load_from_disk(cnt):
                with self._lock:
                    self._dirty = False
                return
            # Query path: if we already have a live snapshot (or can load a stale one from disk),
            # serve it immediately and run the expensive rebuild on a background thread.
            if allow_async_rebuild and (has_snapshot or self._try_load_from_disk(None)):
                def _bg_rebuild() -> None:
                    try:
                        with timed(f"bm25 background rebuild [{self.shard_name}]"):
                            self._rebuild_and_publish(collection)
                    finally:
                        self._build_lock.release()

                threading.Thread(
                    target=_bg_rebuild,
                    name=f"telua-bm25-bg-{self.shard_name[:20]}",
                    daemon=True,
                ).start()
                bg_started = True
                return
            with timed(f"bm25 blocking rebuild [{self.shard_name}]"):
                self._rebuild_and_publish(collection)
        finally:
            if not bg_started:
                self._build_lock.release()

    def _rebuild_and_publish(self, collection: Any) -> None:
        """Rebuild outside self._lock. The caller must hold self._build_lock."""
        with self._lock:
            start_generation = self._generation
            start_drop_generation = self._drop_generation
        # Page through the collection in bounded batches: one unpaged get() on a
        # 100K+ chunk shard overflows SQLite's bind-variable limit.
        ids: List[str] = []
        docs: List[str] = []
        metas: List[Dict[str, Any]] = []
        try:
            for b_ids, b_docs, b_metas in iter_collection_documents(collection):
                ids.extend(b_ids)
                docs.extend(b_docs)
                metas.extend(b_metas)
        except Exception as exc:
            print(f"[Telua BM25s] rebuild read failed on '{self.shard_name}': {exc}", flush=True)
            # Serve the last saved snapshot; stay dirty so the next query retries
            self._dirty = True
            self.load_stale_snapshot()
            return
        new_ids, new_docs, new_metas, new_ret, new_eng = self._build_snapshot_off_lock(
            ids, docs, metas, persist=False
        )
        saved = False
        if new_ids:
            self._mark_disk_stale()
            native = new_ret if new_eng == "bm25s" else None
            saved = self._save_snapshot_to_disk(new_ids, new_docs, new_metas, native, new_eng)
        with self._lock:
            if self._drop_generation != start_drop_generation:
                shutil.rmtree(self.bm25_dir, ignore_errors=True)
                return
            self._ids, self._docs, self._metas = new_ids, new_docs, new_metas
            self._doc_count = len(new_ids)
            self._retriever = new_ret
            self._engine = new_eng
            # An invalidation during the rebuild keeps the index and disk copy stale
            self._dirty = self._generation != start_generation
            if saved and not self._dirty:
                self.stale_file.unlink(missing_ok=True)

    def query(
        self,
        query_text: str,
        n_results: int = 8,
        source_id: str = "",
        project: str = "",
        aosp_version: str = "",
    ) -> List[dict]:
        """Search this shard's BM25 index and return hits matching VectorDB hit format."""
        q_tokens = tokenize_code(query_text)
        if not q_tokens:
            return []
        with self._lock:
            if self._retriever is None or self._doc_count <= 0:
                return []
            filters = {"source_id": source_id, "project": project, "aosp_version": aosp_version}
            k_fetch = min(self._doc_count, max(n_results * 4, 20))
            while True:
                raw_pairs = self._rank_locked(q_tokens, k_fetch)
                hits = self._collect_hits_locked(raw_pairs, n_results, filters)
                exhausted = len(raw_pairs) < k_fetch or k_fetch >= self._doc_count
                if len(hits) >= n_results or exhausted:
                    return hits
                # Filters removed too many of the top hits: rank every match
                k_fetch = self._doc_count

    def _rank_locked(self, q_tokens: List[str], top_k: int) -> List[Tuple[int, float]]:
        """Return up to `top_k` (doc_index, score) pairs with a positive score, best first."""
        if isinstance(self._retriever, _PurePythonBM25):
            return self._retriever.search(q_tokens, top_k=top_k)
        if self._engine != "bm25s" or _bm25s is None:
            return []
        try:
            results, scores = self._retriever.retrieve([q_tokens], k=top_k, show_progress=False)
            return [(int(i), float(s)) for i, s in zip(results[0], scores[0]) if float(s) > 0.0]
        except Exception as exc:
            print(f"[Telua BM25s] retrieve failed on '{self.shard_name}': {exc}", flush=True)
            return []

    def _collect_hits_locked(
        self,
        raw_pairs: List[Tuple[int, float]],
        n_results: int,
        filters: Dict[str, str],
    ) -> List[dict]:
        """Turn ranked pairs into at most `n_results` hits that pass the metadata filters."""
        hits: List[dict] = []
        for idx, score in raw_pairs:
            if idx < 0 or idx >= self._doc_count:
                continue
            meta = self._metas[idx] or {}
            if not matches_meta_filters(meta, **filters):
                continue
            hits.append({
                "id": self._ids[idx],
                "text": self._docs[idx],
                "meta": meta,
                "bm25_score": float(score),
                "distance": max(0.0, 1.0 / (1.0 + float(score))),
                "shard": self.shard_name,
                "search_engine": self._engine,
            })
            if len(hits) >= n_results:
                break
        return hits


def merge_hybrid_rrf(
    vector_hits: List[dict],
    bm25_hits: List[dict],
    alpha: float = 0.5,
    n_results: int = 10,
    rrf_k: int = 60,
) -> List[dict]:
    """Merge VectorDB hits and BM25 hits using Weighted Reciprocal Rank Fusion (RRF).

    alpha: weight for vector hits (0.0 = pure BM25, 1.0 = pure vector, 0.5 = balanced).
    Deduplicates by (shard, id) or (shard, rel_path, start_line, text prefix).
    """
    a = max(0.0, min(1.0, float(alpha)))
    scores: Dict[str, float] = {}
    records: Dict[str, dict] = {}

    def _hit_key(h: dict) -> str:
        hid = str(h.get("id") or "").strip()
        sh = str(h.get("shard") or "")
        if hid:
            return f"{sh}::id::{hid}"
        m = h.get("meta") or {}
        rel = str(m.get("rel_path") or m.get("source") or "")
        sl = str(m.get("start_line") or "")
        txt_head = str(h.get("text") or "")[:120]
        return f"{sh}::{rel}::{sl}::{txt_head}"

    for rank, h in enumerate(vector_hits, start=1):
        key = _hit_key(h)
        scores[key] = scores.get(key, 0.0) + a * (1.0 / (rrf_k + rank))
        if key not in records:
            records[key] = dict(h)

    for rank, h in enumerate(bm25_hits, start=1):
        key = _hit_key(h)
        scores[key] = scores.get(key, 0.0) + (1.0 - a) * (1.0 / (rrf_k + rank))
        if key not in records:
            records[key] = dict(h)
        else:
            records[key]["bm25_score"] = h.get("bm25_score", 0.0)
            records[key]["search_engine"] = f"hybrid({h.get('search_engine', 'bm25')}+vector)"

    ranked = sorted(scores.items(), key=lambda pair: -pair[1])
    out: List[dict] = []
    for key, rrf_score in ranked[:n_results]:
        rec = records[key]
        rec["rrf_score"] = round(rrf_score, 6)
        out.append(rec)
    return out


def merge_bm25_shard_hits(per_shard_lists: List[List[dict]], rrf_k: int = 60) -> List[dict]:
    """Merge BM25 hits across multiple shards without comparing raw shard-specific IDF scores.

    Raw BM25 scores depend on each shard's corpus size and average document length, so a
    mediocre hit in a huge shard can have a larger raw score than an exact #1 hit in a small
    shard. Uses scale-invariant Reciprocal Rank Fusion (per-shard rank) with a small
    per-shard normalized-score tie-breaker (`score / max_shard_score`).
    """
    non_empty = [lst for lst in (per_shard_lists or []) if lst]
    if not non_empty:
        return []
    if len(non_empty) == 1:
        return list(non_empty[0])

    scored: List[Tuple[float, float, dict]] = []
    for lst in non_empty:
        ordered = sorted(lst, key=lambda h: -float(h.get("bm25_score") or 0.0))
        max_raw = max(float(ordered[0].get("bm25_score") or 0.0), 1e-9)
        for rank, h in enumerate(ordered, start=1):
            raw = float(h.get("bm25_score") or 0.0)
            norm = raw / max_raw
            fused = (1.0 / (rrf_k + rank)) + 1e-4 * norm
            rec = dict(h)
            rec["bm25_norm_score"] = round(norm, 4)
            scored.append((fused, norm, rec))

    scored.sort(key=lambda item: (-item[0], -item[1]))
    return [item[2] for item in scored]
