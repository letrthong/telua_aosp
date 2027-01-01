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
# ==============================================================================
# Unit tests for telua_web_docs.py & Sphinx Docs Web API
# ==============================================================================

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
for p in (str(REPO_ROOT), str(WEB_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import telua_web_docs as twd
import telua_web as tw


class TestTeluaWebDocsConverters(unittest.TestCase):
    def test_rst_to_html_basic(self):
        rst = "My Heading\n==========\n\nHello **world**.\n\n* Item A\n* Item B\n"
        html = twd.rst_to_html(rst)
        self.assertIn("My Heading", html)
        self.assertIn("<strong>world</strong>", html)
        self.assertIn("<li>", html)

    def test_rst_to_html_admonition(self):
        rst = ".. note::\n\n   Pay close attention.\n"
        html = twd.rst_to_html(rst)
        self.assertIn("admonition", html)
        self.assertIn("Pay close attention.", html)

    def test_html_to_rst_headings_and_formatting(self):
        html = "<h1>Main Title</h1><p>This is <strong>bold</strong> and <em>italic</em> and <code>code</code>.</p>"
        rst = twd.html_to_rst(html)
        self.assertIn("Main Title\n==========", rst)
        self.assertIn("**bold**", rst)
        self.assertIn("*italic*", rst)
        self.assertIn("``code``", rst)

    def test_html_to_rst_lists(self):
        html = "<ul><li>First</li><li>Second</li></ul><ol><li>One</li><li>Two</li></ol>"
        rst = twd.html_to_rst(html)
        self.assertIn("* First", rst)
        self.assertIn("* Second", rst)
        self.assertIn("#. One", rst)
        self.assertIn("#. Two", rst)

    def test_html_to_rst_code_block(self):
        html = "<pre class=\"ql-syntax\">def foo():\n    return 42</pre>"
        rst = twd.html_to_rst(html)
        self.assertIn(".. code-block:: text", rst)
        self.assertIn("    def foo():", rst)

    def test_html_to_rst_admonition(self):
        html = '<div class="admonition note"><p class="admonition-title">Note</p><p>Important detail.</p></div>'
        rst = twd.html_to_rst(html)
        self.assertIn(".. note::", rst)
        self.assertIn("    Important detail.", rst)

    def test_roundtrip_conversion(self):
        original_rst = "Architecture\n============\n\nOverview of the system.\n\n* Service A\n* Service B\n"
        html = twd.rst_to_html(original_rst)
        converted_rst = twd.html_to_rst(html)
        self.assertIn("Architecture", converted_rst)
        self.assertIn("Overview of the system.", converted_rst)
        self.assertIn("* Service A", converted_rst)

    def test_mermaid_and_table_and_image_support(self):
        rst = (
            "System Flows\n"
            "============\n\n"
            ".. mermaid::\n\n"
            "   graph TB\n"
            "   A --> B\n\n"
            ".. list-table:: Tech Breakdown\n"
            "   :header-rows: 1\n\n"
            "   * - Layer\n"
            "     - Framework\n"
            "   * - App\n"
            "     - Kotlin\n\n"
            ".. image:: /path/to/diagram.png\n"
            "   :alt: Diagram Image\n"
        )
        html = twd.rst_to_html(rst)
        self.assertIn("mermaid-block", html)
        self.assertIn("<table", html)
        self.assertIn("<img", html)

        # Convert back to RST
        back_rst = twd.html_to_rst(html)
        self.assertIn(".. mermaid::", back_rst)
        self.assertIn("graph TB", back_rst)
        self.assertIn(".. list-table:: Tech Breakdown", back_rst)
        self.assertIn("Kotlin", back_rst)
        self.assertIn(".. image:: /path/to/diagram.png", back_rst)

    def test_plantuml_support(self):
        rst = (
            "Architecture Model\n"
            "==================\n\n"
            ".. uml::\n\n"
            "   @startuml\n"
            "   Alice -> Bob: Call Service\n"
            "   Bob --> Alice: Return Status\n"
            "   @enduml\n"
        )
        html = twd.rst_to_html(rst)
        self.assertIn("plantuml-block", html)
        self.assertIn("plantuml-diagram-wrap", html)
        self.assertIn("/api/docs/plantuml/svg", html)
        self.assertIn("plantuml-svg-img", html)
        self.assertIn("btn-view-diag", html)
        self.assertIn("btn-view-code", html)
        self.assertIn("btn-copy-uml", html)
        self.assertIn("btn-del-uml", html)
        self.assertIn("Alice -&gt; Bob", html)

        # Convert back to RST
        back_rst = twd.html_to_rst(html)
        self.assertIn(".. uml::", back_rst)
        self.assertIn("Alice -> Bob: Call Service", back_rst)

    def test_plantuml_url_encoder(self):
        code = "Alice -> Bob: Test Service"
        enc = twd.encode_plantuml(code)
        self.assertTrue(len(enc) > 10)
        url = twd.get_plantuml_url(code)
        self.assertTrue(url.startswith("https://www.plantuml.com/plantuml/svg/"))
        self.assertNotIn("~1", url)

    def test_quill_mermaid_dom_preservation(self):
        quill_html = (
            '<p>Section text</p>'
            '<div class="mermaid-block" contenteditable="false" data-mermaid="graph TB\n   App --> HAL">'
            '  <div class="mermaid-header">'
            '    <span class="mermaid-label">Mermaid</span>'
            '    <span class="mermaid-chip">.. mermaid::</span>'
            '  </div>'
            '  <div class="mermaid-diagram-wrap"><svg><g id="test"></g></svg></div>'
            '  <pre class="mermaid" style="display:none;">graph TB\n   App --> HAL</pre>'
            '</div>'
            '<p>Following text</p>'
        )
        back_rst = twd.html_to_rst(quill_html)
        self.assertIn(".. mermaid::", back_rst)
        self.assertIn("App --> HAL", back_rst)
        self.assertIn("Section text", back_rst)
        self.assertIn("Following text", back_rst)

    def test_quill_mermaid_with_textarea(self):
        quill_html = (
            '<div class="mermaid-block" contenteditable="false" data-mermaid="graph TD\n   A --> B">'
            '  <div class="mermaid-header"></div>'
            '  <textarea class="mermaid-code-input">graph TD\n   A --> B</textarea>'
            '</div>'
        )
        back_rst = twd.html_to_rst(quill_html)
        self.assertIn(".. mermaid::", back_rst)
        self.assertIn("A --> B", back_rst)

    def test_doc_table_block_to_rst(self):
        table_html = (
            '<div class="doc-table-block" contenteditable="false">'
            '  <div class="doc-table-header">'
            '    <input class="doc-table-caption-input" value="Performance SLAs">'
            '  </div>'
            '  <div class="doc-table-scroll">'
            '    <table class="doc-table-grid">'
            '      <thead>'
            '        <tr><th>Metric</th><th>Target</th></tr>'
            '      </thead>'
            '      <tbody>'
            '        <tr><td>Latency</td><td>&lt; 50ms</td></tr>'
            '        <tr><td>Throughput</td><td>10k req/s</td></tr>'
            '      </tbody>'
            '    </table>'
            '  </div>'
            '</div>'
        )
        back_rst = twd.html_to_rst(table_html)
        self.assertIn(".. list-table:: Performance SLAs", back_rst)
        self.assertIn(":header-rows: 1", back_rst)
        self.assertIn("* - Metric", back_rst)
        self.assertIn("  - Target", back_rst)
        self.assertIn("* - Latency", back_rst)
        self.assertIn("  - < 50ms", back_rst)


class TestTeluaWebDocsAPI(unittest.TestCase):
    def setUp(self):
        tw.app.config["TESTING"] = True
        self.client = tw.app.test_client()
        self.test_dir = tempfile.mkdtemp(prefix="telua_web_docs_test_")
        self.orig_root = tw.ROOT
        tw.ROOT = Path(self.test_dir)

        # Create sample docs structure in temp dir
        docs_dir = tw.ROOT / "sphinx" / "templates" / "architecture"
        docs_dir.mkdir(parents=True, exist_ok=True)
        self.sample_rst = docs_dir / "index.rst"
        self.sample_rst.write_text("Test Title\n==========\n\nContent here.\n", encoding="utf-8")
        # Minimal Sphinx config so the staged build in /api/docs/start can run
        (docs_dir / "conf.py").write_text(
            "project = 'Test'\nextensions = []\nmaster_doc = 'index'\n", encoding="utf-8"
        )

    def tearDown(self):
        tw.ROOT = self.orig_root
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_api_docs_files(self):
        res = self.client.get("/api/docs/files")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("ok"))
        self.assertGreaterEqual(len(data.get("files", [])), 1)

    def test_api_docs_file_read(self):
        rel_path = "sphinx/templates/architecture/index.rst"
        res = self.client.get(f"/api/docs/file?name={rel_path}")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("name"), rel_path)
        self.assertIn("Test Title", data.get("rst", ""))
        self.assertIn("Test Title", data.get("html", ""))

    def test_api_docs_file_read_invalid(self):
        res = self.client.get("/api/docs/file?name=../../escape.rst")
        self.assertEqual(res.status_code, 400)
        res2 = self.client.get("/api/docs/file?name=notfound.rst")
        self.assertEqual(res2.status_code, 404)

    def test_api_docs_plantuml_svg(self):
        res = self.client.get("/api/docs/plantuml/svg?code=Alice%20-%3E%20Bob:%20Hello")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, "image/svg+xml")
        self.assertIn("<svg", res.get_data(as_text=True))

    def test_api_docs_convert_endpoint(self):
        # rst2html
        res = self.client.post("/api/docs/convert", json={
            "content": "Sample\n======\n\nText here.",
            "direction": "rst2html",
        })
        self.assertEqual(res.status_code, 200)
        self.assertIn("Sample", res.get_json().get("html", ""))

        # html2rst
        res2 = self.client.post("/api/docs/convert", json={
            "content": "<h1>Sample</h1><p>Text here.</p>",
            "direction": "html2rst",
        })
        self.assertEqual(res2.status_code, 200)
        self.assertIn("Sample\n======", res2.get_json().get("rst", ""))

    def test_api_docs_file_write_html_and_rst(self):
        rel_path = "sphinx/templates/architecture/index.rst"
        # Write via HTML (Quill format)
        res = self.client.post("/api/docs/file", json={
            "name": rel_path,
            "content": "<h1>Updated Title</h1><p>Updated content.</p>",
            "format": "html",
        })
        self.assertEqual(res.status_code, 200)
        saved = self.sample_rst.read_text(encoding="utf-8")
        self.assertIn("Updated Title\n=============", saved)
        self.assertIn("Updated content.", saved)

        # Check backup created
        bak = self.sample_rst.with_suffix(".rst.bak")
        self.assertTrue(bak.is_file())

    def test_api_docs_file_write_new_uploaded_file(self):
        # Save a new uploaded document that didn't exist before
        new_name = "new_section.rst"
        res = self.client.post("/api/docs/file", json={
            "name": new_name,
            "content": "<h1>Uploaded Section</h1><p>From computer.</p>",
            "format": "html",
        })
        self.assertEqual(res.status_code, 200)
        target = tw.ROOT / "docs" / new_name
        self.assertTrue(target.is_file())
        self.assertIn("Uploaded Section", target.read_text(encoding="utf-8"))

    def test_api_docs_custom_directory(self):
        # Create a separate custom docs folder
        custom_docs = tw.ROOT / "my_external_docs"
        custom_docs.mkdir(parents=True, exist_ok=True)
        custom_file = custom_docs / "guide.rst"
        custom_file.write_text("External Guide\n==============\n\nExternal docs content.\n", encoding="utf-8")

        # Scan with custom dir query param
        res = self.client.get(f"/api/docs/files?dir={custom_docs.as_posix()}")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(len(data.get("files", [])), 1)
        self.assertEqual(data["files"][0]["name"], "guide.rst")

        # Read file from custom dir
        res2 = self.client.get(f"/api/docs/file?name=guide.rst&dir={custom_docs.as_posix()}")
        self.assertEqual(res2.status_code, 200)
        self.assertIn("External Guide", res2.get_json().get("rst", ""))

        # Write file to custom dir
        res3 = self.client.post("/api/docs/file", json={
            "name": "guide.rst",
            "dir": custom_docs.as_posix(),
            "content": "<h1>Updated External</h1><p>New content.</p>",
            "format": "html",
        })
        self.assertEqual(res3.status_code, 200)
        self.assertIn("Updated External\n================", custom_file.read_text(encoding="utf-8"))

    def test_detect_docs_project_dir(self):
        root = tw.ROOT
        # Template basic with index.rst
        basic_dir = root / "sphinx" / "templates" / "basic"
        basic_dir.mkdir(parents=True, exist_ok=True)
        (basic_dir / "index.rst").write_text("Basic\n=====\n", encoding="utf-8")
        (basic_dir / "chapter1").mkdir(parents=True, exist_ok=True)
        (basic_dir / "chapter1" / "chapter1_section1.rst").write_text("S1\n==\n", encoding="utf-8")

        d1 = twd.detect_docs_project_dir(current_file="sphinx/templates/basic/chapter1/chapter1_section1.rst", root=root)
        self.assertEqual(d1, basic_dir.resolve())

        # Template architecture (created in setUp)
        d2 = twd.detect_docs_project_dir(current_file="sphinx/templates/architecture/index.rst", root=root)
        self.assertEqual(d2, (root / "sphinx" / "templates" / "architecture").resolve())

        # Custom dir
        custom = Path(self.test_dir) / "my_docs"
        custom.mkdir(parents=True, exist_ok=True)
        d3 = twd.detect_docs_project_dir(custom_dir=str(custom), root=root)
        self.assertEqual(d3, custom.resolve())

    def test_scan_docs_files_excludes_build_staging(self):
        root = Path(self.test_dir)
        docs_dir = root / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        (docs_dir / "valid.rst").write_text("Valid Doc\n=========\n", encoding="utf-8")
        staging_dir = docs_dir / "_build" / ".staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        (staging_dir / "staged.rst").write_text("Staged Doc\n==========\n", encoding="utf-8")

        files, _ = twd.scan_docs_files(root, custom_dir=str(docs_dir))
        file_names = [f["name"] for f in files]
        self.assertIn("valid.rst", file_names)
        self.assertNotIn("staged.rst", file_names)
        self.assertFalse(any("_build" in name or ".staging" in name for name in file_names))

    def test_api_docs_start(self):
        # Test /api/docs/start endpoint
        res = self.client.post("/api/docs/start", json={"port": 8899})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("port"), 8899)
        self.assertIn("http://localhost:8899", data.get("url", ""))
        self.assertIn("target_dir", data)
        self.assertIn("html_dir", data)

        # Nonexistent custom dir returns 404
        bad_res = self.client.post("/api/docs/start", json={"dir": "/path/to/nonexistent/docs", "port": 8899})
        self.assertEqual(bad_res.status_code, 404)

        # Clean up any spawned process
        if tw._DOCS_SERVER_PROC is not None:
            try:
                tw._DOCS_SERVER_PROC.terminate()
                tw._DOCS_SERVER_PROC.wait(timeout=2)
            except Exception:
                pass
            tw._DOCS_SERVER_PROC = None


    def test_api_docs_clean(self):
        # Create a dummy _build directory in architecture template
        arch_dir = tw.ROOT / "sphinx" / "templates" / "architecture"
        build_dir = arch_dir / "_build"
        build_dir.mkdir(parents=True, exist_ok=True)
        (build_dir / "dummy.txt").write_text("cache", encoding="utf-8")

        res = self.client.post("/api/docs/clean", json={"dir": str(arch_dir)})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("ok"))
        self.assertTrue(data.get("was_present"))
        self.assertFalse(build_dir.exists())

    def test_html_to_rst_architecture_format(self):
        # Verify architecture section formatting: section title uses hyphens, subsections use tildes, bullets use -
        sample_html = (
            "<h1>1.1 System Overview</h1>"
            "<p>Intro text with (<strong>Bold Part</strong>) and <code>code_ref</code>.</p>"
            "<h2>Sub Title</h2>"
            "<ul><li><strong>Item 1</strong>: Desc 1</li><li><strong>Item 2</strong>: Desc 2</li></ul>"
            "<ol><li>Step 1</li><li>Step 2</li></ol>"
        )
        rst = twd.html_to_rst(sample_html, file_name="chapter1/chapter1_section1.rst")
        self.assertIn("1.1 System Overview", rst)
        self.assertIn("-" * 90, rst)  # 90 dashes for section title
        self.assertIn("Sub Title\n~~~~~~~~~", rst)  # Tilde underline matching text
        self.assertIn("- **Item 1**: Desc 1", rst)  # Hyphen bullets
        self.assertIn("1. Step 1", rst)  # Numbered lists
        self.assertIn("(**Bold Part**)", rst)  # No extra spacing around brackets/punctuation

    def test_resolve_rst_target_prefix_deduplication(self):
        # When name already starts with custom_dir, it should not double the path prefix
        custom_dir = "sphinx/templates/architecture"
        name = "sphinx/templates/architecture/index.rst"
        target, full = twd.resolve_rst_target(name, tw.ROOT, custom_dir=custom_dir)
        expected = (tw.ROOT / "sphinx" / "templates" / "architecture" / "index.rst").resolve()
        self.assertEqual(target, expected)
        self.assertTrue(target.is_file())

    def test_resolve_rst_target_absolute_and_fallback(self):
        # Existing absolute path should resolve directly
        real_file = (tw.ROOT / "sphinx" / "templates" / "architecture" / "index.rst").resolve()
        target, full = twd.resolve_rst_target(str(real_file), tw.ROOT, custom_dir="sphinx/templates/architecture")
        self.assertEqual(target, real_file)

        # Single relative name in custom dir
        target, full = twd.resolve_rst_target("index.rst", tw.ROOT, custom_dir="sphinx/templates/architecture")
        self.assertEqual(target, real_file)

    def test_api_docs_templates_catalog(self):
        # Populate a sample PlantUML sequence & Mermaid flowchart in architecture template
        sec_file = tw.ROOT / "sphinx" / "templates" / "architecture" / "chapter2_section1.rst"
        sec_file.write_text(
            "Sample Flow\n===========\n\n"
            ".. uml::\n\n"
            "   @startuml\n"
            "   actor User\n"
            "   participant API\n"
            "   User -> API : Request\n"
            "   @enduml\n\n"
            ".. mermaid::\n\n"
            "   flowchart LR\n"
            "       A[Client] --> B[Server]\n",
            encoding="utf-8",
        )
        res = self.client.get("/api/docs/templates?kind=all")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("ok"))
        self.assertTrue(data.get("templates"))
        self.assertTrue(data.get("supported_directives"))
        self.assertIn("plantuml_sequence", data.get("canonical_snippets", {}))
        self.assertIn("plantuml_block", data.get("canonical_snippets", {}))
        self.assertTrue(any(ex.get("directive") == ".. uml::" and ex.get("diagram_kind") == "sequence" for ex in data.get("examples", [])))

        res_uml = self.client.get("/api/docs/templates?kind=uml&template=architecture")
        self.assertEqual(res_uml.status_code, 200)
        uml_data = res_uml.get_json()
        self.assertTrue(all(ex.get("category") == "uml" for ex in uml_data.get("examples", [])))


class TestAgentDocsPathAndTemplates(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "doubled-path scenario uses POSIX absolute paths (lstrip('/'))")
    def test_deduplicate_double_docs_path(self):
        from ai import agent_tools as at

        root = at._repo_root().resolve()
        docs_dir = (root / "docs").resolve()
        expected = (docs_dir / "review" / "cl_12345.rst").resolve()

        prev_dd = getattr(at._CHAT_CTX, "docs_dir", "")
        at._CHAT_CTX.docs_dir = str(docs_dir)
        try:
            # Doubled absolute path: /.../docs/.../docs/review/cl_12345.rst
            p1, err1 = at._resolve_workspace_or_docs_path(
                f"{docs_dir.as_posix()}/{docs_dir.as_posix().lstrip('/')}/review/cl_12345.rst",
                allow_sources=False,
                allow_docs=True,
            )
            self.assertEqual(err1, "")
            self.assertEqual(p1, expected)

            # Relative 'docs/' + missing leading slash: docs/home/.../docs/review/cl_12345.rst
            p2, err2 = at._resolve_workspace_or_docs_path(
                f"docs/{docs_dir.as_posix().lstrip('/')}/review/cl_12345.rst",
                allow_sources=False,
                allow_docs=True,
            )
            self.assertEqual(err2, "")
            self.assertEqual(p2, expected)

            # Missing leading slash only: home/.../docs/review/cl_12345.rst
            p3, err3 = at._resolve_workspace_or_docs_path(
                f"{docs_dir.as_posix().lstrip('/')}/review/cl_12345.rst",
                allow_sources=False,
                allow_docs=True,
            )
            self.assertEqual(err3, "")
            self.assertEqual(p3, expected)
        finally:
            at._CHAT_CTX.docs_dir = prev_dd

    def test_external_active_docs_dir_allowed_for_write(self):
        from ai import agent_tools as at

        with tempfile.TemporaryDirectory() as tmp:
            ext_docs = (Path(tmp) / "docs").resolve()
            ext_docs.mkdir(parents=True, exist_ok=True)
            prev_dd = getattr(at._CHAT_CTX, "docs_dir", "")
            at._CHAT_CTX.docs_dir = str(ext_docs)
            try:
                # Absolute path inside external Active_Docs_Dir
                p1, err1 = at._resolve_workspace_or_docs_path(
                    f"{ext_docs.as_posix()}/review/cl_99.rst",
                    allow_sources=False,
                    allow_docs=True,
                )
                self.assertEqual(err1, "")
                self.assertEqual(p1, (ext_docs / "review" / "cl_99.rst").resolve())

                # Relative .rst path resolves inside external Active_Docs_Dir
                p2, err2 = at._resolve_workspace_or_docs_path(
                    "review/cl_99.rst",
                    allow_sources=False,
                    allow_docs=True,
                )
                self.assertEqual(err2, "")
                self.assertEqual(p2, (ext_docs / "review" / "cl_99.rst").resolve())

                # Redundant 'docs/' prefix stripped when Active_Docs_Dir ends with 'docs'
                p3, err3 = at._resolve_workspace_or_docs_path(
                    "docs/review/cl_99.rst",
                    allow_sources=False,
                    allow_docs=True,
                )
                self.assertEqual(err3, "")
                self.assertEqual(p3, (ext_docs / "review" / "cl_99.rst").resolve())
            finally:
                at._CHAT_CTX.docs_dir = prev_dd

    def test_tool_get_sphinx_templates(self):
        from ai import agent_tools as at

        out = at._tool_get_sphinx_templates({"kind": "uml", "template": "architecture"})
        self.assertIn("Sphinx Templates Catalog", out)
        self.assertIn(".. uml::", out)
        self.assertIn("@startuml", out)
        self.assertIn("plantuml_sequence", out)
        self.assertIn("plantuml_block", out)


class TestDocsHardeningAndFidelity(unittest.TestCase):
    """Tests for DOCS_TAB_DESIGN.md fixes: toctree, code lang, nested lists, blockquote, admonition, save 409/non-UTF-8/port."""

    def test_toctree_survives_rst_html_rst_roundtrip(self):
        rst = (
            "Project Index\n"
            "=============\n\n"
            ".. toctree::\n"
            "   :maxdepth: 2\n"
            "   :caption: Contents:\n\n"
            "   chapter1\n"
            "   chapter2\n"
        )
        html = twd.rst_to_html(rst)
        self.assertIn("toctree-block", html)
        back = twd.html_to_rst(html, file_name="index.rst")
        self.assertIn(".. toctree::", back)
        self.assertIn(":maxdepth: 2", back)
        self.assertIn("chapter1", back)
        self.assertIn("chapter2", back)

    def test_code_block_preserves_language(self):
        html = '<pre class="code java literal-block"><code>int x = 1;</code></pre>'
        rst = twd.html_to_rst(html)
        self.assertIn(".. code-block:: java", rst)
        self.assertIn("    int x = 1;", rst)

        html2 = '<pre><code class="language-cpp">auto v = 42;</code></pre>'
        rst2 = twd.html_to_rst(html2)
        self.assertIn(".. code-block:: cpp", rst2)

    def test_nested_lists_and_blockquote_inline_markup(self):
        html = (
            "<ul>"
            "<li>Parent A<ul><li>Child 1</li><li>Child 2</li></ul></li>"
            "<li>Parent B</li>"
            "</ul>"
            "<blockquote><p>Quoted <strong>bold</strong> and <code>code</code>.</p></blockquote>"
        )
        rst = twd.html_to_rst(html)
        self.assertIn("* Parent A", rst)
        self.assertIn("   - Child 1", rst)
        self.assertIn("   - Child 2", rst)
        self.assertIn("* Parent B", rst)
        self.assertIn("   Quoted **bold** and ``code``.", rst)

    def test_custom_admonition_title_uses_valid_directive(self):
        html = '<div class="admonition note"><p class="admonition-title">Custom Heading</p><p>Body text.</p></div>'
        rst = twd.html_to_rst(html)
        self.assertIn(".. admonition:: Custom Heading", rst)
        self.assertNotIn(":title:", rst)
        self.assertIn("Body text.", rst)

    def test_docs_save_conflict_409_and_non_utf8_readonly_and_bad_port(self):
        tw.app.config["TESTING"] = True
        client = tw.app.test_client()
        orig_root = tw.ROOT
        td = tempfile.mkdtemp(prefix="telua_docs_harden_")
        try:
            tw.ROOT = Path(td)
            docs_dir = tw.ROOT / "docs"
            docs_dir.mkdir(parents=True, exist_ok=True)
            doc = docs_dir / "guide.rst"
            doc.write_text("Guide\n=====\n\nOriginal.\n", encoding="utf-8")

            r_get = client.get("/api/docs/file?name=docs/guide.rst")
            self.assertEqual(r_get.status_code, 200)
            orig_mtime = r_get.get_json()["mtime"]

            # External modification bumps mtime
            doc.write_text("Guide\n=====\n\nChanged externally.\n", encoding="utf-8")
            os.utime(doc, (orig_mtime + 10.0, orig_mtime + 10.0))

            r_conflict = client.post("/api/docs/file", json={
                "name": "docs/guide.rst",
                "content": "Guide\n=====\n\nMy edit.\n",
                "format": "rst",
                "expected_mtime": orig_mtime,
            })
            self.assertEqual(r_conflict.status_code, 409)
            self.assertTrue(r_conflict.get_json().get("conflict"))
            self.assertIn("Changed externally.", doc.read_text(encoding="utf-8"))

            r_force = client.post("/api/docs/file", json={
                "name": "docs/guide.rst",
                "content": "Guide\n=====\n\nForced edit.\n",
                "format": "rst",
                "expected_mtime": orig_mtime,
                "force": True,
            })
            self.assertEqual(r_force.status_code, 200)
            self.assertIn("Forced edit.", doc.read_text(encoding="utf-8"))
            self.assertEqual(list(docs_dir.glob("*.tmp")), [])

            # Non-UTF-8 file opens read-only AND direct POST without force is rejected (409)
            bad = docs_dir / "latin1.rst"
            orig_bytes = b"Caf\xe9\n====\n"
            bad.write_bytes(orig_bytes)
            r_bad = client.get("/api/docs/file?name=docs/latin1.rst")
            self.assertEqual(r_bad.status_code, 200)
            body = r_bad.get_json()
            self.assertTrue(body["non_utf8"])
            self.assertTrue(body["readonly"])

            r_bad_post = client.post("/api/docs/file", json={
                "name": "docs/latin1.rst",
                "content": "Overwritten\n===========\n",
                "format": "rst",
            })
            self.assertEqual(r_bad_post.status_code, 409)
            self.assertTrue(r_bad_post.get_json().get("non_utf8"))
            self.assertEqual(bad.read_bytes(), orig_bytes)

            # Busy port returns 409 instead of ok: True
            import socket
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
                srv.bind(("127.0.0.1", 0))
                srv.listen(1)
                busy_port = srv.getsockname()[1]
                stale_html = docs_dir / "_build" / "html"
                stale_html.mkdir(parents=True, exist_ok=True)
                (stale_html / "index.html").write_text("<h1>OK</h1>", encoding="utf-8")
                from unittest.mock import patch
                with patch.object(twd, "_build_sphinx_docs_py", return_value=(True, 0, "", "", docs_dir, stale_html)):
                    r_busy = client.post("/api/docs/start", json={"dir": docs_dir.as_posix(), "port": busy_port})
                self.assertEqual(r_busy.status_code, 409)
                self.assertFalse(r_busy.get_json().get("ok"))

            # Bad port returns 400 instead of 500
            r_port = client.post("/api/docs/start", json={"port": "not-a-number"})
            self.assertEqual(r_port.status_code, 400)

            # #3: Absolute path outside root/custom_dir is rejected on both GET and POST
            with tempfile.TemporaryDirectory(prefix="telua_outside_") as out_td:
                outside_existing = Path(out_td) / "secret.rst"
                outside_existing.write_text("Secret\n======\n", encoding="utf-8")
                r_out_get = client.get(f"/api/docs/file?name={outside_existing.as_posix()}")
                self.assertEqual(r_out_get.status_code, 400)

                outside_new = Path(out_td) / "nested_new" / "pwn.rst"
                r_out_post = client.post("/api/docs/file", json={
                    "name": outside_new.as_posix(),
                    "content": "Nope\n====\n",
                    "format": "rst",
                })
                self.assertEqual(r_out_post.status_code, 400)
                self.assertFalse(outside_new.parent.exists())

            # #5: Failed Sphinx build returns HTTP 400 even when stale _build/html/index.html exists
            stale_html = docs_dir / "_build" / "html"
            stale_html.mkdir(parents=True, exist_ok=True)
            (stale_html / "index.html").write_text("<h1>Stale</h1>", encoding="utf-8")
            from unittest.mock import patch
            with patch.object(twd, "_build_sphinx_docs_py", return_value=(False, 2, "", "Sphinx syntax error", docs_dir, stale_html)):
                r_fail = client.post("/api/docs/start", json={"dir": docs_dir.as_posix(), "port": 8898})
            self.assertEqual(r_fail.status_code, 400)
            self.assertFalse(r_fail.get_json().get("ok"))
        finally:
            tw.ROOT = orig_root
            shutil.rmtree(td, ignore_errors=True)

    def test_raw_html_neutralized_and_fallback_escaped(self):
        # Allow-list sanitizer must block ALL raw:: html variants, custom roles, event handlers, and dangerous URIs
        rst = (
            "Title\n=====\n\n"
            ".. raw:: html\n\n"
            "   <script>alert(1)</script>\n\n"
            "* .. raw:: html\n\n"
            "     <img src=x onerror=alert(2)>\n\n"
            ".. |x| raw:: html\n\n"
            "   <img src=x onerror=alert(3)>\n\n"
            "|x|\n\n"
            ".. role:: rh(raw)\n"
            "   :format: html\n\n"
            ":rh:`<img src=x onerror=alert(4)>`\n\n"
            ".. raw:: latex html\n\n"
            "   <svg onload=alert(5)>\n\n"
            "`click <javascript:alert(6)>`_\n\n"
            "`data <data:text/html,hello>`_\n"
        )
        out = twd.rst_to_html(rst)
        soup = twd.BeautifulSoup(out, "html.parser")
        self.assertEqual(soup.find_all(["script", "svg", "iframe", "object", "embed"]), [])
        for tag in soup.find_all(True):
            for attr, val in tag.attrs.items():
                self.assertFalse(attr.lower().startswith("on"), f"Event handler leaked on <{tag.name}>: {attr}={val}")
                if attr.lower() in ("href", "src"):
                    sval = str(val).lower()
                    self.assertFalse(sval.startswith(("javascript:", "vbscript:", "data:")), f"Unsafe URI on <{tag.name}>: {sval}")

        # Fallback when publish_parts is None must HTML-escape input
        from unittest.mock import patch
        with patch.object(twd, "publish_parts", None):
            fb = twd.rst_to_html("<img src=x onerror=alert(1)>")
        self.assertNotIn("<img ", fb)
        self.assertIn("&lt;img ", fb)

    def test_toctree_eof_no_trailing_newline_and_sphinx_role_spacing(self):
        # Toctree at EOF with NO trailing newline must keep its last entry
        rst = "Index\n=====\n\n.. toctree::\n   :maxdepth: 2\n\n   chap1\n   chap2"
        html = twd.rst_to_html(rst)
        back = twd.html_to_rst(html, file_name="index.rst")
        self.assertIn("chap1", back)
        self.assertIn("chap2", back)

        # _clean_rst_spacing must preserve space before :ref: and :doc: roles
        self.assertEqual(twd._clean_rst_spacing("See :ref:`my-label` and :doc:`guide`."), "See :ref:`my-label` and :doc:`guide`.")
        self.assertEqual(twd._clean_rst_spacing("Note : something"), "Note: something")

        # Quill registers ToctreeBlockBlot and .toctree-block matcher
        js = (REPO_ROOT / "web" / "static" / "js" / "tab_docs.js").read_text(encoding="utf-8")
        self.assertIn("class ToctreeBlockBlot", js)
        self.assertIn('addMatcher(".toctree-block"', js)


if __name__ == "__main__":
    unittest.main()
