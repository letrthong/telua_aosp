#!/usr/bin/env python3
"""Unit tests for the 🐛 Bugs tab (5-stage Bug-Fix & Cross-Team Integration Triage + Sphinx Docs export)."""

import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestBugsTab(unittest.TestCase):
    def setUp(self):
        import web.telua_web as telua_web
        self.app = telua_web.app
        self.client = self.app.test_client()
        self.bugs_mod = importlib.import_module("ai.telua_web_bugs")
        self.tools_mod = importlib.import_module("ai.agent_tools")

    def test_bugs_crud_stage_gating_reject_reopen_and_checklist(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(self.bugs_mod, "_repo_root", return_value=root):
                # 1. Create bug
                r_new = self.client.post("/api/bugs", json={
                    "title": "Binder timeout on suspend resume",
                    "bug_id": "BUG-1042",
                    "severity": "P1",
                    "project": "aosp_aaos",
                    "affected_teams": "CarService, VHAL",
                    "symptoms": "Timeout after resume",
                    "logcat": "E CarService: Binder transaction failed",
                })
                self.assertEqual(r_new.status_code, 200, r_new.get_data(as_text=True))
                body = r_new.get_json()
                self.assertTrue(body["ok"])
                slug = body["bug"]["meta"]["slug"]
                self.assertEqual(body["bug"]["meta"]["severity"], "P1")
                self.assertEqual(body["bug"]["meta"]["current_stage"], "evidence")
                self.assertIn("Binder transaction failed", body["bug"]["artifacts"]["evidence"])

                # 2. List & Get
                r_list = self.client.get("/api/bugs")
                self.assertEqual(r_list.status_code, 200)
                self.assertEqual(r_list.get_json()["count"], 1)

                # 3. Approve Stage 01 (evidence) -> unlocks Stage 02 (triage)
                r_ap1 = self.client.post(f"/api/bugs/{slug}/artifact", json={
                    "stage": "evidence",
                    "content": "# Evidence\nConfirmed logcat.\n",
                    "stage_state": "approved",
                })
                self.assertEqual(r_ap1.status_code, 200)
                m1 = r_ap1.get_json()["bug"]["meta"]
                self.assertEqual(m1["stages"]["evidence"], "approved")
                self.assertEqual(m1["stages"]["triage"], "active")
                self.assertEqual(m1["current_stage"], "triage")

                # 4. Reject from triage -> returns to evidence with reason
                r_rej = self.client.post(f"/api/bugs/{slug}/reject-stage", json={
                    "stage": "triage",
                    "reason": "Need dumpsys output",
                })
                self.assertEqual(r_rej.status_code, 200)
                m_rej = r_rej.get_json()["bug"]["meta"]
                self.assertEqual(m_rej["current_stage"], "evidence")
                self.assertEqual(m_rej["stages"]["evidence"], "active")
                self.assertEqual(m_rej["stages"]["triage"], "idle")
                self.assertIn("Need dumpsys output", m_rej["reject_note"])

                # 5. Checklist toggle in fix.md
                self.client.post(f"/api/bugs/{slug}/artifact", json={
                    "stage": "fix",
                    "content": "- [ ] B1: Fix null check in `Service.java`\n- [ ] B2: Add regression test\n",
                })
                r_tog = self.client.post(f"/api/bugs/{slug}/toggle-task", json={"index": 0, "done": True})
                self.assertEqual(r_tog.status_code, 200)
                self.assertEqual(r_tog.get_json()["bug"]["meta"]["tasks_done"], 1)
                self.assertEqual(r_tog.get_json()["bug"]["meta"]["tasks_total"], 2)

                # 6. Backend stage gating: cannot approve out of order
                r_skip = self.client.post(f"/api/bugs/{slug}/artifact", json={"stage": "verify", "content": "PASS", "stage_state": "approved"})
                self.assertEqual(r_skip.status_code, 400)
                self.assertIn("previous stage", r_skip.get_json()["error"])

                # Approve all stages in order, then Re-open Stage 05
                for st_name in ("evidence", "triage", "root_cause", "fix", "verify"):
                    payload = {"stage": st_name, "stage_state": "approved"}
                    if st_name != "fix":
                        payload["content"] = f"# {st_name} OK\n"
                    r_ap = self.client.post(f"/api/bugs/{slug}/artifact", json=payload)
                    self.assertEqual(r_ap.status_code, 200, r_ap.get_data(as_text=True))

                # Approved stages are read-only on the backend too
                r_ro = self.client.post(f"/api/bugs/{slug}/artifact", json={"stage": "evidence", "content": "tampered"})
                self.assertEqual(r_ro.status_code, 400)
                self.assertIn("read-only", r_ro.get_json()["error"])
                r_tog_ro = self.client.post(f"/api/bugs/{slug}/toggle-task", json={"index": 1, "done": True})
                self.assertEqual(r_tog_ro.status_code, 400)

                r_re = self.client.post(f"/api/bugs/{slug}/reopen")
                self.assertEqual(r_re.status_code, 200)
                self.assertEqual(r_re.get_json()["bug"]["meta"]["stages"]["verify"], "active")

                # 7. Delete bug
                r_del = self.client.delete(f"/api/bugs/{slug}")
                self.assertEqual(r_del.status_code, 200)
                self.assertEqual(self.client.get(f"/api/bugs/{slug}").status_code, 404)

    def test_bugs_export_to_sphinx_docs_and_ai_tools(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            docs_dir = root / "docs"
            docs_dir.mkdir(parents=True, exist_ok=True)
            (docs_dir / "index.rst").write_text(
                "Root Docs\n=========\n\n.. toctree::\n   :maxdepth: 2\n\n",
                encoding="utf-8",
            )

            with patch.object(self.bugs_mod, "_repo_root", return_value=root), \
                 patch.object(self.bugs_mod, "_resolve_docs_dir_for_bug", return_value=(docs_dir, "")):
                r_new = self.client.post("/api/bugs", json={
                    "title": "Race condition in IPC",
                    "bug_id": "BUG-2001",
                    "severity": "P0",
                })
                slug = r_new.get_json()["bug"]["meta"]["slug"]

                # Test AI Agent tools directly
                self.assertIn("bug_read_context", self.tools_mod.TOOL_EXECUTORS)
                self.assertIn("bug_write_artifact", self.tools_mod.TOOL_EXECUTORS)
                w_out = self.tools_mod.TOOL_EXECUTORS["bug_write_artifact"]({
                    "slug": slug,
                    "stage": "triage",
                    "content": (
                        "## Failure Sequence\n\n"
                        "```mermaid\n"
                        "sequenceDiagram\n"
                        "    participant Caller\n"
                        "    participant Service\n"
                        "    Caller->>Service: sendRequest\n"
                        "    Service-->>Caller: timeout\n"
                        "```\n"
                    ),
                })
                self.assertIn("[SUCCESS]", w_out)
                r_ctx = self.tools_mod.TOOL_EXECUTORS["bug_read_context"]({"slug": slug, "stage": "root_cause"})
                self.assertIn("Race condition in IPC", r_ctx)
                self.assertIn("sendRequest", r_ctx)

                # Export to Sphinx Docs (.rst)
                r_exp = self.client.post(f"/api/bugs/{slug}/export-docs")
                self.assertEqual(r_exp.status_code, 200, r_exp.get_data(as_text=True))
                exp = r_exp.get_json()
                self.assertTrue(exp["ok"])
                rst_path = Path(exp["path"])
                self.assertTrue(rst_path.is_file())
                rst_text = rst_path.read_text(encoding="utf-8")
                self.assertIn(".. mermaid::", rst_text)
                self.assertIn("BUG-2001", rst_text)
                # Verify auto-registration in bugs/index.rst
                bugs_idx = (docs_dir / "bugs" / "index.rst").read_text(encoding="utf-8")
                self.assertIn(f"bug_{slug}", bugs_idx)

    def test_bugs_compare_logcat_ok_vs_fail_with_filters(self):
        import io
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(self.bugs_mod, "_repo_root", return_value=root):
                r_new = self.client.post("/api/bugs", json={"title": "HAL ACK missing", "bug_id": "BUG-3001"})
                slug = r_new.get_json()["bug"]["meta"]["slug"]

                ok_log = (
                    "12-18 22:00:01.100  1000  1001 D NoiseTag: noisy debug line 1\n"
                    "12-18 22:00:01.110  1000  1001 I CarService: TX sendRequest reqId=41\n"
                    "12-18 22:00:01.125  1000  1002 I VHAL: RX onRequest reqId=41 applied\n"
                    "12-18 22:00:01.130  1000  1001 I CarService: ACK received reqId=41 status=OK\n"
                ).encode("utf-8")
                fail_log = (
                    "12-18 22:05:01.200  2000  2001 D NoiseTag: noisy debug line 99\n"
                    "12-18 22:05:01.210  2000  2001 I CarService: TX sendRequest reqId=88\n"
                    "12-18 22:05:06.215  2000  2001 E CarService: DeadObjectException timeout waiting for VHAL reqId=88\n"
                ).encode("utf-8")

                resp = self.client.post(
                    f"/api/bugs/{slug}/compare-logcat",
                    data={
                        "ok_file": (io.BytesIO(ok_log), "ok.log"),
                        "fail_file": (io.BytesIO(fail_log), "fail.log"),
                        "tags": "CarService, VHAL",
                        "min_level": "I",
                        "append_to_evidence": "1",
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
                body = resp.get_json()
                self.assertTrue(body["ok"])
                diff = body["diff"]
                self.assertEqual(diff["new_error_count"], 1)
                self.assertEqual(diff["missing_event_count"], 2)  # VHAL RX + CarService ACK
                ev_md = body["bug"]["artifacts"]["evidence"]
                self.assertIn("DeadObjectException", ev_md)
                self.assertIn("ACK received", ev_md)
                self.assertNotIn("NoiseTag", ev_md)

                # Verify zero raw log files persisted on disk (Option 1)
                bug_folder = root / "config" / "overlay" / "bugs" / slug
                raw_logs = list(bug_folder.rglob("*.log"))
                self.assertEqual(raw_logs, [], "Raw logcat files must NOT be persisted to disk")


if __name__ == "__main__":
    unittest.main()
