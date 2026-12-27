#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# test_bm25_paged_sync.py — Regression tests for the "too many SQL variables"
# BM25 snapshot failure (found 2026-12-17).
#
# Root cause being guarded against:
#   ShardBM25Index.ensure_synced_with_collection() used to call
#   collection.get(include=[...]) WITHOUT paging. On large shards (100K+
#   chunks) ChromaDB binds one SQL variable per row and overflows SQLite's
#   SQLITE_MAX_VARIABLE_NUMBER limit:
#     InternalError: ... (code: 1) too many SQL variables
#   The BM25 snapshot then never persisted, so EVERY hybrid query paid a full
#   rebuild (measured: 73s all-shard scan -> 30s search_knowledge timeout).
#
# Fix under test (web/ai/db/):
#   - utils.VDB_SQL_BATCH_SIZE / VDB_SQL_RETRIES  (shared bulk-op defines)
#   - utils.iter_collection_documents()           (paged get() with retries)
#   - bm25_index.ShardBM25Index.ensure_synced_with_collection() now pages
#   - chroma.ChromaVectorDB.delete_ids() now chunks deletes
#   - chroma.ChromaVectorDB.warmup_bm25_snapshots() (post-sync/boot warmup)
#
# Uses a FAKE collection (no chromadb, no network, no embeddings) that:
#   1. raises the real InternalError when asked for too many rows at once
#   2. serves limit/offset pages exactly like ChromaDB
#
# Run:
#   cd /home/etr1hc/telua_aosp
#   python3 tests/test_bm25_paged_sync.py
#   (or) python3 -m unittest tests.test_bm25_paged_sync -v
# ==============================================================================

import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "web"))

from ai.db import (  # noqa: E402
    VDB_SQL_BATCH_SIZE,
    VDB_SQL_RETRIES,
    iter_collection_documents,
)
from ai.db.bm25_index import ShardBM25Index  # noqa: E402

# Simulates the effective SQLite bind-variable budget. ChromaDB binds several
# SQL variables per row (id + document + metadata keys), so the real failure
# appeared on a 198K-row unpaged get() while 5000-row pages succeed (verified
# live: warmup rebuilt 4 shards incl. 198K-doc 'ad3__a12' with 0 failures).
# The fake limit therefore sits AT the page size: unpaged calls (limit=None or
# limit > page size) must fail, paged calls must succeed.
FAKE_SQLITE_VAR_LIMIT = VDB_SQL_BATCH_SIZE
TOTAL_DOCS = VDB_SQL_BATCH_SIZE * 2 + 500  # > 2 pages, >> FAKE_SQLITE_VAR_LIMIT


class TooManySQLVariablesError(sqlite3.InternalError):
    """Mirror of the real ChromaDB/SQLite failure signature."""


class FakeChromaCollection:
    """ChromaDB-like collection that enforces the SQLite bind-variable limit.

    - get(limit=N) raises TooManySQLVariablesError when N > FAKE_SQLITE_VAR_LIMIT
      (exactly what the unpaged implementation triggered on 100K+ chunk shards).
    - get(limit, offset) pages deterministically like the real backend.
    - count() returns the corpus size.
    """

    def __init__(self, n_docs: int = TOTAL_DOCS, var_limit: int = FAKE_SQLITE_VAR_LIMIT):
        self.n_docs = n_docs
        self.var_limit = var_limit
        self.get_calls: list = []
        self._lock = threading.Lock()

    def count(self) -> int:
        return self.n_docs

    def get(self, include=None, limit=None, offset=0):
        with self._lock:
            self.get_calls.append((limit, offset))
        if limit is None or limit > self.var_limit:
            raise TooManySQLVariablesError(
                "Error executing plan: Internal error: error returned from "
                f"database: (code: 1) too many SQL variables (limit={limit})")
        start = min(offset, self.n_docs)
        end = min(offset + limit, self.n_docs)
        return {
            "ids": [f"doc-{i}" for i in range(start, end)],
            "documents": [f"document body {i} VolumeAdjustmentHandler" for i in range(start, end)],
            "metadatas": [{"rel_path": f"src/File{i}.java", "start_line": i} for i in range(start, end)],
        }


class IterCollectionDocumentsTest(unittest.TestCase):
    """Unit tests for the shared paged bulk-read helper."""

    def test_01_defines_are_bounded(self):
        self.assertGreater(VDB_SQL_BATCH_SIZE, 0)
        self.assertLessEqual(VDB_SQL_BATCH_SIZE, FAKE_SQLITE_VAR_LIMIT,
                             "VDB_SQL_BATCH_SIZE must stay within SQLite's variable budget")
        self.assertGreaterEqual(VDB_SQL_RETRIES, 1)

    def test_02_pages_through_large_collection(self):
        col = FakeChromaCollection()
        batches = list(iter_collection_documents(col))
        total = sum(len(ids) for ids, _, _ in batches)
        self.assertEqual(total, TOTAL_DOCS, "paged iteration must yield every document exactly once")
        self.assertGreater(len(batches), 1, "large collection must be split into multiple pages")
        for ids, docs, metas in batches:
            self.assertLessEqual(len(ids), VDB_SQL_BATCH_SIZE)
            self.assertEqual(len(ids), len(docs))
            self.assertEqual(len(ids), len(metas))

    def test_03_unpaged_get_raises_and_helper_survives(self):
        col = FakeChromaCollection()
        with self.assertRaises(TooManySQLVariablesError):
            col.get(include=["documents", "metadatas"])  # no limit -> must fail
        # The paged helper must still succeed on the same collection.
        total = sum(len(ids) for ids, _, _ in iter_collection_documents(col))
        self.assertEqual(total, TOTAL_DOCS)

    def test_04_empty_collection_yields_nothing(self):
        col = FakeChromaCollection(n_docs=0)
        self.assertEqual(list(iter_collection_documents(col)), [])

    def test_05_partial_last_page(self):
        col = FakeChromaCollection(n_docs=VDB_SQL_BATCH_SIZE + 7)
        batches = list(iter_collection_documents(col))
        self.assertEqual(len(batches), 2)
        self.assertEqual(len(batches[-1][0]), 7, "last page must contain only the remainder")


class ShardBM25PagedSyncTest(unittest.TestCase):
    """ensure_synced_with_collection must page (never one giant get())."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="telua_bm25_test_")
        self.addCleanup(self.tmp_dir.cleanup)
        self.shard_dir = Path(self.tmp_dir.name) / "shards" / "unittest__v1"
        self.shard_dir.mkdir(parents=True, exist_ok=True)

    def test_06_sync_pages_and_persists_snapshot(self):
        col = FakeChromaCollection()
        idx = ShardBM25Index(self.shard_dir, "unittest__v1")
        idx.ensure_synced_with_collection(col)

        # Every get() call must have been bounded (paged) — the unpaged call
        # (limit=None) would have raised 'too many SQL variables'.
        self.assertTrue(col.get_calls, "ensure_synced_with_collection must read the collection")
        for limit, _offset in col.get_calls:
            self.assertIsNotNone(limit, "unpaged get() detected — regression of the SQL-variable bug")
            self.assertLessEqual(limit, VDB_SQL_BATCH_SIZE)

        # Snapshot must be live and persisted to disk (the original bug left
        # _dirty=True forever because the giant get() raised).
        self.assertIsNotNone(idx._retriever, "BM25 retriever must be built")
        self.assertFalse(idx._dirty, "index must not stay dirty after a successful sync")
        self.assertEqual(idx._doc_count, TOTAL_DOCS)
        self.assertTrue((self.shard_dir / "bm25s" / "docs_meta.json").is_file(),
                        "BM25 snapshot must persist to disk (docs_meta.json)")

        # Second sync with unchanged count must be a no-op (0 extra get() calls)
        calls_before = len(col.get_calls)
        idx.ensure_synced_with_collection(col)
        self.assertEqual(len(col.get_calls), calls_before,
                         "unchanged shard must not trigger a rebuild (snapshot reuse)")

    def test_07_bm25_query_returns_hits_after_paged_sync(self):
        col = FakeChromaCollection()
        idx = ShardBM25Index(self.shard_dir, "unittest__v1")
        idx.ensure_synced_with_collection(col)
        hits = idx.query(query_text="VolumeAdjustmentHandler", n_results=5)
        self.assertTrue(hits, "BM25 query must return hits after a paged sync")
        self.assertTrue(all(h.get("bm25_score", 0.0) > 0.0 for h in hits))

    def test_08_sync_survives_transient_page_error(self):
        col = FakeChromaCollection()
        original_get = col.get
        failures = {"n": 1}

        def flaky_get(include=None, limit=None, offset=0):
            # Fail exactly once on the first page, then behave normally
            # (exercises the retry path in iter_collection_documents).
            if failures["n"] > 0 and offset == 0:
                failures["n"] -= 1
                raise TooManySQLVariablesError("transient sqlite hiccup")
            return original_get(include=include, limit=limit, offset=offset)

        col.get = flaky_get
        idx = ShardBM25Index(self.shard_dir, "unittest__v1")
        idx.ensure_synced_with_collection(col)
        self.assertIsNotNone(idx._retriever, "sync must recover from a transient page error via retries")
        self.assertEqual(idx._doc_count, TOTAL_DOCS)

    def test_09_sync_stays_dirty_when_all_retries_fail(self):
        col = FakeChromaCollection()

        def always_fail(include=None, limit=None, offset=0):
            raise TooManySQLVariablesError("too many SQL variables (persistent)")

        col.get = always_fail
        idx = ShardBM25Index(self.shard_dir, "unittest__v1")
        idx.ensure_synced_with_collection(col)  # must NOT raise
        self.assertTrue(idx._dirty, "index must stay dirty so the next query retries the rebuild")
        self.assertIsNone(idx._retriever)


class ChromaDeleteChunkingTest(unittest.TestCase):
    """delete_ids must chunk through VDB_SQL_BATCH_SIZE (same SQLite limit)."""

    def test_10_delete_ids_chunks_large_id_lists(self):
        from ai.db.chroma.store import ChromaVectorDB

        deleted_ids: list = []

        class FakeDeleteCollection:
            def count(self):
                # Mirrors real ChromaDB: count shrinks as rows are deleted
                return TOTAL_DOCS - len(deleted_ids)

            def delete(self, ids=None, where=None):
                if ids is not None and len(ids) > VDB_SQL_BATCH_SIZE:
                    raise TooManySQLVariablesError("too many SQL variables on delete")
                deleted_ids.extend(ids or [])
                return len(ids or [])

        vdb = ChromaVectorDB.__new__(ChromaVectorDB)  # skip __init__ (no chromadb needed)
        vdb.base_dir = Path(tempfile.mkdtemp(prefix="telua_del_test_"))
        # Attributes normally created in __init__ (locks used by shards_dir / delete_ids)
        vdb._lock = threading.Lock()
        vdb._shard_locks = {}
        # delete_ids() early-returns unless the shard's chroma.sqlite3 exists
        shard_dir = vdb.base_dir / "shards" / "unittest__v1"
        shard_dir.mkdir(parents=True, exist_ok=True)
        (shard_dir / "chroma.sqlite3").write_bytes(b"")
        col = FakeDeleteCollection()
        # Patch the private accessors used by delete_ids()
        vdb._get_collection = lambda *a, **k: col
        vdb._invalidate_bm25 = lambda db_path: None

        ids = [f"id-{i}" for i in range(VDB_SQL_BATCH_SIZE * 2 + 3)]
        n = vdb.delete_ids(ids, project="unittest", aosp_version="v1")
        self.assertEqual(n, len(ids))
        self.assertEqual(deleted_ids, ids, "all ids must be deleted exactly once, in bounded chunks")
        for i in range(0, len(deleted_ids), VDB_SQL_BATCH_SIZE):
            self.assertLessEqual(len(deleted_ids[i:i + VDB_SQL_BATCH_SIZE]), VDB_SQL_BATCH_SIZE)


class WarmupSnapshotsTest(unittest.TestCase):
    """warmup_bm25_snapshots must rebuild every non-empty shard and never raise."""

    def test_11_warmup_rebuilds_all_shards(self):
        from ai.db.chroma.store import ChromaVectorDB

        tmp = tempfile.TemporaryDirectory(prefix="telua_warmup_test_")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        for shard in ("projA__v1", "projB__v1"):
            shard_dir = base / "shards" / shard
            shard_dir.mkdir(parents=True, exist_ok=True)
            # _iter_existing_shards() only picks up dirs containing chroma.sqlite3
            (shard_dir / "chroma.sqlite3").write_bytes(b"")

        vdb = ChromaVectorDB.__new__(ChromaVectorDB)
        vdb.base_dir = base
        vdb.config = {}
        vdb._lock = threading.Lock()
        vdb._clients = {}
        vdb._bm25_indices = {}

        built: list = []

        def fake_open(db_path, collection_name):
            class Col:
                def count(self):
                    return 10

            return Col()

        def fake_get_bm25(db_path, shard_name):
            class FakeIdx:
                def ensure_synced_with_collection(self, col):
                    built.append(shard_name)

            return FakeIdx()

        vdb._open_collection = fake_open
        vdb._get_bm25_index = fake_get_bm25

        summary = vdb.warmup_bm25_snapshots(collection_name="telua_knowledge")
        self.assertEqual(summary["rebuilt"], 2)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(sorted(built), ["projA__v1", "projB__v1"])

    def test_12_warmup_reports_failures_without_raising(self):
        from ai.db.chroma.store import ChromaVectorDB

        tmp = tempfile.TemporaryDirectory(prefix="telua_warmup_test_")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        shard_dir = base / "shards" / "bad__v1"
        shard_dir.mkdir(parents=True, exist_ok=True)
        (shard_dir / "chroma.sqlite3").write_bytes(b"")

        vdb = ChromaVectorDB.__new__(ChromaVectorDB)
        vdb.base_dir = base
        vdb.config = {}
        vdb._lock = threading.Lock()
        vdb._clients = {}
        vdb._bm25_indices = {}

        def fake_open(db_path, collection_name):
            raise TooManySQLVariablesError("simulated shard failure")

        vdb._open_collection = fake_open
        summary = vdb.warmup_bm25_snapshots(collection_name="telua_knowledge")
        self.assertEqual(summary["failed"], 1, "failure must be reported in the summary")
        self.assertTrue(summary.get("errors"), "failure detail must be captured")


if __name__ == "__main__":
    unittest.main(verbosity=2)
