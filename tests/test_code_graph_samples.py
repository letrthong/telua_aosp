"""Unit tests verifying Code Graph indexing and queries against tests/code Java & C++ fixtures."""

import tempfile
import unittest
from pathlib import Path

from web.ai.db import code_graph as cg


SAMPLES_DIR = Path(__file__).resolve().parent / "code"


class TestCodeGraphSamples(unittest.TestCase):
    """End-to-end Code Graph verification using real Java & C++ sample files in tests/code."""

    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls._td.name) / "shards" / "aosp_aaos__samples" / "code_graph.db"
        cls.index_res = cg.index_directory_to_code_graph(
            SAMPLES_DIR,
            cls.db_path,
            source_id="tests_code_samples",
        )

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def test_index_all_sample_files_cleanly(self):
        code_exts = (".java", ".kt", ".kts", ".aidl", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".py", ".js", ".ts", ".mjs")
        expected_files = sum(
            1 for p in SAMPLES_DIR.rglob("*")
            if p.is_file() and p.suffix.lower() in code_exts
        )
        self.assertGreaterEqual(expected_files, 23)
        self.assertTrue(self.index_res["ok"])
        self.assertEqual(self.index_res["indexed"], expected_files)
        self.assertEqual(self.index_res["skipped"], 0)
        self.assertEqual(self.index_res.get("scan_errors", []), [])
        self.assertGreater(self.index_res["nodes"], 100)
        self.assertGreater(self.index_res["edges"], 90)

        # Incremental re-index must skip all unchanged files
        res2 = cg.index_directory_to_code_graph(
            SAMPLES_DIR,
            self.db_path,
            source_id="tests_code_samples",
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["indexed"], 0)
        self.assertEqual(res2["skipped"], expected_files)

    def test_java_aidl_stub_and_interface_inheritance(self):
        q_aidl = cg.query_code_graph("ICarVolumeCallback", db_path=self.db_path)
        self.assertTrue(q_aidl["ok"])
        self.assertTrue(
            any(
                i["kind"] == "AIDL_IMPL" and i["sub"] == "CarVolumeService"
                for i in q_aidl["impls"]
            ),
            f"Expected AIDL_IMPL CarVolumeService -> ICarVolumeCallback, got {q_aidl['impls']}",
        )

        q_iface = cg.query_code_graph("AudioZoneListener", db_path=self.db_path)
        self.assertTrue(q_iface["ok"])
        self.assertTrue(
            any(
                i["kind"] == "IMPLEMENTS" and i["sub"] == "CarVolumeService"
                for i in q_iface["impls"]
            ),
            f"Expected IMPLEMENTS CarVolumeService -> AudioZoneListener, got {q_iface['impls']}",
        )

    def test_java_chained_builder_exact_line_numbers(self):
        q = cg.query_code_graph(
            "CarVolumeService.setGroupVolume",
            db_path=self.db_path,
            direction="callees",
            depth=1,
        )
        self.assertTrue(q["ok"])
        callees_by_name = {c["callee"]: c["line"] for c in q["callees"]}

        # Lines in CarVolumeService.java:
        # 33: mPolicyEngine.newBuilder()
        # 34:     .setZoneId(zoneId)
        # 35:     .setGroupId(groupId)
        # 36:     .setTargetGain(clamped)
        # 37:     .build();
        for name in ("newBuilder", "setZoneId", "setGroupId", "setTargetGain", "build"):
            matching = [c for c in q["callees"] if c["callee"].endswith(name)]
            self.assertTrue(matching, f"Missing chained callee {name} in {q['callees']}")

        def _line_of(suffix: str) -> int:
            for c in q["callees"]:
                if c["callee"].endswith(suffix):
                    return c["line"]
            self.fail(f"Callee ending with {suffix} not found in {callees_by_name}")

        l_new = _line_of("newBuilder")
        l_zone = _line_of("setZoneId")
        l_group = _line_of("setGroupId")
        l_gain = _line_of("setTargetGain")
        l_build = _line_of("build")
        self.assertEqual([l_zone, l_group, l_gain, l_build], [l_new + 1, l_new + 2, l_new + 3, l_new + 4])

    def test_java_cross_file_callers_and_location_lookup(self):
        q = cg.query_code_graph(
            "CarVolumeService.setGroupVolume",
            db_path=self.db_path,
            direction="callers",
            depth=1,
        )
        self.assertTrue(q["ok"])
        callers = {c["caller"] for c in q["callers"]}
        self.assertTrue(
            any("CarAudioFocusController.requestTransientDuck" in c for c in callers),
            f"Expected CarAudioFocusController.requestTransientDuck in {callers}",
        )
        self.assertTrue(
            any("CarAudioFocusController.abandonFocus" in c for c in callers),
            f"Expected CarAudioFocusController.abandonFocus in {callers}",
        )

        # Location lookup (Search <-> Code Graph enrichment)
        loc = cg.lookup_code_graph_for_location(
            "java/CarVolumeService.java",
            25,
            45,
            source_id="tests_code_samples",
            db_path=self.db_path,
        )
        self.assertTrue(loc.get("ok"), f"Location lookup failed: {loc}")
        methods = loc.get("methods") or []
        self.assertTrue(methods, "Expected non-empty location lookup for CarVolumeService.java:25-45")
        sym_names = [item.get("qname") or item.get("name", "") for item in methods]
        self.assertTrue(any("setGroupVolume" in s for s in sym_names), f"Got symbols: {sym_names}")
        has_focus_caller = any(
            any("CarAudioFocusController" in c.get("caller", "") for c in (item.get("callers") or []))
            or any("CarAudioFocusController" in c.get("caller", "") for c in (item.get("possible_callers") or []))
            for item in methods
        )
        self.assertTrue(has_focus_caller, f"Expected CarAudioFocusController caller in {methods}")

    def test_cpp_cross_file_calls_and_overloads(self):
        q_hal = cg.query_code_graph(
            "VehicleAudioHal",
            db_path=self.db_path,
            direction="both",
            depth=1,
        )
        self.assertTrue(q_hal["ok"])
        def_files = {d["file"] for d in q_hal["definitions"]}
        self.assertTrue(
            any(f.endswith("VehicleAudioHal.h") for f in def_files),
            f"Expected VehicleAudioHal.h in {def_files}",
        )

        callee_names = {c["callee"] for c in q_hal["callees"]}
        for expected in ("isConnected", "connect", "readZoneState", "writeAudioGain", "clampGain"):
            self.assertTrue(
                any(name.endswith(expected) for name in callee_names),
                f"Expected C++ callee '{expected}' in {callee_names}",
            )

        # Query VhalPropertyClient.writeAudioGain callers -> VehicleAudioHal.applyGain & setMuted
        q_vhal = cg.query_code_graph(
            "VhalPropertyClient.writeAudioGain",
            db_path=self.db_path,
            direction="callers",
            depth=1,
        )
        self.assertTrue(q_vhal["ok"])
        vhal_callers = {c["caller"] for c in q_vhal["callers"]}
        self.assertTrue(
            any("VehicleAudioHal" in c and "applyGain" in c for c in vhal_callers),
            f"Expected VehicleAudioHal.applyGain caller in {vhal_callers}",
        )
        self.assertTrue(
            any("VehicleAudioHal" in c and "setMuted" in c for c in vhal_callers),
            f"Expected VehicleAudioHal.setMuted caller in {vhal_callers}",
        )

        # Query VhalPropertyClient class with .cpp file_hint -> must still return .h/.cpp members & USES_TYPE
        q_vhal_cls = cg.query_code_graph(
            "VhalPropertyClient",
            db_path=self.db_path,
            file_hint="cpp/VhalPropertyClient.cpp",
            direction="both",
            depth=2,
        )
        self.assertTrue(q_vhal_cls["ok"])
        member_names = {m["name"] for m in q_vhal_cls.get("members", [])}
        for expected in ("connect", "writeAudioGain", "readZoneState", "isConnected"):
            self.assertIn(expected, member_names, f"Expected member '{expected}' in {member_names}")
        type_pairs = {(t["sub"], t["base"]) for t in q_vhal_cls.get("type_usages", [])}
        self.assertIn(("VehicleAudioHal", "VhalPropertyClient"), type_pairs)

        # Regression guard: #vsc-cg-mmd-kind change listener must preserve "class" mode
        repo_root = Path(__file__).resolve().parents[1]
        vscode_js = (repo_root / "web" / "static" / "js" / "tab_vscode.js").read_text(encoding="utf-8")
        self.assertIn('_vscCgMmdKind = (v === "sequence" || v === "class") ? v : "flowchart"', vscode_js)

    def test_subfolder_reindex_preserves_sibling_language_files(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "code_graph.db"
            code_exts = (".java", ".kt", ".kts", ".aidl", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".py", ".js", ".ts", ".mjs")
            expected_files = sum(
                1 for p in SAMPLES_DIR.rglob("*")
                if p.is_file() and p.suffix.lower() in code_exts
            )
            r_all = cg.index_directory_to_code_graph(
                SAMPLES_DIR, db_path, source_id="samples_sub"
            )
            self.assertTrue(r_all["ok"])
            self.assertEqual(r_all["indexed"], expected_files)

            # Re-index only cpp/ subfolder -> java/ definitions must stay intact
            r_cpp = cg.index_directory_to_code_graph(
                SAMPLES_DIR,
                db_path,
                source_id="samples_sub",
                scan_dir=SAMPLES_DIR / "cpp",
            )
            self.assertTrue(r_cpp["ok"])
            self.assertEqual(r_cpp["deleted"], 0)

            q_java = cg.query_code_graph("CarVolumeService", db_path=db_path)
            self.assertTrue(q_java["ok"])
            self.assertTrue(
                any(d["name"] == "CarVolumeService" for d in q_java["definitions"]),
                "Java CarVolumeService should still exist after re-indexing cpp/ subfolder",
            )

    def test_weborder_6class_inheritance_and_multihop_flow(self):
        # 1. Inheritance: OrderApiController extends BaseController
        q_ctrl = cg.query_code_graph("OrderApiController", db_path=self.db_path, depth=3)
        self.assertTrue(q_ctrl["ok"])
        self.assertTrue(
            any(i["kind"] == "EXTENDS" and i["sub"] == "OrderApiController" and i["base"] == "BaseController"
                for i in q_ctrl["impls"]),
            f"Expected EXTENDS BaseController in {q_ctrl['impls']}",
        )
        self.assertTrue(
            any(t["sub"] == "OrderApiController" and t["base"] == "OrderService"
                for t in q_ctrl["type_usages"]),
            f"Expected USES_TYPE OrderService in {q_ctrl['type_usages']}",
        )
        # Multi-hop callees from OrderApiController -> OrderService -> OrderValidator & OrderRepository
        callee_targets = {c["callee"] for c in q_ctrl["callees"]}
        for expected in ("OrderService.createOrder", "OrderValidator.validateInput",
                         "OrderValidator.checkInventoryLimit", "OrderRepository.saveOrder"):
            self.assertIn(expected, callee_targets, f"Expected '{expected}' in {callee_targets}")

        # 2. Interface implementation: SqlOrderRepository implements OrderRepository
        q_repo = cg.query_code_graph("OrderRepository", db_path=self.db_path, depth=2)
        self.assertTrue(q_repo["ok"])
        self.assertTrue(
            any(i["kind"] == "IMPLEMENTS" and i["sub"] == "SqlOrderRepository" and i["base"] == "OrderRepository"
                for i in q_repo["impls"]),
            f"Expected IMPLEMENTS SqlOrderRepository in {q_repo['impls']}",
        )
        self.assertTrue(
            any(t["sub"] == "OrderService" and t["base"] == "OrderRepository"
                for t in q_repo["type_usages"]),
            f"Expected OrderService uses OrderRepository in {q_repo['type_usages']}",
        )

        # 3. OrderService uses both OrderValidator and OrderRepository, and at depth=2
        #    also surfaces 2-hop inheritance (BaseController <|-- OrderApiController, OrderRepository <|.. SqlOrderRepository)
        q_svc = cg.query_code_graph("OrderService", db_path=self.db_path, depth=2)
        svc_uses = {(t["sub"], t["base"]) for t in q_svc["type_usages"]}
        self.assertIn(("OrderService", "OrderValidator"), svc_uses)
        self.assertIn(("OrderService", "OrderRepository"), svc_uses)
        svc_impls = {(i["kind"], i["sub"], i["base"]) for i in q_svc["impls"]}
        self.assertIn(("EXTENDS", "OrderApiController", "BaseController"), svc_impls)
        self.assertIn(("IMPLEMENTS", "SqlOrderRepository", "OrderRepository"), svc_impls)

        # 4. Polymorphic callers: querying SqlOrderRepository finds OrderService calling OrderRepository.*
        q_sql_repo = cg.query_code_graph("SqlOrderRepository", db_path=self.db_path, depth=2)
        sql_callers = {c["caller"] for c in q_sql_repo["callers"]}
        self.assertIn("OrderService.createOrder", sql_callers)
        self.assertIn("OrderService.cancelOrder", sql_callers)

    def test_cpp_telemetry_5class_inheritance_and_multihop_flow(self):
        # Query TelemetryCollector (depth=2) -> must surface USES_TYPE (SpeedSensor, ITelemetrySink),
        # 2-hop C++ inheritance (BaseSensor <|-- SpeedSensor, ITelemetrySink <|-- CanBusTelemetrySink),
        # members, and multi-hop callees across .h/.cpp
        q_col = cg.query_code_graph("TelemetryCollector", db_path=self.db_path, depth=2)
        self.assertTrue(q_col["ok"])
        col_uses = {(t["sub"], t["base"]) for t in q_col["type_usages"]}
        self.assertIn(("TelemetryCollector", "SpeedSensor"), col_uses)
        self.assertIn(("TelemetryCollector", "ITelemetrySink"), col_uses)

        col_impls = {(i["kind"], i["sub"], i["base"]) for i in q_col["impls"]}
        self.assertIn(("EXTENDS", "SpeedSensor", "BaseSensor"), col_impls)
        self.assertIn(("EXTENDS", "CanBusTelemetrySink", "ITelemetrySink"), col_impls)

        member_names = {m["name"] for m in q_col.get("members", [])}
        self.assertIn("collectAndPublish", member_names)
        self.assertIn("validateReading", member_names)

        callee_names = {c["callee"] for c in q_col["callees"]}
        for expected in ("SpeedSensor.readSpeedKmh", "validateReading", "ITelemetrySink.writeMetric", "ITelemetrySink.flush"):
            self.assertIn(expected, callee_names, f"Expected resolved C++ callee '{expected}' in {callee_names}")

        # Symmetrical 2-hop + polymorphic callers: querying CanBusTelemetrySink -> ITelemetrySink
        # also surfaces TelemetryCollector uses ITelemetrySink AND TelemetryCollector.collectAndPublish caller
        q_sink = cg.query_code_graph("CanBusTelemetrySink", db_path=self.db_path, depth=2)
        self.assertTrue(q_sink["ok"])
        sink_uses = {(t["sub"], t["base"]) for t in q_sink["type_usages"]}
        self.assertIn(("TelemetryCollector", "ITelemetrySink"), sink_uses)
        sink_callers = {c["caller"] for c in q_sink["callers"]}
        self.assertIn("TelemetryCollector.collectAndPublish", sink_callers)

    def test_code_graph_mermaid_generator_for_ai_agent_and_flow(self):
        from web.ai.db.code_graph_mermaid import render_code_graph_mermaid

        q_svc = cg.query_code_graph("OrderService", db_path=self.db_path, depth=2)
        mmd = render_code_graph_mermaid(q_svc, kind="all")
        self.assertIn("```mermaid", mmd)
        self.assertIn("classDiagram", mmd)
        self.assertIn("BaseController <|-- OrderApiController", mmd)
        self.assertIn("OrderRepository <|.. SqlOrderRepository : implements", mmd)
        self.assertIn("sequenceDiagram", mmd)
        self.assertIn("flowchart LR", mmd)
        # Noise must be filtered out
        self.assertNotIn("IllegalArgumentException", mmd)
        self.assertNotIn("participant P5 as userId", mmd)

        q_sink = cg.query_code_graph("CanBusTelemetrySink", db_path=self.db_path, depth=2)
        mmd_cpp = render_code_graph_mermaid(q_sink, kind="class")
        self.assertIn("ITelemetrySink <|-- CanBusTelemetrySink", mmd_cpp)
        self.assertIn("TelemetryCollector --> ITelemetrySink : uses", mmd_cpp)

    def test_webcheckout_graph_callers_callees_and_mermaid(self):
        from web.ai.db.code_graph_mermaid import render_code_graph_mermaid

        # 1. CheckoutController -> CheckoutService -> InventoryService / PriceCalculator / PaymentGateway
        q_ctrl = cg.query_code_graph("CheckoutController", db_path=self.db_path, depth=2)
        self.assertTrue(q_ctrl["ok"])
        ctrl_uses = {(t["sub"], t["base"]) for t in q_ctrl["type_usages"]}
        self.assertIn(("CheckoutController", "CheckoutService"), ctrl_uses)
        ctrl_callers = {c["caller"] for c in q_ctrl["callers"]}
        self.assertIn("CheckoutTest.repeatedRequestChargesOnce", ctrl_callers)
        ctrl_callees = {c["callee"] for c in q_ctrl["callees"]}
        for expected in ("CheckoutService.checkout", "InventoryService.reserveAll",
                         "PriceCalculator.total", "PaymentGateway.charge"):
            self.assertIn(expected, ctrl_callees, f"Expected '{expected}' in {ctrl_callees}")

        # 2. CheckoutService: callers (prod + test), callees, and all 3 USES_TYPE dependencies
        q_svc = cg.query_code_graph("CheckoutService", db_path=self.db_path, depth=2)
        self.assertTrue(q_svc["ok"])
        svc_uses = {(t["sub"], t["base"]) for t in q_svc["type_usages"]}
        self.assertIn(("CheckoutService", "InventoryService"), svc_uses)
        self.assertIn(("CheckoutService", "PriceCalculator"), svc_uses)
        self.assertIn(("CheckoutService", "PaymentGateway"), svc_uses)
        svc_callers = {c["caller"] for c in q_svc["callers"]}
        self.assertIn("CheckoutController.post", svc_callers)
        self.assertIn("CheckoutTest.declinedPaymentReleasesStock", svc_callers)

        # 3. InventoryService & PriceCalculator internal calls + callers
        q_inv = cg.query_code_graph("InventoryService.reserveAll", db_path=self.db_path, depth=1)
        inv_callers = {c["caller"] for c in q_inv["callers"]}
        self.assertIn("CheckoutService.checkout", inv_callers)
        self.assertIn("CheckoutTest.reservationIsAllOrNothing", inv_callers)
        self.assertTrue(any(c["callee"].endswith("getStock") for c in q_inv["callees"]))

        q_price = cg.query_code_graph("PriceCalculator.total", db_path=self.db_path, direction="callees", depth=1)
        price_callees = {c["callee"] for c in q_price["callees"]}
        self.assertIn("applyCoupon", price_callees)
        self.assertIn("shippingFee", price_callees)

        # 4. Mermaid output for CheckoutService
        mmd = render_code_graph_mermaid(q_svc, kind="all")
        self.assertIn("CheckoutController --> CheckoutService : uses", mmd)
        self.assertIn("CheckoutService --> InventoryService : uses", mmd)
        self.assertIn("CheckoutService --> PriceCalculator : uses", mmd)
        self.assertIn("CheckoutService --> PaymentGateway : uses", mmd)

    def test_listener_scope_sample_no_false_callers(self):
        # Query VolumeListener.onChange -> ONLY VolumePanel.adjust (NOT Screen.onKey)
        q_vol = cg.query_code_graph("VolumeListener.onChange", db_path=self.db_path, direction="callers", depth=1)
        self.assertTrue(q_vol["ok"])
        vol_callers = {c["caller"] for c in q_vol["callers"]}
        self.assertIn("VolumePanel.adjust", vol_callers)
        self.assertNotIn("Screen.onKey", vol_callers)

        # Query PowerListener.onChange -> ONLY Screen.onKey (NOT VolumePanel.adjust)
        q_pwr = cg.query_code_graph("PowerListener.onChange", db_path=self.db_path, direction="callers", depth=1)
        self.assertTrue(q_pwr["ok"])
        pwr_callers = {c["caller"] for c in q_pwr["callers"]}
        self.assertIn("Screen.onKey", pwr_callers)
        self.assertNotIn("VolumePanel.adjust", pwr_callers)


class TestCodeGraphParserConfigAndTreeSitterFallback(unittest.TestCase):
    """Tests for py-tree-sitter vs built-in AST config, fallback, route, and UI contracts."""

    def test_save_and_read_code_graph_parser_config_and_route(self):
        from unittest.mock import patch
        from flask import Flask
        from web.ai import db as vdb_mod
        from web.ai.telua_web_ai import ai_bp
        import web.ai.routes.mcp_sources  # noqa: F401

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "ai_vectordb.json"
            old_cache = vdb_mod._CG_PARSER_CACHE
            vdb_mod._CG_PARSER_CACHE = None
            try:
                with patch.object(vdb_mod, "_vectordb_cfg_file", return_value=cfg_path):
                    self.assertEqual(vdb_mod.get_code_graph_parser_mode(), "ast")

                    ok, pub, msg = vdb_mod.save_code_graph_parser_config("tree_sitter")
                    self.assertTrue(ok, msg)
                    self.assertEqual(pub["code_graph"]["parser"], "tree_sitter")
                    self.assertEqual(vdb_mod.get_code_graph_parser_mode(), "tree_sitter")
                    self.assertIn("treesitter", pub["code_graph"])

                    # Flask route works and rejects invalid parser with HTTP 400
                    app = Flask(__name__)
                    app.register_blueprint(ai_bp)
                    client = app.test_client()
                    r_ok = client.post("/api/ai/vectordb/code-graph-parser", json={"parser": "ast"})
                    self.assertEqual(r_ok.status_code, 200)
                    self.assertEqual(r_ok.get_json()["vectordb"]["code_graph"]["parser"], "ast")

                    r_bad = client.post("/api/ai/vectordb/code-graph-parser", json={"parser": "invalid_engine"})
                    self.assertEqual(r_bad.status_code, 400)
            finally:
                vdb_mod._CG_PARSER_CACHE = old_cache

    def test_tree_sitter_mode_dispatches_and_falls_back_gracefully(self):
        from unittest.mock import patch
        from web.ai.db.code_graph_extract import extract_file_graph
        from web.ai.db import code_graph_treesitter as cg_ts

        java_path = SAMPLES_DIR / "java" / "CarVolumeService.java"
        src = java_path.read_text(encoding="utf-8")

        # 1. Fallback to built-in when tree-sitter returns None (e.g. not installed)
        with patch.object(cg_ts, "extract_file_graph_treesitter", return_value=None):
            nodes, edges = extract_file_graph("java/CarVolumeService.java", src, parser_mode="tree_sitter")
            self.assertTrue(any(n[0] == "CarVolumeService" and n[2] == "class" for n in nodes))
            self.assertTrue(any(e[2] == "AIDL_IMPL" for e in edges))

        # 2. Uses tree-sitter output when available
        fake_nodes = [("FakeTsClass", "java/CarVolumeService.java::FakeTsClass", "class", "java/CarVolumeService.java", 1, 10, "class FakeTsClass")]
        with patch.object(cg_ts, "extract_file_graph_treesitter", return_value=(fake_nodes, [])):
            nodes2, edges2 = extract_file_graph("java/CarVolumeService.java", src, parser_mode="tree_sitter")
            self.assertEqual(nodes2, fake_nodes)
            self.assertEqual(edges2, [])

    def test_ast_and_treesitter_parity_on_samples(self):
        """Run identical Java & C++ sample fixtures through both `ast` and `tree_sitter`
        (skipping cleanly if tree-sitter or a language grammar is not installed).
        """
        from web.ai.db import code_graph_treesitter as cg_ts
        from web.ai.db.code_graph_extract import extract_file_graph

        status = cg_ts.get_treesitter_status(force_refresh=True)
        if not status.get("available"):
            self.skipTest("py-tree-sitter not installed in this environment")
        langs = status.get("languages") or {}

        if langs.get("java"):
            # 1. ListenerScopeSample.java: both parsers must resolve annotated fields after use per-class
            p_ls = SAMPLES_DIR / "java" / "ListenerScopeSample.java"
            src_ls = p_ls.read_text(encoding="utf-8")
            _, e_ast = extract_file_graph("java/ListenerScopeSample.java", src_ls, parser_mode="ast")
            _, e_ts = extract_file_graph("java/ListenerScopeSample.java", src_ls, parser_mode="tree_sitter")
            calls_ast = {(s, d) for s, d, k, _, _ in e_ast if k == "CALLS"}
            calls_ts = {(s, d) for s, d, k, _, _ in e_ts if k == "CALLS"}
            for expected in (("Screen.onKey", "PowerListener.onChange"), ("VolumePanel.adjust", "VolumeListener.onChange")):
                self.assertIn(expected, calls_ast)
                self.assertIn(expected, calls_ts)

            # 2. OrderService.java: both parsers must agree on methods and key CALLS
            p_os = SAMPLES_DIR / "java" / "weborder" / "OrderService.java"
            src_os = p_os.read_text(encoding="utf-8")
            n_ast, e_ast = extract_file_graph("java/weborder/OrderService.java", src_os, parser_mode="ast")
            n_ts, e_ts = extract_file_graph("java/weborder/OrderService.java", src_os, parser_mode="tree_sitter")
            self.assertEqual(
                {n[0] for n in n_ast if n[2] == "method"},
                {n[0] for n in n_ts if n[2] == "method"},
            )
            for req_edge in (("OrderService.createOrder", "OrderValidator.validateInput"),
                             ("OrderService.createOrder", "OrderRepository.saveOrder")):
                self.assertIn(req_edge, {(s, d) for s, d, k, _, _ in e_ast if k == "CALLS"})
                self.assertIn(req_edge, {(s, d) for s, d, k, _, _ in e_ts if k == "CALLS"})

        if langs.get("cpp"):
            p_cpp = SAMPLES_DIR / "cpp" / "telemetry" / "CanBusTelemetrySink.cpp"
            src_cpp = p_cpp.read_text(encoding="utf-8")
            n_ast, e_ast = extract_file_graph("cpp/telemetry/CanBusTelemetrySink.cpp", src_cpp, parser_mode="ast")
            n_ts, e_ts = extract_file_graph("cpp/telemetry/CanBusTelemetrySink.cpp", src_cpp, parser_mode="tree_sitter")
            for meth in ("writeMetric", "flush", "encodeFrame", "transmitFrame"):
                self.assertIn(meth, {n[0] for n in n_ast if n[2] == "method"})
                self.assertIn(meth, {n[0] for n in n_ts if n[2] == "method"})
            for callee in ("encodeFrame", "transmitFrame"):
                self.assertTrue(any(d.endswith(callee) for _, d, k, _, _ in e_ast if k == "CALLS"))
                self.assertTrue(any(d.endswith(callee) for _, d, k, _, _ in e_ts if k == "CALLS"))


if __name__ == "__main__":
    unittest.main()
