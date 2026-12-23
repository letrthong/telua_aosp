#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# tests/test_mcp_e2e_integration.py — Real End-to-End Integration Tests for
# Telua VectorDB + MCP (both real HTTP `/mcp` server and real `stdio` subprocess).
#
# Runs completely isolated against a temp ChromaDB + BM25s directory (never
# modifies your real VectorDB or overlay config).
#
# Optional live-server smoke test:
#   TELUA_MCP_URL=http://192.168.124.129:8788/mcp python -m unittest tests/test_mcp_e2e_integration.py -v
# ==============================================================================

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
WEB_DIR = REPO_ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))


class _DeterministicTestEF:
    """Fast, offline, ChromaDB-1.x-compatible embedding function for deterministic E2E tests."""

    def name(self) -> str:
        return "telua_e2e_deterministic_ef"

    def is_legacy(self) -> bool:
        return False

    def _vec(self, text: str) -> list:
        # 16-dim bag-of-keywords projection so semantic queries match the right docs deterministically
        buckets = [
            ("audio", "focus", "ducking", "volume", "navigation"),
            ("vhal", "vehicle", "gear", "property", "ignition"),
            ("power", "sleep", "suspend", "policy", "wakeup"),
            ("selinux", "avc", "denied", "sepolicy", "audit"),
            ("bluetooth", "sco", "hfp", "call", "handsfree"),
            ("watchdog", "timeout", "stalled", "heartbeat", "reboot"),
            ("thermal", "temperature", "throttling", "cpu", "shutdown"),
            ("ota", "signature", "sha256", "update", "flash"),
        ]
        low = str(text or "").lower()
        vec = []
        for grp in buckets:
            score = sum(1.0 for kw in grp if kw in low)
            vec.append(score + 0.01)
            vec.append(0.5 if score > 0 else 0.01)
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    def __call__(self, input):
        return [self._vec(t) for t in input]

    def embed_query(self, input):
        return [self._vec(t) for t in input]


def _http_json(url: str, payload=None, method: str = "POST", headers: dict = None):
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, dict(resp.headers), (json.loads(raw) if raw.strip() else None)


class TestMcpEndToEndIntegration(unittest.TestCase):
    """Real HTTP `/mcp` + real ChromaDB/BM25s + real `stdio` subprocess integration tests."""

    def test_http_mcp_real_server_full_workflow_and_corrupted_shard_warning(self):
        try:
            import chromadb  # noqa: F401
        except ImportError:
            self.skipTest("chromadb not installed")

        from flask import Flask
        from werkzeug.serving import make_server
        import ai.db as db_mod
        import ai.db.chroma.store as chroma_store
        import ai.telua_web_ai as telua_web_ai

        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "vectordb"
            vdb = chroma_store.ChromaVectorDB(base_dir=data_dir)
            ef = _DeterministicTestEF()

            # Seed 2 real auto-sharded parts (__p1 and __p2) for a16 using real ChromaDB + BM25s
            with patch.object(vdb, "_get_embedding_fn", return_value=ef):
                vdb.upsert(
                    ids=["doc_audio_1"],
                    documents=[
                        "CarAudioFocusManager.java: requestAudioFocus applies navigation guidance ducking to media volume."
                    ],
                    metadatas=[{
                        "source_id": "a16_audio",
                        "source_name": "A16 Audio",
                        "project": "aosp_aaos",
                        "aosp_version": "a16",
                        "rel_path": "services/audio/CarAudioFocusManager.java",
                        "abs_path": "/aosp/a16/services/audio/CarAudioFocusManager.java",
                        "visibility": "public",
                        "is_private": False,
                    }],
                    project="aosp_aaos",
                    aosp_version="a16",
                    collection_name="telua_knowledge",
                    shard_part=1,
                )
                vdb.upsert(
                    ids=["doc_vhal_2"],
                    documents=[
                        "VehicleHalClient.cpp: subscribeVhalProperty registers gear selection and ignition state callbacks."
                    ],
                    metadatas=[{
                        "source_id": "a16_vhal",
                        "source_name": "A16 VHAL",
                        "project": "aosp_aaos",
                        "aosp_version": "a16",
                        "rel_path": "hal/vehicle/VehicleHalClient.cpp",
                        "abs_path": "/aosp/a16/hal/vehicle/VehicleHalClient.cpp",
                        "visibility": "public",
                        "is_private": False,
                    }],
                    project="aosp_aaos",
                    aosp_version="a16",
                    collection_name="telua_knowledge",
                    shard_part=2,
                )

                # Start real HTTP server on ephemeral localhost port
                app = Flask(__name__)
                app.register_blueprint(telua_web_ai.ai_bp)
                srv = make_server("127.0.0.1", 0, app)
                port = srv.server_port
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                mcp_url = f"http://127.0.0.1:{port}/mcp"

                try:
                    with patch.object(db_mod, "get_vector_db", return_value=vdb), \
                         patch.object(db_mod, "get_vector_db_config", return_value={
                             "backend": "chroma",
                             "chroma": {"storage_dir": str(data_dir)},
                             "weaviate": {"url": "http://localhost:8080", "grpc_port": 50051, "api_key": ""},
                             "embedding": {"model": "all-MiniLM-L6-v2"},
                         }):
                        # 1. GET /mcp discovery
                        st_get, _h, body_get = _http_json(mcp_url, method="GET")
                        self.assertEqual(st_get, 200)
                        self.assertEqual(body_get["transport"], "streamable-http")
                        self.assertIn("search_vectordb", body_get["tools"])

                        # 2. initialize + notifications/initialized + tools/list
                        st_init, hdr_init, body_init = _http_json(mcp_url, {
                            "jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2024-11-05"},
                        })
                        self.assertEqual(st_init, 200)
                        sess_id = hdr_init.get("Mcp-Session-Id") or hdr_init.get("mcp-session-id")
                        self.assertTrue(sess_id)
                        self.assertEqual(body_init["result"]["serverInfo"]["name"], "telua-vectordb-mcp")

                        st_notif, _h, _b = _http_json(
                            mcp_url,
                            {"jsonrpc": "2.0", "method": "notifications/initialized"},
                            headers={"Mcp-Session-Id": sess_id},
                        )
                        self.assertEqual(st_notif, 202)

                        st_list, _h, body_list = _http_json(
                            mcp_url,
                            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                            headers={"Mcp-Session-Id": sess_id},
                        )
                        self.assertEqual(st_list, 200)
                        tool_names = [x["name"] for x in body_list["result"]["tools"]]
                        self.assertIn("search_vectordb", tool_names)
                        self.assertIn("save_knowledge", tool_names)

                        # 3. search_vectordb (hybrid) across BOTH __p1 and __p2 shards
                        st_s1, _h, body_s1 = _http_json(mcp_url, {
                            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {
                                "name": "search_vectordb",
                                "arguments": {"query": "navigation guidance ducking audio focus", "aosp_version": "a16", "n_results": 3},
                            },
                        })
                        self.assertEqual(st_s1, 200)
                        self.assertFalse(body_s1["result"]["isError"])
                        txt_s1 = body_s1["result"]["content"][0]["text"]
                        self.assertIn("CarAudioFocusManager.java", txt_s1)
                        self.assertIn("Path: /aosp/a16/services/audio/CarAudioFocusManager.java", txt_s1)

                        # 4. search_vectordb (keyword / BM25s) hits __p2 shard
                        st_s2, _h, body_s2 = _http_json(mcp_url, {
                            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                            "params": {
                                "name": "search_vectordb",
                                "arguments": {"query": "subscribeVhalProperty", "aosp_version": "a16", "search_mode": "keyword", "n_results": 2},
                            },
                        })
                        self.assertEqual(st_s2, 200)
                        txt_s2 = body_s2["result"]["content"][0]["text"]
                        self.assertIn("VehicleHalClient.cpp", txt_s2)

                        # 5. save_knowledge persists a new note and search_vectordb retrieves it
                        st_save, _h, body_save = _http_json(mcp_url, {
                            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                            "params": {
                                "name": "save_knowledge",
                                "arguments": {
                                    "content": "SELinux avc denied audit fix: run telua sec avc and add allow rule.",
                                    "topic": "selinux_audit",
                                    "project": "aosp_aaos",
                                    "aosp_version": "a16",
                                },
                            },
                        })
                        self.assertEqual(st_save, 200)
                        self.assertFalse(body_save["result"]["isError"])
                        self.assertIn("Saved to Telua VectorDB", body_save["result"]["content"][0]["text"])

                        st_s3, _h, body_s3 = _http_json(mcp_url, {
                            "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                            "params": {
                                "name": "search_vectordb",
                                "arguments": {"query": "selinux avc denied allow rule", "aosp_version": "a16", "n_results": 3},
                            },
                        })
                        self.assertEqual(st_s3, 200)
                        self.assertIn("telua sec avc", body_s3["result"]["content"][0]["text"])

                        # 6. vectordb_status reports real shards & docs
                        st_stat, _h, body_stat = _http_json(mcp_url, {
                            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                            "params": {"name": "vectordb_status", "arguments": {}},
                        })
                        self.assertEqual(st_stat, 200)
                        self.assertFalse(body_stat["result"]["isError"], body_stat["result"]["content"][0]["text"])
                        stat_json = json.loads(body_stat["result"]["content"][0]["text"])
                        self.assertGreaterEqual(stat_json["status"]["doc_count"], 3)

                        # 7. Corrupt shard warning propagation over real HTTP MCP
                        with patch.object(vdb, "_open_collection", side_effect=RuntimeError("simulated HNSW corruption")):
                            st_w, _h, body_w = _http_json(mcp_url, {
                                "jsonrpc": "2.0", "id": 8, "method": "tools/call",
                                "params": {
                                    "name": "search_vectordb",
                                    "arguments": {"query": "CarAudioFocusManager", "aosp_version": "a16"},
                                },
                            })
                        self.assertEqual(st_w, 200)
                        self.assertIn("WARNING: partial/incomplete VectorDB search", body_w["result"]["content"][0]["text"])

                        # 8. DELETE /mcp teardown -> 204
                        st_del, _h, _b = _http_json(mcp_url, method="DELETE", headers={"Mcp-Session-Id": sess_id})
                        self.assertEqual(st_del, 204)
                finally:
                    srv.shutdown()
                    vdb.close()

    def test_stdio_mcp_real_subprocess_handshake_and_tools_list(self):
        """Spawn web/ai/telua_vectordb_mcp.py as a real subprocess and verify JSON-RPC 2.0 over stdio."""
        script = REPO_ROOT / "web" / "ai" / "telua_vectordb_mcp.py"
        frames = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        ]) + "\n"
        proc = subprocess.run(
            [sys.executable, str(script)],
            input=frames,
            capture_output=True,
            text=True,
            timeout=20,
            cwd=str(REPO_ROOT),
        )
        self.assertEqual(proc.returncode, 0, f"stdio MCP failed: {proc.stderr}")
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        # Exactly 3 responses (notification must produce NO response)
        self.assertEqual(len(lines), 3, f"Expected 3 JSON-RPC responses, got: {lines}")
        r1, r2, r3 = (json.loads(ln) for ln in lines)
        self.assertEqual(r1["id"], 1)
        self.assertEqual(r1["result"]["serverInfo"]["name"], "telua-vectordb-mcp")
        self.assertEqual(r2["id"], 2)
        self.assertEqual(r2["result"], {})
        self.assertEqual(r3["id"], 3)
        names = [t["name"] for t in r3["result"]["tools"]]
        self.assertIn("search_vectordb", names)
        self.assertIn("vectordb_status", names)

    def test_optional_live_mcp_server_smoke(self):
        """Optional smoke test against a live remote server when TELUA_MCP_URL is set."""
        live_url = str(os.environ.get("TELUA_MCP_URL") or "").strip()
        if not live_url:
            self.skipTest("Set TELUA_MCP_URL=http://<SERVER_IP>:8788/mcp to run live server smoke test")
        hdrs = {}
        tok = str(os.environ.get("TELUA_MCP_TOKEN") or "").strip()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        st_get, _h, info = _http_json(live_url, method="GET", headers=hdrs)
        self.assertEqual(st_get, 200)
        self.assertIn("search_vectordb", info.get("tools") or [])

        st_stat, _h, body_stat = _http_json(
            live_url,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "vectordb_status", "arguments": {}}},
            headers=hdrs,
        )
        self.assertEqual(st_stat, 200)
        self.assertFalse(body_stat["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
