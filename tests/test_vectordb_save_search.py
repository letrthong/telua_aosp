#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# test_vectordb_save_search.py — Round-trip unittest for the Telua VectorDB.
#
# Verifies that Java example templates from repos/telua_skill/Java_Android/examples
# can be SAVED into the sharded VectorDB and SEARCHED back correctly:
#   1. save  : add() each example file into a temporary shard (project/version)
#   2. search: query() with semantic keywords must return the right template
#   3. shard isolation: a doc saved in shard A must not leak into shard B
#   4. delete: delete_by_source() removes only that source's documents
#
# Uses the real ChromaDB backend with its built-in default embedding function
# (all-MiniLM-L6-v2 ONNX) — no network, no external services.
#
# Run:
#   cd /home/etr1hc/telua_aosp
#   python3 tests/test_vectordb_save_search.py
#   (or) python3 -m unittest tests.test_vectordb_save_search -v
# ==============================================================================

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "web"))

from ai.db import get_vector_db  # noqa: E402
from ai.db.base import shard_key  # noqa: E402

EXAMPLES_DIR = REPO_ROOT / "repos" / "telua_skill" / "Java_Android" / "examples"


def _norm_source_id(filename: str) -> str:
    """Production source_id convention (telua_mcp_skill): lowercase, '-'/'.' -> '_'."""
    return filename.lower().replace("-", "_").replace(".", "_")


# (file name, query keywords that should semantically match the template)
EXPECTED_MATCHES = [
    ("SingletonTemplate.java", "thread safe singleton double checked locking"),
    ("RepositoryPatternTemplate.java", "repository pattern data source abstraction"),
    ("ProducerConsumerTemplate.java", "producer consumer blocking queue threads"),
    ("SafeHandlerLeakPreventionTemplate.java", "handler leak prevention weak reference"),
    ("BinderServiceTemplate.java", "binder service aidl ipc bound"),
]

TEST_PROJECT = "unittest_proj"
TEST_VERSION = "v_test"
TEST_COLLECTION = "telua_knowledge"

# Embedding model under test: "bge-m3" (1024 dims, multilingual VN/EN, 8K ctx,
# local ONNX — no network) or "" for ChromaDB built-in all-MiniLM-L6-v2.
EMBEDDING_MODEL = "bge-m3"


def _vdb_config():
    if not EMBEDDING_MODEL:
        return {}
    return {"embedding": {"model": EMBEDDING_MODEL, "bge_runtime": "local_onnx"}}


def _load_example_docs():
    """Load example files as (normalized_source_id, text) pairs.

    Follows the production convention (telua_mcp_skill._make_skill_entry):
    source_id is lowercased with '-'/'.' replaced by '_' so that
    delete_by_source()'s clean_tag() normalization matches.
    """
    docs = []
    for name, _ in EXPECTED_MATCHES:
        path = EXAMPLES_DIR / name
        if path.is_file():
            docs.append((_norm_source_id(name), path.read_text(encoding="utf-8", errors="replace")))
    return docs


class VectorDBSaveSearchTest(unittest.TestCase):
    """Round-trip save & search tests against a temporary ChromaDB shard."""

    @classmethod
    def setUpClass(cls):
        ok, reason = cls._check_chroma()
        if not ok:
            raise unittest.SkipTest(f"chromadb unavailable: {reason}")

        cls.tmp_dir = tempfile.mkdtemp(prefix="telua_vdb_test_")
        cls.vdb = get_vector_db(
            backend="chroma", base_dir=Path(cls.tmp_dir), config=_vdb_config())
        cls.docs = _load_example_docs()
        if len(cls.docs) < 3:
            raise unittest.SkipTest(
                f"expected example files missing under {EXAMPLES_DIR}")

        # --- SAVE phase: one document per example file -----------------------
        for source_id, text in cls.docs:
            shard = cls.vdb.add(
                doc_id=f"unittest::{source_id}",
                document=text,
                metadata={
                    "source_id": source_id,
                    "title": source_id.replace(".java", ""),
                    "language": "java",
                    "kind": "example_template",
                },
                project=TEST_PROJECT,
                aosp_version=TEST_VERSION,
                collection_name=TEST_COLLECTION,
            )
            assert shard == shard_key(TEST_PROJECT, TEST_VERSION), (
                f"unexpected shard key: {shard}")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.vdb.close()
        finally:
            shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    @staticmethod
    def _check_chroma():
        try:
            import chromadb  # noqa: F401
            return True, ""
        except ImportError as exc:
            return False, str(exc)

    # --- 1. save persisted & countable ---------------------------------------
    def test_01_saved_documents_are_counted(self):
        status = self.vdb.status(collection_name=TEST_COLLECTION)
        self.assertTrue(status, "status() returned empty dict")

        shard = shard_key(TEST_PROJECT, TEST_VERSION)
        shards = status.get("shards") or []
        keys = [s["key"] if isinstance(s, dict) else str(s) for s in shards]
        self.assertTrue(
            any(shard in str(k) for k in keys),
            f"shard '{shard}' not found in status keys: {keys}")

    # --- 2. semantic search returns the right template ------------------------
    def test_02_search_returns_matching_template(self):
        for filename, keywords in EXPECTED_MATCHES:
            expected_sid = _norm_source_id(filename)
            with self.subTest(source=filename):
                records, queried = self.vdb.query(
                    query_text=keywords,
                    n_results=3,
                    project=TEST_PROJECT,
                    aosp_version=TEST_VERSION,
                    collection_name=TEST_COLLECTION,
                )
                self.assertTrue(queried, f"no shard queried for '{filename}'")
                self.assertTrue(records, f"no results for query '{keywords}'")

                top_meta = records[0]["meta"]
                self.assertEqual(
                    top_meta.get("source_id"), expected_sid,
                    f"query '{keywords}' -> top hit was "
                    f"'{top_meta.get('source_id')}', expected '{expected_sid}'")

    # --- 3. shard isolation ----------------------------------------------------
    def test_03_shard_isolation_between_projects(self):
        # Save a marker doc into a DIFFERENT project shard
        other_project = "unittest_other"
        self.vdb.add(
            doc_id="unittest::other_marker",
            document="unique marker document about weaviate migrations",
            metadata={"source_id": "other_marker", "kind": "marker"},
            project=other_project,
            aosp_version=TEST_VERSION,
            collection_name=TEST_COLLECTION,
        )
        try:
            # Query the original shard: marker must NOT appear
            records, _ = self.vdb.query(
                query_text="unique marker document weaviate migrations",
                n_results=5,
                project=TEST_PROJECT,
                aosp_version=TEST_VERSION,
                collection_name=TEST_COLLECTION,
            )
            sources = [r["meta"].get("source_id") for r in records]
            self.assertNotIn(
                "other_marker", sources,
                f"cross-shard leak! other project doc returned: {sources}")

            # Query the other shard: marker MUST appear
            records_other, queried_other = self.vdb.query(
                query_text="unique marker document weaviate migrations",
                n_results=5,
                project=other_project,
                aosp_version=TEST_VERSION,
                collection_name=TEST_COLLECTION,
            )
            self.assertTrue(queried_other, "other shard was not queried")
            self.assertEqual(
                records_other[0]["meta"].get("source_id"), "other_marker")
        finally:
            self.vdb.drop_shard(
                project=other_project,
                aosp_version=TEST_VERSION,
                collection_name=TEST_COLLECTION,
            )

    # --- 4. delete_by_source removes only that source --------------------------
    def test_04_delete_by_source_removes_only_target(self):
        victim = self.docs[-1][0]  # last loaded example (normalized source_id)
        deleted = self.vdb.delete_by_source(
            source_id=victim,
            project=TEST_PROJECT,
            aosp_version=TEST_VERSION,
            collection_name=TEST_COLLECTION,
        )
        self.assertGreaterEqual(deleted, 1, f"delete_by_source removed {deleted} docs")

        records, _ = self.vdb.query(
            query_text="singleton repository binder handler template",
            n_results=10,
            project=TEST_PROJECT,
            aosp_version=TEST_VERSION,
            collection_name=TEST_COLLECTION,
        )
        sources = [r["meta"].get("source_id") for r in records]
        self.assertNotIn(victim, sources, f"deleted source '{victim}' still searchable")
        # other docs must survive
        survivors = {d[0] for d in self.docs[:-1]}
        self.assertTrue(
            survivors & set(sources),
            f"no survivor docs found after delete; got {sources}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
