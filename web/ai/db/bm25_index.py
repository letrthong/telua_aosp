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

from .utils import iter_collection_documents, is_symbol_like_query, matches_meta_filters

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
            if drop_snapshot:
                self._doc_count = -1
                self._ids = []
                self._docs = []
                self._metas = []
                self._retriever = None
                self._engine = "none"
        try:
            if self.bm25_dir.exists():
                shutil.rmtree(self.bm25_dir, ignore_errors=True)
        except Exception:
            pass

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
            except Exception:
                pass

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
    ) -> None:
        try:
            self.bm25_dir.mkdir(parents=True, exist_ok=True)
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
        except Exception:
            pass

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
        except Exception:
            pass

    def _save_to_disk(self, retriever: Any) -> None:
        try:
            self.bm25_dir.mkdir(parents=True, exist_ok=True)
            if self.index_dir.exists():
                shutil.rmtree(self.index_dir, ignore_errors=True)
            retriever.save(str(self.index_dir))
            self._save_meta_only()
        except Exception:
            pass

    def _try_load_from_disk(self, expected_count: int) -> bool:
        if not self.meta_file.is_file():
            return False
        try:
            payload = json.loads(self.meta_file.read_text(encoding="utf-8"))
            if int(payload.get("count", -1)) != expected_count:
                return False
            ids = payload.get("ids") or []
            docs = payload.get("docs") or []
            metas = payload.get("metas") or []
            if len(ids) != expected_count or len(docs) != expected_count:
                return False
            if HAS_BM25S and _bm25s is not None and self.index_dir.is_dir():
                try:
                    retriever = _bm25s.BM25.load(str(self.index_dir), load_corpus=False)
                    self._ids = ids
                    self._docs = docs
                    self._metas = metas
                    self._doc_count = expected_count
                    self._retriever = retriever
                    self._engine = "bm25s"
                    return True
                except Exception:
                    pass
            # Fallback: rebuild pure-Python BM25 in memory from saved docs
            tokenized = [tokenize_code(d) for d in docs]
            self._ids = ids
            self._docs = docs
            self._metas = metas
            self._doc_count = expected_count
            self._retriever = _PurePythonBM25(tokenized)
            self._engine = "pure_bm25"
            return True
        except Exception:
            return False

    def ensure_synced_with_collection(self, collection: Any) -> None:
        """Ensure this shard's BM25 index matches the ChromaDB collection without blocking queries."""
        try:
            cnt = int(collection.count())
        except Exception:
            return
        with self._lock:
            has_snapshot = self._retriever is not None and self._doc_count > 0
            if cnt == 0:
                self._doc_count = 0
                self._retriever = None
                self._ids, self._docs, self._metas = [], [], []
                self._dirty = False
                return
            if not self._dirty and has_snapshot and self._doc_count == cnt:
                return

        # If another thread is already rebuilding AND we have a valid live snapshot,
        # return immediately so AI Agent queries never block!
        acquired = self._build_lock.acquire(blocking=(not has_snapshot))
        if not acquired:
            return
        try:
            with self._lock:
                if not self._dirty and self._retriever is not None and self._doc_count == cnt:
                    return
                if self._try_load_from_disk(cnt):
                    self._dirty = False
                    return
            # Expensive I/O + tokenization runs OUTSIDE self._lock (readers keep serving at 0 ms)
            # Page through the collection in bounded batches (shared VDB_SQL_BATCH_SIZE
            # define): a single get() on a 100K+ chunk shard overflows SQLite's
            # bind-variable limit ("too many SQL variables"), so the BM25 snapshot
            # never persisted and every query paid a full rebuild (73s all-shard scans).
            ids: List[str] = []
            docs: List[str] = []
            metas: List[Dict[str, Any]] = []
            try:
                for b_ids, b_docs, b_metas in iter_collection_documents(collection):
                    ids.extend(b_ids)
                    docs.extend(b_docs)
                    metas.extend(b_metas)
            except Exception:
                # Keep serving the previous snapshot (if any); stay dirty so the
                # next query automatically retries the rebuild.
                self._dirty = True
                return
            new_ids, new_docs, new_metas, new_ret, new_eng = self._build_snapshot_off_lock(
                ids, docs, metas, persist=True
            )
            # Atomic pointer swap (< 0.1 ms)
            with self._lock:
                self._ids = new_ids
                self._docs = new_docs
                self._metas = new_metas
                self._doc_count = len(new_ids)
                self._retriever = new_ret
                self._engine = new_eng
                self._dirty = False
        finally:
            self._build_lock.release()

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
            k_fetch = min(self._doc_count, max(n_results * 4, 20))
            raw_pairs: List[Tuple[int, float]] = []
            if self._engine == "bm25s" and _bm25s is not None:
                try:
                    results, scores = self._retriever.retrieve([q_tokens], k=k_fetch, show_progress=False)
                    doc_idxs = results[0].tolist() if hasattr(results[0], "tolist") else list(results[0])
                    doc_scores = scores[0].tolist() if hasattr(scores[0], "tolist") else list(scores[0])
                    for idx, sc in zip(doc_idxs, doc_scores):
                        f_sc = float(sc)
                        if f_sc > 0.0:
                            raw_pairs.append((int(idx), f_sc))
                except Exception:
                    raw_pairs = []
            elif isinstance(self._retriever, _PurePythonBM25):
                raw_pairs = self._retriever.search(q_tokens, top_k=k_fetch)

            hits: List[dict] = []
            for idx, score in raw_pairs:
                if idx < 0 or idx >= self._doc_count:
                    continue
                meta = self._metas[idx] or {}
                if not matches_meta_filters(meta, source_id=source_id, project=project, aosp_version=aosp_version):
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
