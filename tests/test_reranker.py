# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0 (the "License").
# ==============================================================================
"""Unit tests for web/ai/db/reranker.py (second-stage hybrid search reranker)."""

import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "web"))

from ai.db import reranker as rr  # noqa: E402
from ai.db.bm25_index import merge_hybrid_rrf  # noqa: E402


def _hit(hid, text, rrf=0.0, **meta):
    return {"id": hid, "shard": "s", "text": text, "meta": dict(meta), "rrf_score": rrf}


class TestTokenizing(unittest.TestCase):
    def test_split_identifier_camel_and_snake(self):
        self.assertEqual(rr.split_identifier("getVolumeLevel"), ["get", "volume", "level"])
        self.assertEqual(rr.split_identifier("set_audio_mode"), ["set", "audio", "mode"])
        self.assertEqual(rr.split_identifier("HTTPServer2"), ["http", "server", "2"])

    def test_tokenize_query_drops_stopwords(self):
        raw, words = rr.tokenize_query("how does AudioManager setVolume work")
        self.assertIn("audiomanager", raw)
        self.assertNotIn("how", raw)
        self.assertIn("volume", words)
        self.assertIn("audio", words)


class TestMode(unittest.TestCase):
    def test_modes(self):
        for val, exp in [("off", "off"), ("0", "off"), ("false", "off"),
                         ("heuristic", "heuristic"),
                         ("cross-encoder", "cross_encoder")]:
            with patch.dict(os.environ, {"TELUA_RERANK": val}):
                self.assertEqual(rr.get_rerank_mode(), exp, val)

    def test_default_is_off(self):
        env = {k: v for k, v in os.environ.items() if k != "TELUA_RERANK"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(rr, "_load_reranker_cfg", return_value={"enabled": False, "mode": "heuristic"}):
            self.assertEqual(rr.get_rerank_mode(), "off")
            self.assertEqual(rr.candidate_pool_size(4), 4)

    def test_config_enables_reranker_and_env_overrides(self):
        env = {k: v for k, v in os.environ.items() if k != "TELUA_RERANK"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(rr, "_load_reranker_cfg", return_value={"enabled": True, "mode": "heuristic", "pool_multiplier": 4}):
            self.assertEqual(rr.get_rerank_mode(), "heuristic")
            self.assertEqual(rr.candidate_pool_size(4), 16)
        with patch.dict(os.environ, {"TELUA_RERANK": "off"}), \
             patch.object(rr, "_load_reranker_cfg", return_value={"enabled": True, "mode": "heuristic"}):
            self.assertEqual(rr.get_rerank_mode(), "off")

    def test_save_reranker_config_persists_without_wipe(self):
        import tempfile
        from pathlib import Path
        from ai import db as vdb_mod

        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "ai_vectordb.json"
            with patch.object(vdb_mod, "_vectordb_cfg_file", return_value=cfg_file):
                # Default is disabled
                self.assertFalse(vdb_mod.get_vector_db_config()["reranker"]["enabled"])
                ok, pub, _msg = vdb_mod.save_reranker_config({
                    "enabled": True,
                    "mode": "heuristic",
                    "pool_multiplier": 4,
                })
                self.assertTrue(ok)
                self.assertTrue(pub["reranker"]["enabled"])
                self.assertEqual(pub["reranker"]["pool_multiplier"], 4)
                # Invalid mode rejected
                ok_bad, _, _ = vdb_mod.save_reranker_config({"enabled": True, "mode": "bogus"})
                self.assertFalse(ok_bad)

    def test_pool_size(self):
        with patch.dict(os.environ, {"TELUA_RERANK": "heuristic"}), \
             patch.object(rr, "_load_reranker_cfg", return_value={"pool_multiplier": 3}):
            self.assertEqual(rr.candidate_pool_size(4), 12)
            self.assertEqual(rr.candidate_pool_size(25), rr.MAX_POOL)
        with patch.dict(os.environ, {"TELUA_RERANK": "off"}):
            self.assertEqual(rr.candidate_pool_size(4), 4)

    def test_override_rerank_mode_thread_local(self):
        with patch.dict(os.environ, {"TELUA_RERANK": "heuristic"}):
            self.assertEqual(rr.get_rerank_mode(), "heuristic")
            with rr.override_rerank_mode("off"):
                self.assertEqual(rr.get_rerank_mode(), "off")
            self.assertEqual(rr.get_rerank_mode(), "heuristic")


class TestHeuristicRerank(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(os.environ, {"TELUA_RERANK": "heuristic"})
        self._env.start()

    def tearDown(self):
        self._env.stop()

    def test_exact_symbol_beats_higher_rrf(self):
        hits = [
            _hit("noise", "unrelated config text", rrf=0.030, chunk_type="class_context",
                 symbol_name="__class_context__", rel_path="a/Other.java"),
            _hit("target", "void setVolume(int v) { mVolume = v; }", rrf=0.020,
                 chunk_type="method_symbol", symbol_name="setVolume", rel_path="audio/AudioService.java"),
        ]
        out = rr.rerank_hits("setVolume", hits, 2)
        self.assertEqual(out[0]["id"], "target")
        self.assertEqual(out[0]["reranker"], "heuristic")
        self.assertIn("rerank_score", out[0])

    def test_path_match_boosts(self):
        hits = [
            _hit("x", "volume handling generic", rrf=0.02, chunk_type="text_range", rel_path="misc/readme.md"),
            _hit("y", "volume handling generic", rrf=0.02, chunk_type="text_range", rel_path="audio/volume.cpp"),
        ]
        out = rr.rerank_hits("volume audio", hits, 2)
        self.assertEqual(out[0]["id"], "y")

    def test_top_n_truncates_and_same_objects(self):
        hits = [_hit(str(i), f"text {i}", rrf=1.0 / (i + 1)) for i in range(10)]
        out = rr.rerank_hits("text", hits, 3)
        self.assertEqual(len(out), 3)
        self.assertTrue(all(o in hits for o in out))

    def test_stable_when_scores_tie(self):
        hits = [_hit(str(i), "same", rrf=0.0) for i in range(4)]
        # Identical content, no rrf -> rank prior preserves incoming order
        out = rr.rerank_hits("zzz", hits, 4)
        self.assertEqual([h["id"] for h in out], ["0", "1", "2", "3"])

    def test_empty_and_single(self):
        self.assertEqual(rr.rerank_hits("q", [], 5), [])
        one = [_hit("a", "t")]
        self.assertEqual(rr.rerank_hits("q", one, 5), one)

    def test_accepts_chroma_style_metadata_key(self):
        h = {"id": "m", "document": "setVolume body", "metadata": {"symbol_name": "setVolume",
             "chunk_type": "method_symbol"}, "rrf_score": 0.01}
        o = {"id": "n", "document": "nothing", "metadata": {}, "rrf_score": 0.02}
        out = rr.rerank_hits("setVolume", [o, h], 2)
        self.assertEqual(out[0]["id"], "m")

    def test_unrelated_method_symbol_does_not_outrank_higher_rrf_doc(self):
        hits = [
            _hit("doc_top", "general architecture notes", rrf=0.010, rel_path="unittest"),
            _hit("unrelated_fn", "void registerObserver() {}", rrf=0.007,
                 chunk_type="method_symbol", symbol_name="registerObserver", rel_path="examples/Template.java"),
        ]
        out = rr.rerank_hits("oemservice", hits, 2)
        self.assertEqual(out[0]["id"], "doc_top", "unrelated method_symbol must not jump above higher-RRF hit")


class TestOffAndFallbacks(unittest.TestCase):
    def test_off_preserves_order(self):
        hits = [_hit("a", "x", rrf=0.01), _hit("b", "setVolume", rrf=0.02, symbol_name="setVolume")]
        with patch.dict(os.environ, {"TELUA_RERANK": "off"}):
            out = rr.rerank_hits("setVolume", hits, 2)
        self.assertEqual([h["id"] for h in out], ["a", "b"])
        self.assertNotIn("rerank_score", out[0])

    def test_internal_error_returns_original_order(self):
        hits = [_hit("a", "x"), _hit("b", "y")]
        with patch.dict(os.environ, {"TELUA_RERANK": "heuristic"}), \
             patch.object(rr, "heuristic_scores", side_effect=RuntimeError("boom")):
            out = rr.rerank_hits("q", hits, 2)
        self.assertEqual([h["id"] for h in out], ["a", "b"])

    def test_cross_encoder_unavailable_falls_back_to_heuristic(self):
        hits = [_hit("a", "nothing", rrf=0.02), _hit("b", "setVolume", rrf=0.01,
                chunk_type="method_symbol", symbol_name="setVolume")]
        with patch.dict(os.environ, {"TELUA_RERANK": "cross_encoder"}), \
             patch.object(rr, "cross_encoder_scores", return_value=None):
            out = rr.rerank_hits("setVolume", hits, 2)
        self.assertEqual(out[0]["id"], "b")
        self.assertEqual(out[0]["reranker"], "heuristic")

    def test_cross_encoder_scores_used_when_available(self):
        hits = [_hit("a", "x"), _hit("b", "y")]
        with patch.dict(os.environ, {"TELUA_RERANK": "cross_encoder"}), \
             patch.object(rr, "cross_encoder_scores", return_value=[0.1, 0.9]):
            out = rr.rerank_hits("q", hits, 2)
        self.assertEqual([h["id"] for h in out], ["b", "a"])
        self.assertEqual(out[0]["reranker"], "cross_encoder")

    def test_load_cross_encoder_failure_is_cached(self):
        rr._CE_FAILED.discard("no/such-model")
        with patch.dict("sys.modules", {"sentence_transformers": None}):
            self.assertIsNone(rr._load_cross_encoder("no/such-model"))
        self.assertIn("no/such-model", rr._CE_FAILED)
        self.assertIsNone(rr._load_cross_encoder("no/such-model"))


class TestPipelineWithRRF(unittest.TestCase):
    def test_rrf_pool_then_rerank(self):
        vec = [_hit(f"v{i}", f"vec {i}", shard="s") for i in range(6)]
        bm = [_hit("target", "setVolume impl", chunk_type="method_symbol", symbol_name="setVolume")]
        bm += [_hit(f"b{i}", f"bm {i}") for i in range(5)]
        with patch.dict(os.environ, {"TELUA_RERANK": "heuristic"}):
            pool = rr.candidate_pool_size(2)
            merged = merge_hybrid_rrf(vec, bm, alpha=0.5, n_results=pool)
            out = rr.rerank_hits("setVolume", merged, 2)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["id"], "target")


if __name__ == "__main__":
    unittest.main()
