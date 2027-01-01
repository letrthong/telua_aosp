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
import os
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
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve), \
             patch.object(telua_web_code, "_bm25_search_for_vscode", return_value=[]):
            r = self.client.get("/api/code/references?root=test&symbol=setMute&lang=java")
            self.assertEqual(r.status_code, 200)
            body = r.get_json()
            matches = body["matches"]
            self.assertEqual(len(matches), 2)
            self.assertEqual([m["line"] for m in matches], [3, 6])
            self.assertFalse(body["truncated"])

    def test_references_rejects_invalid_symbol(self):
        r = self.client.get("/api/code/references?root=test&symbol=123bad!")
        self.assertEqual(r.status_code, 400)

    def test_global_grep_searches_code_and_docs(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve), \
             patch.object(telua_web_code, "_bm25_search_for_vscode", return_value=[]):
            r = self.client.get("/api/code/grep?root=test&q=setMute")
            self.assertEqual(r.status_code, 200)
            body = r.get_json()
            matches = body["matches"]
            paths = {m["path"] for m in matches}
            self.assertIn("CoreService.java", paths)
            self.assertIn("README.md", paths)
            self.assertEqual(len(matches), 3)
            self.assertFalse(body["truncated"])

            # When limit is hit, truncated must be True
            r_cap = self.client.get("/api/code/grep?root=test&q=setMute&limit=1")
            self.assertEqual(r_cap.status_code, 200)
            self.assertTrue(r_cap.get_json()["truncated"])

    def test_file_save_conflict_returns_409_and_force_overwrites(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve):
            r_get = self.client.get("/api/code/file?root=test&path=CoreService.java")
            self.assertEqual(r_get.status_code, 200)
            orig_mtime = r_get.get_json()["mtime"]

            # Simulate external modification on disk (git checkout / AI agent)
            target = self.root / "CoreService.java"
            target.write_text("// changed externally\n", encoding="utf-8")
            os.utime(target, (orig_mtime + 10.0, orig_mtime + 10.0))

            r_conflict = self.client.post("/api/code/file", json={
                "root": "test",
                "path": "CoreService.java",
                "content": "// my local edit\n",
                "expected_mtime": orig_mtime,
            })
            self.assertEqual(r_conflict.status_code, 409)
            self.assertTrue(r_conflict.get_json().get("conflict"))
            self.assertEqual(target.read_text(encoding="utf-8"), "// changed externally\n")

            # Force overwrite succeeds atomically with no leftover temp files
            r_force = self.client.post("/api/code/file", json={
                "root": "test",
                "path": "CoreService.java",
                "content": "// my forced edit\n",
                "expected_mtime": orig_mtime,
                "force": True,
            })
            self.assertEqual(r_force.status_code, 200)
            self.assertEqual(target.read_text(encoding="utf-8"), "// my forced edit\n")
            self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_non_utf8_file_opens_readonly(self):
        bad_file = self.root / "latin1.txt"
        bad_file.write_bytes(b"int caf\xe9 = 1;\n")
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve):
            r = self.client.get("/api/code/file?root=test&path=latin1.txt")
            self.assertEqual(r.status_code, 200)
            body = r.get_json()
            self.assertTrue(body["non_utf8"])
            self.assertTrue(body["readonly"])

    def test_bad_numeric_query_params_do_not_return_500(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve), \
             patch.object(telua_web_code, "_bm25_search_for_vscode", return_value=[]):
            for url in (
                "/api/code/grep?root=test&q=setMute&limit=abc",
                "/api/code/references?root=test&symbol=setMute&limit=xyz",
                "/api/code/bm25-search?root=test&q=setMute&limit=bad",
            ):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200, f"Unexpected status for {url}: {r.status_code}")

    def test_create_rename_and_delete_routes(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve):
            r_cr = self.client.post("/api/code/create", json={"root": "test", "parent": "src", "name": "Temp.java", "kind": "file"})
            self.assertEqual(r_cr.status_code, 200)
            self.assertTrue((self.root / "src" / "Temp.java").is_file())

            r_ren = self.client.post("/api/code/rename", json={"root": "test", "path": "src/Temp.java", "new_name": "Temp2.java"})
            self.assertEqual(r_ren.status_code, 200)
            self.assertTrue((self.root / "src" / "Temp2.java").is_file())
            self.assertFalse((self.root / "src" / "Temp.java").exists())

            r_del = self.client.post("/api/code/delete", json={"root": "test", "path": "src/Temp2.java"})
            self.assertEqual(r_del.status_code, 200)
            self.assertFalse((self.root / "src" / "Temp2.java").exists())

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

class TestDocsBackendAPIs(unittest.TestCase):
    """Backend API tests for Docs tree CRUD and path traversal protection."""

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


class TestVisualCodeOnFixtures(unittest.TestCase):
    """Section 4 tests from tests/code/VISUAL_CODE_DESIGN.md run against tests/code Java & C++ fixtures."""

    def setUp(self):
        self.samples_root = REPO_ROOT / "tests" / "code"
        self.app = Flask(__name__)
        self.app.register_blueprint(telua_web_code.code_bp)
        self.client = self.app.test_client()

    def _mock_resolve(self, root_id, rel):
        return self.samples_root, (self.samples_root / rel) if rel else self.samples_root, ""

    def test_definition_of_setGroupVolume_excludes_call_sites(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve), \
             patch.object(telua_web_code, "_bm25_search_for_vscode", return_value=[]):
            r = self.client.get(
                "/api/code/definition?root=samples&symbol=setGroupVolume&current_path=java/CarVolumeService.java&lang=java"
            )
            self.assertEqual(r.status_code, 200)
            matches = [m for m in r.get_json()["matches"] if m["path"] == "java/CarVolumeService.java"]
            self.assertEqual([m["line"] for m in matches], [26, 30])
            self.assertTrue(all(m["kind"] == "method" for m in matches))

    def test_definition_finds_fields_and_constants(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve), \
             patch.object(telua_web_code, "_bm25_search_for_vscode", return_value=[]):
            cases = [
                ("DEFAULT_ZONE_ID", "java/CarVolumeService.java", "java"),
                ("mNumber", "java/CarVolumeService.java", "java"),
                ("kMaxGainDb", "cpp/VehicleAudioHal.cpp", "cpp"),
            ]
            for sym, expected_path, lang in cases:
                r = self.client.get(
                    f"/api/code/definition?root=samples&symbol={sym}&current_path={expected_path}&lang={lang}"
                )
                self.assertEqual(r.status_code, 200)
                matches = [m for m in r.get_json()["matches"] if m["path"] == expected_path]
                self.assertEqual(len(matches), 1, f"Expected 1 definition for {sym}, got {matches}")
                self.assertEqual(matches[0]["kind"], "field")

    def test_symbols_skip_comments_and_cpp_local_vars_and_keep_overloads(self):
        java_src = (self.samples_root / "java" / "ICarVolumeCallback.java").read_text(encoding="utf-8")
        java_syms = telua_web_code._extract_symbols_from_text(java_src, "java", "ICarVolumeCallback.java")
        self.assertFalse(
            any(s["label"] == "for" for s in java_syms),
            f"Comment text 'interface for testing' leaked fake class 'for': {java_syms}",
        )

        cpp_src = (self.samples_root / "cpp" / "VehicleAudioHal.cpp").read_text(encoding="utf-8")
        cpp_syms = telua_web_code._extract_symbols_from_text(cpp_src, "cpp", "VehicleAudioHal.cpp")
        self.assertFalse(
            any(s["label"] == "guard" for s in cpp_syms),
            f"Local std::lock_guard leaked fake function 'guard': {cpp_syms}",
        )
        apply_entries = [s for s in cpp_syms if s["label"] == "applyGain"]
        self.assertEqual(len(apply_entries), 2, f"Expected 2 applyGain overloads, got {apply_entries}")

    def test_definition_no_bm25_flag_skips_bm25_fallback(self):
        with patch.object(telua_web_code, "_resolve_safe_path", side_effect=self._mock_resolve), \
             patch.object(telua_web_code, "_bm25_search_for_vscode", return_value=[]) as m_bm25:
            r = self.client.get(
                "/api/code/definition?root=samples&symbol=NonExistentSymbolXYZ&lang=java&no_bm25=1"
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["matches"], [])
            m_bm25.assert_not_called()

    def test_save_preserves_file_mode(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            script = root / "run.sh"
            script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            os.chmod(script, 0o755)
            before_mode = script.stat().st_mode

            with patch.object(
                telua_web_code,
                "_resolve_safe_path",
                side_effect=lambda r, rel: (root, root / rel, ""),
            ), patch.object(telua_web_code.shutil, "copymode", wraps=telua_web_code.shutil.copymode) as m_copy:
                r = self.client.post("/api/code/file", json={
                    "root": "test",
                    "path": "run.sh",
                    "content": "#!/bin/sh\necho updated\n",
                })
                self.assertEqual(r.status_code, 200)
                m_copy.assert_called_once()
                if os.name != "nt":
                    self.assertEqual(script.stat().st_mode & 0o777, 0o755)
                else:
                    self.assertEqual(script.stat().st_mode, before_mode)


if __name__ == "__main__":
    unittest.main()
