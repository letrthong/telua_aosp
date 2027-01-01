#!/usr/bin/env python3
"""Unit tests for safe quarantine auto-recovery of corrupted ChromaDB HNSW shards."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from web.ai.db.chroma.store import ChromaVectorDB, is_hnsw_corruption_error


class TestChromaAutoRecover(unittest.TestCase):
    def test_is_hnsw_corruption_error_detection(self):
        self.assertTrue(
            is_hnsw_corruption_error(
                RuntimeError("Error in compaction: Failed to apply logs to the hnsw segment writer")
            )
        )
        self.assertTrue(
            is_hnsw_corruption_error(
                RuntimeError("InternalError: Error sending backfill request to compactor")
            )
        )
        self.assertFalse(is_hnsw_corruption_error(ValueError("embedding dimension mismatch")))

    def test_upsert_quarantines_shard_preserves_code_graph_and_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChromaVectorDB(base_dir=Path(tmp))
            shard_dir = store.shards_dir / "aosp_aaos__shared"
            shard_dir.mkdir(parents=True, exist_ok=True)
            (shard_dir / "chroma.sqlite3").write_bytes(b"corrupt-db")
            (shard_dir / "code_graph.db").write_bytes(b"valid-code-graph")

            bad_col = mock.MagicMock()
            bad_col.upsert.side_effect = RuntimeError(
                "Error in compaction: Failed to apply logs to the hnsw segment writer"
            )
            good_col = mock.MagicMock()

            with mock.patch.object(store, "_get_collection", side_effect=[bad_col, good_col]) as mock_get_col, \
                 mock.patch.object(store, "_emit_bm25_ui_event") as mock_emit:
                store.upsert(
                    ids=["doc1"],
                    documents=["hello"],
                    metadatas=[{"source_id": "s1"}],
                    project="aosp_aaos",
                    aosp_version="shared",
                    embeddings=[[0.1, 0.2]],
                )

            self.assertEqual(mock_get_col.call_count, 2)
            good_col.upsert.assert_called_once()
            mock_emit.assert_called_once()
            self.assertEqual(store.consume_recovered_shards(), {"aosp_aaos__shared"})
            self.assertEqual(store.consume_recovered_shards(), set())

            # Quarantined backup exists (not permanently deleted!)
            quarantined = [p for p in store.shards_dir.iterdir() if ".corrupt-" in p.name]
            self.assertEqual(len(quarantined), 1)
            self.assertTrue((quarantined[0] / "chroma.sqlite3").is_file())
            # code_graph.db preserved in the recreated shard
            self.assertTrue((shard_dir / "code_graph.db").is_file())
            # Quarantined folder is ignored by _iter_existing_shards()
            active_keys = [k for k, _, _ in store._iter_existing_shards()]
            self.assertNotIn(quarantined[0].name, active_keys)

    def test_upsert_refuses_to_touch_work_experience_shard(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChromaVectorDB(base_dir=Path(tmp))
            shard_dir = store.shards_dir / "work_experience__shared"
            shard_dir.mkdir(parents=True, exist_ok=True)
            (shard_dir / "chroma.sqlite3").write_bytes(b"manual-notes")

            bad_col = mock.MagicMock()
            bad_col.upsert.side_effect = RuntimeError(
                "Error in compaction: Failed to apply logs to the hnsw segment writer"
            )
            with mock.patch.object(store, "_get_collection", return_value=bad_col):
                with self.assertRaises(RuntimeError):
                    store.upsert(
                        ids=["note1"],
                        documents=["lesson learned"],
                        metadatas=[{"source_id": "manual"}],
                        project="work_experience",
                        aosp_version="shared",
                        embeddings=[[0.1, 0.2]],
                    )
            # Manual notes shard untouched!
            self.assertTrue((shard_dir / "chroma.sqlite3").is_file())
            self.assertEqual(store.consume_recovered_shards(), set())

    def test_add_never_auto_wipes_shard(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChromaVectorDB(base_dir=Path(tmp))
            shard_dir = store.shards_dir / "aosp_aaos__shared"
            shard_dir.mkdir(parents=True, exist_ok=True)
            (shard_dir / "chroma.sqlite3").write_bytes(b"db")

            bad_col = mock.MagicMock()
            bad_col.add.side_effect = RuntimeError(
                "Error in compaction: Failed to apply logs to the hnsw segment writer"
            )
            with mock.patch.object(store, "_get_collection", return_value=bad_col):
                with self.assertRaises(RuntimeError):
                    store.add(
                        doc_id="manual1",
                        document="manual note",
                        metadata={"source_id": "manual"},
                        project="aosp_aaos",
                        aosp_version="shared",
                        embedding=[0.1, 0.2],
                    )
            self.assertTrue((shard_dir / "chroma.sqlite3").is_file())
            self.assertEqual(store.consume_recovered_shards(), set())

    def test_upsert_does_not_quarantine_on_non_corruption_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChromaVectorDB(base_dir=Path(tmp))
            shard_dir = store.shards_dir / "aosp_aaos__shared"
            shard_dir.mkdir(parents=True, exist_ok=True)
            (shard_dir / "chroma.sqlite3").write_bytes(b"db")

            bad_col = mock.MagicMock()
            bad_col.upsert.side_effect = ValueError("embedding dimension mismatch")

            with mock.patch.object(store, "_get_collection", return_value=bad_col):
                with self.assertRaises(ValueError):
                    store.upsert(
                        ids=["doc1"],
                        documents=["hello"],
                        metadatas=[{"source_id": "s1"}],
                        project="aosp_aaos",
                        aosp_version="shared",
                        embeddings=[[0.1, 0.2]],
                    )
            self.assertTrue((shard_dir / "chroma.sqlite3").is_file())
            self.assertEqual(store.consume_recovered_shards(), set())

    def test_chroma_delete_by_source_propagates_shard_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChromaVectorDB(base_dir=Path(tmp))
            shard_dir = store.shards_dir / "aosp_aaos__shared"
            shard_dir.mkdir(parents=True, exist_ok=True)
            (shard_dir / "chroma.sqlite3").write_bytes(b"db")

            with mock.patch.object(store, "_open_collection", side_effect=RuntimeError("locked")):
                with self.assertRaises(RuntimeError) as ctx:
                    store.delete_by_source("src1", project="aosp_aaos", aosp_version="")
            self.assertIn("aosp_aaos__shared", str(ctx.exception))

    def test_weaviate_batch_upsert_detects_per_object_errors_on_http_200(self):
        from web.ai.db.weaviate.store import WeaviateVectorDB

        wdb = WeaviateVectorDB(config={"url": "http://localhost:8080"})
        with mock.patch.object(wdb, "_ensure_tenant"), \
             mock.patch.object(
                 wdb,
                 "_request",
                 return_value=(
                     200,
                     [
                         {
                             "id": "u1",
                             "result": {
                                 "status": "FAILED",
                                 "errors": {"error": [{"message": "vector dimension mismatch"}]},
                             },
                         }
                     ],
                 ),
             ):
            with self.assertRaises(RuntimeError) as ctx:
                wdb.upsert(
                    ids=["d1"],
                    documents=["hello"],
                    metadatas=[{"source_id": "s1"}],
                    project="aosp_aaos",
                    aosp_version="shared",
                    embeddings=[[0.1, 0.2]],
                )
            self.assertIn("vector dimension mismatch", str(ctx.exception))

    def test_weaviate_query_records_graphql_errors_as_warnings(self):
        from web.ai.db.weaviate.store import WeaviateVectorDB

        wdb = WeaviateVectorDB(config={"url": "http://localhost:8080"})
        with mock.patch.object(wdb, "_matching_tenants", return_value=["aosp_aaos__shared"]), \
             mock.patch.object(
                 wdb,
                 "_request",
                 return_value=(200, {"data": {"Get": {}}, "errors": [{"message": "tenant inactive"}]}),
             ):
            hits, queried = wdb.query("audio", project="aosp_aaos", aosp_version="shared")
        self.assertEqual(hits, [])
        self.assertEqual(queried, [])
        warnings = wdb.get_last_query_warnings()
        self.assertTrue(any("tenant inactive" in w for w in warnings))

    def test_weaviate_delete_by_source_raises_on_failed_objects(self):
        from web.ai.db.weaviate.store import WeaviateVectorDB

        wdb = WeaviateVectorDB(config={"url": "http://localhost:8080"})
        with mock.patch.object(wdb, "_matching_tenants", return_value=["aosp_aaos__shared"]), \
             mock.patch.object(
                 wdb,
                 "_request",
                 return_value=(200, {"results": {"successful": 2, "failed": 1}}),
             ):
            with self.assertRaises(RuntimeError) as ctx:
                wdb.delete_by_source("src1", project="aosp_aaos", aosp_version="shared")
        self.assertIn("1 object(s) failed", str(ctx.exception))

    def test_purge_removed_sources_keeps_hashes_when_delete_fails(self):
        from web.ai.mcp import disk_and_purge

        saved_hashes = {"skill_bad_src_1": {"hash": "aaa"}, "skill_ok_src_1": {"hash": "bbb"}}
        written = {}

        class _FakeVDB:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def delete_by_source(self, source_id, **kwargs):
                if source_id == "bad_src":
                    raise RuntimeError("shard corrupted")
                return 3

            def status(self, **kwargs):
                return {"shards": []}

        def _fake_save(h, backend=None):
            written.clear()
            written.update(h)

        fake_ms = mock.MagicMock()
        fake_ms._load_skill_hashes.return_value = dict(saved_hashes)
        fake_ms._save_skill_hashes.side_effect = _fake_save
        fake_ms._log = mock.MagicMock()

        with mock.patch.object(disk_and_purge, "_mcp_facade", return_value=fake_ms), \
             mock.patch("web.ai.db.get_vector_db", return_value=_FakeVDB()):
            res = disk_and_purge.purge_removed_sources(
                [
                    {"id": "bad_src", "project": "aosp_aaos", "aosp_version": "shared"},
                    {"id": "ok_src", "project": "aosp_aaos", "aosp_version": "shared"},
                ]
            )
        self.assertEqual(res["deleted_docs"], 3)
        self.assertEqual(res["purged_hashes"], 1)
        self.assertEqual(len(res["failed_sources"]), 1)
        self.assertEqual(res["failed_sources"][0]["source_id"], "bad_src")
        # bad_src hash was preserved (not orphaned); ok_src hash was purged
        self.assertIn("skill_bad_src_1", written)
        self.assertNotIn("skill_ok_src_1", written)


if __name__ == "__main__":
    unittest.main()
