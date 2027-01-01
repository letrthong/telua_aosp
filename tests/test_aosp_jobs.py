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


if __name__ == "__main__":
    unittest.main()
