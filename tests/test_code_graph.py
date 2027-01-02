"""Unit tests for per-shard SQLite Code Graph, AI tool, routes, and post-BM25 hook."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from web.ai import agent_tools
from web.ai.db import code_graph as cg


class TestCodeGraphCore(unittest.TestCase):
    def test_python_and_java_aidl_extraction_incremental_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"

            (root / "CarAudioService.java").write_text(
                "package com.android.car.audio;\n"
                "public class CarAudioService extends ICarAudio.Stub {\n"
                "    public void onAudioFocusChange(int focusChange) {\n"
                "        dispatchFocus(focusChange);\n"
                "    }\n"
                "    private void dispatchFocus(int val) {\n"
                "        notifyHal(val);\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "helper.py").write_text(
                "import os\n"
                "class Runner:\n"
                "    def run_step(self):\n"
                "        self.dispatchFocus()\n",
                encoding="utf-8",
            )

            # 1. Initial index
            r1 = cg.index_directory_to_code_graph(root, db_path)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["indexed"], 2)
            self.assertEqual(r1["skipped"], 0)
            self.assertGreater(r1["nodes"], 0)
            self.assertGreater(r1["edges"], 0)

            # 2. Second run skips unchanged files
            r2 = cg.index_directory_to_code_graph(root, db_path)
            self.assertEqual(r2["indexed"], 0)
            self.assertEqual(r2["skipped"], 2)

            # 3. Query callers/callees/impls
            q1 = cg.query_code_graph("dispatchFocus", db_path=db_path, direction="both", depth=2)
            self.assertTrue(q1["ok"])
            caller_names = [c["caller"] for c in q1["callers"]]
            self.assertTrue(any("onAudioFocusChange" in c for c in caller_names))
            self.assertTrue(any("run_step" in c for c in caller_names))
            callee_names = [c["callee"] for c in q1["callees"]]
            self.assertIn("notifyHal", callee_names)

            q_impl = cg.query_code_graph("ICarAudio", db_path=db_path)
            self.assertTrue(any(i["kind"] == "AIDL_IMPL" and i["sub"] == "CarAudioService" for i in q_impl["impls"]))

            # 3b. Partial keyword fallback ("audio" -> CarAudioService / onAudioFocusChange)
            q_fuzzy = cg.query_code_graph("audio", db_path=db_path)
            self.assertTrue(any("Audio" in d["name"] for d in q_fuzzy["definitions"]))

            # 3c. Querying by CLASS name rolls up its member methods' callers & callees across classes
            q_cls = cg.query_code_graph("CarAudioService", db_path=db_path, direction="both", depth=2)
            self.assertIn("notifyHal", [c["callee"] for c in q_cls["callees"]])
            self.assertTrue(any("run_step" in c["caller"] for c in q_cls["callers"]))

            # 4. Delete helper.py -> stale nodes/edges must be removed
            (root / "helper.py").unlink()
            r3 = cg.index_directory_to_code_graph(root, db_path)
            self.assertEqual(r3["deleted"], 1)
            q2 = cg.query_code_graph("dispatchFocus", db_path=db_path, direction="callers")
            self.assertFalse(any("run_step" in c["caller"] for c in q2["callers"]))

    def test_no_fake_edges_from_strings_and_scoped_hop2_callers(self):
        """Regression: `"Skipping duplicate init() call."` must NOT create a CALLS edge to init(),
        and hop-2 callers must NOT fan out to unrelated templates' init() methods."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__shared" / "code_graph.db"

            (root / "TemplateA.java").write_text(
                "public class TemplateA {\n"
                "    public void init() {\n"
                "        AppLogger.d(TAG, \"Already initialized. Skipping duplicate init() call.\");\n"
                "        onCarLifecycleChanged();\n"
                "    }\n"
                "    private void onCarLifecycleChanged() {}\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "UnrelatedTemplate.java").write_text(
                "public class UnrelatedTemplate {\n"
                "    public void boot() { init(); }\n"
                "    public void init() {}\n"
                "}\n",
                encoding="utf-8",
            )
            cg.index_directory_to_code_graph(root, db_path)

            # 1. String literal `"duplicate init()"` must NOT appear as callee `init` from TemplateA.init
            q_init = cg.query_code_graph("TemplateA.init", db_path=db_path, direction="callees", depth=1)
            self.assertNotIn("init", [c["callee"] for c in q_init["callees"]])
            self.assertIn("onCarLifecycleChanged", [c["callee"] for c in q_init["callees"]])

            # 2. Hop-2 callers of onCarLifecycleChanged must NOT include UnrelatedTemplate.boot
            q_lc = cg.query_code_graph("onCarLifecycleChanged", db_path=db_path, direction="callers", depth=3)
            caller_qnames = [c["caller"] for c in q_lc["callers"]]
            self.assertIn("TemplateA.init", caller_qnames)
            self.assertNotIn("UnrelatedTemplate.boot", caller_qnames)

            # 3. Class-level query for TemplateA must NOT include UnrelatedTemplate.boot calling its own init()
            q_cls = cg.query_code_graph("TemplateA", db_path=db_path, direction="callers", depth=3)
            self.assertNotIn("UnrelatedTemplate.boot", [c["caller"] for c in q_cls["callers"]])

    def test_interface_declaration_not_treated_as_call_and_no_false_cross_file_link(self):
        """Regression: `boolean isVhalConnected();` is a declaration (NOT a CALLS edge),
        and UnitTestTemplate calling its own VhalGateway.isVhalConnected() must NOT leak into ServiceA."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__shared" / "code_graph.db"

            (root / "ServiceA.java").write_text(
                "public class ServiceA {\n"
                "    public void start() { isVhalConnected(); }\n"
                "    public boolean isVhalConnected() { return true; }\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "UnitTestTemplate.java").write_text(
                "public class UnitTestTemplate {\n"
                "    interface VhalGateway {\n"
                "        boolean isVhalConnected();\n"
                "    }\n"
                "    public void testFetch() { mGateway.isVhalConnected(); }\n"
                "}\n",
                encoding="utf-8",
            )
            cg.index_directory_to_code_graph(root, db_path)

            # 1. Interface declaration `boolean isVhalConnected();` must NOT appear as a CALLS edge
            q_gw = cg.query_code_graph("UnitTestTemplate.java", db_path=db_path, direction="callees", depth=1)
            for c in q_gw["callees"]:
                self.assertNotEqual(c["line"], 3)

            # 2. Querying ServiceA must NOT pull in UnitTestTemplate.testFetch (different VhalGateway.isVhalConnected)
            # Note: In UnitTestTemplate.java, VhalGateway.isVhalConnected is an interface decl;
            # let's also ensure if UnitTestTemplate has its own method/decl, ServiceA doesn't pull testFetch.
            q_sa = cg.query_code_graph("ServiceA", db_path=db_path, direction="callers", depth=2)
            self.assertNotIn("UnitTestTemplate.testFetch", [c["caller"] for c in q_sa["callers"]])

    def test_real_automotive_full_architecture_template_accuracy(self):
        """When repos/telua_skill is present, verify AutomotiveFullArchitectureTemplate has zero false
        UnitTestTemplate callers and VehicleTelemetryRepository resolves real callees."""
        java_dir = Path(__file__).resolve().parent.parent / "repos" / "telua_skill" / "Java_Android"
        if not (java_dir / "examples" / "AutomotiveFullArchitectureTemplate.java").is_file():
            self.skipTest("repos/telua_skill/Java_Android not present")
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "cg.db"
            cg.index_directory_to_code_graph(java_dir, db_path)
            q = cg.query_code_graph("AutomotiveFullArchitectureTemplate", db_path=db_path, direction="both", depth=3)
            self.assertFalse(
                any("UnitTestTemplate" in c["file"] for c in q["callers"]),
                f"Unexpected UnitTestTemplate callers: {q['callers']}",
            )
            q_repo = cg.query_code_graph("VehicleTelemetryRepository", db_path=db_path, direction="both", depth=2)
            callees = [c["callee"] for c in q_repo["callees"]]
            self.assertTrue(any("getInstance" in x for x in callees))
            self.assertTrue(any("isVhalConnected" in x for x in callees))

            # Querying VehicleServiceLocator must show VehicleTelemetryRepository (USES_TYPE line 153 + calls 159/170)
            q_loc = cg.query_code_graph("VehicleServiceLocator", db_path=db_path, direction="both", depth=2)
            self.assertTrue(
                any(i["kind"] == "USES_TYPE" and i["sub"] == "VehicleTelemetryRepository" for i in q_loc["type_usages"]),
                f"Expected USES_TYPE from VehicleTelemetryRepository, got type_usages={q_loc['type_usages']}",
            )
            self.assertTrue(
                any("VehicleTelemetryRepository" in c["caller"] for c in q_loc["callers"]),
                f"Expected VehicleTelemetryRepository callers, got {q_loc['callers']}",
            )
            # Parameter receiver type resolution in MediaPlaybackStateTemplate (newTrack -> TrackInfo)
            q_mp = cg.query_code_graph("MediaPlaybackStateTemplate.publishNewTrack", db_path=db_path, direction="callees", depth=1)
            mp_callees = [c["callee"] for c in q_mp["callees"]]
            self.assertIn("TrackInfo.getTitle", mp_callees)
            self.assertNotIn("newTrack.getTitle", mp_callees)


class TestCodeGraphToolAndRoutes(unittest.TestCase):
    def test_ai_tool_and_flask_routes(self):
        import web.telua_web as telua_web

        self.assertIn("query_code_graph", agent_tools.TOOL_EXECUTORS)

        with tempfile.TemporaryDirectory() as td:
            base_dir = Path(td)
            src_dir = base_dir / "repo"
            src_dir.mkdir()
            (src_dir / "AudioFocus.java").write_text(
                "public class AudioFocus {\n"
                "    public void requestFocus() { applyGain(); }\n"
                "    public void applyGain() {}\n"
                "}\n",
                encoding="utf-8",
            )
            db_path = base_dir / "shards" / "aosp_aaos__v1" / "code_graph.db"
            cg.index_directory_to_code_graph(src_dir, db_path)

            fake_vdb = MagicMock()
            fake_vdb.base_dir = base_dir

            import ai.db as ai_db_mod
            client = telua_web.app.test_client()
            with patch("web.ai.db.get_vector_db", return_value=fake_vdb), \
                 patch.object(ai_db_mod, "get_vector_db", return_value=fake_vdb):
                # AI Tool direct call
                tool_out = agent_tools.TOOL_EXECUTORS["query_code_graph"]({
                    "symbol": "applyGain",
                    "direction": "callers",
                })
                self.assertIn("requestFocus", tool_out)

                # Web API /query
                r_q = client.get("/api/ai/code-graph/query?symbol=applyGain&direction=callers")
                self.assertEqual(r_q.status_code, 200)
                body = r_q.get_json()
                self.assertTrue(body["ok"])
                self.assertTrue(any("requestFocus" in c["caller"] for c in body["callers"]))

                # Web API /status
                r_st = client.get("/api/ai/code-graph/status")
                self.assertEqual(r_st.status_code, 200)
                st_body = r_st.get_json()
                self.assertEqual(st_body["total_files"], 1)
                self.assertGreater(st_body["total_nodes"], 0)

                # Web API /sync with root_dir (Visual Code workspace sync)
                r_sy = client.post("/api/ai/code-graph/sync", json={"root_dir": str(src_dir)})
                self.assertEqual(r_sy.status_code, 200)
                self.assertTrue(r_sy.get_json()["ok"])

                # Web API /sync with Visual Code root_id ('toolkit')
                with patch("web.telua_web_code._resolve_safe_path", return_value=(src_dir, src_dir, None)):
                    r_tk = client.post("/api/ai/code-graph/sync", json={"root_dir": "toolkit"})
                    self.assertEqual(r_tk.status_code, 200)
                    self.assertTrue(r_tk.get_json()["ok"])

                # Direct sync_code_graph_after_bm25 (exercises real imports: shard_key & get_all_configured_sources)
                fake_vdb._emit_bm25_ui_event = MagicMock()
                with patch(
                    "web.ai.telua_mcp_skill.get_all_configured_sources",
                    return_value=[{"id": "s1", "dir": str(src_dir), "project": "aosp_aaos", "aosp_version": "v1", "enabled": True}],
                ):
                    cg_res = cg.sync_code_graph_after_bm25(vdb=fake_vdb, shard_keys=["aosp_aaos__v1"])
                    self.assertTrue(cg_res["ok"], cg_res)
                    self.assertEqual(len(cg_res["shards"]), 1)
                    self.assertEqual(cg_res["shards"][0]["shard"], "aosp_aaos__v1")
                    emitted = [c.args[0] for c in fake_vdb._emit_bm25_ui_event.call_args_list]
                    self.assertTrue(any("Code Graph syncing" in m for m in emitted))
                    self.assertTrue(any("Code Graph (aosp_aaos__v1) done" in m for m in emitted))

                    # Route POST /api/ai/code-graph/sync without root_dir (runs sync_code_graph_after_bm25)
                    r_all = client.post("/api/ai/code-graph/sync", json={})
                    self.assertEqual(r_all.status_code, 200)
                    self.assertTrue(r_all.get_json()["ok"])

                # Querying returns resolved abs_path when source_id matches configured source
                with patch(
                    "web.ai.telua_mcp_skill.get_all_configured_sources",
                    return_value=[{"id": "s1", "dir": str(src_dir), "project": "aosp_aaos", "aosp_version": "v1", "enabled": True}],
                ):
                    q_abs = cg.query_code_graph("applyGain", base_dir=base_dir, file_hint="AudioFocus.java")
                    self.assertTrue(
                        any(d["abs_path"].endswith("AudioFocus.java") for d in q_abs["definitions"]),
                        f"Expected AudioFocus.java in {q_abs['definitions']}",
                    )

    def test_cpp_kotlin_extraction_and_post_bm25_hook(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"
            (root / "HalClient.cpp").write_text(
                "#include <utils/Log.h>\n"
                "void HalClient::sendSignal(int id) {\n"
                "    writeProperty(id);\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "CarPanel.kt").write_text(
                "class CarPanel : BasePanel() {\n"
                "    fun onBind() {\n"
                "        sendSignal(1)\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            res = cg.index_directory_to_code_graph(root, db_path)
            self.assertTrue(res["ok"])
            self.assertEqual(res["indexed"], 2)
            q = cg.query_code_graph("sendSignal", db_path=db_path, direction="both")
            self.assertTrue(any("HalClient.sendSignal" in d["qname"] for d in q["definitions"]))
            self.assertTrue(any("onBind" in c["caller"] for c in q["callers"]))
            self.assertIn("writeProperty", [c["callee"] for c in q["callees"]])

        # Verify sync_code_graph_after_bm25 resets running flag even on error
        bad_vdb = MagicMock()
        bad_vdb._emit_bm25_ui_event = MagicMock()
        with patch("web.ai.telua_mcp_skill.get_all_configured_sources", side_effect=RuntimeError("boom")):
            err_res = cg.sync_code_graph_after_bm25(vdb=bad_vdb)
            self.assertFalse(err_res["ok"])
            self.assertFalse(cg._GRAPH_SYNC_STATE["running"])
            emitted = [c.args[0] for c in bad_vdb._emit_bm25_ui_event.call_args_list]
            self.assertTrue(any("Code Graph error" in m for m in emitted))

        # Verify per-file parse crash is logged and does NOT abort indexing remaining files
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            (root / "Bad.java").write_text("public class Bad {}\n", encoding="utf-8")
            (root / "Good.java").write_text("public class Good { public void ok() {} }\n", encoding="utf-8")
            db_path = Path(td) / "cg.db"
            orig_extract = cg.extract_file_graph

            def _boom_on_bad(rel_p, txt):
                if "Bad.java" in rel_p:
                    raise ValueError("simulated parser crash")
                return orig_extract(rel_p, txt)

            with patch.object(cg, "extract_file_graph", side_effect=_boom_on_bad):
                res = cg.index_directory_to_code_graph(root, db_path)
                self.assertTrue(res["ok"])
                self.assertEqual(res["indexed"], 1)
                q = cg.query_code_graph("Good", db_path=db_path)
                self.assertTrue(any(d["name"] == "Good" for d in q["definitions"]))

    def test_shared_shard_two_sources_do_not_wipe_each_other(self):
        """Regression: 2nd docs-only source in same shard must NOT delete 1st source's Code Graph."""
        with tempfile.TemporaryDirectory() as td:
            base_dir = Path(td)
            code_src = base_dir / "code_src"
            docs_src = base_dir / "docs_src"
            code_src.mkdir()
            docs_src.mkdir()
            (code_src / "Service.java").write_text(
                "public class Service {\n"
                "    public void start() { init(); }\n"
                "    private void init() {}\n"
                "}\n",
                encoding="utf-8",
            )
            (docs_src / "README.md").write_text("# Docs only\n", encoding="utf-8")

            fake_vdb = MagicMock()
            fake_vdb.base_dir = base_dir
            with patch(
                "web.ai.telua_mcp_skill.get_all_configured_sources",
                return_value=[
                    {"id": "src_code", "dir": str(code_src), "project": "aosp_aaos", "aosp_version": "", "enabled": True},
                    {"id": "src_docs", "dir": str(docs_src), "project": "aosp_aaos", "aosp_version": "", "enabled": True},
                ],
            ):
                res = cg.sync_code_graph_after_bm25(vdb=fake_vdb, shard_keys=["aosp_aaos__shared"])
                self.assertTrue(res["ok"])
                st = cg.get_code_graph_status(base_dir=base_dir)
                self.assertEqual(st["total_files"], 1)
                self.assertGreater(st["total_nodes"], 0)
                self.assertGreater(st["total_edges"], 0)

    def test_mcp_server_exposes_and_executes_query_code_graph(self):
        from web.ai import telua_vectordb_mcp as mcp_srv

        list_resp = mcp_srv.handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertIn("query_code_graph", tool_names)

        with tempfile.TemporaryDirectory() as td:
            base_dir = Path(td)
            src_dir = base_dir / "src"
            src_dir.mkdir()
            (src_dir / "CarAudio.java").write_text(
                "public class CarAudio {\n"
                "    public void setFocus() { applyFocus(); }\n"
                "    private void applyFocus() {}\n"
                "}\n",
                encoding="utf-8",
            )
            cg.index_directory_to_code_graph(src_dir, base_dir / "shards" / "aosp_aaos__v1" / "code_graph.db")
            fake_vdb = MagicMock()
            fake_vdb.base_dir = base_dir

            import ai.db as ai_db_mod
            with patch("web.ai.db.get_vector_db", return_value=fake_vdb), \
                 patch.object(ai_db_mod, "get_vector_db", return_value=fake_vdb):
                call_resp = mcp_srv.handle_mcp_request({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "query_code_graph", "arguments": {"symbol": "applyFocus", "direction": "callers"}},
                })
                txt = call_resp["result"]["content"][0]["text"]
                self.assertIn("setFocus", txt)


class TestCodeGraphScannerOverloads(unittest.TestCase):
    def test_java_kotlin_cpp_overloads_and_multiline_signatures(self):
        """Overloaded methods in Java/Kotlin/C++ get real end_line spans so calls attach to the exact overload."""
        import sqlite3

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"

            # Java: 2 overloads of setVolume + multi-line signature + multi-line block comment
            (root / "AudioCtrl.java").write_text(
                "public class AudioCtrl {\n"
                "    /* fakeCallInsideComment(); */\n"
                "    public void setVolume(\n"
                "            int groupId,\n"
                "            int level) {\n"
                "        applyGroupVolume(groupId, level);\n"
                "    }\n"
                "    public void setVolume(int level) {\n"
                "        applyMasterVolume(level);\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            # Kotlin: 2 overloads of publish
            (root / "MediaBus.kt").write_text(
                "class MediaBus {\n"
                "    fun publish(title: String) {\n"
                "        emitTitleOnly(title)\n"
                "    }\n"
                "    fun publish(title: String, artist: String) {\n"
                "        emitFullTrack(title, artist)\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            # C++: 2 overloads of AudioHal::write
            (root / "AudioHal.cpp").write_text(
                "#include <audio.h>\n"
                "void AudioHal::write(int ch) {\n"
                "    writeSingle(ch);\n"
                "}\n"
                "void AudioHal::write(int ch, int gain) {\n"
                "    writeWithGain(ch, gain);\n"
                "}\n",
                encoding="utf-8",
            )

            res = cg.index_directory_to_code_graph(root, db_path)
            self.assertTrue(res["ok"])
            self.assertEqual(res["indexed"], 3)

            conn = sqlite3.connect(str(db_path))
            try:
                # 1. Java: applyGroupVolume must belong to the 2-arg overload (line 3..7), NOT the 1-arg overload
                row_g = conn.execute(
                    "SELECT n.sig, n.line, n.end_line FROM edges e JOIN nodes n ON e.src_id = n.id "
                    "WHERE e.dst_name = 'applyGroupVolume'"
                ).fetchone()
                self.assertIsNotNone(row_g)
                self.assertIn("groupId", row_g[0])
                self.assertGreater(row_g[2], row_g[1])

                row_m = conn.execute(
                    "SELECT n.sig, n.line, n.end_line FROM edges e JOIN nodes n ON e.src_id = n.id "
                    "WHERE e.dst_name = 'applyMasterVolume'"
                ).fetchone()
                self.assertIsNotNone(row_m)
                self.assertNotIn("groupId", row_m[0])
                self.assertGreater(row_m[2], row_m[1])

                # Commented call must NOT exist
                fake = conn.execute(
                    "SELECT COUNT(*) FROM edges WHERE dst_name = 'fakeCallInsideComment'"
                ).fetchone()[0]
                self.assertEqual(fake, 0)

                # 2. Kotlin: emitTitleOnly belongs to 1-arg publish, emitFullTrack to 2-arg publish
                kt1 = conn.execute(
                    "SELECT n.sig FROM edges e JOIN nodes n ON e.src_id = n.id WHERE e.dst_name = 'emitTitleOnly'"
                ).fetchone()
                kt2 = conn.execute(
                    "SELECT n.sig FROM edges e JOIN nodes n ON e.src_id = n.id WHERE e.dst_name = 'emitFullTrack'"
                ).fetchone()
                self.assertIsNotNone(kt1)
                self.assertIsNotNone(kt2)
                self.assertNotIn("artist", kt1[0])
                self.assertIn("artist", kt2[0])

                # 3. C++: writeSingle belongs to 1-arg AudioHal::write, writeWithGain to 2-arg AudioHal::write
                cpp1 = conn.execute(
                    "SELECT n.sig FROM edges e JOIN nodes n ON e.src_id = n.id WHERE e.dst_name = 'writeSingle'"
                ).fetchone()
                cpp2 = conn.execute(
                    "SELECT n.sig FROM edges e JOIN nodes n ON e.src_id = n.id WHERE e.dst_name = 'writeWithGain'"
                ).fetchone()
                self.assertIsNotNone(cpp1)
                self.assertIsNotNone(cpp2)
                self.assertNotIn("gain", cpp1[0])
                self.assertIn("gain", cpp2[0])
            finally:
                conn.close()

    def test_qualified_lookup_isolates_class_and_file_hint_filters(self):
        """Querying `A.init` must NOT return `B.init` (definitions, callers, or callees), and `file_hint` must filter."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"

            (root / "A.java").write_text(
                "public class A {\n"
                "    public void bootA() { init(); }\n"
                "    public void init() { helperA(); }\n"
                "    private void helperA() {}\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "B.java").write_text(
                "public class B {\n"
                "    public void bootB() { init(); }\n"
                "    public void init() { helperB(); }\n"
                "    private void helperB() {}\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "Main.java").write_text(
                "public class Main {\n"
                "    void startAll(A a, B b) {\n"
                "        a.init();\n"
                "        b.init();\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )

            cg.index_directory_to_code_graph(root, db_path)

            # 1. Qualified lookup `A.init`: only A.init definition, only A.bootA & Main.startAll (via A.init), only helperA
            qa = cg.query_code_graph("A.init", db_path=db_path, direction="both", depth=1)
            def_qnames = [d["qname"] for d in qa["definitions"]]
            self.assertEqual(def_qnames, ["A.init"])

            caller_qnames = [c["caller"] for c in qa["callers"]]
            self.assertIn("A.bootA", caller_qnames)
            self.assertIn("Main.startAll", caller_qnames)
            self.assertNotIn("B.bootB", caller_qnames)

            callee_names = [c["callee"] for c in qa["callees"]]
            self.assertIn("helperA", callee_names)
            self.assertNotIn("helperB", callee_names)

            # 2. Unqualified `init` with `file_hint="B.java"` returns only B.init
            qb = cg.query_code_graph("init", db_path=db_path, file_hint="B.java", direction="both", depth=1)
            self.assertEqual([d["qname"] for d in qb["definitions"]], ["B.init"])
            self.assertIn("helperB", [c["callee"] for c in qb["callees"]])
            self.assertNotIn("helperA", [c["callee"] for c in qb["callees"]])

            # 3. Hop-2 callees from `M.go -> A.init` must include `helperA` and NEVER `B.init -> helperB`
            (root / "M.java").write_text(
                "public class M {\n"
                "    void go(A a) {\n"
                "        a.init();\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            cg.index_directory_to_code_graph(root, db_path)
            qm = cg.query_code_graph("M.go", db_path=db_path, direction="callees", depth=2)
            m_callees = [(c["caller"], c["callee"]) for c in qm["callees"]]
            self.assertIn(("A.init", "helperA"), m_callees)
            self.assertNotIn(("B.init", "helperB"), m_callees)

    def test_corrupt_shard_surfaces_warning_in_markdown_output(self):
        """A corrupt/locked shard must appear in `warnings` AND `markdown` (never look like empty results)."""
        with tempfile.TemporaryDirectory() as td:
            bad_db = Path(td) / "shards" / "aosp_aaos__broken" / "code_graph.db"
            bad_db.parent.mkdir(parents=True, exist_ok=True)
            bad_db.write_bytes(b"not a valid sqlite database")

            res = cg.query_code_graph("CarAudioService", base_dir=Path(td))
            self.assertTrue(res["ok"])
            self.assertTrue(res["warnings"])
            self.assertIn("Warnings", res["markdown"])
            self.assertIn("aosp_aaos__broken", res["markdown"])
            self.assertNotIn("No matching symbols or edges found", res["markdown"])

    def test_code_graph_sync_root_dir_is_queryable_not_ws_skipped(self):
        """POST /api/ai/code-graph/sync with root_dir must write to a queryable shard (not skipped ws__*)."""
        from flask import Flask
        from web.ai import telua_web_ai

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ws_dir = base / "my_module"
            ws_dir.mkdir()
            (ws_dir / "DemoSvc.java").write_text(
                "public class DemoSvc { public void pingDemo() {} }\n", encoding="utf-8"
            )
            fake_vdb = MagicMock()
            fake_vdb.base_dir = base

            app = Flask(__name__)
            app.register_blueprint(telua_web_ai.ai_bp)
            client = app.test_client()

            with patch("web.ai.db.get_vector_db", return_value=fake_vdb), \
                 patch("web.ai.telua_mcp_skill.get_all_configured_sources", return_value=[]):
                resp = client.post("/api/ai/code-graph/sync", json={"root_dir": str(ws_dir)})
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                self.assertTrue(body["ok"])
                self.assertFalse(body["shard"].startswith("ws__"))

                q = cg.query_code_graph("pingDemo", base_dir=base)
                self.assertTrue(any(d["name"] == "pingDemo" for d in q["definitions"]))

    def test_chained_and_multiline_call_line_numbers(self):
        """Chained calls, multi-line ifs, Kotlin expr functions, Python chains & duplicate calls report exact lines."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "src"
            root.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"

            # 1. Java builder chain + multi-line if + same method called twice on different lines + break after var
            (root / "Chain.java").write_text(
                "class Chain {\n"                         # L1
                "    private Builder mBuilder;\n"         # L2
                "    void run() {\n"                      # L3
                "        mBuilder.setName(\"x\")\n"       # L4
                "            .setAge(3)\n"                # L5
                "            .build();\n"                 # L6
                "        if (checkFirst()\n"              # L7
                "                && checkSecond()) {\n"   # L8
                "            mBuilder\n"                  # L9
                "                .commit();\n"            # L10
                "        }\n"                             # L11
                "        combine(\n"                      # L12
                "            fetchVal(1),\n"              # L13
                "            fetchVal(2)\n"               # L14
                "        );\n"                            # L15
                "    }\n"                                 # L16
                "}\n",                                    # L17
                encoding="utf-8",
            )
            # 2. Kotlin multi-line expression-body function
            (root / "KtChain.kt").write_text(
                "class KtChain {\n"                       # L1
                "    fun make() =\n"                      # L2
                "        stepOne()\n"                     # L3
                "            .stepTwo()\n"                # L4
                "}\n",                                    # L5
                encoding="utf-8",
            )
            # 3. Python chained call
            (root / "py_chain.py").write_text(
                "def go(obj):\n"                          # L1
                "    return (\n"                          # L2
                "        obj.pyFirst()\n"                 # L3
                "        .pySecond()\n"                   # L4
                "    )\n",                                # L5
                encoding="utf-8",
            )

            res = cg.index_directory_to_code_graph(root, db_path)
            self.assertTrue(res["ok"])

            q_java = cg.query_code_graph("Chain.run", db_path=db_path, direction="callees", depth=1)
            by_callee = {}
            for c in q_java["callees"]:
                by_callee.setdefault(c["callee"], []).append(c["line"])
            self.assertEqual(by_callee.get("Builder.setName"), [4])
            self.assertEqual(by_callee.get("setAge"), [5])
            self.assertEqual(by_callee.get("build"), [6])
            self.assertEqual(by_callee.get("checkFirst"), [7])
            self.assertEqual(by_callee.get("checkSecond"), [8])
            # Receiver type preserved even across newline break `mBuilder\n.commit()`!
            self.assertEqual(by_callee.get("Builder.commit"), [10])
            # Same method called twice on lines 13 & 14 -> BOTH lines reported (not collapsed into 1!)
            self.assertEqual(sorted(by_callee.get("fetchVal", [])), [13, 14])

            q_kt = cg.query_code_graph("KtChain.make", db_path=db_path, direction="callees", depth=1)
            kt_lines = {c["callee"]: c["line"] for c in q_kt["callees"]}
            self.assertEqual(kt_lines.get("stepOne"), 3)
            self.assertEqual(kt_lines.get("stepTwo"), 4)

            q_py = cg.query_code_graph("py_chain.go", db_path=db_path, direction="callees", depth=1)
            py_lines = {c["callee"]: c["line"] for c in q_py["callees"]}
            self.assertEqual(py_lines.get("obj.pyFirst"), 3)
            self.assertEqual(py_lines.get("pySecond"), 4)

    def test_subfolder_index_preserves_sibling_files_and_root_relative_paths(self):
        """Indexing a subfolder of a configured source must NOT delete A.java/B.java and must keep sub/C.java path."""
        from flask import Flask
        from web.ai import telua_web_ai

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src_root = base / "repo_src"
            sub_dir = src_root / "sub"
            sub_dir.mkdir(parents=True)
            (src_root / "A.java").write_text("public class A { public void runA() {} }\n", encoding="utf-8")
            (src_root / "B.java").write_text("public class B { public void runB() {} }\n", encoding="utf-8")
            (sub_dir / "C.java").write_text("public class C { public void runC() {} }\n", encoding="utf-8")
            (sub_dir / "D.java").write_text("public class D { public void runD() {} }\n", encoding="utf-8")

            fake_sources = [{"id": "src_demo", "dir": str(src_root), "project": "aosp_aaos", "aosp_version": "shared"}]
            fake_vdb = MagicMock()
            fake_vdb.base_dir = base

            app = Flask(__name__)
            app.register_blueprint(telua_web_ai.ai_bp)
            client = app.test_client()

            with patch("web.ai.db.get_vector_db", return_value=fake_vdb), \
                 patch("web.ai.telua_mcp_skill.get_all_configured_sources", return_value=fake_sources):
                # 1. Index full source (4 files)
                r1 = client.post("/api/ai/code-graph/sync", json={"root_dir": str(src_root)})
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.get_json()["files"], 4)

                # 2. Delete sub/D.java and update sub/C.java, then index ONLY subfolder `sub`
                (sub_dir / "D.java").unlink()
                (sub_dir / "C.java").write_text("public class C { public void runC2() {} }\n", encoding="utf-8")

                r2 = client.post("/api/ai/code-graph/sync", json={"root_dir": str(sub_dir)})
                self.assertEqual(r2.status_code, 200)
                b2 = r2.get_json()
                self.assertTrue(b2["ok"])
                self.assertEqual(b2["deleted"], 1)  # only sub/D.java deleted
                self.assertEqual(b2["files"], 3)    # A.java, B.java, sub/C.java all remain

                # 3. Verify A.java & B.java still exist, sub/C.java has root-relative path & new method, D.java gone
                qa = cg.query_code_graph("runA", base_dir=base)
                qb = cg.query_code_graph("runB", base_dir=base)
                qc = cg.query_code_graph("runC2", base_dir=base)
                qd = cg.query_code_graph("runD", base_dir=base)
                self.assertTrue(any(d["file"] == "A.java" for d in qa["definitions"]))
                self.assertTrue(any(d["file"] == "B.java" for d in qb["definitions"]))
                self.assertTrue(any(d["file"] == "sub/C.java" for d in qc["definitions"]))
                self.assertEqual(qd["definitions"], [])

                # 4. Folder name with `_` (`my_app`) must NOT delete sibling `my-app/Dash.java` (SQL LIKE `_` wildcard bug)
                my_dash = src_root / "my-app"
                my_under = src_root / "my_app"
                my_dash.mkdir()
                my_under.mkdir()
                (my_dash / "Dash.java").write_text("public class Dash { void runDash() {} }\n", encoding="utf-8")
                (my_under / "Under.java").write_text("public class Under { void runUnder() {} }\n", encoding="utf-8")

                client.post("/api/ai/code-graph/sync", json={"root_dir": str(src_root)})
                r_under = client.post("/api/ai/code-graph/sync", json={"root_dir": str(my_under)})
                self.assertEqual(r_under.status_code, 200)
                self.assertEqual(r_under.get_json()["deleted"], 0)
                q_dash = cg.query_code_graph("runDash", base_dir=base)
                self.assertTrue(any(d["file"] == "my-app/Dash.java" for d in q_dash["definitions"]))

    def test_callers_query_uses_sqlite_index_no_full_scan(self):
        """Callers SQL must use idx_edges_dst_short / idx_edges_dst instead of scanning edges."""
        import sqlite3

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            (src / "Svc.java").write_text(
                "public class Svc { void a() { b(); } void b() {} }\n", encoding="utf-8"
            )
            dbp = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"
            cg.index_directory_to_code_graph(src, dbp)

            conn = sqlite3.connect(str(dbp))
            try:
                plan_rows = conn.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT e.dst_name FROM edges e "
                    "WHERE e.kind = 'CALLS' AND ("
                    "  e.dst_short = ? OR e.dst_name = ? OR (e.dst_name >= ? AND e.dst_name < ?)"
                    ") LIMIT 35",
                    ("b", "Svc.b", "Svc.b.", "Svc.b/"),
                ).fetchall()
                plan_txt = "\n".join(str(r) for r in plan_rows)
                self.assertIn("USING INDEX", plan_txt)
                self.assertNotIn("SCAN e", plan_txt)
                self.assertNotIn("SCAN edges", plan_txt)
            finally:
                conn.close()

    def test_lookup_code_graph_for_location_and_search_enrichment(self):
        """Location lookup distinguishes Callers vs Possible callers, handles multi-method chunks, docs, and corrupt DB."""
        from web.ai.tools import knowledge as ktools

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            src.mkdir()
            (src / "CarAudioService.java").write_text(
                "public class CarAudioService {\n"          # L1
                "    public void requestFocus() {\n"        # L2
                "        evaluateFocus();\n"                # L3
                "    }\n"                                   # L4
                "    public void abandonFocus() {\n"        # L5
                "        clearFocus();\n"                   # L6
                "    }\n"                                   # L7
                "}\n",                                      # L8
                encoding="utf-8",
            )
            (src / "CarAudioManager.java").write_text(
                "public class CarAudioManager {\n"
                "    void ask(CarAudioService svc) {\n"
                "        svc.requestFocus();\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "FocusTest.java").write_text(
                "public class FocusTest {\n"
                "    void run() {\n"
                "        requestFocus();\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )

            dbp = base / "shards" / "aosp_aaos__a15" / "code_graph.db"
            cg.index_directory_to_code_graph(src, dbp, source_id="s1")

            # 1. Chunk spanning BOTH methods (L2..L7)
            loc = cg.lookup_code_graph_for_location(
                "CarAudioService.java", 2, 7, source_id="s1", shard="aosp_aaos__a15", base_dir=base
            )
            self.assertTrue(loc["ok"])
            self.assertEqual(len(loc["methods"]), 2)
            m_req, m_ab = loc["methods"]
            self.assertEqual(m_req["qname"], "CarAudioService.requestFocus")
            self.assertTrue(any(c["caller"] == "CarAudioManager.ask" for c in m_req["callers"]))
            self.assertTrue(any(c["caller"] == "FocusTest.run" for c in m_req["possible_callers"]))
            self.assertIn("evaluateFocus", m_req["callees"])
            self.assertIn("Callers: CarAudioManager.ask", loc["text"])
            self.assertIn("Possible callers: FocusTest.run", loc["text"])
            # abandonFocus has no callers -> says "none found in graph" (not "unused")
            self.assertIn("Callers: none found in graph", loc["text"])

            # 2. Document (.md) is skipped immediately
            doc_res = cg.lookup_code_graph_for_location("README.md", 1, 50, base_dir=base)
            self.assertTrue(doc_res.get("skipped"))
            self.assertEqual(doc_res["text"], "")

            # 3. Corrupt DB fails gracefully without raising
            bad_db = base / "shards" / "aosp_aaos__bad" / "code_graph.db"
            bad_db.parent.mkdir(parents=True, exist_ok=True)
            bad_db.write_bytes(b"corrupt")
            bad_res = cg.lookup_code_graph_for_location("CarAudioService.java", 2, 4, db_path=bad_db)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["text"], "")

            # 4. _tool_query_code_graph inherits default project & aosp_version from _CHAT_CTX
            fake_ctx = MagicMock()
            fake_ctx.project = "aosp_aaos"
            fake_ctx.aosp_version = "a15"
            fake_at = MagicMock()
            fake_at._CHAT_CTX = fake_ctx
            fake_at._clean_filter_val = lambda v: str(v or "").strip()
            with patch.object(ktools, "_tools_facade", return_value=fake_at), \
                 patch("web.ai.db.code_graph.query_code_graph", return_value={"ok": True, "markdown": "ok"}) as mock_qcg:
                ktools._tool_query_code_graph({"symbol": "requestFocus"})
                _, kw = mock_qcg.call_args
                self.assertEqual(kw["project"], "aosp_aaos")
                self.assertEqual(kw["aosp_version"], "a15")

            # 5. Updating Code Graph clears search_knowledge TTL cache so stale callers never linger
            (src / "CarAudioService.java").write_text(
                "public class CarAudioService { public void requestFocus() { newCallee(); } }\n",
                encoding="utf-8",
            )
            with patch("web.ai.agent_tools.invalidate_search_knowledge_cache") as mock_inv:
                cg.index_directory_to_code_graph(src, dbp, source_id="s1")
                mock_inv.assert_called_once()

            # 6. Read-only connect helper must NEVER create an empty DB file if missing
            from web.ai.db.code_graph_query import _connect_ro
            missing_db = base / "shards" / "vanished__a15" / "code_graph.db"
            missing_db.parent.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(Exception):
                _connect_ro(missing_db, timeout=1.0)
            self.assertFalse(missing_db.exists())

            # 7. Parse-error file gets a `files` row so unchanged broken file is skipped on next sync
            bad_src = base / "bad_parse"
            bad_src.mkdir()
            (bad_src / "Broken.java").write_text("class Broken {}\n", encoding="utf-8")
            bad_parse_db = base / "shards" / "aosp_aaos__bp" / "code_graph.db"
            calls = []

            def _always_boom(rel, txt):
                calls.append(rel)
                raise ValueError("boom")

            with patch.object(cg, "extract_file_graph", side_effect=_always_boom):
                cg.index_directory_to_code_graph(bad_src, bad_parse_db, source_id="bp1")
                cg.index_directory_to_code_graph(bad_src, bad_parse_db, source_id="bp1")
            # Parsed only ONCE; second sync skipped it because mtime/size matched the recorded row
            self.assertEqual(len(calls), 1)

    def test_sync_reports_failures_and_queues_concurrent_shard_request(self):
        """sync_code_graph_after_bm25 must report failed/truncated counts and run queued shards before clearing running."""
        import threading
        from web.ai.db import code_graph_sync as cgs

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            s1 = base / "s1"
            s2 = base / "s2"
            s1.mkdir()
            s2.mkdir()
            (s1 / "A.java").write_text("class A {}\n", encoding="utf-8")
            (s2 / "B.java").write_text("class B {}\n", encoding="utf-8")

            sources = [
                {"id": "src1", "dir": str(s1), "project": "aosp_aaos", "aosp_version": "a14", "enabled": True},
                {"id": "src2", "dir": str(s2), "project": "aosp_aaos", "aosp_version": "a15", "enabled": True},
            ]
            fake_vdb = MagicMock()
            fake_vdb.base_dir = base

            in_first = threading.Event()
            allow_first_done = threading.Event()
            indexed_sids = []

            def fake_index(root_dir, db_path, source_id="", **kw):
                indexed_sids.append(source_id)
                if source_id == "src1":
                    in_first.set()
                    allow_first_done.wait(timeout=3.0)
                    return {"ok": False, "error": "disk err", "indexed": 0, "skipped": 0, "deleted": 0, "truncated": True, "nodes": 0, "edges": 0, "elapsed_ms": 1}
                return {"ok": True, "indexed": 1, "skipped": 0, "deleted": 0, "truncated": False, "nodes": 2, "edges": 1, "elapsed_ms": 1}

            res_holder = {}
            with patch("web.ai.telua_mcp_skill.get_all_configured_sources", return_value=sources), \
                 patch.object(cgs, "index_directory_to_code_graph", side_effect=fake_index):
                t = threading.Thread(
                    target=lambda: res_holder.setdefault(
                        "r1", cgs.sync_code_graph_after_bm25(vdb=fake_vdb, shard_keys=["aosp_aaos__a14"])
                    )
                )
                t.start()
                self.assertTrue(in_first.wait(timeout=3.0))
                # Second sync arrives while first is running -> must be queued, not dropped!
                r2 = cgs.sync_code_graph_after_bm25(vdb=fake_vdb, shard_keys=["aosp_aaos__a15"])
                self.assertTrue(r2.get("queued"))
                allow_first_done.set()
                t.join(timeout=5.0)

            r1 = res_holder["r1"]
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["failed"], 1)
            self.assertEqual(r1["truncated"], 1)
            # Both src1 (initial pass) and src2 (queued follow-up pass) ran!
            self.assertEqual(indexed_sids, ["src1", "src2"])

    def test_annotated_field_after_use_and_multiclass_scoping_no_false_callers(self):
        """Regression: annotated fields declared after use, sibling classes with same field name,
        Outer.Inner & nested generics, and Kotlin `val` fields must NOT produce false callers.
        """
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            db_path = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"

            (src / "Listeners.java").write_text(
                "interface VolumeListener {\n"
                "    void onChange();\n"
                "}\n"
                "interface PowerListener {\n"
                "    void onChange();\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "ScreenAndPanel.java").write_text(
                "class Screen {\n"
                "    void onKey() {\n"
                "        mListener.onChange();\n"
                "        mInner.onChange();\n"
                "    }\n"
                "    private @Nullable PowerListener mListener;\n"
                "    private Outer.PowerInner mInner;\n"
                "    private Map<String, List<PowerListener>> mMap;\n"
                "}\n"
                "class VolumePanel {\n"
                "    void adjust() {\n"
                "        mListener.onChange();\n"
                "    }\n"
                "    private @Nullable VolumeListener mListener;\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "KtScreen.kt").write_text(
                "class KtScreen {\n"
                "    fun onKtKey() {\n"
                "        mListener.onChange()\n"
                "    }\n"
                "    private val mListener: PowerListener? = null\n"
                "}\n",
                encoding="utf-8",
            )

            res = cg.index_directory_to_code_graph(src, db_path, source_id="s_false_callers")
            self.assertTrue(res["ok"], res)

            q_vol = cg.query_code_graph("VolumeListener.onChange", db_path=db_path, direction="callers", depth=1)
            self.assertTrue(q_vol["ok"])
            vol_callers = {c["caller"] for c in q_vol["callers"]}
            self.assertIn("VolumePanel.adjust", vol_callers)
            self.assertNotIn("Screen.onKey", vol_callers)
            self.assertNotIn("KtScreen.onKtKey", vol_callers)

            q_pwr = cg.query_code_graph("PowerListener.onChange", db_path=db_path, direction="callers", depth=1)
            self.assertTrue(q_pwr["ok"])
            pwr_callers = {c["caller"] for c in q_pwr["callers"]}
            self.assertIn("Screen.onKey", pwr_callers)
            self.assertIn("KtScreen.onKtKey", pwr_callers)
            self.assertNotIn("VolumePanel.adjust", pwr_callers)

    def test_inherited_field_cross_file_same_named_packages_and_chained_calls(self):
        """Cover BugReport edge cases:
        1) Inherited field declared in parent class in another file (`protected AuditService mAudit;`).
        2) Same-named classes in two different packages (`com/a/FocusManager.java` vs `com/b/FocusManager.java`).
        3) Chained return-type call (`getHelper().apply()`).
        """
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            (src / "com" / "a").mkdir(parents=True)
            (src / "com" / "b").mkdir(parents=True)
            db_path = Path(td) / "shards" / "aosp_aaos__v1" / "code_graph.db"

            # 1. Cross-file inherited field: BaseCtrl declares mAudit, SubCtrl calls mAudit.record()
            (src / "AuditService.java").write_text(
                "public class AuditService {\n"
                "    public void record(String event) {}\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "BaseCtrl.java").write_text(
                "public abstract class BaseCtrl {\n"
                "    protected AuditService mAudit;\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "SubCtrl.java").write_text(
                "public class SubCtrl extends BaseCtrl {\n"
                "    public void handleRequest() {\n"
                "        mAudit.record(\"req\");\n"
                "        getHelper().apply();\n"
                "    }\n"
                "    private PolicyHelper getHelper() { return null; }\n"
                "}\n"
                "class PolicyHelper {\n"
                "    void apply() {}\n"
                "}\n",
                encoding="utf-8",
            )

            # 2. Same-named class in two different packages
            (src / "com" / "a" / "FocusManager.java").write_text(
                "package com.a;\n"
                "public class FocusManager {\n"
                "    public void requestFocus() {}\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "com" / "b" / "FocusManager.java").write_text(
                "package com.b;\n"
                "public class FocusManager {\n"
                "    public void requestFocus() {}\n"
                "}\n",
                encoding="utf-8",
            )

            res = cg.index_directory_to_code_graph(src, db_path, source_id="s_edge_cases")
            self.assertTrue(res["ok"], res)

            # Inherited field call: AuditService.record finds SubCtrl.handleRequest
            q_aud = cg.query_code_graph("AuditService.record", db_path=db_path, direction="callers", depth=1)
            self.assertTrue(q_aud["ok"])
            aud_callers = {c["caller"] for c in q_aud["callers"]}
            self.assertIn("SubCtrl.handleRequest", aud_callers)
            # BaseCtrl -> AuditService USES_TYPE & SubCtrl -> BaseCtrl EXTENDS are recorded
            q_sub = cg.query_code_graph("SubCtrl", db_path=db_path, depth=2)
            self.assertTrue(any(i["kind"] == "EXTENDS" and i["base"] == "BaseCtrl" for i in q_sub["impls"]))

            # Chained return-type call `getHelper().apply()` captures both calls on line 4
            sub_callees = {(c["callee"], c["line"]) for c in q_sub["callees"]}
            self.assertIn(("getHelper", 4), sub_callees)
            self.assertIn(("apply", 4), sub_callees)

            # Same-named classes in 2 packages disambiguated by file_hint
            q_a = cg.query_code_graph("FocusManager", db_path=db_path, file_hint="com/a/FocusManager.java")
            q_b = cg.query_code_graph("FocusManager", db_path=db_path, file_hint="com/b/FocusManager.java")
            files_a = {d["file"] for d in q_a["definitions"]}
            files_b = {d["file"] for d in q_b["definitions"]}
            self.assertEqual(files_a, {"com/a/FocusManager.java"})
            self.assertEqual(files_b, {"com/b/FocusManager.java"})


if __name__ == "__main__":
    unittest.main()
