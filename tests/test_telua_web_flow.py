"""Unit tests for Tab Flow (Spec-Kit) backend: config, CRUD, workflow stages,
templates, deterministic Markdown->RST export, AI tools, and Flask routes.
"""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

from web.ai import telua_web_flow as flow_mod


class _FlowTestBase(unittest.TestCase):
    """Isolate Spec-Kit storage in a temporary directory for every test."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._td.name)
        self.speckit_dir = self.tmp_root / "speckit"
        self.speckit_dir.mkdir(parents=True, exist_ok=True)
        self.docs_dir = self.tmp_root / "docs"
        self.docs_dir.mkdir(parents=True, exist_ok=True)

        self._orig_ctx = dict(flow_mod._ACTIVE_CONTEXT)
        flow_mod._ACTIVE_CONTEXT["slug"] = ""
        flow_mod._ACTIVE_CONTEXT["stage"] = "specify"

        # Patch _speckit_dir across the facade (and any split submodules when present)
        self._patchers = [
            patch.object(flow_mod, "_speckit_dir", return_value=self.speckit_dir),
            patch.object(flow_mod, "_repo_root", return_value=self.tmp_root),
        ]
        for sub_name in (
            "web.ai.flow.storage",
            "web.ai.flow.templates",
            "web.ai.flow.rst_export",
            "web.ai.flow.runner",
            "web.ai.flow.tools",
        ):
            try:
                import importlib
                sub = importlib.import_module(sub_name)
                if hasattr(sub, "_speckit_dir"):
                    self._patchers.append(patch.object(sub, "_speckit_dir", return_value=self.speckit_dir))
                if hasattr(sub, "_repo_root"):
                    self._patchers.append(patch.object(sub, "_repo_root", return_value=self.tmp_root))
            except ImportError:
                pass

        for p in self._patchers:
            p.start()

        self.app = Flask(__name__)
        self.app.register_blueprint(flow_mod.flow_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        flow_mod._ACTIVE_CONTEXT.clear()
        flow_mod._ACTIVE_CONTEXT.update(self._orig_ctx)
        self._td.cleanup()


class TestFlowConfigAndConstitution(_FlowTestBase):
    def test_config_defaults_and_sanitization(self):
        cfg = flow_mod.get_flow_config()
        self.assertEqual(cfg["docs_export_subdir"], "specs")
        self.assertFalse(cfg["upstream_cloned"])

        saved = flow_mod.save_flow_config({
            "auto_sync_days": 999,
            "docs_export_subdir": "../bad..path/my_specs/",
            "auto_inject_to_ai": False,
        })
        self.assertEqual(saved["auto_sync_days"], 365)
        self.assertNotIn("..", saved["docs_export_subdir"])
        self.assertFalse(saved["auto_inject_to_ai"])

        # Flask route round-trip
        r = self.client.get("/api/flow/config")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["config"]["auto_inject_to_ai"])

    def test_constitution_default_and_footer_stamp_idempotent(self):
        default_txt = flow_mod.get_constitution()
        self.assertIn("Project Engineering Constitution", default_txt)

        s1 = flow_mod.save_constitution("# Custom Rules\n- Rule 1")
        self.assertEqual(s1.count("*Last updated:"), 1)

        s2 = flow_mod.save_constitution(s1 + "\n- Rule 2")
        self.assertEqual(s2.count("*Last updated:"), 1)
        self.assertIn("Rule 2", s2)

        r = self.client.post("/api/flow/constitution", json={"content": "# Via API"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("# Via API", r.get_json()["content"])


class TestFlowFeatureCrudAndStages(_FlowTestBase):
    def test_create_list_filter_pin_archive_delete(self):
        # Empty title rejected
        feat_bad, err = flow_mod.create_feature({"title": ""})
        self.assertIsNone(feat_bad)
        self.assertTrue(err)

        f1, err1 = flow_mod.create_feature({
            "source_type": "custom",
            "title": "Audio Focus Retry",
            "project": "aosp_aaos",
            "aosp_version": "a16",
            "brief": "Add exponential backoff for audio focus.",
        })
        self.assertEqual(err1, "")
        slug1 = f1["meta"]["slug"]
        self.assertEqual(f1["meta"]["stage_states"]["specify"], "draft")

        # Duplicate title gets _2 suffix
        f2, err2 = flow_mod.create_feature({
            "source_type": "custom",
            "title": "Audio Focus Retry",
            "project": "other_proj",
        })
        self.assertEqual(err2, "")
        slug2 = f2["meta"]["slug"]
        self.assertNotEqual(slug1, slug2)
        self.assertTrue(slug2.endswith("_2"))

        # Pin f2 -> appears before f1
        upd, uerr = flow_mod.update_feature_meta_flags(slug2, pinned=True)
        self.assertEqual(uerr, "")
        self.assertTrue(upd["meta"]["pinned"])

        feats, counts, projects = flow_mod.list_features(status_filter="active")
        self.assertEqual(counts["total"], 2)
        self.assertEqual(counts["pinned"], 1)
        self.assertEqual(feats[0]["slug"], slug2)
        self.assertIn("aosp_aaos", projects)

        # Full-text search in spec body
        q_feats, _, _ = flow_mod.list_features(query="exponential backoff")
        self.assertEqual([x["slug"] for x in q_feats], [slug1])

        # Archive auto-unpins
        arch, aerr = flow_mod.update_feature_meta_flags(slug2, archived=True)
        self.assertEqual(aerr, "")
        self.assertTrue(arch["meta"]["archived"])
        self.assertFalse(arch["meta"]["pinned"])

        # Delete
        ok, derr = flow_mod.delete_feature(slug1)
        self.assertTrue(ok, derr)
        self.assertIsNone(flow_mod.get_feature(slug1)[0])

    def test_reserved_and_traversal_slugs_rejected(self):
        for bad in ("", "..", "../etc", "upstream", "templates"):
            fdir, err = flow_mod._safe_feature_dir(bad)
            self.assertIsNone(fdir, f"Expected None for slug={bad!r}")
            self.assertTrue(err)

    def test_outdated_detection_tasks_toggle_reject_and_reopen(self):
        feat, _ = flow_mod.create_feature({"title": "Spec Outdated Test", "brief": "Initial brief"})
        slug = feat["meta"]["slug"]

        # Save plan & tasks -> hashes match current spec
        f_plan, err = flow_mod.save_feature_artifact(slug, "plan", content="# Plan v1", stage_state="approved")
        self.assertEqual(err, "")
        self.assertFalse(f_plan["meta"]["outdated"]["plan"])

        tasks_md = "# Tasks\n- [ ] T1: Create API\n- [ ] T2: Add unit tests\n"
        f_tasks, err = flow_mod.save_feature_artifact(slug, "tasks", content=tasks_md, stage_state="approved")
        self.assertEqual(err, "")
        self.assertEqual(f_tasks["meta"]["tasks_total"], 2)
        self.assertEqual(f_tasks["meta"]["tasks_done"], 0)

        # Toggle task #0 done
        f_tog, err = flow_mod.toggle_task_checkbox(slug, 0, done=True)
        self.assertEqual(err, "")
        self.assertEqual(f_tog["meta"]["tasks_done"], 1)
        self.assertIn("- [x] T1: Create API", f_tog["artifacts"]["tasks"])

        # Out-of-range task index returns error
        _, bad_err = flow_mod.toggle_task_checkbox(slug, 99, done=True)
        self.assertTrue(bad_err)

        # Modify spec -> plan & tasks become outdated!
        f_spec, _ = flow_mod.save_feature_artifact(slug, "spec", content="# Spec v2 changed", stage_state="draft")
        self.assertTrue(f_spec["meta"]["outdated"]["plan"])
        self.assertTrue(f_spec["meta"]["outdated"]["tasks"])

        # Reject stage 'plan' -> rolls back to 'specify' with reason
        f_rej, prev_st, rerr = flow_mod.reject_feature_stage(slug, "plan", reason="Need clearer AC")
        self.assertEqual(rerr, "")
        self.assertEqual(prev_st, "specify")
        self.assertEqual(f_rej["meta"]["stage_states"]["specify"], "draft")
        self.assertEqual(f_rej["meta"]["last_reject"]["reason"], "Need clearer AC")

        # Rejecting step 1 ('constitution') fails
        _, _, c_err = flow_mod.reject_feature_stage(slug, "constitution")
        self.assertTrue(c_err)

        # Reopen final stage
        flow_mod.save_feature_artifact(slug, "verify", content="# OK", stage_state="done", stage_name="report")
        f_reopen, oerr = flow_mod.reopen_feature_final_stage(slug)
        self.assertEqual(oerr, "")
        self.assertEqual(f_reopen["meta"]["stage_states"]["report"], "draft")

    def test_flask_feature_routes_smoke(self):
        r_create = self.client.post("/api/flow/features", json={"title": "Route Feature", "brief": "Hello"})
        self.assertEqual(r_create.status_code, 200)
        slug = r_create.get_json()["feature"]["meta"]["slug"]

        r_get = self.client.get(f"/api/flow/features/{slug}")
        self.assertEqual(r_get.status_code, 200)

        r_art = self.client.post(
            f"/api/flow/features/{slug}/artifact",
            json={"artifact": "tasks", "content": "- [ ] Item 1\n", "stage_state": "draft"},
        )
        self.assertEqual(r_art.status_code, 200)

        r_tog = self.client.post(f"/api/flow/features/{slug}/tasks/toggle", json={"index": 0, "done": True})
        self.assertEqual(r_tog.status_code, 200)
        self.assertEqual(r_tog.get_json()["feature"]["meta"]["tasks_done"], 1)

        r_del = self.client.delete(f"/api/flow/features/{slug}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(self.client.get(f"/api/flow/features/{slug}").status_code, 404)


class TestFlowTemplatesAndRstExport(_FlowTestBase):
    def test_templates_priority_custom_upstream_default(self):
        # Built-in default
        t_def = flow_mod.get_effective_stage_template("specify")
        self.assertEqual(t_def["stage"], "spec")
        self.assertFalse(t_def["is_custom"])
        self.assertIn("Built-in", t_def["source"])

        # Upstream template overrides built-in
        up_tpl = self.speckit_dir / "upstream" / "templates" / "spec_template.md"
        up_tpl.parent.mkdir(parents=True, exist_ok=True)
        up_tpl.write_text("# Upstream Spec Template\n", encoding="utf-8")
        t_up = flow_mod.get_effective_stage_template("spec")
        self.assertIn("Upstream", t_up["source"])
        self.assertIn("Upstream Spec Template", t_up["content"])

        # Custom overlay overrides upstream
        t_cust, err = flow_mod.save_stage_template("spec", "# Custom Spec Template\n")
        self.assertEqual(err, "")
        self.assertTrue(t_cust["is_custom"])
        self.assertIn("Custom Spec Template", t_cust["content"])

        # Reset falls back to upstream
        t_rst, rerr = flow_mod.reset_stage_template("spec")
        self.assertEqual(rerr, "")
        self.assertFalse(t_rst["is_custom"])
        self.assertIn("Upstream", t_rst["source"])

        # Empty template rejected
        _, bad = flow_mod.save_stage_template("plan", "   ")
        self.assertTrue(bad)

    def test_markdown_to_rst_and_mermaid_sanitization(self):
        md = (
            "# Title\n\n"
            "See [Docs](https://example.com) and `foo()`.\n\n"
            "```mermaid\n"
            "flowchart LR\n"
            "    A[Service (Binder)] -->|call() & wait| B[HAL]\n"
            "```\n\n"
            "| Col1 | Col2 |\n"
            "|---|---|\n"
            "| A | `B` |\n\n"
            "- [x] Done task\n"
            "- [ ] Todo task\n"
        )
        rst = flow_mod._markdown_to_rst_body(md)
        self.assertIn("`Docs <https://example.com>`_", rst)
        self.assertIn("``foo()``", rst)
        self.assertIn(".. mermaid::", rst)
        self.assertIn('A["Service (Binder)"]', rst)
        self.assertIn('|"call() & wait"|', rst)
        self.assertIn(".. list-table::", rst)
        self.assertIn("- ✅ Done task", rst)
        self.assertIn("- ☐ Todo task", rst)

    def test_export_feature_to_rst_and_toctree_linking(self):
        (self.docs_dir / "index.rst").write_text(
            "Main Docs\n=========\n\n.. toctree::\n   :maxdepth: 2\n\n   intro\n",
            encoding="utf-8",
        )
        feat, _ = flow_mod.create_feature({"title": "Export Test Feature", "brief": "Export body"})
        slug = feat["meta"]["slug"]
        flow_mod.save_feature_artifact(slug, "plan", content="# Architecture\n\n```python\nx = 1\n```\n")

        res, err = flow_mod.export_feature_to_rst(slug, docs_dir=str(self.docs_dir))
        self.assertEqual(err, "")
        rst_file = Path(res["rst_path"])
        self.assertTrue(rst_file.is_file())
        rst_txt = rst_file.read_text(encoding="utf-8")
        self.assertIn("Export Test Feature", rst_txt)
        self.assertIn(".. code-block:: python", rst_txt)

        # Both specs/index.rst and root index.rst updated without duplicates on second export
        specs_idx = (self.docs_dir / "specs" / "index.rst").read_text(encoding="utf-8")
        self.assertIn(slug, specs_idx)
        root_idx = (self.docs_dir / "index.rst").read_text(encoding="utf-8")
        self.assertIn("specs/index", root_idx)

        flow_mod.export_feature_to_rst(slug, docs_dir=str(self.docs_dir))
        self.assertEqual((self.docs_dir / "specs" / "index.rst").read_text(encoding="utf-8").count(slug), 1)


class TestFlowAiToolsAndRunner(_FlowTestBase):
    def test_ai_tools_read_write_append_and_check_task(self):
        feat, _ = flow_mod.create_feature({"title": "AI Tool Test", "brief": "Tool brief"})
        slug = feat["meta"]["slug"]

        # Read context
        ctx = flow_mod._tool_speckit_read_context({"slug": slug, "stage": "plan"})
        self.assertIn(slug, ctx)
        self.assertIn("Tool brief", ctx)
        self.assertIn("Active Design/Stage Template", ctx)

        # Missing content -> [ERROR]
        self.assertIn("[ERROR]", flow_mod._tool_speckit_write_artifact({"slug": slug, "stage": "plan"}))

        # Write + Append
        w1 = flow_mod._tool_speckit_write_artifact({"slug": slug, "stage": "plan", "content": "# Part 1"})
        self.assertIn("[SUCCESS]", w1)
        w2 = flow_mod._tool_speckit_write_artifact({"slug": slug, "stage": "plan", "content": "## Part 2", "append": True})
        self.assertIn("[SUCCESS]", w2)
        loaded, _ = flow_mod.get_feature(slug)
        self.assertIn("# Part 1", loaded["artifacts"]["plan"])
        self.assertIn("## Part 2", loaded["artifacts"]["plan"])

        # Tasks write & check
        flow_mod._tool_speckit_write_artifact({"slug": slug, "stage": "tasks", "content": "- [ ] Task A\n- [ ] Task B\n"})
        chk = flow_mod._tool_speckit_check_task({"slug": slug, "task_index": 1, "done": True})
        self.assertIn("[SUCCESS]", chk)
        self.assertIn("1/2 done", chk)

    def test_verification_runner_and_sync_validation(self):
        feat, _ = flow_mod.create_feature({"title": "Verify Runner Test"})
        slug = feat["meta"]["slug"]

        # Invalid action
        ok_bad, _, err_bad = flow_mod.run_feature_verification_cmd(slug, "invalid_cmd")
        self.assertFalse(ok_bad)
        self.assertTrue(err_bad)

        # Mocked successful Popen
        fake_proc = MagicMock()
        fake_proc.pid = 99999
        fake_proc.stdout = io.StringIO("BUILD SUCCESSFUL\n")
        fake_proc.poll.return_value = 0
        fake_proc.returncode = 0

        with patch("subprocess.Popen", return_value=fake_proc):
            ok, res, err = flow_mod.run_feature_verification_cmd(slug, "test")
        self.assertTrue(ok, err)
        self.assertTrue(res["passed"])
        self.assertIn("BUILD SUCCESSFUL", res["output"])
        loaded, _ = flow_mod.get_feature(slug)
        self.assertEqual(loaded["meta"]["stage_states"]["verify"], "done")

        # Stop when idle returns False
        stopped, _ = flow_mod.stop_active_verification_cmd()
        self.assertFalse(stopped)

        # Sync rejects bad URL scheme
        flow_mod.save_flow_config({"upstream_url": "file:///etc/passwd"})
        s_ok, _, s_err = flow_mod.sync_upstream_speckit()
        self.assertFalse(s_ok)
        self.assertIn("Invalid upstream_url", s_err)


class TestFlowBugFixRegressions(_FlowTestBase):
    """Regression tests for H1-H4 and M1-M5 fixes."""

    def test_save_artifact_mtime_conflict_returns_409(self):
        import os
        feat, _ = flow_mod.create_feature({"title": "Conflict Guard Test", "brief": "Initial"})
        slug = feat["meta"]["slug"]

        f1, err = flow_mod.save_feature_artifact(slug, "plan", content="# Plan v1")
        self.assertEqual(err, "")
        stale_mtime = f1["meta"]["artifact_mtimes"]["plan"]
        self.assertGreater(stale_mtime, 0.0)

        # Simulate AI Agent updating plan.md with a newer mtime on disk
        plan_path = self.speckit_dir / slug / "plan.md"
        flow_mod.save_feature_artifact(slug, "plan", content="# Plan v2 by AI Agent")
        os.utime(plan_path, (stale_mtime + 5.0, stale_mtime + 5.0))

        # Stale editor save must return HTTP 409 conflict and NOT overwrite AI Agent's file
        r_conflict = self.client.post(
            f"/api/flow/features/{slug}/artifact",
            json={"artifact": "plan", "content": "# Stale overwrite", "expected_mtime": stale_mtime},
        )
        self.assertEqual(r_conflict.status_code, 409)
        self.assertTrue(r_conflict.get_json().get("conflict"))
        self.assertIn("Plan v2 by AI Agent", plan_path.read_text(encoding="utf-8"))

        # Force save (no expected_mtime) succeeds with HTTP 200
        r_force = self.client.post(
            f"/api/flow/features/{slug}/artifact",
            json={"artifact": "plan", "content": "# Forced save"},
        )
        self.assertEqual(r_force.status_code, 200)
        self.assertIn("Forced save", plan_path.read_text(encoding="utf-8"))

    def test_export_rst_confines_docs_dir_and_does_not_mark_done_early(self):
        feat, _ = flow_mod.create_feature({"title": "Export Guard Test", "brief": "Body"})
        slug = feat["meta"]["slug"]

        # 1. Outside docs directory must be rejected
        outside = self.tmp_root / "outside_dir"
        outside.mkdir(parents=True, exist_ok=True)
        res_bad, err_bad = flow_mod.export_feature_to_rst(slug, docs_dir=str(outside))
        self.assertIsNone(res_bad)
        self.assertIn("outside allowed docs roots", err_bad)

        # 2. Exporting from Plan stage (verify still idle) must NOT prematurely mark Step 07 report='done'
        res_ok, err_ok = flow_mod.export_feature_to_rst(slug, docs_dir=str(self.docs_dir), mark_report_done=False)
        self.assertEqual(err_ok, "")
        self.assertTrue(Path(res_ok["rst_path"]).is_file())
        loaded, _ = flow_mod.get_feature(slug)
        self.assertNotEqual(loaded["meta"]["stage_states"].get("report"), "done")

        # 3. Exporting explicitly from Step 07 (mark_report_done=True) marks report='done'
        res_done, err_done = flow_mod.export_feature_to_rst(slug, docs_dir=str(self.docs_dir), mark_report_done=True)
        self.assertEqual(err_done, "")
        loaded2, _ = flow_mod.get_feature(slug)
        self.assertEqual(loaded2["meta"]["stage_states"].get("report"), "done")

    def test_sync_upstream_sets_non_interactive_env_and_blocks_concurrent_sync(self):
        from web.ai.flow import storage as flow_storage

        # 1. Concurrent sync blocked by _SYNC_LOCK
        self.assertTrue(flow_storage._SYNC_LOCK.acquire(blocking=False))
        try:
            ok, _, err = flow_mod.sync_upstream_speckit()
            self.assertFalse(ok)
            self.assertIn("already in progress", err)
        finally:
            flow_storage._SYNC_LOCK.release()

        # 2. GIT_TERMINAL_PROMPT=0 passed to subprocess.run
        captured_env = {}
        fake_res = MagicMock(returncode=0, stdout="", stderr="")

        def _fake_run(*args, **kwargs):
            captured_env.update(kwargs.get("env") or {})
            return fake_res

        with patch("subprocess.run", side_effect=_fake_run):
            ok2, _, err2 = flow_mod.sync_upstream_speckit()
        self.assertTrue(ok2, err2)
        self.assertEqual(captured_env.get("GIT_TERMINAL_PROMPT"), "0")

    def test_frontend_flow_contracts_for_dirty_tables_and_conflict(self):
        repo_root = Path(__file__).resolve().parents[1]
        flow_js = (repo_root / "web" / "static" / "js" / "tab_flow.js").read_text(encoding="utf-8")
        app_js = (repo_root / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")

        for token in (
            "function flowHasUnsavedChanges()",
            "function _flowMarkdownToHtml(",
            "expected_mtime",
            "CONFLICT:",
            "_flowRetryBySlug",
            "mark_report_done",
            "_flowPreviewRenderSeq",
        ):
            self.assertIn(token, flow_js, f"Missing '{token}' in tab_flow.js")
        self.assertIn("flowHasUnsavedChanges()", app_js)

    def test_mcp_exposes_speckit_tools_artifact_paths_and_code_graph_mermaid(self):
        from web.ai.flow.tools import _tool_speckit_list_features
        from web.ai import telua_vectordb_mcp as mcp_mod

        feat, _ = flow_mod.create_feature({"title": "MCP Handoff Feature", "brief": "External AI handoff"})
        slug = feat["meta"]["slug"]

        # speckit_list_features & speckit_read_context expose exact on-disk paths
        listed = _tool_speckit_list_features({})
        self.assertIn(slug, listed)
        self.assertIn("dir:", listed)
        ctx = flow_mod._tool_speckit_read_context({"slug": slug, "stage": "plan"})
        self.assertIn("Artifact Paths:", ctx)
        self.assertIn(f"{slug}/plan.md", ctx)
        self.assertIn(f"{slug}/tasks.md", ctx)

        # MCP tool list exposes speckit_* tools & query_code_graph.mermaid_kind
        with patch.object(mcp_mod, "_is_read_only_mode", return_value=False):
            tools = mcp_mod._get_tool_definitions()
        names = {t["name"]: t for t in tools}
        for req in ("speckit_list_features", "speckit_read_context", "speckit_write_artifact", "speckit_check_task"):
            self.assertIn(req, names)
        self.assertIn("mermaid_kind", names["query_code_graph"]["inputSchema"]["properties"])

        # Read-only mode hides write tools
        with patch.object(mcp_mod, "_is_read_only_mode", return_value=True):
            ro_names = {t["name"] for t in mcp_mod._get_tool_definitions()}
        self.assertIn("speckit_list_features", ro_names)
        self.assertIn("speckit_read_context", ro_names)
        self.assertNotIn("speckit_write_artifact", ro_names)
        self.assertNotIn("speckit_check_task", ro_names)


if __name__ == "__main__":
    unittest.main()
