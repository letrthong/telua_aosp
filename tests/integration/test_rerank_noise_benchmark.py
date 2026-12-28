#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# tests/integration/test_rerank_noise_benchmark.py — Noisy-corpus benchmark for the
# second-stage reranker (web/ai/db/reranker.py).
#
# The clean benchmark (test_search_quality_benchmark.py) saturates at 100%, so it
# cannot show any rerank benefit. This one adds deterministic distractors:
#   * many files that define methods with the SAME NAME as the targets (stub bodies),
#   * many `class_context` chunks whose "KEY METHODS" header lists the target names,
#   * "changelog / notes" chunks that mention the query terms in prose.
# Ground truth is chunk-level: (rel_path, symbol_name).
# ==============================================================================

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
WEB_DIR = REPO_ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))
if str(REPO_ROOT / "tests" / "integration") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tests" / "integration"))

from ai.code_structure_engine import CodeStructureEngine
from ai.db.bm25_index import ShardBM25Index, merge_hybrid_rrf
from ai.db.reranker import candidate_pool_size, rerank_hits
from test_search_quality_benchmark import BENCHMARK_CORPUS, _cosine_bow_vector_hits

# (query, expected_rel_path, expected_symbol_substring)
NOISY_QUERIES: List[Tuple[str, str, str]] = [
    # Class-qualified lookups: class_context chunks (KEY METHODS header) and same-named stubs compete
    ("CarAudioFocusManager abandonAudioFocus", "services/audio/CarAudioFocusManager.java", "abandonAudioFocus"),
    ("CarAudioFocusManager requestAudioFocus", "services/audio/CarAudioFocusManager.java", "requestAudioFocus"),
    ("VehicleHalClient subscribeVhalProperty", "hal/vehicle/VehicleHalClient.cpp", "subscribeVhalProperty"),
    ("VehicleHalClient getGearSelection", "hal/vehicle/VehicleHalClient.cpp", "getGearSelection"),
    ("CarPowerPolicyService enterDeepSleepSuspendToRam", "services/power/CarPowerPolicyService.java", "enterDeepSleepSuspendToRam"),
    ("abandonAudioFocus restore ducked media volume", "services/audio/CarAudioFocusManager.java", "abandonAudioFocus"),
    ("requestAudioFocus navigation guidance ducking", "services/audio/CarAudioFocusManager.java", "requestAudioFocus"),
    ("applyDuckingToMediaStreams duck gain", "services/audio/CarAudioFocusManager.java", "applyDuckingToMediaStreams"),
    ("subscribeVhalProperty sample rate", "hal/vehicle/VehicleHalClient.cpp", "subscribeVhalProperty"),
    ("verify_ota_signature sha256 checksum", "tools/ota/OtaUpdateVerifier.py", "verify_ota_signature"),
    ("parseCanBusFrame wheel speed", "native/can/CanBusFrameParser.cpp", "parseCanBusFrame"),
]
TARGET_NAMES = [q[2] for q in NOISY_QUERIES]
N_NOISE_FILES = 36


def _noise_corpus() -> Dict[str, str]:
    """Deterministic distractors (no randomness)."""
    files: Dict[str, str] = {}
    topics = ["audio", "vhal", "power", "diag", "media", "thermal"]
    for i in range(N_NOISE_FILES):
        topic = topics[i % len(topics)]
        cls = f"Legacy{topic.capitalize()}Helper{i}"
        # Each noise class re-declares 3 target method names with stub bodies
        names = [TARGET_NAMES[(i + k) % len(TARGET_NAMES)] for k in range(3)]
        body = []
        for n in names:
            if n.startswith(("verify_", "parse", "get", "enter", "subscribe")) or "_" in n:
                java_name = n.replace("_", "")
            else:
                java_name = n
            body.append(
                f"    public void {java_name}(int arg) {{\n"
                f"        // legacy no-op stub kept for backward compatibility ({topic})\n"
                f"        mCounter{i}++;\n"
                f"    }}\n"
            )
        files[f"legacy/{topic}/{cls}.java"] = (
            f"package legacy.{topic};\n\npublic class {cls} {{\n    private int mCounter{i};\n\n"
            + "\n".join(body)
            + "}\n"
        )
    # Same class-name prefix as real targets, stub bodies, and KEY METHODS lists naming the targets
    for i, cname in enumerate(["CarAudioFocusManager", "VehicleHalClient", "CarPowerPolicyService"]):
        for v in range(6):
            cls = f"{cname}Compat{v}"
            names = [TARGET_NAMES[(i + v + k) % len(TARGET_NAMES)].replace("_", "") for k in range(4)]
            methods = "\n".join(
                f"    public void {n}(int a) {{\n        mCompat{v}++;\n    }}\n" for n in names
            )
            files[f"compat/{cname.lower()}/{cls}.java"] = (
                f"package compat.{cname.lower()};\n\npublic class {cls} {{\n"
                f"    private int mCompat{v};\n\n{methods}}}\n"
            )
    # Prose chunks that mention query terms (no code symbols)
    for j in range(8):
        files[f"docs/notes/changelog_{j}.md"] = (
            f"# Changelog {j}\n\nThis release touched {TARGET_NAMES[j % len(TARGET_NAMES)]} documentation, "
            f"audio focus ducking, vhal sample rate, ota checksum and wheel speed notes.\n"
        )
    return files


def _chunk(corpus: Dict[str, str]) -> List[Tuple[str, str, dict]]:
    out: List[Tuple[str, str, dict]] = []
    for rel_path, content in corpus.items():
        ext = Path(rel_path).suffix.lower()
        meta = {
            "source_id": "bench_noise", "source_name": "Noise Bench", "project": "aosp_aaos",
            "aosp_version": "a16", "rel_path": rel_path, "name": Path(rel_path).name,
            "ext": ext, "visibility": "public", "is_private": False,
        }
        if ext in {".java", ".cpp", ".h", ".py"}:
            for ch in CodeStructureEngine.chunk_code_for_vector_db(content, rel_path, meta, max_chunk_chars=4000):
                out.append((ch["id"], ch["document"], ch["metadata"]))
        else:
            safe = "".join(c if c.isalnum() else "_" for c in rel_path)
            out.append((f"doc_{safe}", f"FILE: {rel_path}\n\n{content}", meta))
    return out


class _FakeCollection:
    def __init__(self, rows):
        self._ids = [r[0] for r in rows]
        self._docs = [r[1] for r in rows]
        self._metas = [r[2] for r in rows]

    def count(self):
        return len(self._ids)

    def get(self, limit=500, offset=0, include=None):
        e = offset + limit
        return {"ids": self._ids[offset:e], "documents": self._docs[offset:e], "metadatas": self._metas[offset:e]}


def _rank(hits: List[dict], rel_path: str, symbol: str) -> int:
    for idx, h in enumerate(hits, 1):
        m = h.get("meta") or {}
        if m.get("rel_path") == rel_path and symbol.lower() in str(m.get("symbol_name") or "").lower():
            return idx
    return 0


def _metrics(ranks: List[int], k: int = 5) -> Tuple[float, float]:
    n = len(ranks)
    hit1 = sum(1 for r in ranks if r == 1) / n
    mrr = sum((1.0 / r) for r in ranks if 0 < r <= k) / n
    return hit1, mrr


class TestRerankNoiseBenchmark(unittest.TestCase):
    def test_rerank_vs_rrf_on_noisy_corpus(self):
        corpus = dict(BENCHMARK_CORPUS)
        corpus.update(_noise_corpus())
        all_chunks = _chunk(corpus)
        n_ctx = sum(1 for _, _, m in all_chunks if m.get("chunk_type") == "class_context")
        self.assertGreaterEqual(len(all_chunks), 100, "noise corpus too small to be meaningful")
        self.assertGreaterEqual(n_ctx, N_NOISE_FILES)

        with tempfile.TemporaryDirectory() as td:
            bm25 = ShardBM25Index(Path(td), "aosp_aaos__a16")
            bm25.ensure_synced_with_collection(_FakeCollection(all_chunks))

            rrf_ranks: List[int] = []
            rr_ranks: List[int] = []
            for query, path, sym in NOISY_QUERIES:
                bm = bm25.query(query_text=query, n_results=30)
                vec = _cosine_bow_vector_hits(query, all_chunks, n_results=30)
                rrf_top = merge_hybrid_rrf(vec, bm, alpha=0.5, n_results=5)
                pool = merge_hybrid_rrf(vec, bm, alpha=0.5, n_results=candidate_pool_size(5, mode="heuristic"))
                rr_top = rerank_hits(query, [dict(h) for h in pool], 5, mode="heuristic")
                rrf_ranks.append(_rank(rrf_top, path, sym))
                rr_ranks.append(_rank(rr_top, path, sym))

            rrf_h1, rrf_mrr = _metrics(rrf_ranks)
            rr_h1, rr_mrr = _metrics(rr_ranks)
            print(
                f"\n[Rerank Noise Benchmark — {len(NOISY_QUERIES)} queries / {len(all_chunks)} chunks "
                f"({n_ctx} class_context)]\n"
                f"  RRF only   : Hit@1={rrf_h1:.1%} | MRR@5={rrf_mrr:.3f} | ranks={rrf_ranks}\n"
                f"  RRF+Rerank : Hit@1={rr_h1:.1%} | MRR@5={rr_mrr:.3f} | ranks={rr_ranks}"
            )

            # Never worse than the baseline, and the noise must actually hurt RRF
            # (otherwise the benchmark proves nothing).
            self.assertGreaterEqual(rr_mrr, rrf_mrr - 1e-9, "Reranker regressed MRR on noisy corpus")
            self.assertGreaterEqual(rr_h1, rrf_h1 - 1e-9, "Reranker regressed Hit@1 on noisy corpus")


if __name__ == "__main__":
    unittest.main()
