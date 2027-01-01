"""Unit tests for shared AOSP background job runner, SSE callback events, and AI Agent tools."""

import queue
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from web import telua_web_aosp_jobs as aj
from web.ai import agent_tools
from web.ai.tools import schemas


class TestAospBackgroundJobs(unittest.TestCase):
    def test_command_validation_blocks_non_tel_and_shell_injection(self):
        ok_cmd, err = aj.validate_aosp_job_command("tel b")
        self.assertEqual(ok_cmd, "tel b")
        self.assertEqual(err, "")

        ok_cmd2, err2 = aj.validate_aosp_job_command("tel t CarAudioServiceTest")
        self.assertEqual(ok_cmd2, "tel t CarAudioServiceTest")
        self.assertEqual(err2, "")

        for bad in ("", "rm -rf /", "tel b; echo pwn", "tel b && ls", "tel t | cat", "tel $(whoami)"):
            _, berr = aj.validate_aosp_job_command(bad)
            self.assertTrue(berr, f"Expected error for unsafe command: {bad!r}")

    def test_async_job_streams_events_persists_log_and_fires_callback(self):
        sub_q: queue.Queue = queue.Queue(maxsize=100)
        with aj._SUB_LOCK:
            aj._SUBSCRIBERS.append(sub_q)
        try:
            with tempfile.TemporaryDirectory() as td:
                with patch.object(aj, "_get_root", return_value=Path(td)):
                    job, err = aj.start_aosp_job(
                        command="tel t",
                        cwd=td,
                        triggered_by="ai_agent",
                        callback_requested=True,
                        callback_note="Verify CarVolumeServiceTest passes",
                        exec_override=[
                            sys.executable,
                            "-c",
                            "import sys; print('Running CarVolumeServiceTest'); "
                            "print('error: expected 50 but got 40'); sys.exit(1)",
                        ],
                    )
                    self.assertEqual(err, "")
                    self.assertIsNotNone(job)
                    jid = job["job_id"]

                    completed, summary = aj.wait_for_aosp_job(jid, timeout_s=10.0)
                    self.assertTrue(completed)
                    self.assertEqual(summary["status"], "failed")
                    self.assertEqual(summary["exit_code"], 1)
                    self.assertTrue(any("expected 50" in ln for ln in summary["error_lines"]))
                    self.assertTrue(Path(summary["log_file"]).is_file())

                    # Collect broadcast SSE events
                    events = []
                    while not sub_q.empty():
                        events.append(sub_q.get_nowait())
                    ev_types = [e["event"] for e in events]
                    self.assertIn("job_started", ev_types)
                    self.assertIn("job_log", ev_types)
                    self.assertIn("job_done", ev_types)
                    done_payload = next(e["data"] for e in events if e["event"] == "job_done" and e["data"]["job_id"] == jid)
                    self.assertTrue(done_payload["callback_requested"])
                    self.assertEqual(done_payload["callback_note"], "Verify CarVolumeServiceTest passes")
                    self.assertEqual(done_payload["exit_code"], 1)
        finally:
            with aj._SUB_LOCK:
                if sub_q in aj._SUBSCRIBERS:
                    aj._SUBSCRIBERS.remove(sub_q)

    def test_ai_tools_registered_and_flask_routes_work(self):
        self.assertIn("trigger_aosp_job", agent_tools.TOOL_EXECUTORS)
        self.assertIn("read_aosp_job_log", agent_tools.TOOL_EXECUTORS)
        schema_names = {t["function"]["name"] for t in schemas.TOOL_SCHEMAS}
        self.assertIn("trigger_aosp_job", schema_names)
        self.assertIn("read_aosp_job_log", schema_names)

        app = Flask(__name__)
        app.register_blueprint(aj.aosp_jobs_bp)
        client = app.test_client()

        r_bad = client.post("/api/aosp/jobs/start", json={"command": "rm -rf /"})
        self.assertEqual(r_bad.status_code, 400)

        r_list = client.get("/api/aosp/jobs")
        self.assertEqual(r_list.status_code, 200)
        self.assertTrue(r_list.get_json()["ok"])

        # Test read_aosp_job_log tool with grep
        with tempfile.TemporaryDirectory() as td:
            with patch.object(aj, "_get_root", return_value=Path(td)):
                job, _ = aj.start_aosp_job(
                    command="tel b",
                    cwd=td,
                    exec_override=[sys.executable, "-c", "print('Compile OK'); print('BUILD SUCCESSFUL')"],
                )
                aj.wait_for_aosp_job(job["job_id"], timeout_s=10.0)
                out = agent_tools.TOOL_EXECUTORS["read_aosp_job_log"]({
                    "job_id": job["job_id"],
                    "grep": "SUCCESSFUL",
                })
                self.assertIn("BUILD SUCCESSFUL", out)
                self.assertIn("Exit code: 0", out)

                r_log = client.get(f"/api/aosp/jobs/{job['job_id']}/log?grep=SUCCESSFUL")
                self.assertEqual(r_log.status_code, 200)
                self.assertTrue(any("BUILD SUCCESSFUL" in ln for ln in r_log.get_json()["matched_lines"]))


class TestLogcatSyncAndWatch(unittest.TestCase):
    def setUp(self):
        from web import telua_web_logcat as lc
        self.lc = lc
        with lc._LOGCAT_SYNC_LOCK:
            lc._LOGCAT_RING.clear()
            lc._LOGCAT_WATCHES.clear()

    def test_ring_buffer_snapshot_filters_and_collapses_spam(self):
        lc = self.lc
        sample_lines = [
            "01-01 19:50:00.100  1000  1001 I CarAudioService: setGroupVolume zone=0 gain=50",
            "01-01 19:50:00.101  1000  1001 D NoiseTag: heartbeat",
            "01-01 19:50:00.102  1000  1001 D NoiseTag: heartbeat",
            "01-01 19:50:00.102  1000  1001 D NoiseTag: heartbeat",
            "01-01 19:50:00.200  1000  1001 E AndroidRuntime: FATAL EXCEPTION: main",
        ]
        for ln in sample_lines:
            lc._record_logcat_line(ln, device="emulator-5554")

        # Filter by tag CarAudioService -> keeps CarAudioService + critical FATAL EXCEPTION
        snap = lc.read_logcat_snapshot(tags="CarAudioService", fallback_adb=False)
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["source"], "tab_logcat_buffer")
        self.assertTrue(any("setGroupVolume" in l for l in snap["lines"]))
        self.assertTrue(any("FATAL EXCEPTION" in l for l in snap["critical_lines"]))
        self.assertFalse(any("NoiseTag" in l for l in snap["lines"]))

        # Unfiltered collapses consecutive duplicate lines
        snap_all = lc.read_logcat_snapshot(fallback_adb=False)
        self.assertTrue(any("repeated 2 more time(s)" in l for l in snap_all["lines"]))

    def test_watch_logcat_triggers_sse_callback_with_context_and_tools_registered(self):
        lc = self.lc
        self.assertIn("read_logcat", agent_tools.TOOL_EXECUTORS)
        self.assertIn("watch_logcat", agent_tools.TOOL_EXECUTORS)
        schema_names = {t["function"]["name"] for t in schemas.TOOL_SCHEMAS}
        self.assertIn("read_logcat", schema_names)
        self.assertIn("watch_logcat", schema_names)

        sub_q: queue.Queue = queue.Queue(maxsize=50)
        with lc._LOGCAT_SUB_LOCK:
            lc._LOGCAT_SUBSCRIBERS.append(sub_q)
        try:
            out_w = agent_tools.TOOL_EXECUTORS["watch_logcat"]({
                "pattern": "FATAL EXCEPTION|onAudioFocusChange",
                "context_lines": 10,
                "note": "Check audio crash",
            })
            self.assertIn("Registered Logcat watch", out_w)

            lc._record_logcat_line("01-01 19:51:00.001  1000  1001 I CarAudioService: pre-event")
            lc._record_logcat_line("01-01 19:51:00.002  1000  1001 E CarAudioService: onAudioFocusChange failed")

            events = []
            while not sub_q.empty():
                events.append(sub_q.get_nowait())
            ev_types = [e["event"] for e in events]
            self.assertIn("watch_started", ev_types)
            self.assertIn("watch_triggered", ev_types)
            trig = next(e["data"] for e in events if e["event"] == "watch_triggered")
            self.assertIn("onAudioFocusChange failed", trig["matched_line"])
            self.assertTrue(any("pre-event" in l for l in trig["context_lines"]))
            self.assertEqual(trig["note"], "Check audio crash")

            out_r = agent_tools.TOOL_EXECUTORS["read_logcat"]({"tags": "CarAudioService", "max_lines": 50})
            self.assertIn("onAudioFocusChange failed", out_r)
        finally:
            with lc._LOGCAT_SUB_LOCK:
                if sub_q in lc._LOGCAT_SUBSCRIBERS:
                    lc._LOGCAT_SUBSCRIBERS.remove(sub_q)

    def test_control_logcat_api_and_tool(self):
        lc = self.lc
        self.assertIn("control_logcat", agent_tools.TOOL_EXECUTORS)
        schema_names = {t["function"]["name"] for t in schemas.TOOL_SCHEMAS}
        self.assertIn("control_logcat", schema_names)

        app = Flask(__name__)
        app.register_blueprint(lc.logcat_bp)
        client = app.test_client()

        sub_q: queue.Queue = queue.Queue(maxsize=50)
        with lc._LOGCAT_SUB_LOCK:
            lc._LOGCAT_SUBSCRIBERS.append(sub_q)
        try:
            lc._record_logcat_line("01-01 19:55:00.001 100 101 I TestTag: hello")
            # status
            r_st = client.post("/api/logcat/control", json={"action": "status"})
            self.assertEqual(r_st.status_code, 200)
            self.assertEqual(r_st.get_json()["buffer_lines"], 1)

            # start / set_filter / stop / clear / cancel_watch
            self.assertEqual(client.post("/api/logcat/control", json={"action": "start", "tags": "CarAudio"}).status_code, 200)
            self.assertEqual(client.post("/api/logcat/control", json={"action": "set_filter", "level": "E"}).status_code, 200)
            self.assertEqual(client.post("/api/logcat/control", json={"action": "stop"}).status_code, 200)
            with patch.object(lc, "_resolve_adb_binary", return_value=None):
                r_clr = client.post("/api/logcat/control", json={"action": "clear"})
                self.assertEqual(r_clr.status_code, 200)
                self.assertEqual(r_clr.get_json()["cleared_lines"], 1)

            # invalid action returns 400
            self.assertEqual(client.post("/api/logcat/control", json={"action": "bogus"}).status_code, 400)

            events = []
            while not sub_q.empty():
                events.append(sub_q.get_nowait()["event"])
            for expected in ("control_start", "control_filter", "control_stop", "control_clear"):
                self.assertIn(expected, events)
        finally:
            with lc._LOGCAT_SUB_LOCK:
                if sub_q in lc._LOGCAT_SUBSCRIBERS:
                    lc._LOGCAT_SUBSCRIBERS.remove(sub_q)

    def test_list_tel_commands_returns_core_and_filtered_commands(self):
        self.assertIn("list_tel_commands", agent_tools.TOOL_EXECUTORS)
        schema_names = {t["function"]["name"] for t in schemas.TOOL_SCHEMAS}
        self.assertIn("list_tel_commands", schema_names)

        out_all = agent_tools.TOOL_EXECUTORS["list_tel_commands"]({})
        self.assertIn("tel b", out_all)
        self.assertIn("tel t", out_all)
        self.assertIn("tel dump", out_all)

        out_dump = agent_tools.TOOL_EXECUTORS["list_tel_commands"]({"filter": "dump"})
        self.assertIn("tel dump", out_dump)
        self.assertNotIn("tel docs", out_dump)

    def test_mcp_server_exposes_and_executes_aosp_and_logcat_tools(self):
        from web.ai import telua_vectordb_mcp as mcp_srv

        # Write mode: all 5 tools exposed
        with patch.object(mcp_srv, "_is_read_only_mode", return_value=False):
            r_list = mcp_srv.handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            names = {t["name"] for t in r_list["result"]["tools"]}
            for tname in ("list_tel_commands", "read_logcat", "read_aosp_job_log", "trigger_aosp_job", "control_logcat"):
                self.assertIn(tname, names)

            r_cmd = mcp_srv.handle_mcp_request({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "list_tel_commands", "arguments": {"filter": "build"}},
            })
            self.assertFalse(r_cmd["result"]["isError"])
            self.assertIn("tel b", r_cmd["result"]["content"][0]["text"])

            r_lc = mcp_srv.handle_mcp_request({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "control_logcat", "arguments": {"action": "status"}},
            })
            self.assertFalse(r_lc["result"]["isError"])
            self.assertIn('"action": "status"', r_lc["result"]["content"][0]["text"])

        # Read-only mode: mutating tools hidden & blocked
        with patch.object(mcp_srv, "_is_read_only_mode", return_value=True):
            r_ro = mcp_srv.handle_mcp_request({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
            ro_names = {t["name"] for t in r_ro["result"]["tools"]}
            self.assertIn("list_tel_commands", ro_names)
            self.assertIn("read_logcat", ro_names)
            self.assertIn("read_aosp_job_log", ro_names)
            self.assertNotIn("trigger_aosp_job", ro_names)
            self.assertNotIn("control_logcat", ro_names)

            r_blk = mcp_srv.handle_mcp_request({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "trigger_aosp_job", "arguments": {"command": "tel b"}},
            })
            self.assertIn("read-only", r_blk["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
