#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
"""Mock unit tests (zero network) for new AI Agent integrations:
  - Email (Gmail App Password stripping, Read-Only guardrail, Outlook Graph Draft-Only)
  - MS Teams (Webhook HTTPS validation, Safe Mode, Graph token reuse from Outlook)
  - Calendar (Graceful offline state + Graph calendarView parsing)
  - Gerrit HTTPS (XSSI `)]}'` stripping, CL labels/comments, Git Basic Auth matching)
  - GitHub Private (PAT masking, URL normalization, HTTPS vs SSH auth headers)
  - BI Studio <-> AI Agent (AI Analyze gate, column validation, pending chart queue)
  - Import ZIP Bundle Validator (rejects missing manifest, extra files, count mismatch)
"""

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))


def _mock_http_response(body_str: str, status: int = 200, headers: dict = None):
    resp = MagicMock()
    resp.status = status
    resp.headers = headers or {}
    resp.read.return_value = body_str.encode("utf-8")
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class TestEmailIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "ai_email.json"
        self.patcher = patch("ai.ai_email._email_cfg_file", return_value=self.cfg_path)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_gmail_app_password_spaces_stripped_and_masked(self):
        from ai.ai_email import get_ai_email_config, get_ai_email_public_config, save_ai_email_config

        save_ai_email_config({
            "active_provider": "gmail",
            "gmail": {
                "enabled": True,
                "address": "dev@gmail.com",
                "app_password": "abcd efgh ijkl mnop",
                "allow_send": False,
            },
        })
        cfg = get_ai_email_config()["gmail"]
        self.assertEqual(cfg["app_password"], "abcdefghijklmnop")

        pub = get_ai_email_public_config()["gmail"]
        self.assertTrue(pub["has_password"])
        self.assertNotIn("abcdefghijklmnop", pub["app_password_masked"])

        # Saving again with blank app_password must keep existing password
        save_ai_email_config({"gmail": {"address": "dev2@gmail.com", "app_password": ""}})
        self.assertEqual(get_ai_email_config()["gmail"]["app_password"], "abcdefghijklmnop")

    def test_gmail_read_only_blocks_send(self):
        from ai.ai_email import save_ai_email_config, send_gmail_message

        save_ai_email_config({
            "gmail": {"enabled": True, "address": "dev@gmail.com", "app_password": "abcdefghijklmnop", "allow_send": False}
        })
        ok, err = send_gmail_message("dest@example.com", "Hi", "Body")
        self.assertFalse(ok)
        self.assertIn("disabled", err.lower())

    def test_outlook_graph_test_and_draft_only(self):
        from ai.ai_email import save_ai_email_config, send_outlook_message, test_outlook_connection

        save_ai_email_config({
            "outlook": {
                "enabled": True,
                "mode": "graph_api",
                "address": "eng@company.com",
                "access_token": "Bearer fake_graph_tok_12345",
                "draft_only": True,
                "allow_send": False,
                "safe_mode": True,
            }
        })
        with patch("urllib.request.urlopen", return_value=_mock_http_response(json.dumps({
            "displayName": "Thong Le", "mail": "eng@company.com"
        }))):
            ok, msg = test_outlook_connection()
            self.assertTrue(ok)
            self.assertIn("eng@company.com", msg)

        captured_urls = []

        def fake_urlopen(req, timeout=15):
            captured_urls.append(req.full_url)
            return _mock_http_response(json.dumps({"id": "draft_1"}))

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok, msg = send_outlook_message("boss@company.com", "Weekly", "All good")
            self.assertTrue(ok)
            self.assertIn("Draft", msg)
            self.assertTrue(captured_urls[0].endswith("/me/messages"))


class TestTeamsAndCalendarIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.teams_cfg = Path(self.tmp.name) / "ai_teams.json"
        self.email_cfg = Path(self.tmp.name) / "ai_email.json"
        self.p1 = patch("ai.ai_teams._teams_cfg_file", return_value=self.teams_cfg)
        self.p2 = patch("ai.ai_email._email_cfg_file", return_value=self.email_cfg)
        self.p1.start()
        self.p2.start()

    def tearDown(self):
        self.p1.stop()
        self.p2.stop()
        self.tmp.cleanup()

    def test_teams_webhook_validation_and_safe_send(self):
        from ai.ai_teams import send_teams_webhook

        ok, err = send_teams_webhook("hello", webhook_url="http://insecure.local/hook")
        self.assertFalse(ok)
        self.assertIn("https://", err)

        with patch("urllib.request.urlopen", return_value=_mock_http_response("1", status=200)) as mock_open:
            ok, info = send_teams_webhook("Build OK", webhook_url="https://hooks.office.com/test")
            self.assertTrue(ok)
            self.assertIn("HTTP 200", info)
            sent_payload = json.loads(mock_open.call_args[0][0].data.decode("utf-8"))
            self.assertEqual(sent_payload["attachments"][0]["content"]["type"], "AdaptiveCard")

    def test_teams_reuses_outlook_token_and_calendar_parses_events(self):
        from ai.ai_email import save_ai_email_config
        from ai.ai_teams import fetch_calendar_events, save_ai_teams_config

        # Initially disconnected -> graceful connected=False
        ok, res, err = fetch_calendar_events(days=7)
        self.assertTrue(ok)
        self.assertFalse(res["connected"])
        self.assertEqual(res["events"], [])

        # Save token in Outlook; Teams should reuse it automatically
        save_ai_email_config({"outlook": {"enabled": True, "mode": "graph_api", "access_token": "tok_shared_999"}})
        save_ai_teams_config({"enabled": True, "reuse_outlook_token": True})

        cal_resp = json.dumps({
            "value": [{
                "id": "ev1",
                "subject": "AAOS Sprint Sync",
                "start": {"dateTime": "2026-11-29T07:00:00.0000000"},
                "end": {"dateTime": "2026-11-29T08:00:00.0000000"},
                "organizer": {"emailAddress": {"name": "Lead"}},
                "location": {"displayName": "MS Teams"},
                "isOnlineMeeting": True,
                "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/abc"},
            }]
        })
        with patch("urllib.request.urlopen", return_value=_mock_http_response(cal_resp)):
            ok, res, err = fetch_calendar_events(days=7)
            self.assertTrue(ok, err)
            self.assertTrue(res["connected"])
            self.assertEqual(res["source"], "graph_api")
            self.assertEqual(len(res["events"]), 1)
            self.assertEqual(res["events"][0]["subject"], "AAOS Sprint Sync")
            self.assertIn("teams.microsoft.com", res["events"][0]["join_url"])


class TestGerritIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "ai_gerrit.json"
        self.patcher = patch("ai.ai_gerrit._gerrit_cfg_file", return_value=self.cfg_path)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_gerrit_xssi_strip_and_change_detail(self):
        from ai.ai_gerrit import (
            fetch_gerrit_change_detail,
            get_gerrit_git_auth_args,
            save_ai_gerrit_config,
            test_gerrit_connection,
        )

        save_ai_gerrit_config({
            "enabled": True,
            "base_url": "https://gerrit.corp.local",
            "username": "thongle",
            "http_password": "secret_http_pw",
            "verify_ssl": False,
        })

        # Auth args match only the configured Gerrit host
        args, sec = get_gerrit_git_auth_args("https://gerrit.corp.local/a/platform/car")
        self.assertTrue(any("Authorization: Basic" in a for a in args))
        self.assertIn("http.sslVerify=false", args)
        self.assertEqual(sec, "secret_http_pw")
        self.assertEqual(get_gerrit_git_auth_args("https://github.com/org/repo.git"), ([], ""))

        with patch("urllib.request.urlopen", return_value=_mock_http_response(")]}'\n" + json.dumps({
            "name": "Thong Le", "email": "thong@corp.local"
        }))):
            ok, msg = test_gerrit_connection()
            self.assertTrue(ok)
            self.assertIn("Thong Le", msg)

        detail_body = ")]}'\n" + json.dumps({
            "_number": 4242,
            "project": "platform/packages/apps/Car/OemService",
            "branch": "main",
            "subject": "Fix state priority handling",
            "status": "NEW",
            "owner": {"name": "Thong Le"},
            "updated": "2026-11-29 12:00:00.000000000",
            "current_revision": "rev1",
            "revisions": {"rev1": {"files": {"src/CoreService.java": {}}}},
            "labels": {"Code-Review": {"recommended": {"name": "Rev"}}, "Verified": {"approved": {"name": "CI"}}},
        })
        comments_body = ")]}'\n" + json.dumps({
            "src/CoreService.java": [{
                "line": 88,
                "author": {"name": "Reviewer"},
                "updated": "2026-11-29 12:30:00.000000000",
                "message": "Please handle null focus.",
                "unresolved": True,
            }]
        })
        with patch("urllib.request.urlopen", side_effect=[
            _mock_http_response(detail_body),
            _mock_http_response(comments_body),
        ]):
            ok, detail, err = fetch_gerrit_change_detail("4242")
            self.assertTrue(ok, err)
            self.assertEqual(detail["cr"], "+1")
            self.assertEqual(detail["verified"], "+2")
            self.assertEqual(len(detail["comments"]), 1)
            self.assertTrue(detail["comments"][0]["unresolved"])


class TestGitHubPrivateHelpers(unittest.TestCase):
    def test_url_normalization_and_auth_header(self):
        from ai.telua_mcp_skill import _build_git_auth_args, _normalize_git_clone_url

        url, br = _normalize_git_clone_url("https://github.com/org/private_skill/tree/dev/Android")
        self.assertEqual(url, "https://github.com/org/private_skill.git")
        self.assertEqual(br, "dev")

        self.assertEqual(_build_git_auth_args("git@github.com:org/repo.git", "ghp_123"), [])
        https_args = _build_git_auth_args("https://github.com/org/repo.git", "ghp_123")
        self.assertEqual(len(https_args), 2)
        self.assertIn("http.extraHeader=Authorization: Basic ", https_args[1])


class TestBIAIAnalyzeAndImportZipValidator(unittest.TestCase):
    def test_bi_ai_analyze_gate_and_chart_queue(self):
        import telua_web_bi as bi
        from ai.agent_tools import _tool_bi_add_chart, _tool_bi_get_active_data

        with bi._BI_AI_LOCK:
            bi._BI_AI_CONTEXT["enabled"] = False
            bi._BI_AI_PENDING_VISUALS.clear()

        err_msg = _tool_bi_get_active_data({})
        self.assertTrue(err_msg.startswith("[ERROR]"))

        with bi._BI_AI_LOCK:
            bi._BI_AI_CONTEXT.update({
                "enabled": True,
                "source_name": "sales.xlsx",
                "active_sheet": "Q4",
                "total_rows": 50,
                "filtered_rows": 50,
                "columns": [
                    {"name": "Region", "type": "string", "unique": 3, "top_values": [{"value": "VN", "count": 20}]},
                    {"name": "Revenue", "type": "number", "sum": 1000, "avg": 20, "min": 5, "max": 80, "count": 50},
                ],
                "sample_rows": [{"Region": "VN", "Revenue": 50}],
                "visuals": [],
            })

        summary = _tool_bi_get_active_data({})
        self.assertIn("sales.xlsx", summary)
        self.assertIn("Revenue (number)", summary)

        # Invalid column rejected
        bad = _tool_bi_add_chart({"type": "bar", "title": "Bad", "x": "NoSuchCol", "y": "Revenue"})
        self.assertTrue(bad.startswith("[ERROR]"))

        # Valid chart queued
        good = _tool_bi_add_chart({"type": "bar", "title": "Revenue by Region", "x": "Region", "y": "Revenue", "agg": "sum"})
        self.assertTrue(good.startswith("[SUCCESS]"))
        self.assertEqual(len(bi._BI_AI_PENDING_VISUALS), 1)

        # Clean up shared state
        with bi._BI_AI_LOCK:
            bi._BI_AI_CONTEXT["enabled"] = False
            bi._BI_AI_PENDING_VISUALS.clear()

    def test_import_zip_validator_rejects_malformed_bundles(self):
        from flask import Flask
        from ai.telua_web_ai import ai_bp

        app = Flask(__name__)
        app.register_blueprint(ai_bp)
        client = app.test_client()

        def make_zip(file_map: dict) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for k, v in file_map.items():
                    zf.writestr(k, v if isinstance(v, str) else json.dumps(v))
            return buf.getvalue()

        # 1. Missing manifest.json -> 400
        z_no_manifest = make_zip({"knowledge_sources.json": {"sources": []}})
        r = client.post("/api/ai/mcp/bundle/import", data={"file": (io.BytesIO(z_no_manifest), "bad.zip")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertIn("manifest.json", r.get_json()["error"])

        # 2. Unexpected extra file -> 400
        z_extra = make_zip({
            "manifest.json": {"bundle": "telua_knowledge_bundle", "version": 1, "files": ["knowledge_sources.json", "ai_providers.json", "mcp_state.json"]},
            "knowledge_sources.json": {"sources": []},
            "ai_providers.json": [],
            "mcp_state.json": {},
            "random.txt": "nope",
        })
        r = client.post("/api/ai/mcp/bundle/import", data={"file": (io.BytesIO(z_extra), "extra.zip")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertIn("unexpected", r.get_json()["error"].lower())

        # 3. Manifest counts mismatch -> 400
        z_mismatch = make_zip({
            "manifest.json": {"bundle": "telua_knowledge_bundle", "version": 1, "files": ["knowledge_sources.json", "ai_providers.json", "mcp_state.json"], "counts": {"sources": 5, "providers": 0}},
            "knowledge_sources.json": {"sources": []},
            "ai_providers.json": [],
            "mcp_state.json": {},
        })
        r = client.post("/api/ai/mcp/bundle/import", data={"file": (io.BytesIO(z_mismatch), "mismatch.zip")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertIn("integrity", r.get_json()["error"].lower())

        # 4. Valid Export-format ZIP -> 200 OK
        z_valid = make_zip({
            "manifest.json": {"bundle": "telua_knowledge_bundle", "version": 1, "files": ["knowledge_sources.json", "ai_providers.json", "mcp_state.json"], "counts": {"sources": 0, "providers": 0}},
            "knowledge_sources.json": {"sources": []},
            "ai_providers.json": [],
            "mcp_state.json": {},
        })
        r = client.post("/api/ai/mcp/bundle/import", data={"file": (io.BytesIO(z_valid), "valid.zip")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])


class TestSecurityBugFixes(unittest.TestCase):
    """Regression tests for BUG-001 (private RAG filter) and BUG-002 (masked API keys)."""

    def test_bug001_private_skills_filtered_from_rag_by_default(self):
        from ai.agent_tools import _filter_rag_records

        recs = [
            {"id": "1", "text": "public android guide", "meta": {"is_private": False, "visibility": "public"}},
            {"id": "2", "text": "CONFIDENTIAL OEM SECRET", "meta": {"is_private": True, "visibility": "private"}},
            {"id": "3", "text": "public java rule", "meta": {"visibility": "public"}},
        ]
        # Default (allow_private=False): confidential doc must never be returned
        safe = _filter_rag_records(recs, allow_private=False, limit=4)
        self.assertEqual([r["id"] for r in safe], ["1", "3"])
        self.assertFalse(any("CONFIDENTIAL" in r["text"] for r in safe))

        # Opt-in (allow_private=True, e.g. local/internal LLM): all docs returned
        full = _filter_rag_records(recs, allow_private=True, limit=4)
        self.assertEqual([r["id"] for r in full], ["1", "2", "3"])

    def test_bug002_get_config_masks_apikey_and_post_preserves_secret(self):
        from flask import Flask
        from ai.telua_web_ai import ai_bp

        app = Flask(__name__)
        app.register_blueprint(ai_bp)
        client = app.test_client()

        stored = [{
            "name": "TestProvider",
            "apiType": "chat-completions",
            "apiKey": "sk-super-secret-plaintext-9999",
            "models": [{"id": "m1", "name": "Model 1", "url": "https://api.example.com/v1/chat/completions"}],
        }]
        written = {}

        def fake_write(provs):
            written["providers"] = provs

        with patch("ai.telua_web_ai._read_providers_json", return_value=stored), \
             patch("ai.telua_web_ai._write_providers_json", side_effect=fake_write):
            # 1. GET /api/ai/config must NOT expose plaintext apiKey
            r_get = client.get("/api/ai/config")
            self.assertEqual(r_get.status_code, 200)
            p_out = r_get.get_json()["providers"][0]
            self.assertTrue(p_out["has_key"])
            self.assertNotEqual(p_out["apiKey"], "sk-super-secret-plaintext-9999")
            self.assertNotIn("plaintext", p_out["apiKey"])

            # 2. POST /api/ai/config echoing the masked key must preserve original secret
            r_post = client.post("/api/ai/config", json={"providers": [p_out]})
            self.assertEqual(r_post.status_code, 200)
            saved_p = written["providers"][0]
            self.assertEqual(saved_p["apiKey"], "sk-super-secret-plaintext-9999")
            self.assertNotIn("has_key", saved_p)
            self.assertNotIn("key_hint", saved_p)


class TestVectorDbSwitcher(unittest.TestCase):
    """Verify ChromaDB default and mandatory Weaviate connection check before switching."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "ai_vectordb.json"
        self.patcher = patch("ai.db._vectordb_cfg_file", return_value=self.cfg_path)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_default_chroma_and_weaviate_requires_connection_verify(self):
        from ai.db import get_vector_db_config, save_vector_db_config

        # Default must be chroma
        self.assertEqual(get_vector_db_config()["backend"], "chroma")

        # Switching to unreachable Weaviate must fail and keep chroma active
        with patch("urllib.request.urlopen", side_effect=OSError("Connection refused")):
            ok, pub, msg = save_vector_db_config({
                "backend": "weaviate",
                "weaviate": {"url": "http://127.0.0.1:18080"},
            })
            self.assertFalse(ok)
            self.assertIn("verification failed", msg.lower())
            self.assertEqual(pub["backend"], "chroma")
            self.assertEqual(get_vector_db_config()["backend"], "chroma")

        # When Weaviate /v1/.well-known/ready and /v1/meta respond 200 -> switch succeeds
        with patch("urllib.request.urlopen", side_effect=[
            _mock_http_response("", status=200),
            _mock_http_response(json.dumps({"version": "1.27.0"}), status=200),
        ]):
            ok, pub, msg = save_vector_db_config({
                "backend": "weaviate",
                "weaviate": {"url": "http://localhost:8080", "api_key": "wv_secret_1234"},
            })
            self.assertTrue(ok, msg)
            self.assertEqual(pub["backend"], "weaviate")
            self.assertIn("1.27.0", msg)
            self.assertTrue(pub["weaviate"]["has_api_key"])
            self.assertNotIn("wv_secret_1234", pub["weaviate"]["api_key_masked"])

        # Switching back to chroma always succeeds without external server
        ok, pub, _ = save_vector_db_config({"backend": "chroma"})
        self.assertTrue(ok)
        self.assertEqual(pub["backend"], "chroma")

    def test_custom_chroma_storage_dir_auto_create_and_fallback(self):
        from ai.db import (
            DEFAULT_DATA_DIR,
            get_chroma_storage_dir,
            get_vector_db,
            get_vector_db_public_config,
            save_embedding_model_config,
            save_vector_db_config,
            test_vector_db_connection,
        )

        # Default uses repo ai_agent/data
        self.assertEqual(get_chroma_storage_dir(), DEFAULT_DATA_DIR.resolve())
        pub0 = get_vector_db_public_config()
        self.assertEqual(pub0["chroma"]["storage_dir"], "")
        self.assertFalse(pub0["chroma"]["is_custom_dir"])

        # Relative path must be rejected
        ok_rel, _pub_rel, msg_rel = save_vector_db_config({
            "backend": "chroma",
            "chroma": {"storage_dir": "relative/vectordb"},
        })
        self.assertFalse(ok_rel)
        self.assertIn("absolute path", msg_rel.lower())

        # Non-destructive test check accepts non-existent valid path without creating it
        custom_dir = Path(self.tmp.name) / "nested" / "vectordb"
        self.assertFalse(custom_dir.exists())
        ok_test, msg_test = test_vector_db_connection(backend="chroma", storage_dir=str(custom_dir))
        self.assertTrue(ok_test, msg_test)
        self.assertFalse(custom_dir.exists())

        # Save auto-creates custom directory + shards/ and updates active VectorDB base_dir
        ok_save, pub_custom, msg_save = save_vector_db_config({
            "backend": "chroma",
            "chroma": {"storage_dir": str(custom_dir)},
        })
        self.assertTrue(ok_save, msg_save)
        self.assertTrue(custom_dir.is_dir())
        self.assertTrue((custom_dir / "shards").is_dir())
        self.assertEqual(get_chroma_storage_dir(), custom_dir.resolve())
        self.assertTrue(pub_custom["chroma"]["is_custom_dir"])
        self.assertEqual(pub_custom["chroma"]["storage_dir"], str(custom_dir.resolve()))
        self.assertEqual(get_vector_db().base_dir, custom_dir.resolve())

        # Saving embedding config preserves custom chroma.storage_dir
        ok_emb, pub_emb, _msg_emb, _need = save_embedding_model_config({"model": "all-MiniLM-L6-v2"})
        self.assertTrue(ok_emb)
        self.assertEqual(pub_emb["chroma"]["storage_dir"], str(custom_dir.resolve()))

        # Clearing storage_dir falls back to repo default
        ok_reset, pub_reset, _msg_reset = save_vector_db_config({
            "backend": "chroma",
            "chroma": {"storage_dir": ""},
        })
        self.assertTrue(ok_reset)
        self.assertFalse(pub_reset["chroma"]["is_custom_dir"])
        self.assertEqual(get_chroma_storage_dir(), DEFAULT_DATA_DIR.resolve())

    def test_weaviate_store_full_crud_and_hybrid_query(self):
        from ai.db.weaviate.store import WeaviateVectorDB

        store = WeaviateVectorDB(config={"url": "http://localhost:8080", "api_key": "wv_key"})
        calls = []

        def fake_urlopen(req, timeout=15):
            path = req.full_url.replace("http://localhost:8080", "")
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            calls.append((req.get_method(), path, body))
            if path == "/v1/.well-known/ready":
                return _mock_http_response("", status=200)
            if path.startswith("/v1/schema/") and path.endswith("/tenants") and req.get_method() == "GET":
                return _mock_http_response(json.dumps([{"name": "aosp_aaos__a16"}]), status=200)
            if path.startswith("/v1/schema/") and req.get_method() == "GET":
                return _mock_http_response(json.dumps({"class": "TeluaKnowledge"}), status=200)
            if path == "/v1/graphql":
                q = (body or {}).get("query", "")
                if "Aggregate" in q:
                    return _mock_http_response(json.dumps({"data": {"Aggregate": {"TeluaKnowledge": [{"meta": {"count": 2}}]}}}), status=200)
                return _mock_http_response(json.dumps({
                    "data": {"Get": {"TeluaKnowledge": [{
                        "doc_id": "doc_1",
                        "text": "CoreService session guide",
                        "source_id": "telua_skill",
                        "project": "aosp_aaos",
                        "aosp_version": "a16",
                        "visibility": "public",
                        "is_private": False,
                        "meta_json": json.dumps({"source_id": "telua_skill", "is_private": False}),
                        "_additional": {"id": "u1", "score": "0.85"},
                    }]}}
                }), status=200)
            if path.startswith("/v1/batch/objects") and req.get_method() == "DELETE":
                return _mock_http_response(json.dumps({"results": {"successful": 2}}), status=200)
            return _mock_http_response(json.dumps({"ok": True}), status=200)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok, err = store.is_available()
            self.assertTrue(ok, err)

            # Upsert + Add
            sk = store.add("doc_1", "CoreService session guide", {"source_id": "telua_skill"}, project="aosp_platform", aosp_version="a16")
            self.assertEqual(sk, "aosp_platform__a16")

            # Hybrid Query
            recs, shards = store.query("session guide", n_results=3, project="aosp_platform", aosp_version="a16", source_id="telua_skill")
            self.assertEqual(shards, ["aosp_platform__a16"])
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["id"], "doc_1")
            self.assertAlmostEqual(recs[0]["distance"], 0.15, places=2)

            # Status
            st = store.status()
            self.assertEqual(st["backend"], "weaviate")
            self.assertEqual(st["doc_count"], 2)
            self.assertEqual(st["shard_count"], 1)

            # Delete by source & Drop shard
            self.assertEqual(store.delete_by_source("telua_skill", project="aosp_aaos", aosp_version="a16"), 2)
            self.assertTrue(store.drop_shard("aosp_aaos", "a16"))


class TestEmbeddingModelSwitcherAndDispatch(unittest.TestCase):
    """Verify embedding model config persistence, model switching, and ChromaDB upsert/query dispatch."""

    def setUp(self):
        import ai.db as db_mod
        self.db_mod = db_mod
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = Path(self.tmp.name) / "overlay"
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.cfg_dir / "ai_vectordb.json"
        self.data_dir = Path(self.tmp.name) / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.p_cfg = patch.object(db_mod, "_vectordb_cfg_file", return_value=self.cfg_path)
        self.p_data = patch.object(db_mod, "DEFAULT_DATA_DIR", self.data_dir)
        self.p_cfg.start()
        self.p_data.start()
        db_mod._clear_cached_instances()

    def tearDown(self):
        self.db_mod._clear_cached_instances()
        self.p_data.stop()
        self.p_cfg.stop()
        self.tmp.cleanup()

    @staticmethod
    def _make_fake_embedder(dims: int, calls_log: list):
        def _embed(texts, *args, **kwargs):
            calls_log.append(list(texts))
            vecs = []
            for t in texts:
                base = float((sum(ord(c) for c in str(t)) % 97) + 1) / 100.0
                v = [0.0] * dims
                v[0] = base
                v[1] = 1.0 - base
                vecs.append(v)
            return vecs
        return _embed

    def test_bge_m3_config_dispatches_to_bge_m3_and_supports_chroma_query(self):
        """When ai_vectordb.json has embedding.model='bge-m3', ChromaDB upsert + query must use TeluaBgeM3EmbeddingFunction."""
        from ai.db import get_vector_db, get_vector_db_config
        from ai.db.embeddings import TeluaBgeM3EmbeddingFunction, TeluaGeminiEmbeddingFunction

        self.cfg_path.write_text(json.dumps({
            "backend": "chroma",
            "embedding": {
                "model": "bge-m3",
                "bge_runtime": "local_onnx",
                "ollama_url": "http://localhost:11434",
            },
        }), encoding="utf-8")

        self.assertEqual(get_vector_db_config()["embedding"]["model"], "bge-m3")

        # Protocol methods required by ChromaDB >= 1.0 must exist on both custom EFs
        bge_ef = TeluaBgeM3EmbeddingFunction(runtime="local_onnx")
        gem_ef = TeluaGeminiEmbeddingFunction(api_key="k", model_id="gemini-embedding-2", dims=768)
        for ef in (bge_ef, gem_ef):
            self.assertTrue(callable(getattr(ef, "embed_query", None)))
            self.assertIn(ef.default_space(), ef.supported_spaces())
            self.assertIsInstance(ef.get_config(), dict)

        calls = []
        fake_bge = self._make_fake_embedder(1024, calls)
        with patch("ai.db.embeddings.embed_texts_local_bge_m3", side_effect=fake_bge):
            vdb = get_vector_db(base_dir=self.data_dir)
            ef = vdb._get_embedding_fn()
            self.assertIsInstance(ef, TeluaBgeM3EmbeddingFunction)
            self.assertEqual(ef.runtime, "local_onnx")

            ok_avail, _ = vdb.is_available()
            if not ok_avail:
                self.skipTest("chromadb not installed in test environment")

            vdb.upsert(
                ids=["doc_svc_1"],
                documents=["CoreService manages session focus and configuration groups on Android 16."],
                metadatas=[{"project": "ad3", "aosp_version": "a16", "source_id": "src_a16", "is_private": False}],
                project="ad3",
                aosp_version="a16",
            )
            self.assertEqual(len(calls), 1, "upsert should invoke bge-m3 local ONNX embedder")

            recs, shards = vdb.query(
                query_text="CoreService configuration groups",
                n_results=3,
                project="ad3",
                aosp_version="a16",
            )
            self.assertEqual(len(calls), 2, "query should invoke bge-m3 embed_query -> local ONNX embedder")
            self.assertEqual(shards, ["ad3__a16"])
            self.assertEqual(len(recs), 1)
            self.assertIn("CoreService", recs[0]["text"])

    def test_switch_embedding_model_confirm_wipe_and_downstream_dispatch(self):
        """Switching models requires confirm_wipe, persists config, wipes shards/hashes, and updates downstream EF."""
        from ai.db import get_vector_db, get_vector_db_config, save_embedding_model_config
        from ai.db.embeddings import TeluaBgeM3EmbeddingFunction, TeluaGeminiEmbeddingFunction

        # Default is all-MiniLM-L6-v2
        self.assertEqual(get_vector_db_config()["embedding"]["model"], "all-MiniLM-L6-v2")
        self.assertIsNone(get_vector_db(base_dir=self.data_dir)._get_embedding_fn())

        # Create dummy shard + hash cache to verify wipe behavior
        old_shard = self.data_dir / "shards" / "ad3__a16"
        old_shard.mkdir(parents=True, exist_ok=True)
        (old_shard / "chroma.sqlite3").write_bytes(b"old")
        old_hash = self.cfg_dir / "mcp_skills_hashes_chroma.json"
        old_hash.write_text("{}", encoding="utf-8")

        # 1) Switch to bge-m3 without confirm_wipe -> blocked (needs_confirm=True), data untouched
        ok, _pub, _msg, needs_confirm = save_embedding_model_config(
            {"model": "bge-m3", "bge_runtime": "local_onnx"},
            confirm_wipe=False,
        )
        self.assertFalse(ok)
        self.assertTrue(needs_confirm)
        self.assertTrue(old_shard.is_dir())
        self.assertTrue(old_hash.is_file())
        self.assertEqual(get_vector_db_config()["embedding"]["model"], "all-MiniLM-L6-v2")

        # 2) Switch to bge-m3 (local_onnx) with confirm_wipe=True -> wiped, persisted, downstream updated
        bge_calls = []
        with patch("ai.db.embeddings.embed_texts_local_bge_m3", side_effect=self._make_fake_embedder(1024, bge_calls)):
            ok, pub, _msg, needs_confirm = save_embedding_model_config(
                {"model": "bge-m3", "bge_runtime": "local_onnx"},
                confirm_wipe=True,
            )
            self.assertTrue(ok)
            self.assertFalse(needs_confirm)
            self.assertFalse(old_shard.exists(), "old shard must be wiped on model switch")
            self.assertFalse(old_hash.exists(), "old hash cache must be wiped on model switch")
            self.assertEqual(pub["embedding"]["model"], "bge-m3")
            saved_json = json.loads(self.cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_json["embedding"]["model"], "bge-m3")
            self.assertEqual(saved_json["embedding"]["bge_runtime"], "local_onnx")

            vdb = get_vector_db(base_dir=self.data_dir)
            ef = vdb._get_embedding_fn()
            self.assertIsInstance(ef, TeluaBgeM3EmbeddingFunction)
            self.assertEqual(ef.runtime, "local_onnx")

        # 3) Switch bge_runtime to ollama_docker (same model -> no confirm_wipe required) -> calls Ollama
        ollama_calls = []
        with patch("ai.db.embeddings.embed_texts_ollama", side_effect=self._make_fake_embedder(1024, ollama_calls)):
            ok, pub, _msg, needs_confirm = save_embedding_model_config(
                {"model": "bge-m3", "bge_runtime": "ollama_docker", "ollama_url": "http://127.0.0.1:11434"},
                confirm_wipe=False,
            )
            self.assertTrue(ok)
            self.assertFalse(needs_confirm)
            self.assertEqual(pub["embedding"]["bge_runtime"], "ollama_docker")
            ef = get_vector_db(base_dir=self.data_dir)._get_embedding_fn()
            self.assertIsInstance(ef, TeluaBgeM3EmbeddingFunction)
            self.assertEqual(ef.runtime, "ollama_docker")
            vecs = ef.embed_query(["test query"])
            self.assertEqual(len(vecs[0]), 1024)
            self.assertGreaterEqual(len(ollama_calls), 2)  # 1 test_embedding_model + 1 embed_query

        # 4) Switch to gemini-embedding-2 (dims=768) -> persists & dispatches to TeluaGeminiEmbeddingFunction + ChromaDB
        gem_calls = []
        with patch("ai.db.embeddings.embed_texts_gemini", side_effect=self._make_fake_embedder(768, gem_calls)):
            ok, pub, _msg, needs_confirm = save_embedding_model_config(
                {"model": "gemini-embedding-2", "gemini_api_key": "fake_key_123", "gemini_dims": 768},
                confirm_wipe=True,
            )
            self.assertTrue(ok)
            self.assertFalse(needs_confirm)
            self.assertEqual(pub["embedding"]["model"], "gemini-embedding-2")
            self.assertEqual(pub["embedding"]["gemini_dims"], 768)

            vdb = get_vector_db(base_dir=self.data_dir)
            ef = vdb._get_embedding_fn()
            self.assertIsInstance(ef, TeluaGeminiEmbeddingFunction)
            self.assertEqual(ef.dims, 768)

            ok_avail, _ = vdb.is_available()
            if ok_avail:
                vdb.upsert(
                    ids=["gem_doc_1"],
                    documents=["VehicleHal property subscription flow"],
                    metadatas=[{"project": "ad3", "aosp_version": "a16", "source_id": "s1", "is_private": False}],
                    project="ad3",
                    aosp_version="a16",
                )
                recs, _ = vdb.query("VehicleHal property", n_results=2, project="ad3", aosp_version="a16")
                self.assertEqual(len(recs), 1)
                self.assertIn("VehicleHal", recs[0]["text"])

        # 5) Switch back to default all-MiniLM-L6-v2 -> _get_embedding_fn() returns None
        ok, pub, _msg, needs_confirm = save_embedding_model_config(
            {"model": "all-MiniLM-L6-v2"},
            confirm_wipe=True,
        )
        self.assertTrue(ok)
        self.assertFalse(needs_confirm)
        self.assertEqual(pub["embedding"]["model"], "all-MiniLM-L6-v2")
        self.assertIsNone(get_vector_db(base_dir=self.data_dir)._get_embedding_fn())

    def test_search_knowledge_tool_uses_bge_m3_high_res_defaults(self):
        """AI agent search_knowledge tool uses high-res top-K (10) and reads bge-m3 ChromaDB shard cleanly."""
        from ai.db import get_vector_db
        import ai.agent_tools as tools_mod

        self.cfg_path.write_text(json.dumps({
            "backend": "chroma",
            "embedding": {"model": "bge-m3", "bge_runtime": "local_onnx"},
        }), encoding="utf-8")

        calls = []
        fake_bge = self._make_fake_embedder(1024, calls)
        with patch("ai.db.embeddings.embed_texts_local_bge_m3", side_effect=fake_bge), \
             patch.object(tools_mod, "CHROMA_DATA_DIR", self.data_dir):
            vdb = get_vector_db(base_dir=self.data_dir)
            ok_avail, _ = vdb.is_available()
            if not ok_avail:
                self.skipTest("chromadb not installed in test environment")

            vdb.upsert(
                ids=["k1"],
                documents=["PolicyPriorityServiceImpl evaluates session routing priorities."],
                metadatas=[{"project": "ad3", "aosp_version": "a16", "source_id": "oem", "is_private": False, "title": "Ducking"}],
                project="ad3",
                aosp_version="a16",
            )
            out = tools_mod._tool_search_knowledge({
                "query": "session routing priorities",
                "project": "ad3",
                "aosp_version": "a16",
            })
            self.assertIn("PolicyPriorityServiceImpl", out)
            self.assertNotIn("No knowledge records matched", out)


class TestVisualCodeExplorer(unittest.TestCase):
    def test_code_tree_read_save_and_path_traversal_block(self):
        from flask import Flask
        import telua_web_code as code_mod

        app = Flask(__name__)
        app.register_blueprint(code_mod.code_bp)
        client = app.test_client()

        with tempfile.TemporaryDirectory() as tmp:
            aosp_dir = Path(tmp) / "aosp_src"
            (aosp_dir / "java").mkdir(parents=True)
            (aosp_dir / "java" / "CoreService.java").write_text("public class CoreService {}\n", encoding="utf-8")
            (aosp_dir / "tool.py").write_text("def hello():\n    return 1\n", encoding="utf-8")

            fake_info = {"project": "aaos_demo", "aosp_root_dir": str(aosp_dir), "source_path": ""}
            with patch.object(code_mod, "_parse_aosp_info", return_value=fake_info), \
                 patch.object(code_mod, "_project_source_dir", return_value=aosp_dir):
                # Info
                r_info = client.get("/api/code/info")
                self.assertEqual(r_info.status_code, 200)
                d_info = r_info.get_json()
                self.assertEqual(d_info["default_root"], "project")

                # Tree listing
                r_tree = client.get("/api/code/tree?root=project&path=")
                self.assertEqual(r_tree.status_code, 200)
                names = [x["name"] for x in r_tree.get_json()["items"]]
                self.assertEqual(names[0], "java")
                self.assertIn("tool.py", names)

                # Read Java file + language detection
                r_get = client.get("/api/code/file?root=project&path=java/CoreService.java")
                self.assertEqual(r_get.status_code, 200)
                d_get = r_get.get_json()
                self.assertEqual(d_get["language"], "java")
                self.assertIn("CoreService", d_get["content"])

                # Edit & Save file
                r_save = client.post("/api/code/file", json={
                    "root": "project",
                    "path": "tool.py",
                    "content": "def hello():\n    return 42\n",
                })
                self.assertEqual(r_save.status_code, 200)
                self.assertIn("return 42", (aosp_dir / "tool.py").read_text(encoding="utf-8"))

                # Path traversal must be blocked
                r_bad = client.get("/api/code/file?root=project&path=../../etc/passwd")
                self.assertEqual(r_bad.status_code, 400)

                # Create new folder & new file
                r_mk = client.post("/api/code/create", json={"root": "project", "parent": "java", "name": "utils", "is_dir": True})
                self.assertEqual(r_mk.status_code, 200)
                self.assertTrue((aosp_dir / "java" / "utils").is_dir())

                r_nf = client.post("/api/code/create", json={"root": "project", "parent": "java/utils", "name": "Helper.java", "is_dir": False})
                self.assertEqual(r_nf.status_code, 200)
                self.assertEqual(r_nf.get_json()["lang"], "java")
                self.assertTrue((aosp_dir / "java" / "utils" / "Helper.java").is_file())

                # Duplicate create rejected (409) & traversal rejected (400)
                r_dup = client.post("/api/code/create", json={"root": "project", "parent": "java/utils", "name": "Helper.java", "is_dir": False})
                self.assertEqual(r_dup.status_code, 409)
                r_trav = client.post("/api/code/create", json={"root": "project", "parent": "", "name": "../evil.py", "is_dir": False})
                self.assertEqual(r_trav.status_code, 400)

                # Go to Definition & Symbols for Java and C++
                (aosp_dir / "java" / "CoreService.java").write_text(
                    "public class CoreService {\n    public void setLevel(int level) {}\n}\n",
                    encoding="utf-8",
                )
                (aosp_dir / "java" / "Main.java").write_text(
                    "public class Main {\n    void run(CoreService s) { s.setLevel(5); }\n}\n",
                    encoding="utf-8",
                )
                (aosp_dir / "native").mkdir(parents=True)
                (aosp_dir / "native" / "driver_hal.h").write_text(
                    "#define HAL_MAX_LEVEL 100\nstruct HalStream {\n    int openStream(int ch);\n};\n",
                    encoding="utf-8",
                )
                (aosp_dir / "native" / "driver_hal.cpp").write_text(
                    "int HalStream::openStream(int ch) { return HAL_MAX_LEVEL; }\n",
                    encoding="utf-8",
                )

                # Java cross-file Go to Definition
                r_jdef = client.get("/api/code/definition?root=project&symbol=setLevel&current_path=java/Main.java&lang=java")
                self.assertEqual(r_jdef.status_code, 200)
                j_matches = r_jdef.get_json()["matches"]
                self.assertTrue(any(m["path"] == "java/CoreService.java" and m["line"] == 2 for m in j_matches))

                # C++ cross-file Go to Definition (#define macro + struct)
                r_cdef = client.get("/api/code/definition?root=project&symbol=HAL_MAX_LEVEL&current_path=native/driver_hal.cpp&lang=cpp")
                self.assertEqual(r_cdef.status_code, 200)
                c_matches = r_cdef.get_json()["matches"]
                self.assertTrue(any(m["path"] == "native/driver_hal.h" and m["line"] == 1 and m["kind"] == "macro" for m in c_matches))

                # Autocomplete symbols extraction (Java & C++)
                r_jsym = client.get("/api/code/symbols?root=project&current_path=java/Main.java&lang=java")
                self.assertEqual(r_jsym.status_code, 200)
                j_labels = [s["label"] for s in r_jsym.get_json()["symbols"]]
                self.assertIn("CoreService", j_labels)
                self.assertIn("setLevel", j_labels)

                r_csym = client.get("/api/code/symbols?root=project&current_path=native/driver_hal.cpp&lang=cpp")
                self.assertEqual(r_csym.status_code, 200)
                c_labels = [s["label"] for s in r_csym.get_json()["symbols"]]
                self.assertIn("HalStream", c_labels)
                self.assertIn("HAL_MAX_LEVEL", c_labels)

                # Visual Code <-> AI Agent live context bridge + tool
                r_ctx = client.post("/api/code/ai-context", json={
                    "active_file": {
                        "root": "project",
                        "path": "java/CoreService.java",
                        "name": "CoreService.java",
                        "language": "java",
                        "line": 2,
                        "col": 5,
                        "total_lines": 3,
                        "selected_text": "public void setLevel(int level) {}",
                        "content_snippet": "public class CoreService {\n    public void setLevel(int level) {}\n}\n",
                    },
                    "open_files": ["java/CoreService.java", "java/Main.java"],
                })
                self.assertEqual(r_ctx.status_code, 200)
                from ai.agent_tools import _tool_vscode_get_active_file
                tool_out = _tool_vscode_get_active_file({})
                self.assertIn("java/CoreService.java", tool_out)
                self.assertIn("setLevel", tool_out)


if __name__ == "__main__":
    unittest.main()
