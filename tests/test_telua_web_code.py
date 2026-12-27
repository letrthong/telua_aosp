#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-12: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-12: Antigravity AI - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
"""Unit tests for Telua Visual Code backend APIs + JS/HTML contract checks."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
for p in (str(REPO_ROOT), str(WEB_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import telua_web_code
from web.ai import telua_web_ai


class TestVisualCodeBackendAPIs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "include").mkdir()
        (self.root / "src").mkdir()

        (self.root / "CoreService.java").write_text(
            "public class CoreService {\n"
            "    private int mLevel;\n"
            "    public void setMute(boolean muted) {\n"
            "        mLevel = muted ? 0 : 10;\n"
            "    }\n"
            "    void reset() { setMute(true); }\n"
            "}\n",
            encoding="utf-8",
        )
        (self.root / "include" / "HalDriver.h").write_text("class HalDriver {\npublic:\n    void open();\n};\n", encoding="utf-8")
        (self.root / "src" / "HalDriver.cpp").write_text('#include "HalDriver.h"\nvoid HalDriver::open() {}\n', encoding="utf-8")
        (self.root / "README.md").write_text("# CoreService\nCalls setMute() safely.\n", encoding="utf-8")

        self.app = Flask(__name__)
        self.app.register_blueprint(telua_web_code.code_bp)
        self.app.register_blueprint(telua_web_ai.ai_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _mock_resolve(self, root_id, rel):
        return self.root, (self.root / rel) if rel else self.root, ""

    def test_references_finds_all_symbol_usages(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve):
            r = self.client.get("/api/code/references?root=test&symbol=setMute&lang=java")
            self.assertEqual(r.status_code, 200)
            matches = r.get_json()["matches"]
            self.assertEqual(len(matches), 2)
            self.assertEqual([m["line"] for m in matches], [3, 6])

    def test_references_rejects_invalid_symbol(self):
        r = self.client.get("/api/code/references?root=test&symbol=123bad!")
        self.assertEqual(r.status_code, 400)

    def test_global_grep_searches_code_and_docs(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve):
            r = self.client.get("/api/code/grep?root=test&q=setMute")
            self.assertEqual(r.status_code, 200)
            matches = r.get_json()["matches"]
            paths = {m["path"] for m in matches}
            self.assertIn("CoreService.java", paths)
            self.assertIn("README.md", paths)
            self.assertEqual(len(matches), 3)

    def test_switch_header_and_source_across_include_src(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve):
            r1 = self.client.get("/api/code/switch-header?root=test&path=include/HalDriver.h")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.get_json()["path"], "src/HalDriver.cpp")

            r2 = self.client.get("/api/code/switch-header?root=test&path=src/HalDriver.cpp")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.get_json()["path"], "include/HalDriver.h")

            r3 = self.client.get("/api/code/switch-header?root=test&path=CoreService.java")
            self.assertEqual(r3.status_code, 400)

    def test_git_blame_on_repo_file(self):
        with patch.object(
            telua_web_code,
            "_resolve_safe_path",
            side_effect=lambda r, rel: (REPO_ROOT, REPO_ROOT / rel, ""),
        ):
            r = self.client.get("/api/code/git-blame?root=toolkit&path=web/telua_web_code.py&line=10&radius=2")
            self.assertEqual(r.status_code, 200)
            entries = r.get_json()["entries"]
            self.assertGreaterEqual(len(entries), 1)
            self.assertTrue(any(e["is_focus"] and e["line"] == 10 for e in entries))

    def test_inline_complete_strips_markdown_fences(self):
        class FakeResp:
            def __init__(self, body): self._b = body.encode("utf-8")
            def read(self): return self._b
            def __enter__(self): return self
            def __exit__(self, *a): pass

        body = json.dumps({"choices": [{"message": {"content": "```java\nreturn mVolume;\n```"}}]})
        # Do not depend on the developer's real AI provider config (may be Anthropic-shaped)
        entry = {"apiType": "openai", "apiKey": "x"}
        model = {"id": "test-model", "url": "http://localhost/v1/chat/completions"}
        with patch("web.ai.llm_providers._read_providers_json", return_value=[entry]), \
             patch("web.ai.llm_providers._read_ai_config", return_value={}), \
             patch("web.ai.llm_providers._active_provider_entry", return_value=entry), \
             patch("web.ai.llm_providers._active_model_entry", return_value=model), \
             patch("web.ai.llm_providers._fetch_inline_bm25_context", return_value=""), \
             patch("urllib.request.urlopen", return_value=FakeResp(body)):
            r = self.client.post("/api/ai/inline-complete", json={
                "path": "CoreService.java",
                "lang": "java",
                "prefix": "public int getVolume() {\n    ",
                "suffix": "\n}",
            })
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["completion"], "return mVolume;")


class TestFrontendHtmlJsContracts(unittest.TestCase):
    """Static contract verification between index.html and Visual Code / AI JS modules."""

    def test_required_vscode_dom_ids_exist_in_index_html(self):
        html = (REPO_ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
        required_ids = [
            "btn-vscode-find", "btn-vscode-outline", "vscode-cfg-struct-open", "btn-vscode-grep",
            "btn-vscode-preview", "btn-vscode-guide", "vscode-cfg-ai-inline",
            "vscode-find-bar", "vscode-quick-palette", "vscode-doc-preview", "vscode-inline-suggest",
            "vscode-structure-panel", "modal-vscode-generate", "modal-vscode-guide",
            "btn-vscode-ed-find-refs", "btn-vscode-ed-toggle-comment", "btn-vscode-ed-gen-getset",
            "btn-vscode-ed-rename-sym", "btn-vscode-ed-surround", "btn-vscode-ed-opt-imports",
            "btn-vscode-ed-switch-hdr", "btn-vscode-ed-git-blame", "btn-vscode-ed-bookmark",
            "btn-vscode-ctx-preview",
            "btn-ai-mcp-subtab-rtc", "btn-ai-mcp-subtab-trello",
            "ai-mcp-rtc-guide-box", "ai-mcp-trello-guide-box",
            "tasks-rtc-sync-group", "tasks-trello-sync-group",
        ]
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', html, f"Missing DOM id in index.html: {dom_id}")

    def test_vscode_js_exports_expected_functions(self):
        js = (REPO_ROOT / "web" / "static" / "js" / "tab_vscode.js").read_text(encoding="utf-8")
        for fn in (
            "vscodeFormatCodeStyle", "vscodeToggleLineComment", "vscodeFindAllReferences",
            "vscodeOpenFindBar", "vscodeOpenQuickPalette", "vscodeExtractClassStructure",
            "vscodeToggleStructurePanel", "vscodeRenderMarkdownHtml", "vscodeRenderRstHtml",
            "vscodeTryExpandSnippet", "vscodeTriggerAIInlineSuggest", "vscodeOpenGenerateModal",
            "vscodeBuildGeneratedCode", "vscodeRenameSymbolInFile", "vscodeSurroundSelectionWith",
            "vscodeOptimizeImports", "vscodeSwitchHeaderSource", "vscodeShowGitBlame",
            "vscodeSaveSession",
        ):
            self.assertRegex(js, rf"\bfunction\s+{re.escape(fn)}\s*\(", f"Missing JS function: {fn}")

    def test_docs_tree_create_delete_and_traversal_guard(self):
        from web import telua_web_docs
        app = Flask(__name__)
        app.register_blueprint(telua_web_docs.docs_bp)
        client = app.test_client()
        with tempfile.TemporaryDirectory() as td:
            docs_dir = Path(td) / "my_docs"
            docs_dir.mkdir()
            # Create folder & file
            r_dir = client.post("/api/docs/create", json={"dir": str(docs_dir), "path": "review/12-26", "kind": "folder"})
            self.assertEqual(r_dir.status_code, 200)
            r_file = client.post("/api/docs/create", json={"dir": str(docs_dir), "path": "review/12-26/cl_100", "kind": "file"})
            self.assertEqual(r_file.status_code, 200)
            self.assertEqual(r_file.get_json()["path"], "review/12-26/cl_100.rst")
            self.assertTrue((docs_dir / "review" / "12-26" / "cl_100.rst").is_file())

            # Tree lists folder & file
            r_tree = client.get(f"/api/docs/tree?dir={docs_dir}")
            self.assertEqual(r_tree.status_code, 200)
            tree = r_tree.get_json()["tree"]
            self.assertEqual(tree[0]["name"], "review")
            self.assertEqual(tree[0]["kind"], "dir")

            # Path traversal must be blocked
            r_esc = client.post("/api/docs/delete", json={"dir": str(docs_dir), "path": "../escape.rst"})
            self.assertEqual(r_esc.status_code, 400)

            # Rename file
            r_ren = client.post("/api/docs/rename", json={
                "dir": str(docs_dir),
                "path": "review/12-26/cl_100.rst",
                "new_name": "cl_100_v2.rst",
            })
            self.assertEqual(r_ren.status_code, 200)
            self.assertEqual(r_ren.get_json()["new_path"], "review/12-26/cl_100_v2.rst")
            self.assertTrue((docs_dir / "review" / "12-26" / "cl_100_v2.rst").is_file())

            # Delete file & folder
            r_del_f = client.post("/api/docs/delete", json={"dir": str(docs_dir), "path": "review/12-26/cl_100_v2.rst"})
            self.assertEqual(r_del_f.status_code, 200)
            self.assertFalse((docs_dir / "review" / "12-26" / "cl_100_v2.rst").exists())

            r_del_d = client.post("/api/docs/delete", json={"dir": str(docs_dir), "path": "review"})
            self.assertEqual(r_del_d.status_code, 200)
            self.assertFalse((docs_dir / "review").exists())


if __name__ == "__main__":
    unittest.main()
