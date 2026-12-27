"""Verify BM25s sidecar stays consistent with ChromaDB across modify, delete, and empty shard."""
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "web") not in sys.path:
    sys.path.insert(0, str(ROOT / "web"))

from ai.db.bm25_index import ShardBM25Index  # noqa: E402
from ai.db.chroma.store import ChromaVectorDB  # noqa: E402


class _MemCollection:
    def __init__(self, rows):
        self.rows = dict(rows)  # id -> (doc, meta)

    def count(self):
        return len(self.rows)

    def get(self, limit=500, offset=0, include=None):
        items = list(self.rows.items())[offset:offset + limit]
        return {
            "ids": [k for k, _ in items],
            "documents": [v[0] for _, v in items],
            "metadatas": [v[1] for _, v in items],
        }

    def upsert(self, ids, documents, metadatas, **kwargs):
        for i, d, m in zip(ids, documents, metadatas):
            self.rows[i] = (d, m)

    def delete(self, ids=None, where=None):
        if ids is not None:
            for i in ids:
                self.rows.pop(i, None)
        elif where and "source_id" in where:
            sid = where["source_id"]
            for k in [k for k, (_, m) in self.rows.items() if m.get("source_id") == sid]:
                self.rows.pop(k, None)


class TestBM25StaleSnapshotConsistency(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="telua_bm25_stale_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_in_place_update_same_count_rebuilds_bm25_via_stale_marker(self):
        col = _MemCollection({
            "c1": ("legacyfoo implementation", {"source_id": "s1"}),
            "c2": ("beta implementation", {"source_id": "s1"}),
        })
        idx = ShardBM25Index(self.tmp, "proj__v1")
        idx.ensure_synced_with_collection(col)
        self.assertTrue(idx.query("legacyfoo"))
        self.assertFalse(idx.stale_file.exists())

        # Modify c1 in-place: total doc count stays 2, so count-only checks would miss it!
        col.upsert(["c1"], ["modernbar implementation"], [{"source_id": "s1"}])
        idx.invalidate()
        self.assertTrue(idx.stale_file.exists())

        # Simulate a fresh process reloading from disk: stale_file must force rebuild
        idx2 = ShardBM25Index(self.tmp, "proj__v1")
        idx2.ensure_synced_with_collection(col)
        self.assertFalse(idx2.stale_file.exists())
        self.assertEqual(idx2.query("legacyfoo"), [])
        self.assertEqual(len(idx2.query("modernbar")), 1)

    def test_delete_by_source_locks_invalidates_and_drops_empty_bm25(self):
        vdb = ChromaVectorDB.__new__(ChromaVectorDB)
        vdb.base_dir = self.tmp
        vdb._lock = threading.Lock()
        vdb._shard_locks = {}
        vdb._bm25_indices = {}

        shard_dir = self.tmp / "shards" / "proj__v1"
        shard_dir.mkdir(parents=True, exist_ok=True)
        (shard_dir / "chroma.sqlite3").write_bytes(b"")

        col = _MemCollection({
            "c1": ("unique_token_x", {"source_id": "src_a"}),
        })
        idx = vdb._get_bm25_index(shard_dir, "proj__v1")
        idx.ensure_synced_with_collection(col)
        self.assertTrue(idx.bm25_dir.is_dir())

        vdb._matching_shards = lambda **kw: [("proj__v1", shard_dir, False)]
        vdb._open_collection = lambda path, cname: col

        removed = vdb.delete_by_source("src_a", project="proj", aosp_version="v1")
        self.assertEqual(removed, 1)
        self.assertFalse(idx.bm25_dir.exists(), "emptying a shard must drop its BM25 snapshot")
        self.assertEqual(idx.query("unique_token_x"), [])


if __name__ == "__main__":
    unittest.main()
