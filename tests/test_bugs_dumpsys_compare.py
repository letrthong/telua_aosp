"""Unit tests for 3-Step Dumpsys Compare (web/ai/bugs/dumpsys_compare.py & routes)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

from web.ai import telua_web_bugs as bm


SAMPLE_BEFORE = """\
POWER MANAGER (dumpsys power)
  mWakefulness=Awake
  mLastWakeTime=100450 (2026-12-29 23:00:01.100)

  Wake Locks: size=1
    PARTIAL_WAKE_LOCK 'AudioMix' ACQ=-12m34s567ms (uid=1041 pid=1001 @1a2b3c4d)

  Suspend Blockers: size=1
    PowerManagerService.WakeLocks: ref count=1
"""

SAMPLE_AFTER_SAME_NOISE = """\
POWER MANAGER (dumpsys power)
  mWakefulness=Awake
  mLastWakeTime=100450 (2026-12-29 23:01:15.999)

  Wake Locks: size=1
    PARTIAL_WAKE_LOCK 'AudioMix' ACQ=-13m48s120ms (uid=1041 pid=2002 @deadbeef)

  Suspend Blockers: size=1
    PowerManagerService.WakeLocks: ref count=1
"""

SAMPLE_AFTER_LEAK = """\
POWER MANAGER (dumpsys power)
  mWakefulness=Awake
  mLastWakeTime=100450 (2026-12-29 23:01:15.999)

  Wake Locks: size=2
    PARTIAL_WAKE_LOCK 'AudioMix' ACQ=-13m48s120ms (uid=1041 pid=1001 @1a2b3c4d)
    PARTIAL_WAKE_LOCK 'OemCarService:VhalSync' ACQ=-450ms (uid=1000 pid=3120 @abcd1234)

  Suspend Blockers: size=1
    PowerManagerService.WakeLocks: ref count=1
"""


class TestDumpsysCompareCore(unittest.TestCase):
    def test_validate_dumpsys_target_allows_valid_and_blocks_injection(self):
        tokens, err = bm.validate_dumpsys_target("activity service com.oem/.CarSvc")
        self.assertEqual(err, "")
        self.assertEqual(tokens, ["activity", "service", "com.oem/.CarSvc"])

        tokens2, err2 = bm.validate_dumpsys_target("dumpsys power")
        self.assertEqual(err2, "")
        self.assertEqual(tokens2, ["power"])

        for bad in ("", "power; rm -rf /", "power | grep foo", "power && reboot", "$(id)"):
            _, e = bm.validate_dumpsys_target(bad)
            self.assertNotEqual(e, "", f"Expected rejection for {bad!r}")

    def test_validate_step_cmd_allowlist_and_blocklist(self):
        ok_cmd, err = bm.validate_step_cmd(
            "adb shell cmd car_service inject-vhal-event 291504647 1 && sleep 0.2 && am broadcast -a com.oem.TEST"
        )
        self.assertEqual(err, "")
        self.assertTrue(ok_cmd.startswith("cmd car_service"))

        for bad in (
            "rm -rf /data/local/tmp/*",
            "cmd car_service status | grep foo",
            "reboot bootloader",
            "su 0 id",
            "cmd power sleep && echo hi > /tmp/x",
            "cat /proc/meminfo",
        ):
            _, e = bm.validate_step_cmd(bad)
            self.assertNotEqual(e, "", f"Expected rejection for {bad!r}")

    def test_extract_dumpsys_section(self):
        sec, found = bm.extract_dumpsys_section(SAMPLE_AFTER_LEAK, "Wake Locks")
        self.assertTrue(found)
        self.assertIn("Wake Locks: size=2", sec)
        self.assertIn("OemCarService:VhalSync", sec)
        self.assertNotIn("Suspend Blockers", sec)

        sec_missing, found_missing = bm.extract_dumpsys_section(SAMPLE_BEFORE, "NonExistentSection")
        self.assertFalse(found_missing)
        self.assertEqual(sec_missing, "")

    def test_diff_dumpsys_normalizes_volatile_noise(self):
        res = bm.diff_dumpsys(SAMPLE_BEFORE, SAMPLE_AFTER_SAME_NOISE, section="Wake Locks", normalize=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["identical"])
        self.assertEqual(res["added_count"], 0)
        self.assertEqual(res["removed_count"], 0)
        self.assertEqual(res["leak_warnings"], [])

    def test_diff_dumpsys_detects_state_leak_and_counter_delta(self):
        res = bm.diff_dumpsys(
            SAMPLE_BEFORE,
            SAMPLE_AFTER_LEAK,
            section="Wake Locks",
            normalize=True,
            target="power",
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["identical"])
        self.assertGreater(res["added_count"], 0)
        self.assertIn("OemCarService:VhalSync", res["unified_diff"])
        self.assertEqual(len(res["leak_warnings"]), 1)
        self.assertEqual(res["leak_warnings"][0]["before"], 1)
        self.assertEqual(res["leak_warnings"][0]["after"], 2)
        self.assertEqual(res["leak_warnings"][0]["delta"], 1)
        self.assertIn("Potential State/Resource Leak", res["markdown"])

    @patch("web.ai.bugs.dumpsys_compare.time.sleep", return_value=None)
    @patch("web.ai.bugs.dumpsys_compare.subprocess.run")
    def test_run_3step_dumpsys_compare_order_and_shell_false(self, mock_run, _mock_sleep):
        mock_run.side_effect = [
            MagicMock(returncode=0, stdout=SAMPLE_BEFORE, stderr=""),
            MagicMock(returncode=0, stdout="Injected OK", stderr=""),
            MagicMock(returncode=0, stdout=SAMPLE_AFTER_LEAK, stderr=""),
        ]
        res = bm.run_3step_dumpsys_compare(
            target="power",
            step_cmd="cmd car_service inject-vhal-event 291504647 1",
            serial="EMULATOR-5554",
            section="Wake Locks",
            normalize=True,
            wait_s=0.5,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(mock_run.call_count, 3)

        c0, c1, c2 = mock_run.call_args_list
        self.assertEqual(c0.args[0], ["adb", "-s", "EMULATOR-5554", "shell", "dumpsys", "power"])
        self.assertFalse(c0.kwargs.get("shell"))
        self.assertEqual(
            c1.args[0],
            ["adb", "-s", "EMULATOR-5554", "shell", "cmd car_service inject-vhal-event 291504647 1"],
        )
        self.assertFalse(c1.kwargs.get("shell"))
        self.assertEqual(c2.args[0], ["adb", "-s", "EMULATOR-5554", "shell", "dumpsys", "power"])
        self.assertFalse(c2.kwargs.get("shell"))

        self.assertEqual(res["step_result"]["stdout"], "Injected OK")
        self.assertEqual(len(res["diff"]["leak_warnings"]), 1)


class TestDetectorGapRegressions(unittest.TestCase):
    """Regression tests for DESIGN.md §6.1 Known Detector Gaps G1–G5."""

    def test_g1_counters_scoped_by_parent_header(self):
        before = "Listeners:\n  count=1\nClients:\n  count=3\n"
        after = "Listeners:\n  count=5\nClients:\n  count=3\n"
        deltas, leaks = bm.detect_counter_deltas(before, after)
        self.assertEqual(len(leaks), 1)
        self.assertEqual(leaks[0]["label"], "Listeners: count")
        self.assertEqual((leaks[0]["before"], leaks[0]["after"]), (1, 5))
        self.assertEqual(len(deltas), 1)

    def test_g1_duplicate_labels_do_not_overwrite(self):
        before = "Svc:\n  size=1\n  size=2\n"
        after = "Svc:\n  size=1\n  size=7\n"
        _, leaks = bm.detect_counter_deltas(before, after)
        self.assertEqual(len(leaks), 1)
        self.assertEqual(leaks[0]["label"], "Svc: size #2")
        self.assertEqual(leaks[0]["delta"], 5)

    def test_g2_flat_section_extracts_body(self):
        flat = (
            "CarAudioService\n"
            "Run in legacy mode? false\n"
            "focus holders: 1\n"
            "CarPowerManagementService\n"
            "mCurrentState=ON\n"
        )
        sec, found = bm.extract_dumpsys_section(flat, "CarAudioService")
        self.assertTrue(found)
        self.assertIn("focus holders: 1", sec)
        self.assertNotIn("mCurrentState", sec)

    def test_g3_logcat_retry_storm_detected(self):
        ok = "I Svc: retry connect\n" * 1
        fail = "I Svc: retry connect\n" * 50
        d = bm.analyze_logcat_diff(ok, fail)
        self.assertEqual(d["frequency_anomaly_count"], 1)
        self.assertEqual(d["frequency_anomalies"][0]["fail_count"], 50)
        self.assertIn("Frequency Anomalies", d["markdown"])

        # Normal variance must NOT be flagged
        d2 = bm.analyze_logcat_diff("I Svc: retry connect\n" * 3, "I Svc: retry connect\n" * 6)
        self.assertEqual(d2["frequency_anomaly_count"], 0)

    def test_g4_dangerous_cmd_subcommands_blocked(self):
        for bad in (
            "cmd package uninstall com.oem.app",
            "cmd settings put global airplane_mode_on 1",
            "cmd user remove 10",
            "cmd car_service inject-key 24 && cmd package clear com.oem.app",
            "waitx",
        ):
            _, err = bm.validate_step_cmd(bad)
            self.assertNotEqual(err, "", f"Expected rejection for {bad!r}")
        for good in ("cmd car_service emulate-driving-state drive", "cmd package list packages", "cmd audio get-volume 3"):
            _, err = bm.validate_step_cmd(good)
            self.assertEqual(err, "", f"Expected allow for {good!r}: {err}")

    @patch("web.ai.bugs.logcat_diff.subprocess.run")
    def test_g5_pull_logcat_supports_serial(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="E Tag: boom", stderr="")
        txt, err = bm.pull_adb_logcat_snippet(lines_limit=50, serial="emulator-5556")
        self.assertEqual(err, "")
        self.assertEqual(txt, "E Tag: boom")
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[:3], ["adb", "-s", "emulator-5556"])
        self.assertIn("logcat", cmd)


class TestDumpsysCompareRoutes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo_root = Path(self._tmp.name)
        self._patch_dir = patch.object(bm, "_repo_root", return_value=self.repo_root)
        self._patch_dir.start()

        app = Flask(__name__)
        app.register_blueprint(bm.bugs_bp)
        self.client = app.test_client()

    def tearDown(self):
        self._patch_dir.stop()
        self._tmp.cleanup()

    def test_scratch_compare_dumpsys_route(self):
        resp = self.client.post(
            "/api/bugs/_scratch/compare-dumpsys",
            json={
                "mode": "manual",
                "target": "power",
                "section": "Wake Locks",
                "normalize": True,
                "before_text": SAMPLE_BEFORE,
                "after_text": SAMPLE_AFTER_LEAK,
            },
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["diff"]["identical"])
        self.assertEqual(len(data["diff"]["leak_warnings"]), 1)

    def test_compare_dumpsys_appends_to_bug_evidence(self):
        bug, err = bm.create_bug({"title": "WakeLock leak on VHAL sync", "severity": "P1"})
        self.assertEqual(err, "")
        slug = bug["meta"]["slug"]

        resp = self.client.post(
            f"/api/bugs/{slug}/compare-dumpsys",
            json={
                "mode": "manual",
                "target": "power",
                "section": "Wake Locks",
                "normalize": True,
                "before_text": SAMPLE_BEFORE,
                "after_text": SAMPLE_AFTER_LEAK,
                "append_stage": "evidence",
            },
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        ev_md = data["bug"]["artifacts"]["evidence"]
        self.assertIn("Dumpsys Diff (BEFORE vs AFTER)", ev_md)
        self.assertIn("OemCarService:VhalSync", ev_md)

    @patch("web.ai.bugs.dumpsys_compare.subprocess.run")
    def test_capture_and_run_step_routes(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout=SAMPLE_BEFORE, stderr="")
        r1 = self.client.post("/api/bugs/dumpsys/capture", json={"target": "power"})
        self.assertEqual(r1.status_code, 200)
        self.assertIn("Wake Locks: size=1", r1.get_json()["text"])

        r_bad = self.client.post("/api/bugs/dumpsys/run-step", json={"step_cmd": "rm -rf /"})
        self.assertEqual(r_bad.status_code, 400)
        self.assertFalse(r_bad.get_json()["ok"])

    def test_bad_numeric_inputs_return_400_not_500(self):
        r = self.client.post("/api/bugs/dumpsys/run-step", json={"step_cmd": "rm -rf /", "wait_s": "abc", "timeout_s": "xyz"})
        self.assertEqual(r.status_code, 400)
        r2 = self.client.post("/api/bugs/dumpsys/capture", json={"target": "", "timeout_s": "bad"})
        self.assertEqual(r2.status_code, 400)

    def test_append_to_approved_evidence_is_rejected(self):
        bug, err = bm.create_bug({"title": "Approved evidence lock"})
        self.assertEqual(err, "")
        slug = bug["meta"]["slug"]
        _, err_ap = bm.update_bug_artifact(slug, "evidence", content="# Evidence\n", stage_state="approved")
        self.assertEqual(err_ap, "")
        resp = self.client.post(
            f"/api/bugs/{slug}/compare-dumpsys",
            json={"before_text": SAMPLE_BEFORE, "after_text": SAMPLE_AFTER_LEAK, "append_stage": "evidence"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("read-only", resp.get_json()["error"])
        # AI Agent tool must also respect the lock
        out = bm._tool_bug_write_artifact({"slug": slug, "stage": "evidence", "content": "tampered"})
        self.assertIn("[ERROR]", out)

    def test_load_presets_from_real_repo_configs_and_overlay(self):
        # Verify real repo config/cli/*.config parses cleanly & filters unsafe multi_cli groups
        real_root = Path(__file__).resolve().parent.parent
        res = bm.load_dumpsys_presets(real_root)
        self.assertTrue(res["ok"])

        target_ids = {t["id"]: t["target"] for t in res["dumpsys_targets"]}
        self.assertIn("audio", target_ids)
        self.assertEqual(target_ids["car-service"], "car_service --services CarAudioService")
        # Pipe '| grep ...' must be stripped so diff_dumpsys gets clean raw output
        self.assertNotIn("|", target_ids.get("car-audio", ""))

        step_ids = {s["id"]: s["cmd"] for s in res["step2_presets"]}
        self.assertIn("car:drive", step_ids)
        self.assertIn("multi:audio-cycle", step_ids)
        self.assertIn("multi:media-mute-cycle", step_ids)
        # Dangerous/host multi_cli groups MUST be excluded
        for blocked_id in ("multi:remount-reboot", "multi:net-up", "multi:unittest", "multi:logcat-start"):
            self.assertNotIn(blocked_id, step_ids)

    def test_presets_route_supports_overlay_dumpsys(self):
        ov_dir = self.repo_root / "config" / "overlay" / "cli"
        ov_dir.mkdir(parents=True, exist_ok=True)
        (ov_dir / "const_dumpsys.config").write_text(
            'DUMP_GROUP_LIST=(\n  "oem-vhal :: Custom OEM VHAL dump"\n)\n'
            'DUMP_CMD_OEM_VHAL=(\n  "adb shell dumpsys activity service com.oem/.VhalSvc"\n)\n',
            encoding="utf-8",
        )
        r = self.client.get("/api/bugs/dumpsys/presets")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data["ok"])
        targets = {t["id"]: t["target"] for t in data["dumpsys_targets"]}
        self.assertEqual(targets.get("oem-vhal"), "activity service com.oem/.VhalSvc")


if __name__ == "__main__":
    unittest.main()
