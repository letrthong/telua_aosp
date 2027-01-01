#!/usr/bin/env python3
"""Unit tests for medium-priority DB stability fixes:
1. Atomic config read-merge-write in web/ai/db/__init__.py
2. ONNX session pool generation guard after cancel in web/ai/db/embeddings.py
3. BM25 snapshot loading outside query lock in web/ai/db/bm25_index.py
4. Code Graph strict version filtering (no silent cross-version fallback) & max_files truncation warning
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from web.ai import db as vdb_pkg
from web.ai.db import bm25_index, code_graph as cg, embeddings


class TestDBMediumFixes(unittest.TestCase):
    def test_atomic_config_save_preserves_other_sections_and_leaves_no_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "ai_vectordb.json"
            with mock.patch.object(vdb_pkg, "_vectordb_cfg_file", return_value=cfg_file):
                ok, _, _ = vdb_pkg.save_reranker_config({"enabled": True, "mode": "heuristic", "pool_multiplier": 4})
                self.assertTrue(ok)
                self.assertTrue(cfg_file.is_file())
                # No leftover temp files
                leftovers = [p for p in Path(tmp).iterdir() if ".tmp." in p.name]
                self.assertEqual(leftovers, [])

                loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
                self.assertTrue(loaded["reranker"]["enabled"])
                self.assertEqual(loaded["reranker"]["pool_multiplier"], 4)

    def test_onnx_pool_drops_stale_session_after_release(self):
        with embeddings._BGE_POOL_LOCK:
            embeddings._BGE_POOL_KEY = "fake-model"
            embeddings._BGE_POOL_CREATED = 1
            gen_before = embeddings._BGE_POOL_GEN

        # Simulate cancel/release clearing the pool while a worker was mid-batch
        embeddings.release_sync_bge_sessions()

        # Worker tries to return its stale session from gen_before -> must be dropped, NOT re-queued
        stale_pair = ("stale-sess", "stale-tok", ["input_ids"])
        embeddings._release_bge_m3_session(stale_pair, gen_before)
        self.assertTrue(embeddings._BGE_POOL_Q.empty())

    def test_bm25_load_from_disk_does_not_hold_query_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            idx = bm25_index.ShardBM25Index(Path(tmp), "test_shard")
            idx.bm25_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "count": 1,
                "engine": "pure_bm25",
                "ids": ["d1"],
                "docs": ["CarAudioService setGroupVolume"],
                "metas": [{"source_id": "s1"}],
            }
            idx.meta_file.write_text(json.dumps(payload), encoding="utf-8")

            lock_held_during_read = []
            orig_read = idx._read_snapshot_from_disk_off_lock

            def spy_read(expected_count):
                # If self._lock were held, acquiring it non-blocking would fail (False)
                acquired = idx._lock.acquire(blocking=False)
                lock_held_during_read.append(not acquired)
                if acquired:
                    idx._lock.release()
                return orig_read(expected_count)

            with mock.patch.object(idx, "_read_snapshot_from_disk_off_lock", side_effect=spy_read):
                ok = idx._try_load_from_disk(1)
            self.assertTrue(ok)
            self.assertEqual(lock_held_during_read, [False])

    def test_bm25_query_does_not_block_on_background_rebuild(self):
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            idx = bm25_index.ShardBM25Index(Path(tmp), "test_async")
            # Seed a live snapshot in RAM, then mark dirty
            idx._ids = ["d1"]
            idx._docs = ["CarAudioService"]
            idx._metas = [{}]
            idx._doc_count = 1
            idx._retriever = bm25_index._PurePythonBM25([bm25_index.tokenize_code("CarAudioService")])
            idx._engine = "pure_bm25"
            idx._dirty = True

            rebuild_done = threading.Event()

            def slow_rebuild(collection):
                time.sleep(0.25)
                rebuild_done.set()

            fake_col = mock.MagicMock()
            fake_col.count.return_value = 2

            with mock.patch.object(idx, "_rebuild_and_publish", side_effect=slow_rebuild):
                t0 = time.monotonic()
                idx.ensure_synced_with_collection(fake_col, allow_async_rebuild=True)
                elapsed = time.monotonic() - t0
            # Query thread must return immediately (<0.15s) instead of waiting 0.25s for rebuild
            self.assertLess(elapsed, 0.15)
            self.assertTrue(rebuild_done.wait(timeout=2.0))

    def test_bm25_cross_shard_merge_does_not_compare_raw_idf_scores(self):
        # Huge shard has high raw BM25 scores (14.0, 9.5); small shard's exact #1 hit has raw 3.2
        huge_shard = [
            {"id": "big1", "shard": "huge", "bm25_score": 14.0},
            {"id": "big2", "shard": "huge", "bm25_score": 9.5},
        ]
        small_shard = [
            {"id": "small1", "shard": "small", "bm25_score": 3.2},
            {"id": "small2", "shard": "small", "bm25_score": 1.1},
        ]
        merged = bm25_index.merge_bm25_shard_hits([huge_shard, small_shard])
        ids = [h["id"] for h in merged]
        # Both #1 hits (big1 and small1) must outrank #2 hit (big2), despite big2's raw 9.5 > small1's 3.2
        self.assertEqual(set(ids[:2]), {"big1", "small1"})
        self.assertLess(ids.index("small1"), ids.index("big2"))

    def test_code_graph_max_files_limit_sets_truncated_and_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            for i in range(4):
                (src / f"Mod{i}.java").write_text(f"public class Mod{i} {{ void run{i}() {{}} }}\n", encoding="utf-8")
            dbp = Path(tmp) / "shards" / "aosp_aaos__a15" / "code_graph.db"
            # Index all 4 files first, then re-index with max_files=2 -> must NOT delete the 2 unseen files!
            r_all = cg.index_directory_to_code_graph(src, dbp, max_files=10)
            self.assertEqual(r_all["files"], 4)

            res = cg.index_directory_to_code_graph(src, dbp, max_files=2)
            self.assertTrue(res["ok"])
            self.assertEqual(res["deleted"], 0)
            self.assertEqual(res["files"], 4)
            self.assertTrue(res["truncated"])
            self.assertIn("max_files limit (2)", res.get("warning", ""))

    def test_code_graph_does_not_silently_fallback_to_wrong_aosp_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "src"
            src.mkdir()
            (src / "AudioV14.java").write_text("public class AudioV14 { void boot14() {} }\n", encoding="utf-8")
            db14 = base / "shards" / "aosp_aaos__a14" / "code_graph.db"
            cg.index_directory_to_code_graph(src, db14)

            # Requesting a15 must NOT silently return a14 symbols!
            q15 = cg.query_code_graph("AudioV14", project="aosp_aaos", aosp_version="a15", base_dir=base)
            self.assertTrue(q15["ok"])
            self.assertEqual(q15["definitions"], [])
            self.assertEqual(q15["shards_searched"], [])

            # Requesting a14 finds it cleanly
            q14 = cg.query_code_graph("AudioV14", project="aosp_aaos", aosp_version="a14", base_dir=base)
            self.assertTrue(any(d["kind"] == "class" and d["name"] == "AudioV14" for d in q14["definitions"]))

    def test_code_graph_unreadable_folder_walk_error_does_not_delete_existing_files(self):
        """If os.walk hits PermissionError on a subfolder, existing graph data in that folder must NOT be deleted."""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            sub = src / "locked_sub"
            sub.mkdir(parents=True)
            (src / "Ok.java").write_text("public class Ok { void okFn() {} }\n", encoding="utf-8")
            (sub / "Secret.java").write_text("public class Secret { void secretFn() {} }\n", encoding="utf-8")
            dbp = Path(tmp) / "shards" / "aosp_aaos__a15" / "code_graph.db"

            # 1. Full clean index -> 2 files
            r1 = cg.index_directory_to_code_graph(src, dbp)
            self.assertEqual(r1["files"], 2)

            # 2. Simulate PermissionError on `locked_sub` during os.walk (only root Ok.java yielded)
            def fake_walk(top, onerror=None):
                if onerror is not None:
                    onerror(PermissionError(13, "Permission denied", str(sub)))
                yield str(top), [], ["Ok.java"]

            with mock.patch("web.ai.db.code_graph_indexer.os.walk", side_effect=fake_walk):
                r2 = cg.index_directory_to_code_graph(src, dbp)

            self.assertTrue(r2["ok"])
            self.assertEqual(r2["deleted"], 0)
            self.assertEqual(r2["files"], 2)
            self.assertTrue(r2["scan_errors"])
            self.assertIn("scan/read error", r2.get("warning", ""))
            # Secret.java is still intact in the graph
            qs = cg.query_code_graph("secretFn", db_path=dbp)
            self.assertTrue(any(d["name"] == "secretFn" for d in qs["definitions"]))

    def test_chroma_drop_shard_acquires_shard_lock(self):
        """H2: drop_shard() must acquire the per-shard lock before stopping/deleting."""
        from web.ai.db.chroma.store import ChromaVectorDB

        with tempfile.TemporaryDirectory() as tmp:
            store = ChromaVectorDB(base_dir=Path(tmp))
            shard_dir = store.shards_dir / "aosp_aaos__a15"
            shard_dir.mkdir(parents=True, exist_ok=True)
            (shard_dir / "chroma.sqlite3").write_bytes(b"db")

            real_lock = store._get_shard_lock("aosp_aaos__a15")
            entered = []

            class _SpyLock:
                def __enter__(self):
                    entered.append("enter")
                    real_lock.acquire()
                    return self

                def __exit__(self, *a):
                    real_lock.release()
                    entered.append("exit")

            with mock.patch.object(store, "_get_shard_lock", return_value=_SpyLock()):
                ok = store.drop_shard("aosp_aaos", "a15")
            self.assertTrue(ok)
            self.assertEqual(entered, ["enter", "exit"])
            self.assertFalse(shard_dir.exists())

    def test_chroma_drop_shard_acquires_cg_lock_before_shard_lock(self):
        """drop_shard() must acquire code_graph DB lock BEFORE shard lock so sync doesn't stall Chroma."""
        from web.ai.db.chroma.store import ChromaVectorDB

        with tempfile.TemporaryDirectory() as tmp:
            store = ChromaVectorDB(base_dir=Path(tmp))
            shard_dir = store.shards_dir / "aosp_aaos__a16"
            shard_dir.mkdir(parents=True, exist_ok=True)
            (shard_dir / "chroma.sqlite3").write_bytes(b"db")

            order = []

            class _SpyCgLock:
                def acquire(self, *a, **kw):
                    order.append("cg_acquire")
                    return True

                def release(self):
                    order.append("cg_release")

            class _SpyShardLock:
                def __enter__(self):
                    order.append("shard_enter")
                    return self

                def __exit__(self, *a):
                    order.append("shard_exit")

            with mock.patch("web.ai.db.code_graph_indexer._get_db_lock", return_value=_SpyCgLock()), \
                 mock.patch.object(store, "_get_shard_lock", return_value=_SpyShardLock()):
                ok = store.drop_shard("aosp_aaos", "a16")

            self.assertTrue(ok)
            self.assertEqual(order, ["cg_acquire", "shard_enter", "shard_exit", "cg_release"])

    def test_code_graph_lock_timeout_and_http_409_busy(self):
        """lock_timeout_s returns ok=False/busy=True, and root_dir route maps busy to HTTP 409."""
        import threading
        from flask import Flask
        from web.ai.db import code_graph as cg
        from web.ai.db.code_graph_indexer import _get_db_lock
        from web.ai.telua_web_ai import ai_bp
        import web.ai.routes.mcp_sources  # noqa: F401 (ensures routes are registered on ai_bp)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "src"
            root.mkdir()
            (root / "A.java").write_text("class A { void run() {} }\n", encoding="utf-8")
            base_dir = Path(tmp) / "vdb"
            db_path = base_dir / "shards" / "workspace__src" / "code_graph.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)

            held = threading.Event()
            release = threading.Event()

            def _hold():
                lk = _get_db_lock(db_path)
                lk.acquire()
                held.set()
                release.wait(timeout=5.0)
                lk.release()

            t = threading.Thread(target=_hold, daemon=True)
            t.start()
            self.assertTrue(held.wait(timeout=2.0))
            try:
                res = cg.index_directory_to_code_graph(root, db_path, lock_timeout_s=0.05)
                self.assertFalse(res["ok"])
                self.assertTrue(res.get("busy"))

                app = Flask(__name__)
                app.register_blueprint(ai_bp)
                vdb = mock.MagicMock()
                vdb.base_dir = base_dir
                client = app.test_client()
                with mock.patch("web.ai.db.get_vector_db", return_value=vdb), \
                     mock.patch("web.ai.telua_mcp_skill.get_all_configured_sources", return_value=[]), \
                     mock.patch("web.ai.db.code_graph.index_directory_to_code_graph", return_value=res):
                    resp = client.post("/api/ai/code-graph/sync", json={"root_dir": str(root)})
                self.assertEqual(resp.status_code, 409)
                self.assertTrue(resp.get_json().get("busy"))
            finally:
                release.set()
                t.join(timeout=2.0)

    def test_code_graph_unopenable_db_does_not_abort_sync_and_status_exposes_summary(self):
        """An unopenable DB returns ok=False without raising; sync continues and status exposes last_summary & error."""
        from web.ai.db import code_graph as cg
        from web.ai.db import code_graph_sync as cgs

        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp) / "vdb"
            src_bad = Path(tmp) / "bad_src"
            src_good = Path(tmp) / "good_src"
            src_bad.mkdir()
            src_good.mkdir()
            (src_bad / "Bad.java").write_text("class Bad { void x() {} }\n", encoding="utf-8")
            (src_good / "Good.java").write_text("class Good { void y() {} }\n", encoding="utf-8")

            # Make code_graph.db a directory so sqlite3.connect fails
            bad_db_dir = base_dir / "shards" / "aosp_aaos__bad" / "code_graph.db"
            bad_db_dir.mkdir(parents=True, exist_ok=True)

            direct = cg.index_directory_to_code_graph(src_bad, bad_db_dir, source_id="s_bad")
            self.assertFalse(direct["ok"])
            self.assertIn("error", direct)

            sources = [
                {"id": "s_bad", "enabled": True, "dir": str(src_bad), "project": "aosp_aaos", "aosp_version": "bad"},
                {"id": "s_good", "enabled": True, "dir": str(src_good), "project": "aosp_aaos", "aosp_version": "good"},
            ]
            vdb = mock.MagicMock()
            vdb.base_dir = base_dir
            with mock.patch("web.ai.telua_mcp_skill.get_all_configured_sources", return_value=sources):
                sync_res = cgs.sync_code_graph_after_bm25(vdb=vdb)

            self.assertFalse(sync_res["ok"])
            self.assertEqual(sync_res["failed"], 1)
            self.assertEqual(len(sync_res["shards"]), 2)
            by_src = {r["source_id"]: r for r in sync_res["shards"]}
            self.assertFalse(by_src["s_bad"]["ok"])
            self.assertTrue(by_src["s_good"]["ok"])

            # Corrupt a real file shard too to verify get_code_graph_status() exposes per-shard error & last_summary
            corrupt_db = base_dir / "shards" / "aosp_aaos__corrupt" / "code_graph.db"
            corrupt_db.parent.mkdir(parents=True, exist_ok=True)
            corrupt_db.write_bytes(b"not-a-sqlite-file")

            st = cgs.get_code_graph_status(base_dir=base_dir)
            self.assertIn("last_summary", st)
            self.assertEqual(st["last_summary"]["failed"], 1)
            corrupt_entry = next((s for s in st["shards"] if s["shard"] == "aosp_aaos__corrupt"), None)
            self.assertIsNotNone(corrupt_entry)
            self.assertIn("error", corrupt_entry)

    def test_code_graph_root_dir_sibling_backfill_surfaces_errors(self):
        """When schema_migrated=True on root_dir sync, sibling backfill failures are returned in backfill_errors."""
        from flask import Flask
        from web.ai.telua_web_ai import ai_bp
        import web.ai.routes.mcp_sources  # noqa: F401

        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp) / "vdb"
            src1 = Path(tmp) / "src1"
            src2 = Path(tmp) / "src2"
            src1.mkdir()
            src2.mkdir()
            (src1 / "A.java").write_text("class A {}\n", encoding="utf-8")
            (src2 / "B.java").write_text("class B {}\n", encoding="utf-8")

            sources = [
                {"id": "s1", "enabled": True, "dir": str(src1), "project": "aosp_aaos", "aosp_version": "a15"},
                {"id": "s2", "enabled": True, "dir": str(src2), "project": "aosp_aaos", "aosp_version": "a15"},
            ]

            def _fake_index(root, db_path, source_id="", **kw):
                if source_id == "s1":
                    return {"ok": True, "schema_migrated": True, "indexed": 1, "skipped": 0, "nodes": 2, "edges": 0}
                return {"ok": False, "error": "disk full"}

            app = Flask(__name__)
            app.register_blueprint(ai_bp)
            vdb = mock.MagicMock()
            vdb.base_dir = base_dir
            client = app.test_client()
            with mock.patch("web.ai.db.get_vector_db", return_value=vdb), \
                 mock.patch("web.ai.telua_mcp_skill.get_all_configured_sources", return_value=sources), \
                 mock.patch("web.ai.db.code_graph.index_directory_to_code_graph", side_effect=_fake_index):
                resp = client.post("/api/ai/code-graph/sync", json={"root_dir": str(src1)})

            self.assertEqual(resp.status_code, 200)
            body = resp.get_json()
            self.assertTrue(body["ok"])
            self.assertIn("backfill_errors", body)
            self.assertTrue(any("s2: disk full" in e for e in body["backfill_errors"]))


if __name__ == "__main__":
    unittest.main()
