#!/usr/bin/env python3
"""Unit tests for lightweight Save Model (`POST /api/ai/config`) and
Test Connect (`POST /api/ai/config/test` + `test_provider_connection`).
"""

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from flask import Flask

from web.ai import llm_providers, telua_web_ai


class _FakeHTTPResponse:
    def __init__(self, body_dict: dict):
        self._raw = json.dumps(body_dict).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestAIConfigModelSaveAndTestConnect(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(telua_web_ai.ai_bp)
        self.client = self.app.test_client()
        self.sample_providers = [
            {
                "name": "DeepSeek",
                "apiType": "chat-completions",
                "apiKey": "sk-stored-deepseek-1234",
                "models": [
                    {
                        "id": "deepseek-chat",
                        "name": "DeepSeek Chat",
                        "url": "https://api.deepseek.com/v1/chat/completions",
                        "toolCalling": True,
                    },
                    {
                        "id": "deepseek-reasoner",
                        "name": "DeepSeek R1",
                        "url": "https://api.deepseek.com/v1/chat/completions",
                        "toolCalling": True,
                    },
                ],
            },
            {
                "name": "Anthropic",
                "apiType": "anthropic",
                "apiKey": "sk-ant-stored-5678",
                "models": [
                    {
                        "id": "claude-sonnet-4-6",
                        "name": "Claude Sonnet 4.6",
                        "url": "https://api.anthropic.com/v1/messages",
                        "toolCalling": True,
                    }
                ],
            },
        ]

    def test_save_model_only_persists_const_ai_without_touching_providers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "const_ai.config"
            cfg_file.write_text("active_provider=OldProv\nactive_model=old-m\ncustom_flag=1\n", encoding="utf-8")
            with mock.patch.object(telua_web_ai, "_ai_overlay_file", return_value=cfg_file), \
                 mock.patch.object(telua_web_ai, "_write_providers_json") as mock_write_prov:
                resp = self.client.post(
                    "/api/ai/config",
                    json={"activeProvider": "DeepSeek", "activeModel": "deepseek-reasoner"},
                )
            self.assertEqual(resp.status_code, 200)
            body = resp.get_json()
            self.assertTrue(body["ok"])
            self.assertTrue(body["model_only"])
            self.assertEqual(body["activeProvider"], "DeepSeek")
            self.assertEqual(body["activeModel"], "deepseek-reasoner")
            mock_write_prov.assert_not_called()

            saved = cfg_file.read_text(encoding="utf-8")
            self.assertIn("active_provider=DeepSeek", saved)
            self.assertIn("active_model=deepseek-reasoner", saved)
            self.assertIn("custom_flag=1", saved)
            self.assertNotIn("old-m", saved)

    def test_save_config_rejects_empty_payload(self):
        resp = self.client.post("/api/ai/config", json={})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.get_json()["ok"])

    def test_header_display_privacy_flags_persist_and_return_in_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "const_ai.config"
            cfg_file.write_text("active_provider=DeepSeek\nactive_model=deepseek-chat\n", encoding="utf-8")

            def fake_read_cfg():
                out = {}
                if cfg_file.is_file():
                    for line in cfg_file.read_text(encoding="utf-8").splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            out[k.strip()] = v.strip()
                return out

            with mock.patch.object(telua_web_ai, "_ai_overlay_file", return_value=cfg_file), \
                 mock.patch.object(telua_web_ai, "_read_ai_config", side_effect=fake_read_cfg), \
                 mock.patch.object(telua_web_ai, "_read_providers_json", return_value=self.sample_providers), \
                 mock.patch.object(telua_web_ai, "_write_providers_json") as mock_write_prov:
                resp = self.client.post(
                    "/api/ai/config",
                    json={"showModelBadge": False, "showTokenBadge": False},
                )
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                self.assertTrue(body["ok"])
                self.assertFalse(body["show_model_badge"])
                self.assertFalse(body["show_token_badge"])
                mock_write_prov.assert_not_called()

                # Ensure active_provider / active_model were preserved in const_ai.config
                saved = cfg_file.read_text(encoding="utf-8")
                self.assertIn("active_provider=DeepSeek", saved)
                self.assertIn("show_model_badge=0", saved)
                self.assertIn("show_token_badge=0", saved)

                # GET /api/ai/status exposes the flags
                st_resp = self.client.get("/api/ai/status")
                self.assertEqual(st_resp.status_code, 200)
                st = st_resp.get_json()
                self.assertFalse(st["show_model_badge"])
                self.assertFalse(st["show_token_badge"])

    def test_config_test_openai_compatible_success(self):
        captured = {}

        def fake_urlopen(req, timeout=15):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse({"choices": [{"message": {"content": "OK"}}]})

        with mock.patch.object(llm_providers, "_read_providers_json", return_value=self.sample_providers), \
             mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = self.client.post(
                "/api/ai/config/test",
                json={"provider": "DeepSeek", "model": "deepseek-reasoner"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["model"], "deepseek-reasoner")
        self.assertEqual(body["reply"], "OK")
        self.assertGreaterEqual(body["elapsed_ms"], 0)
        self.assertEqual(captured["auth"], "Bearer sk-stored-deepseek-1234")
        self.assertEqual(captured["body"]["model"], "deepseek-reasoner")

    def test_config_test_anthropic_unsaved_key_override_in_memory_only(self):
        captured = {}

        def fake_urlopen(req, timeout=15):
            captured["url"] = req.full_url
            captured["x_api_key"] = req.get_header("X-api-key")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse({"content": [{"type": "text", "text": "OK"}]})

        with mock.patch.object(llm_providers, "_read_providers_json", return_value=self.sample_providers), \
             mock.patch.object(llm_providers, "_write_providers_json") as mock_write_prov, \
             mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = self.client.post(
                "/api/ai/config/test",
                json={
                    "provider": "Anthropic",
                    "model": "claude-sonnet-4-6",
                    "apiKey": "sk-ant-unsaved-override-999",
                },
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(captured["x_api_key"], "sk-ant-unsaved-override-999")
        self.assertNotIn("temperature", captured["body"])
        mock_write_prov.assert_not_called()
        # Stored key untouched
        self.assertEqual(self.sample_providers[1]["apiKey"], "sk-ant-stored-5678")

    def test_config_test_http_error_extracts_clean_message(self):
        err_fp = io.BytesIO(json.dumps({"error": {"message": "Invalid API key provided"}}).encode("utf-8"))
        http_err = urllib.error.HTTPError(
            url="https://api.deepseek.com/v1/chat/completions",
            code=401,
            msg="Unauthorized",
            hdrs={},
            fp=err_fp,
        )
        with mock.patch.object(llm_providers, "_read_providers_json", return_value=self.sample_providers), \
             mock.patch("urllib.request.urlopen", side_effect=http_err):
            resp = self.client.post(
                "/api/ai/config/test",
                json={"provider": "DeepSeek", "model": "deepseek-chat"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertFalse(body["ok"])
        self.assertIn("HTTP 401", body["error"])
        self.assertIn("Invalid API key provided", body["error"])

    def test_config_test_missing_or_unknown_provider(self):
        resp_missing = self.client.post("/api/ai/config/test", json={"model": "deepseek-chat"})
        self.assertEqual(resp_missing.status_code, 400)

        with mock.patch.object(llm_providers, "_read_providers_json", return_value=self.sample_providers):
            resp_unknown = self.client.post(
                "/api/ai/config/test",
                json={"provider": "NonExistent", "model": "foo"},
            )
        self.assertEqual(resp_unknown.status_code, 200)
        body = resp_unknown.get_json()
        self.assertFalse(body["ok"])
        self.assertIn("not found", body["error"])

    def test_chat_display_model_uses_active_model_not_default_sonnet(self):
        from web.ai.routes import chat as chat_routes
        with mock.patch.object(telua_web_ai, "_read_providers_json", return_value=self.sample_providers):
            prov, mod = chat_routes._resolve_active_display_model(
                "anthropic", "claude-sonnet-5-6", "DeepSeek", "deepseek-reasoner"
            )
        self.assertEqual(prov, "DeepSeek")
        self.assertEqual(mod, "deepseek-reasoner")


if __name__ == "__main__":
    unittest.main()
