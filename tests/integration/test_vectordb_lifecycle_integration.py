#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# tests/integration/test_vectordb_lifecycle_integration.py — End-to-End
# VectorDB Lifecycle Integration Tests (real ChromaDB + real BM25s + real sync):
#   1. Incremental sync on modified & deleted files (no stale chunks in VectorDB/BM25s)
#   2. Strict Private vs Public isolation across Vector, BM25s & MCP search_vectordb
#   3. Embedding model dimension switch (384d -> 1024d) with confirm_wipe guard
#   4. Mid-sync cancellation & incremental resume without re-indexing completed files
# ==============================================================================

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
WEB_DIR = REPO_ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))


class _FixedDimEF:
    """Offline deterministic embedding function with configurable vector dimensions."""

    def __init__(self, dims: int = 16, tag: str = "ef16"):
        self._dims = int(dims)
        self._tag = tag

    def name(self) -> str:
        return self._tag

    def is_legacy(self) -> bool:
        return False

    def _vec(self, text: str) -> list:
        v = [0.01] * self._dims
        for i, ch in enumerate(str(text or "").encode("utf-8")):
            v[(ch + i) % self._dims] += 1.0
        norm = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / norm for x in v]

    def __call__(self, input):
        return [self._vec(t) for t in input]

    def embed_query(self, input):
        return [self._vec(t) for t in input]


class TestVectorDbLifecycleIntegration(unittest.TestCase):
    """Real ChromaDB + BM25s lifecycle integration tests."""

    def test_1_incremental_sync_modify_and_delete_cleans_stale_chunks(self):
        """Modifying a method removes old chunks & indexes new ones; deleting a file removes it from ChromaDB & BM25s."""
        try:
            import chromadb  # noqa: F401
        except ImportError:
            self.skipTest("chromadb not installed")

        import ai.db as db_mod
        import ai.db.chroma.store as chroma_store
        import ai.telua_mcp_skill as mcp_skill

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            src_dir = root / "repo"
            src_dir.mkdir(parents=True, exist_ok=True)
            data_dir = root / "vectordb"
            hashes_file = root / "hashes.json"

            f_audio = src_dir / "AudioPolicy.java"
            f_obsolete = src_dir / "ObsoleteDriver.java"
            f_audio.write_text(
                "public class AudioPolicy {\n"
                "    public void legacyMuteAllStreams() {\n"
                "        System.out.println(\"LEGACY_MUTE_TOKEN_V1\");\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            f_obsolete.write_text(
                "public class ObsoleteDriver {\n"
                "    public void obsoleteInitHardware() {\n"
                "        System.out.println(\"OBSOLETE_DRIVER_TOKEN_99\");\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )

            vdb = chroma_store.ChromaVectorDB(base_dir=data_dir)
            ef = _FixedDimEF(dims=16, tag="ef_inc_test")
            fake_sources = [{
                "id": "inc_src",
                "name": "Inc Source",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "api_level": 36,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": src_dir,
            }]

            def _load_h(backend="chroma", base_dir=None):
                if hashes_file.is_file():
                    return json.loads(hashes_file.read_text(encoding="utf-8"))
                return {}

            def _save_h(data, backend="chroma", base_dir=None):
                hashes_file.write_text(json.dumps(data), encoding="utf-8")

            try:
                with patch.object(vdb, "_get_embedding_fn", return_value=ef), \
                     patch.object(mcp_skill, "_repo_root", return_value=root), \
                     patch.object(mcp_skill, "_vectordb_base_dir", return_value=data_dir), \
                     patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                     patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                     patch.object(mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False, "sync_auto_split_mb": 0, "sources": fake_sources}), \
                     patch.object(mcp_skill, "_load_skill_hashes", side_effect=_load_h), \
                     patch.object(mcp_skill, "_save_skill_hashes", side_effect=_save_h), \
                     patch.object(mcp_skill, "save_mcp_skill_state", return_value=None), \
                     patch.object(db_mod, "get_vector_db", return_value=vdb):

                    # Pass 1: initial sync indexes both files
                    r1 = mcp_skill.sync_skills_to_chroma(incremental=True)
                    self.assertTrue(r1["ok"], r1)
                    hits_v1, _ = vdb.query("LEGACY_MUTE_TOKEN_V1", n_results=5, aosp_version="a16", search_mode="keyword")
                    self.assertTrue(any("LEGACY_MUTE_TOKEN_V1" in h["text"] for h in hits_v1))
                    hits_obs1, _ = vdb.query("OBSOLETE_DRIVER_TOKEN_99", n_results=5, aosp_version="a16", search_mode="keyword")
                    self.assertTrue(any("OBSOLETE_DRIVER_TOKEN_99" in h["text"] for h in hits_obs1))

                    # Modify AudioPolicy.java (bump mtime) and delete ObsoleteDriver.java
                    time.sleep(0.05)
                    f_audio.write_text(
                        "public class AudioPolicy {\n"
                        "    public void modernDuckNavigationStreams() {\n"
                        "        System.out.println(\"MODERN_DUCK_TOKEN_V2\");\n"
                        "    }\n"
                        "}\n",
                        encoding="utf-8",
                    )
                    f_obsolete.unlink()

                    # Pass 2: incremental sync replaces old chunks and deletes removed file chunks
                    r2 = mcp_skill.sync_skills_to_chroma(incremental=True)
                    self.assertTrue(r2["ok"], r2)

                    hits_new, _ = vdb.query("MODERN_DUCK_TOKEN_V2", n_results=5, aosp_version="a16", search_mode="keyword")
                    self.assertTrue(any("MODERN_DUCK_TOKEN_V2" in h["text"] for h in hits_new))

                    hits_old, _ = vdb.query("LEGACY_MUTE_TOKEN_V1", n_results=5, aosp_version="a16", search_mode="keyword")
                    self.assertFalse(any("LEGACY_MUTE_TOKEN_V1" in h["text"] for h in hits_old), "Stale method chunk must be deleted")

                    hits_del, _ = vdb.query("OBSOLETE_DRIVER_TOKEN_99", n_results=5, aosp_version="a16", search_mode="keyword")
                    self.assertFalse(any("OBSOLETE_DRIVER_TOKEN_99" in h["text"] for h in hits_del), "Deleted file chunk must be removed")
            finally:
                vdb.close()

    def test_2_private_vs_public_isolation_across_vector_bm25_and_mcp(self):
        """When include_private=False, neither Vector, BM25s, nor MCP search_vectordb may leak private chunks."""
        try:
            import chromadb  # noqa: F401
        except ImportError:
            self.skipTest("chromadb not installed")

        import ai.db as db_mod
        import ai.db.chroma.store as chroma_store
        import ai.telua_vectordb_mcp as mcp_mod

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(td))
            ef = _FixedDimEF(dims=16, tag="ef_priv_test")
            try:
                with patch.object(vdb, "_get_embedding_fn", return_value=ef):
                    vdb.upsert(
                        ids=["pub_1", "priv_1"],
                        documents=[
                            "PublicAudioGuide: standard AOSP CarAudioService volume group guideline.",
                            "SecretOemKey: CONFIDENTIAL_OEM_PROPRIETARY_SECRET_KEY_XYZ audio calibration.",
                        ],
                        metadatas=[
                            {
                                "source_id": "pub_src", "source_name": "Public Docs",
                                "project": "aosp_aaos", "aosp_version": "a16",
                                "rel_path": "PublicAudioGuide.md", "visibility": "public", "is_private": False,
                            },
                            {
                                "source_id": "priv_src", "source_name": "Private OEM",
                                "project": "aosp_aaos", "aosp_version": "a16",
                                "rel_path": "SecretOemKey.java", "visibility": "private", "is_private": True,
                            },
                        ],
                        project="aosp_aaos",
                        aosp_version="a16",
                        collection_name="telua_knowledge",
                    )

                    with patch.object(db_mod, "get_vector_db", return_value=vdb), \
                         patch.object(db_mod, "get_vector_db_config", return_value={"backend": "chroma", "embedding": {"model": "all-MiniLM-L6-v2"}}):
                        # Public-only MCP search must NEVER leak the private chunk (even on exact keyword match)
                        out_kw = mcp_mod._exec_search_vectordb({
                            "query": "CONFIDENTIAL_OEM_PROPRIETARY_SECRET_KEY_XYZ",
                            "aosp_version": "a16",
                            "search_mode": "keyword",
                            "include_private": False,
                        })
                        self.assertIn("No VectorDB matches", out_kw)
                        self.assertNotIn("SecretOemKey.java", out_kw)

                        out_hyb = mcp_mod._exec_search_vectordb({
                            "query": "audio calibration volume group",
                            "aosp_version": "a16",
                            "search_mode": "hybrid",
                            "include_private": False,
                        })
                        self.assertIn("PublicAudioGuide", out_hyb)
                        self.assertNotIn("CONFIDENTIAL_OEM_PROPRIETARY_SECRET_KEY_XYZ", out_hyb)

                        # When include_private=True, private chunk IS returned
                        out_priv = mcp_mod._exec_search_vectordb({
                            "query": "CONFIDENTIAL_OEM_PROPRIETARY_SECRET_KEY_XYZ",
                            "aosp_version": "a16",
                            "search_mode": "keyword",
                            "include_private": True,
                        })
                        self.assertIn("CONFIDENTIAL_OEM_PROPRIETARY_SECRET_KEY_XYZ", out_priv)
            finally:
                vdb.close()

    def test_3_embedding_model_switch_requires_confirm_and_prevents_dim_mismatch(self):
        """Switching embedding model requires confirm_wipe=True, wipes old shards, and allows clean re-index at new dims."""
        try:
            import chromadb  # noqa: F401
        except ImportError:
            self.skipTest("chromadb not installed")

        import ai.db as db_mod
        import ai.db.chroma.store as chroma_store

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            cfg_file = root / "overlay" / "ai_vectordb.json"
            data_dir = root / "vectordb"

            # Seed an existing 16-dim shard
            vdb_old = chroma_store.ChromaVectorDB(base_dir=data_dir)
            with patch.object(vdb_old, "_get_embedding_fn", return_value=_FixedDimEF(dims=16, tag="ef16")):
                vdb_old.upsert(
                    ids=["d1"], documents=["old 16d doc"], metadatas=[{"rel_path": "Old.java"}],
                    project="aosp_aaos", aosp_version="a16",
                )
            vdb_old.close()
            self.assertTrue((data_dir / "shards" / "aosp_aaos__a16" / "chroma.sqlite3").is_file())

            with patch.object(db_mod, "_vectordb_cfg_file", return_value=cfg_file), \
                 patch.object(db_mod, "DEFAULT_DATA_DIR", data_dir), \
                 patch.object(db_mod, "test_embedding_model", return_value=(True, "bge-m3 ok")):
                # 1. Without confirm_wipe -> blocked with needs_confirm=True, shard preserved
                ok_no, _pub, _msg, needs_confirm = db_mod.save_embedding_model_config(
                    {"model": "bge-m3"}, confirm_wipe=False
                )
                self.assertFalse(ok_no)
                self.assertTrue(needs_confirm)
                self.assertTrue((data_dir / "shards" / "aosp_aaos__a16").is_dir())

                # 2. With confirm_wipe=True -> wipes old 16d shard cleanly
                ok_yes, pub_yes, _msg2, needs2 = db_mod.save_embedding_model_config(
                    {"model": "bge-m3"}, confirm_wipe=True
                )
                self.assertTrue(ok_yes)
                self.assertFalse(needs2)
                self.assertEqual(pub_yes["embedding"]["model"], "bge-m3")
                self.assertFalse((data_dir / "shards" / "aosp_aaos__a16").exists())

            # 3. Re-indexing at 32 dims succeeds with zero DimensionMismatchError
            vdb_new = chroma_store.ChromaVectorDB(base_dir=data_dir)
            try:
                with patch.object(vdb_new, "_get_embedding_fn", return_value=_FixedDimEF(dims=32, tag="ef32")):
                    vdb_new.upsert(
                        ids=["d2"], documents=["new 32d doc"], metadatas=[{"rel_path": "New.java"}],
                        project="aosp_aaos", aosp_version="a16",
                    )
                    recs, _ = vdb_new.query("new 32d doc", n_results=2, aosp_version="a16", search_mode="vector")
                    self.assertEqual(len(recs), 1)
                    self.assertEqual(recs[0]["id"], "d2")
            finally:
                vdb_new.close()

    def test_4_cancel_sync_midway_and_resume_incrementally(self):
        """Cancelling a sync preserves written batches & hashes; the next incremental sync skips completed files."""
        try:
            import chromadb  # noqa: F401
        except ImportError:
            self.skipTest("chromadb not installed")

        import ai.db as db_mod
        import ai.db.chroma.store as chroma_store
        import ai.telua_mcp_skill as mcp_skill

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            src_dir = root / "repo"
            src_dir.mkdir(parents=True, exist_ok=True)
            data_dir = root / "vectordb"
            hashes_file = root / "hashes.json"

            for i in range(4):
                (src_dir / f"Module{i}.java").write_text(
                    f"public class Module{i} {{ public void runStep{i}() {{ System.out.println({i}); }} }}\n",
                    encoding="utf-8",
                )

            vdb = chroma_store.ChromaVectorDB(base_dir=data_dir)
            ef = _FixedDimEF(dims=16, tag="ef_cancel_test")
            fake_sources = [{
                "id": "can_src",
                "name": "Cancel Source",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "api_level": 36,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": src_dir,
            }]

            def _load_h(backend="chroma", base_dir=None):
                if hashes_file.is_file():
                    return json.loads(hashes_file.read_text(encoding="utf-8"))
                return {}

            def _save_h(data, backend="chroma", base_dir=None):
                hashes_file.write_text(json.dumps(data), encoding="utf-8")

            orig_upsert = vdb.upsert
            upsert_calls = {"n": 0, "cancel_after_first": True}

            def _cancelling_upsert(*args, **kwargs):
                orig_upsert(*args, **kwargs)
                upsert_calls["n"] += 1
                if upsert_calls["cancel_after_first"] and upsert_calls["n"] == 1:
                    mcp_skill._SYNC_CANCEL.set()

            try:
                with patch.object(vdb, "_get_embedding_fn", return_value=ef), \
                     patch.object(vdb, "upsert", side_effect=_cancelling_upsert), \
                     patch.object(mcp_skill, "_repo_root", return_value=root), \
                     patch.object(mcp_skill, "_vectordb_base_dir", return_value=data_dir), \
                     patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                     patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                     patch.object(mcp_skill, "get_mcp_skill_config", return_value={
                         "auto_git_pull": False, "sync_auto_split_mb": 0,
                         "sync_reader_threads": 1, "sync_embed_workers": 1, "sync_batch_size": 1,
                         "sources": fake_sources,
                     }), \
                     patch.object(mcp_skill, "_load_skill_hashes", side_effect=_load_h), \
                     patch.object(mcp_skill, "_save_skill_hashes", side_effect=_save_h), \
                     patch.object(mcp_skill, "save_mcp_skill_state", return_value=None), \
                     patch.object(db_mod, "get_vector_db", return_value=vdb):

                    # Pass 1: cancels after first batch
                    r1 = mcp_skill.sync_skills_to_chroma(incremental=True)
                    self.assertTrue(r1["cancelled"], f"Expected cancelled=True, got {r1}")
                    self.assertGreaterEqual(r1["indexed"], 1)
                    saved_after_cancel = _load_h()
                    self.assertGreaterEqual(len(saved_after_cancel), 1, "Hashes of completed files must be checkpointed on cancel")

                    # Pass 2: resume incrementally -> skips already-completed files and finishes the rest
                    upsert_calls["cancel_after_first"] = False
                    r2 = mcp_skill.sync_skills_to_chroma(incremental=True)
                    self.assertTrue(r2["ok"], r2)
                    self.assertFalse(r2["cancelled"])
                    self.assertGreaterEqual(r2["skipped"], 1, "Resumed sync must skip already-indexed files")
                    self.assertEqual(len(_load_h()), 4, "All 4 files must be indexed after resume")
            finally:
                mcp_skill._SYNC_CANCEL.clear()
                vdb.close()


if __name__ == "__main__":
    unittest.main()
