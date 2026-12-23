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

        # tools/call -> search_vectordb (fast keyword mode)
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

    def test_6_sync_status_readonly_endpoint(self):
        """Read-only check of GET /api/ai/mcp/sync/status (never triggers sync on live server)."""
        st, _h, body = _http_req(f"{self.base_url}/api/ai/mcp/sync/status")
        self.assertEqual(st, 200)
        self.assertTrue(body.get("ok"))
        prog = body.get("progress") if isinstance(body.get("progress"), dict) else body
        self.assertIn("running", prog)
        self.assertIn("phase", prog)


if __name__ == "__main__":
    unittest.main()
