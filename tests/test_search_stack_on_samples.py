"""End-to-end accuracy unit tests for VectorDB (Chroma), BM25 (BM25s), and Code Graph
using the real Java & C++ fixtures in tests/code/.
"""

import hashlib
import math
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from web.ai.db import code_graph as cg
from web.ai.db.chroma.store import ChromaVectorDB
from web.ai.tools import knowledge as knowledge_tools


SAMPLES_DIR = Path(__file__).resolve().parent / "code"
PROJECT = "aosp_aaos"
VERSION = "samples"
SOURCE_ID = "tests_code_samples"


class _DeterministicTokenEF:
    """Fast offline deterministic 64-dim bag-of-tokens embedding function for ChromaDB tests."""

    def __init__(self, dim: int = 256):
        self._dim = dim

    def name(self) -> str:
        return "telua_test_hash_ef_v1"

    def _embed_one(self, text: str) -> list:
        vec = [0.0] * self._dim
        tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", str(text or ""))
        for tok in tokens:
            # Split camelCase so e.g. `setGroupVolume` matches both whole token and sub-words
            parts = [tok.lower()] + [p.lower() for p in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|[0-9]+", tok)]
            for p in parts:
                if len(p) < 2:
                    continue
                h = int(hashlib.md5(p.encode("utf-8")).hexdigest()[:8], 16)
                vec[h % self._dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def __call__(self, input):
        return [self._embed_one(t) for t in input]

    def embed_query(self, input):
        if isinstance(input, str):
            return [self._embed_one(input)]
        return [self._embed_one(t) for t in input]


def _load_sample_chunks():
    """Load all Java & C++ fixture files recursively from tests/code/ as chunk dicts."""
    chunks = []
    for sub in ("java", "cpp"):
        for fp in sorted((SAMPLES_DIR / sub).rglob("*.*")):
            if not fp.is_file():
                continue
            text = fp.read_text(encoding="utf-8")
            rel = fp.relative_to(SAMPLES_DIR).as_posix()
            total_lines = max(1, len(text.splitlines()))
            chunks.append({
                "id": f"{SOURCE_ID}__{rel.replace('/', '__')}",
                "document": text,
                "metadata": {
                    "source": SOURCE_ID,
                    "source_id": SOURCE_ID,
                    "file": rel,
                    "path": rel,
                    "rel_path": rel,
                    "start_line": 1,
                    "end_line": total_lines,
                    "line_start": 1,
                    "line_end": total_lines,
                    "project": PROJECT,
                    "aosp_version": VERSION,
                    "lang": "java" if fp.suffix == ".java" else "cpp",
                },
            })
    return chunks


class TestSearchStackOnSamples(unittest.TestCase):
    """Guarantees VectorDB, BM25, Code Graph, and Search<->CodeGraph enrichment all return accurate results on tests/code."""

    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.base_dir = Path(cls._td.name) / "vdb"
        cls.chunks = _load_sample_chunks()
        assert len(cls.chunks) >= 24, f"Expected >=24 sample files in {SAMPLES_DIR}, got {len(cls.chunks)}"

        # 1. Index into real ChromaVectorDB (using fast deterministic token embeddings)
        cls.vdb = ChromaVectorDB(base_dir=cls.base_dir)
        cls._ef = _DeterministicTokenEF()
        cls._ef_patch = patch.object(cls.vdb, "_get_embedding_fn", return_value=cls._ef)
        cls._ef_patch.start()
        ok, err = cls.vdb.is_available()
        if not ok:
            cls._ef_patch.stop()
            cls._td.cleanup()
            raise unittest.SkipTest(f"chromadb unavailable: {err}")

        cls.vdb.upsert(
            ids=[c["id"] for c in cls.chunks],
            documents=[c["document"] for c in cls.chunks],
            metadatas=[c["metadata"] for c in cls.chunks],
            project=PROJECT,
            aosp_version=VERSION,
        )

        # 2. Index into Code Graph in the exact same shard directory
        cls.cg_db_path = cls.base_dir / "shards" / f"{PROJECT}__{VERSION}" / "code_graph.db"
        cls.cg_res = cg.index_directory_to_code_graph(
            SAMPLES_DIR,
            cls.cg_db_path,
            source_id=SOURCE_ID,
        )

    @classmethod
    def tearDownClass(cls):
        try:
            cls.vdb.close()
        except Exception:
            pass
        try:
            cls._ef_patch.stop()
        except Exception:
            pass
        cls._td.cleanup()

    # ── 1. BM25 (ShardBM25Index via ChromaVectorDB search_mode='bm25') ────────
    def test_bm25_returns_exact_java_and_cpp_files(self):
        hits_java, shards_j = self.vdb.query(
            "setGroupVolume CarVolumeService",
            n_results=3,
            project=PROJECT,
            aosp_version=VERSION,
            search_mode="keyword",
        )
        self.assertIn(f"{PROJECT}__{VERSION}", shards_j)
        self.assertEqual(self.vdb.get_last_query_warnings(), [])
        self.assertTrue(hits_java, "BM25 returned no hits for setGroupVolume")
        top2_java = {h["meta"]["file"] for h in hits_java[:2]}
        self.assertEqual(top2_java, {"java/CarVolumeService.java", "java/CarAudioFocusController.java"})

        hits_vol_only, _ = self.vdb.query(
            "onZoneConfigUpdated mZoneGains",
            n_results=3,
            project=PROJECT,
            aosp_version=VERSION,
            search_mode="keyword",
        )
        self.assertTrue(hits_vol_only)
        self.assertEqual(hits_vol_only[0]["meta"]["file"], "java/CarVolumeService.java")

        hits_focus, _ = self.vdb.query(
            "requestTransientDuck DUCK_GAIN_DB",
            n_results=3,
            project=PROJECT,
            aosp_version=VERSION,
            search_mode="keyword",
        )
        self.assertTrue(hits_focus)
        self.assertEqual(hits_focus[0]["meta"]["file"], "java/CarAudioFocusController.java")

        hits_cpp, _ = self.vdb.query(
            "writeAudioGain VhalPropertyClient",
            n_results=3,
            project=PROJECT,
            aosp_version=VERSION,
            search_mode="keyword",
        )
        self.assertTrue(hits_cpp)
        cpp_files = {h["meta"]["file"] for h in hits_cpp}
        self.assertIn("cpp/VhalPropertyClient.cpp", cpp_files)

    # ── 2. VectorDB (pure vector + hybrid) accuracy & shard isolation ─────────
    def test_vectordb_vector_and_hybrid_search_return_expected_files(self):
        res_vec, shards_v = self.vdb.query(
            "setGroupVolume CarVolumeService",
            n_results=3,
            project=PROJECT,
            aosp_version=VERSION,
            search_mode="vector",
        )
        self.assertIn(f"{PROJECT}__{VERSION}", shards_v)
        self.assertEqual(self.vdb.get_last_query_warnings(), [])
        self.assertTrue(res_vec, "Pure vector search returned no hits")
        self.assertIn("java/CarVolumeService.java", [r["meta"]["file"] for r in res_vec[:2]])

        res_hyb, shards_h = self.vdb.query(
            "VehicleAudioHal applyGain clampGain",
            n_results=3,
            project=PROJECT,
            aosp_version=VERSION,
            search_mode="hybrid",
        )
        self.assertIn(f"{PROJECT}__{VERSION}", shards_h)
        self.assertEqual(self.vdb.get_last_query_warnings(), [])
        self.assertTrue(res_hyb, "Hybrid search returned no hits for VehicleAudioHal")
        self.assertIn("cpp/VehicleAudioHal.cpp", [r["meta"]["file"] for r in res_hyb[:2]])

        # Shard isolation: querying a different version must return 0 hits
        res_other, _ = self.vdb.query(
            "setGroupVolume",
            n_results=5,
            project=PROJECT,
            aosp_version="nonexistent_aosp_version",
            search_mode="hybrid",
        )
        self.assertEqual(res_other, [])

    # ── 3. Code Graph accuracy (Java + C++) ───────────────────────────────────
    def test_code_graph_returns_accurate_java_and_cpp_relationships(self):
        self.assertTrue(self.cg_res["ok"])
        self.assertEqual(self.cg_res["indexed"], len(self.chunks))

        # Java: AIDL_IMPL + callers of CarVolumeService.setGroupVolume
        q_aidl = cg.query_code_graph("ICarVolumeCallback", db_path=self.cg_db_path)
        self.assertTrue(
            any(i["kind"] == "AIDL_IMPL" and i["sub"] == "CarVolumeService" for i in q_aidl["impls"])
        )

        q_java = cg.query_code_graph(
            "CarVolumeService.setGroupVolume",
            db_path=self.cg_db_path,
            direction="both",
            depth=1,
        )
        callers = {c["caller"] for c in q_java["callers"]}
        self.assertTrue(any("CarAudioFocusController.requestTransientDuck" in c for c in callers))
        self.assertTrue(any("CarAudioFocusController.abandonFocus" in c for c in callers))
        callees = {c["callee"] for c in q_java["callees"]}
        self.assertTrue(any("evaluateGain" in c for c in callees))
        self.assertTrue(any("build" in c for c in callees))

        # C++: VehicleAudioHal -> VhalPropertyClient.writeAudioGain
        q_cpp = cg.query_code_graph(
            "VhalPropertyClient.writeAudioGain",
            db_path=self.cg_db_path,
            direction="callers",
            depth=1,
        )
        cpp_callers = {c["caller"] for c in q_cpp["callers"]}
        self.assertTrue(any("VehicleAudioHal" in c and "applyGain" in c for c in cpp_callers))
        self.assertTrue(any("VehicleAudioHal" in c and "setMuted" in c for c in cpp_callers))

    # ── 4. End-to-End search_knowledge <-> Code Graph auto-enrichment ─────────
    def test_search_knowledge_tool_auto_enriches_with_code_graph(self):
        with patch("web.ai.db.get_vector_db", return_value=self.vdb), \
             patch("web.ai.agent_tools._effective_chroma_data_dir", return_value=self.base_dir):
            rendered = knowledge_tools._tool_search_knowledge_impl({
                "query": "setGroupVolume CarVolumeService",
                "project": PROJECT,
                "aosp_version": VERSION,
                "n_results": 2,
            })
        self.assertIn("CarVolumeService.java", rendered)
        self.assertIn("Code Graph", rendered)
        self.assertIn("CarAudioFocusController.requestTransientDuck", rendered)
        self.assertIn("VehiclePolicyEngine.evaluateGain", rendered)

    # ── 5. VectorDB & BM25 accuracy across weborder, webcheckout & cpp/telemetry ──
    def test_vectordb_and_bm25_on_weborder_webcheckout_and_cpp_telemetry(self):
        cases = [
            ("TelemetryCollector validateReading collectAndPublish", "TelemetryCollector.cpp"),
            ("CanBusTelemetrySink encodeFrame transmitFrame", "CanBusTelemetrySink.cpp"),
            ("OrderApiController handleCreateOrder OrderService", "OrderApiController.java"),
            ("SqlOrderRepository executeInsert openConnection", "SqlOrderRepository.java"),
            ("CheckoutController STATUS_CONFLICT repeated requestId", "CheckoutController.java"),
            ("PriceCalculator FREE_SHIPPING_THRESHOLD_CENTS applyCoupon", "PriceCalculator.java"),
        ]
        for query, expected_file in cases:
            for mode in ("keyword", "vector", "hybrid"):
                hits, _ = self.vdb.query(
                    query_text=query,
                    n_results=3,
                    project=PROJECT,
                    aosp_version=VERSION,
                    search_mode=mode,
                )
                top_files = [(h.get("meta") or {}).get("rel_path", "") for h in hits]
                self.assertTrue(
                    any(f.endswith(expected_file) for f in top_files),
                    f"mode={mode} query={query!r} expected {expected_file} in {top_files}",
                )

    # ── 6. Missing symbol warning: TelemetryDaemon must flag NO EXACT MATCH ──
    def test_search_knowledge_warns_no_exact_match_for_missing_symbol(self):
        with patch("web.ai.db.get_vector_db", return_value=self.vdb), \
             patch("web.ai.agent_tools._effective_chroma_data_dir", return_value=self.base_dir):
            rendered = knowledge_tools._tool_search_knowledge_impl({
                "query": "TelemetryDaemon",
                "project": PROJECT,
                "aosp_version": VERSION,
                "n_results": 3,
            })
        self.assertIn("[NO EXACT MATCH for `TelemetryDaemon`]", rendered)


if __name__ == "__main__":
    unittest.main()
