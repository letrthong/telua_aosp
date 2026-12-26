#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# tests/integration/test_live_api_integration.py — Live HTTP API & MCP
# integration tests against the running `telua web` server configured in
# `tests/integration/conf_test.py` (or `conf_test.local.py`).
#
# Auto-skips cleanly if the target server is offline/unreachable so CI and
# offline test runs never fail.
# ==============================================================================

import json
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import conf_test


def _http_req(url: str, payload=None, method: str = "GET", headers: dict = None, timeout: int = None):
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout or conf_test.HTTP_TIMEOUT_S) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, dict(resp.headers), (json.loads(raw) if raw.strip() else None)


class TestLiveTeluaWebApiAndMcp(unittest.TestCase):
    """Live HTTP API & MCP smoke/integration tests against `conf_test.BASE_URL`."""

    @classmethod
    def setUpClass(cls):
        cls.base_url = conf_test.get_base_url()
        cls.mcp_url = conf_test.get_mcp_url()
        cls.auth_headers = conf_test.get_auth_headers()
        try:
            st, _h, body = _http_req(f"{cls.base_url}/api/health", timeout=3)
            if st != 200 or not isinstance(body, dict):
                raise RuntimeError(f"Unexpected /api/health status={st}")
        except Exception as exc:
            raise unittest.SkipTest(
                f"Live Telua Web server unreachable at {cls.base_url} ({exc}). "
                "Start `telua web` or update tests/integration/conf_test.local.py."
            )

    def test_1_health_and_ai_status(self):
        st_h, _h, body_h = _http_req(f"{self.base_url}/api/health")
        self.assertEqual(st_h, 200)
        self.assertTrue(body_h.get("ok"))

        st_ai, _h, body_ai = _http_req(f"{self.base_url}/api/ai/status")
        self.assertEqual(st_ai, 200)
        self.assertTrue(body_ai.get("ok"))
        self.assertIn("providers", body_ai)

    def test_1b_api_health_payload_fields(self):
        """GET /api/health — lightweight liveness probe with expected payload."""
        t0 = time.monotonic()
        st, _h, body = _http_req(f"{self.base_url}/api/health")
        elapsed = time.monotonic() - t0
        self.assertEqual(st, 200)
        self.assertIsInstance(body, dict)
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("status"), "healthy")
        self.assertEqual(body.get("tool"), "telua_web")
        self.assertIsInstance(body.get("version"), str)
        self.assertTrue(body.get("version"))
        self.assertIsInstance(body.get("uptime_s"), int)
        self.assertGreaterEqual(body.get("uptime_s"), 0)
        self.assertIsInstance(body.get("threads_active"), int)
        self.assertGreater(body.get("threads_active"), 0)
        self.assertIsInstance(body.get("time"), int)
        # Lightweight probe must respond fast (non-blocking, no disk/ADB scans)
        self.assertLess(elapsed, 3.0, f"/api/health too slow: {elapsed:.2f}s")

    def test_2_vectordb_config_and_chroma_status(self):
        st_vdb, _h, body_vdb = _http_req(f"{self.base_url}/api/ai/vectordb")
        self.assertEqual(st_vdb, 200)
        self.assertTrue(body_vdb.get("ok"))
        vdb = body_vdb.get("vectordb") or {}
        self.assertIn(vdb.get("backend"), ("chroma", "weaviate"))
        self.assertIn("embedding", vdb)
        self.assertIn("chroma", vdb)

        st_ch, _h, body_ch = _http_req(f"{self.base_url}/api/ai/chroma/status")
        self.assertEqual(st_ch, 200)
        self.assertTrue(body_ch.get("ok"))
        self.assertIn("shards", body_ch)

    def test_3_mcp_config_lite_is_fast_and_complete(self):
        t0 = time.monotonic()
        st, _h, body = _http_req(f"{self.base_url}/api/ai/mcp/config?lite=1")
        elapsed = time.monotonic() - t0
        self.assertEqual(st, 200)
        self.assertTrue(body.get("ok"))
        self.assertIsInstance(body.get("sources"), list)
        self.assertIsInstance(body.get("projects"), list)
        self.assertIsInstance(body.get("aosp_versions"), list)
        self.assertLess(elapsed, 5.0, f"/api/ai/mcp/config?lite=1 too slow: {elapsed:.2f}s")

    def test_4_live_http_mcp_handshake_and_tools(self):
        st_get, _h, info = _http_req(self.mcp_url, method="GET", headers=self.auth_headers)
        self.assertEqual(st_get, 200)
        self.assertEqual(info.get("transport"), "streamable-http")
        self.assertIn("search_vectordb", info.get("tools") or [])

        # initialize -> 200 + Mcp-Session-Id
        st_init, hdr_init, body_init = _http_req(
            self.mcp_url,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            method="POST",
            headers=self.auth_headers,
        )
        self.assertEqual(st_init, 200)
        sess_id = hdr_init.get("Mcp-Session-Id") or hdr_init.get("mcp-session-id")
        self.assertTrue(sess_id)
        self.assertEqual(body_init["result"]["serverInfo"]["name"], "telua-vectordb-mcp")

        req_hdrs = {**self.auth_headers, "Mcp-Session-Id": sess_id}

        # notifications/initialized -> 202
        st_notif, _h, _b = _http_req(
            self.mcp_url,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            method="POST",
            headers=req_hdrs,
        )
        self.assertEqual(st_notif, 202)

        # tools/call -> vectordb_status
        st_stat, _h, body_stat = _http_req(
            self.mcp_url,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "vectordb_status", "arguments": {}}},
            method="POST",
            headers=req_hdrs,
        )
        self.assertEqual(st_stat, 200)
        self.assertFalse(body_stat["result"]["isError"])

        # tools/call -> list_knowledge_sources
        st_src, _h, body_src = _http_req(
            self.mcp_url,
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_knowledge_sources", "arguments": {}}},
            method="POST",
            headers=req_hdrs,
        )
        self.assertEqual(st_src, 200)
        self.assertFalse(body_src["result"]["isError"])

        # tools/call -> search_vectordb (fast keyword mode; allow extra timeout on cold-start)
        st_q, _h, body_q = _http_req(
            self.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "search_vectordb",
                    "arguments": {"query": "telua", "search_mode": "keyword", "n_results": 2},
                },
            },
            method="POST",
            headers=req_hdrs,
            timeout=45,
        )
        self.assertEqual(st_q, 200)
        self.assertFalse(body_q["result"]["isError"])

        # DELETE /mcp -> 204
        st_del, _h, _b = _http_req(self.mcp_url, method="DELETE", headers=req_hdrs)
        self.assertEqual(st_del, 204)

    def test_5_live_vectordb_hybrid_query_api_and_mcp(self):
        """Verify live Hybrid (Vector embedding + BM25s) search via both /api/ai/chroma/query and HTTP /mcp."""
        # 1. Direct HTTP API: POST /api/ai/chroma/query
        st_q, _h, body_q = _http_req(
            f"{self.base_url}/api/ai/chroma/query",
            {"query": "telua build deploy aosp", "n_results": 3},
            method="POST",
            timeout=25,
        )
        self.assertEqual(st_q, 200)
        self.assertTrue(body_q.get("ok"))
        self.assertIsInstance(body_q.get("records"), list)
        self.assertIsInstance(body_q.get("shards_queried"), list)
        if "warnings" in body_q:
            self.assertIsInstance(body_q["warnings"], list)

        # 2. HTTP MCP: search_vectordb in hybrid mode (tests real embedding model + BM25s RRF end-to-end)
        st_m, _h, body_m = _http_req(
            self.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "search_vectordb",
                    "arguments": {
                        "query": "telua build deploy aosp",
                        "search_mode": "hybrid",
                        "n_results": 3,
                    },
                },
            },
            method="POST",
            headers=self.auth_headers,
            timeout=25,
        )
        self.assertEqual(st_m, 200)
        self.assertFalse(body_m["result"]["isError"], body_m["result"]["content"][0]["text"])
        txt = body_m["result"]["content"][0]["text"]
        self.assertIn("Mode: hybrid", txt)

    def test_5b_live_vectordb_vector_query_api_and_mcp(self):
        """Verify live pure Vector (embedding) search via /api/ai/chroma/query and HTTP /mcp."""
        # 1. Direct HTTP API: POST /api/ai/chroma/query with search_mode=vector
        # Query targets the telua_skill knowledge source (Java/Android & AAOS examples)
        st_q, _h, body_q = _http_req(
            f"{self.base_url}/api/ai/chroma/query",
            {"query": "onCarAudioUpdated CarAudioManager service connect disconnect", "n_results": 3, "search_mode": "vector"},
            method="POST",
            timeout=30,
        )
        self.assertEqual(st_q, 200)
        self.assertTrue(body_q.get("ok"))
        records = body_q.get("records")
        self.assertIsInstance(records, list)
        self.assertLessEqual(len(records), 3)
        for rec in records:
            self.assertIsInstance(rec, dict)
            # Each record must carry minimal metadata for identification
            # (metadata lives under rec["meta"], e.g. abs_path / rel_path / source)
            meta = rec.get("meta") or {}
            self.assertTrue(
                meta.get("abs_path") or meta.get("rel_path") or meta.get("source"),
                f"Record missing path metadata: {rec.get('id')}",
            )
            self.assertIsInstance(rec.get("text"), str)
            self.assertTrue(rec.get("text"), f"Record has empty text: {rec.get('id')}")
            self.assertIsInstance(rec.get("shard"), str)
            self.assertTrue(rec.get("shard"), f"Record missing shard: {rec.get('id')}")
        self.assertIsInstance(body_q.get("shards_queried"), list)

        # 2. HTTP MCP: search_vectordb in pure vector mode (tests real embedding model end-to-end)
        st_m, _h, body_m = _http_req(
            self.mcp_url,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "search_vectordb",
                    "arguments": {
                        "query": "onCarAudioUpdated CarAudioManager service connect disconnect",
                        "search_mode": "vector",
                        "n_results": 3,
                    },
                },
            },
            method="POST",
            headers=self.auth_headers,
            timeout=30,
        )
        self.assertEqual(st_m, 200)
        self.assertFalse(body_m["result"]["isError"], body_m["result"]["content"][0]["text"])
        txt = body_m["result"]["content"][0]["text"]
        self.assertIn("Mode: vector", txt)

    def test_6_sync_status_readonly_endpoint(self):
        """Read-only check of GET /api/ai/mcp/sync/status (never triggers sync on live server)."""
        st, _h, body = _http_req(f"{self.base_url}/api/ai/mcp/sync/status")
        self.assertEqual(st, 200)
        self.assertTrue(body.get("ok"))
        prog = body.get("progress") if isinstance(body.get("progress"), dict) else body
        self.assertIn("running", prog)
        self.assertIn("phase", prog)

    def test_7_concurrent_vector_queries_10_threads(self):
        """Fire 10 concurrent threads mixing REST /api/ai/chroma/query and MCP search_vectordb.

        Verifies the live server handles parallel vector searches without errors,
        timeouts, or corrupted responses (thread-safety of embedding + Chroma + BM25s).
        """
        import concurrent.futures

        n_threads = 10
        queries = [
            "onCarAudioUpdated CarAudioManager service connect disconnect",
            "audio focus management in car service",
            "telua build deploy aosp",
        ]

        def worker(i: int):
            """Each thread alternates between REST API and MCP vector search."""
            q = queries[i % len(queries)]
            if i % 2 == 0:
                # REST API vector query
                st, _h, body = _http_req(
                    f"{self.base_url}/api/ai/chroma/query",
                    {"query": q, "n_results": 2, "search_mode": "vector"},
                    method="POST",
                    timeout=60,
                )
                return ("rest", i, st, body)
            # MCP tools/call vector search
            st, _h, body = _http_req(
                self.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": 100 + i,
                    "method": "tools/call",
                    "params": {
                        "name": "search_vectordb",
                        "arguments": {"query": q, "search_mode": "vector", "n_results": 2},
                    },
                },
                method="POST",
                headers=self.auth_headers,
                timeout=60,
            )
            return ("mcp", i, st, body)

        t0 = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=n_threads) as pool:
            futures = [pool.submit(worker, i) for i in range(n_threads)]
            results = [f.result(timeout=90) for f in futures]  # raises if a thread crashed
        elapsed = time.monotonic() - t0

        self.assertEqual(len(results), n_threads)
        for kind, i, st, body in results:
            self.assertEqual(st, 200, f"{kind} thread {i} got status {st}")
            if kind == "rest":
                self.assertTrue(body.get("ok"), f"REST thread {i}: ok flag missing")
                self.assertIsInstance(body.get("records"), list)
                self.assertLessEqual(len(body["records"]), 2)
            else:
                self.assertFalse(body["result"]["isError"], f"MCP thread {i}: isError")
                self.assertIn("Mode: vector", body["result"]["content"][0]["text"])

        print(f"\n[concurrency] {n_threads} parallel vector queries done in {elapsed:.2f}s "
              f"({elapsed / n_threads:.2f}s/thread avg)")

    def test_8_concurrent_1000_threads_with_delay(self):
        """Stress test: 1000 concurrent threads with random stagger delay (0-50ms).

        Mixes REST /api/ai/chroma/query and MCP search_vectordb (vector mode).
        Verifies the server stays stable under high concurrency: no errors,
        no timeouts, no connection resets. Threads are staggered with a small
        random delay to simulate realistic bursty client traffic.
        """
        import concurrent.futures
        import random

        n_threads = 1000
        max_workers = 100  # cap in-flight connections; 1000 tasks queued
        queries = [
            "onCarAudioUpdated CarAudioManager service connect disconnect",
            "audio focus management in car service",
            "telua build deploy aosp",
            "CarAudioConnectionSharingTemplate",
        ]

        def worker(i: int):
            # Random stagger delay 0-50ms to simulate bursty real-world traffic
            time.sleep(random.uniform(0, 0.05))
            q = queries[i % len(queries)]
            if i % 2 == 0:
                st, _h, body = _http_req(
                    f"{self.base_url}/api/ai/chroma/query",
                    {"query": q, "n_results": 2, "search_mode": "vector"},
                    method="POST",
                    timeout=120,
                )
                return ("rest", i, st, body)
            st, _h, body = _http_req(
                self.mcp_url,
                {
                    "jsonrpc": "2.0",
                    "id": 1000 + i,
                    "method": "tools/call",
                    "params": {
                        "name": "search_vectordb",
                        "arguments": {"query": q, "search_mode": "vector", "n_results": 2},
                    },
                },
                method="POST",
                headers=self.auth_headers,
                timeout=120,
            )
            return ("mcp", i, st, body)

        t0 = time.monotonic()
        errors = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(worker, i) for i in range(n_threads)]
            results = []
            for f in concurrent.futures.as_completed(futures):
                try:
                    results.append(f.result(timeout=180))
                except Exception as exc:
                    errors.append(repr(exc))
        elapsed = time.monotonic() - t0

        # Allow a tiny failure budget (0.5%) for socket-level flakiness under
        # extreme concurrency; anything above that means a real server problem.
        max_allowed_errors = n_threads // 200
        self.assertLessEqual(
            len(errors), max_allowed_errors,
            f"Too many thread failures ({len(errors)}): {errors[:5]}",
        )
        self.assertGreater(len(results), 0)

        ok = sum(1 for kind, _i, st, _b in results if st == 200)
        self.assertEqual(ok, len(results), f"Some requests returned non-200: "
                         f"{[(k, i, st) for k, i, st, _b in results if st != 200][:5]}")

        for kind, i, st, body in results:
            if kind == "rest":
                self.assertTrue(body.get("ok"), f"REST thread {i}: ok flag missing")
                self.assertIsInstance(body.get("records"), list)
            else:
                self.assertFalse(body["result"]["isError"], f"MCP thread {i}: isError")

        rps = len(results) / elapsed if elapsed > 0 else 0
        print(f"\n[stress] {len(results)}/{n_threads} queries OK in {elapsed:.2f}s "
              f"({rps:.1f} req/s, {len(errors)} errors)")

    def test_9_regenerate_single_small_source_end_to_end(self):
        """End-to-end live test for regenerating a single small Knowledge Source.

        Verifies:
        1. POST /api/ai/mcp/sources/<key>/reindex returns 202 promptly (non-blocking purge).
        2. Progress resets cleanly (not stuck on stale 'cancelled' state).
        3. Background VectorDB sync + parallel BM25s build complete with phase='done'.
        4. Regenerated source transitions cleanly back to sync_status='READY' with non-zero DB size.
        """
        st_pre, _h, pre_body = _http_req(f"{self.base_url}/api/ai/mcp/sync/status", timeout=20)
        self.assertEqual(st_pre, 200)
        pre = pre_body.get("progress") or pre_body
        if pre.get("running") or pre.get("bm25_running"):
            self.skipTest("A VectorDB/BM25s sync is already running on the live server")

        st_src, _h, src_body = _http_req(f"{self.base_url}/api/ai/mcp/sources", timeout=30)
        self.assertEqual(st_src, 200)
        sources = src_body.get("sources") or []
        max_bytes = 5 * 1024 * 1024  # <= 5 MB so the live test stays fast

        candidates = [
            s for s in sources
            if s.get("enabled", True)
            and s.get("exists", True)
            and 0 < int(s.get("source_size_bytes") or 0) <= max_bytes
        ]
        if not candidates:
            self.skipTest("No enabled small (<= 5 MB) Knowledge Source available to regenerate")

        # Pick the smallest source (e.g. claude-code-java or telua_skill)
        candidates.sort(key=lambda s: int(s.get("source_size_bytes") or 0))
        target = candidates[0]
        source_key = str(target.get("uuid") or target.get("id") or "")
        source_name = str(target.get("name") or source_key)
        self.assertTrue(source_key, "Selected source has no uuid/id")

        # Trigger single-source regenerate and verify non-blocking 202 response
        t_req = time.monotonic()
        st_re, _h, re_body = _http_req(
            f"{self.base_url}/api/ai/mcp/sources/{source_key}/reindex",
            {},
            method="POST",
            timeout=20,
        )
        post_elapsed = time.monotonic() - t_req
        self.assertEqual(st_re, 202, f"Expected 202 from reindex, got {st_re}: {re_body}")
        self.assertTrue(re_body.get("ok"), f"reindex ok=False: {re_body}")
        self.assertTrue(re_body.get("started"), f"reindex started=False: {re_body}")
        self.assertLess(
            post_elapsed, 8.0,
            f"POST /reindex took {post_elapsed:.2f}s (purge should run in background, not block HTTP)",
        )
        init_prog = re_body.get("progress") or {}
        self.assertNotEqual(
            init_prog.get("phase"), "cancelled",
            f"Progress was not reset on reindex start: {init_prog}",
        )

        # Poll /api/ai/mcp/sync/status until both VectorDB sync and BM25s build finish
        t_start = time.monotonic()
        timeout_sec = 180.0
        final_prog = init_prog
        saw_activity = False
        while time.monotonic() - t_start < timeout_sec:
            time.sleep(1.0)
            st_p, _h, p_body = _http_req(f"{self.base_url}/api/ai/mcp/sync/status", timeout=20)
            self.assertEqual(st_p, 200)
            prog = p_body.get("progress") or p_body
            final_prog = prog
            running = bool(prog.get("running"))
            bm25_running = bool(prog.get("bm25_running"))
            if running or bm25_running:
                saw_activity = True
            if not running and not bm25_running:
                # Wait briefly on the very first poll if thread hasn't flipped phase yet
                if saw_activity or prog.get("phase") in ("done", "error", "cancelled"):
                    break
        total_elapsed = time.monotonic() - t_start

        self.assertFalse(final_prog.get("running"), f"Sync still running after {timeout_sec}s: {final_prog}")
        self.assertFalse(final_prog.get("bm25_running"), f"BM25s still running after {timeout_sec}s: {final_prog}")
        self.assertEqual(
            final_prog.get("phase"), "done",
            f"Expected phase='done', got {final_prog.get('phase')!r} (last_error={final_prog.get('last_error')!r})",
        )
        self.assertFalse(final_prog.get("last_error"), f"Unexpected sync error: {final_prog.get('last_error')}")
        indexed_count = int(final_prog.get("files_indexed") or (final_prog.get("result") or {}).get("indexed") or 0)
        self.assertGreaterEqual(
            indexed_count, 1,
            f"Expected at least 1 indexed file after purge+regen, got: {final_prog}",
        )
        self.assertTrue(
            final_prog.get("recent_events"),
            "Expected live VectorDB sync recent_events to be populated",
        )
        self.assertTrue(
            final_prog.get("bm25_events"),
            "Expected live BM25s bm25_events to be populated",
        )

        # Verify source status returned to READY in /api/ai/mcp/sources
        st_after, _h, after_body = _http_req(f"{self.base_url}/api/ai/mcp/sources", timeout=30)
        self.assertEqual(st_after, 200)
        after_src = next(
            (
                s for s in (after_body.get("sources") or [])
                if str(s.get("uuid") or "") == source_key or str(s.get("id") or "") == source_key
            ),
            None,
        )
        self.assertIsNotNone(after_src, f"Source '{source_name}' disappeared after reindex")
        self.assertEqual(
            after_src.get("sync_status"), "READY",
            f"Expected source '{source_name}' sync_status='READY', got {after_src.get('sync_status')!r}",
        )
        self.assertTrue(
            after_src.get("vectordb_exists"),
            f"Expected vectordb_exists=True for '{source_name}' after reindex",
        )
        self.assertTrue(
            after_src.get("bm25_exists"),
            f"Expected bm25_exists=True for '{source_name}' after reindex",
        )
        self.assertGreater(
            int(after_src.get("bm25_size_bytes") or 0), 0,
            f"Expected bm25_size_bytes > 0 for '{source_name}' after reindex",
        )

        print(
            f"\n[regen] '{source_name}' ({source_key}) reindexed in {total_elapsed:.2f}s "
            f"(POST {post_elapsed:.2f}s, indexed={indexed_count}, "
            f"status={after_src.get('sync_status')}, "
            f"vectordb={after_src.get('vectordb_size_human')}, "
            f"bm25={after_src.get('bm25_size_human')}, "
            f"bm25_events={len(final_prog.get('bm25_events') or [])})"
        )


if __name__ == "__main__":
    unittest.main()
