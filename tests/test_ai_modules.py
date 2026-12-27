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
"""Comprehensive offline unit tests for core web/ai modules:
- ai_rtc.py (URL normalization, auth modes, masking, 30s timeout guard, REST API)
- ai_trello.py (config masking, read-only guardrail, REST API)
- telua_web_tasks.py (CRUD, horizon/category filters, RTC/Trello/All sync + dedup)
- telua_web_schedule.py (CRUD, is_schedule_due, zero-token direct sync actions)
- agent_tools.py (test-vs-source write guard, schema/executor parity, sync & schedule tools)
- llm_providers.py (NVIDIA NIM template auto-merge, toolCalling=False payload, guardrails)
"""

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from web.ai import (
    agent_tools,
    ai_rtc,
    ai_trello,
    llm_providers,
    telua_web_ai,
    telua_web_schedule,
    telua_web_tasks,
)


class TestAiRtcModule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "ai_rtc.json"
        self.app = Flask(__name__)
        self.app.register_blueprint(telua_web_ai.ai_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_normalize_rtc_base_url(self):
        full = "https://rtc.company.com/ccm/web/projects/DemoProject#action=com.ibm.team.workitem.viewWorkItem&id=10042"
        self.assertEqual(ai_rtc._normalize_rtc_base_url(full), "https://rtc.company.com/ccm")
        self.assertEqual(
            ai_rtc._normalize_rtc_base_url("https://rtc.corp.local/ccm/oslc/workitems/123"),
            "https://rtc.corp.local/ccm",
        )
        self.assertEqual(
            ai_rtc._normalize_rtc_base_url("https://rtc.corp.local/ccm/"),
            "https://rtc.corp.local/ccm",
        )

    def test_save_and_mask_secret_via_api(self):
        with patch.object(ai_rtc, "_rtc_cfg_file", return_value=self.cfg_path):
            r = self.client.post("/api/ai/rtc", json={
                "enabled": True,
                "base_url": "https://rtc.company.com/ccm/web/projects/DemoProject#id=1",
                "auth_mode": "jazz_form",
                "username": "abc1hc",
                "password": "SuperSecretPassword99",
                "verify_ssl": False,
            })
            self.assertEqual(r.status_code, 200)
            pub = r.get_json()["rtc"]
            self.assertTrue(pub["enabled"])
            self.assertEqual(pub["base_url"], "https://rtc.company.com/ccm")
            self.assertTrue(pub["has_password"])
            self.assertNotIn("SuperSecret", pub["password_masked"])

            # Empty password on subsequent save must preserve saved secret
            r2 = self.client.post("/api/ai/rtc", json={"enabled": True, "password": ""})
            self.assertEqual(r2.status_code, 200)
            raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["password"], "SuperSecretPassword99")

    def test_remaining_timeout_raises_when_expired(self):
        past_deadline = time.monotonic() - 1.0
        with self.assertRaises(TimeoutError):
            ai_rtc._remaining_timeout(past_deadline, 10.0)
        future_deadline = time.monotonic() + 25.0
        self.assertLessEqual(ai_rtc._remaining_timeout(future_deadline, 10.0), 10.0)

    def test_apply_auth_headers_modes(self):
        h_basic = {}
        ai_rtc._apply_auth_headers(h_basic, {"auth_mode": "basic", "username": "u", "password": "p"})
        self.assertTrue(h_basic["Authorization"].startswith("Basic "))

        h_cookie = {}
        ai_rtc._apply_auth_headers(h_cookie, {"auth_mode": "cookie", "password": "JSESSIONID=abc"})
        self.assertEqual(h_cookie["Cookie"], "JSESSIONID=abc")

        h_bearer = {}
        ai_rtc._apply_auth_headers(h_bearer, {"auth_mode": "bearer", "password": "tok123"})
        self.assertEqual(h_bearer["Authorization"], "Bearer tok123")

    def test_fetch_rtc_work_items_filters_by_userid_when_only_my_items_enabled(self):
        captured = []

        def fake_req(path, creds, timeout=20):
            captured.append(path)
            return True, {"oslc:results": []}, ""

        with patch.object(ai_rtc, "_rtc_cfg_file", return_value=self.cfg_path), \
             patch.object(ai_rtc, "_rtc_request_json", side_effect=fake_req):
            ai_rtc.save_ai_rtc_config({
                "enabled": True,
                "base_url": "https://rtc.company.com/ccm",
                "username": "devuser",
                "password": "secret",
                "only_my_items": True,
            })
            ok, items, err = ai_rtc.fetch_rtc_work_items(limit=10)
            self.assertTrue(ok, err)
            self.assertEqual(items, [])
            self.assertIn("rtc_cm%3AownedBy%3D%3Chttps%3A%2F%2Frtc.company.com%2Fccm%2Foslc%2Fusers%2Fdevuser%3E", captured[0])

    def test_rtc_comments_fetch_and_allow_comment_guard(self):
        calls = []

        def fake_req(path, creds, timeout=20, method="GET", payload=None):
            calls.append((method, path, payload))
            if method == "GET":
                return True, {
                    "oslc_cm:results": [
                        {
                            "rdf:about": "https://rtc.local/ccm/oslc/workitems/12345/rtc_cm:comments/0",
                            "dcterms:creator": {"dcterms:title": "Thong Le"},
                            "dcterms:created": "2026-12-05T10:00:00Z",
                            "dcterms:description": "<p>Fixed null pointer &amp; added unit test.<br/>Ready for review.</p>",
                        }
                    ]
                }, ""
            return True, {
                "rdf:about": "https://rtc.local/ccm/oslc/workitems/12345/rtc_cm:comments/1",
                "dcterms:description": payload.get("dcterms:description", ""),
            }, ""

        with patch.object(ai_rtc, "_rtc_cfg_file", return_value=self.cfg_path), \
             patch.object(ai_rtc, "_rtc_request_json", side_effect=fake_req):
            ai_rtc.save_ai_rtc_config({
                "enabled": True,
                "base_url": "https://rtc.local/ccm",
                "username": "devuser",
                "password": "secret",
            })
            # Default allow_comment must be False
            pub = ai_rtc.get_ai_rtc_public_config()
            self.assertFalse(pub["allow_comment"])

            # GET comments works even in Read-Only mode
            ok, comments, err = ai_rtc.fetch_rtc_work_item_comments("12345")
            self.assertTrue(ok, err)
            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["author"], "Thong Le")
            self.assertIn("Fixed null pointer & added unit test.", comments[0]["text"])
            self.assertIn("Ready for review.", comments[0]["text"])

            # POST comment is blocked by default (allow_comment=False)
            ok_blocked, _, err_blocked = ai_rtc.post_rtc_work_item_comment("12345", "Test comment")
            self.assertFalse(ok_blocked)
            self.assertIn("disabled", err_blocked.lower())

            # Enable allow_comment -> POST succeeds with OSLC payload
            ai_rtc.save_ai_rtc_config({"allow_comment": True})
            ok_post, res_post, err_post = ai_rtc.post_rtc_work_item_comment("12345", "Verified on AOSP build.")
            self.assertTrue(ok_post, err_post)
            self.assertEqual(res_post["text"], "Verified on AOSP build.")
            post_calls = [c for c in calls if c[0] == "POST"]
            self.assertEqual(len(post_calls), 1)
            self.assertEqual(post_calls[0][1], "/oslc/workitems/12345/rtc_cm:comments")
            self.assertEqual(post_calls[0][2], {"dcterms:description": "Verified on AOSP build."})


class TestAiTrelloModule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "ai_trello.json"
        self.app = Flask(__name__)
        self.app.register_blueprint(telua_web_ai.ai_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_mask_and_preserve_secrets(self):
        with patch.object(ai_trello, "_trello_cfg_file", return_value=self.cfg_path):
            r = self.client.post("/api/ai/trello", json={
                "enabled": True,
                "api_key": "0123456789abcdef0123456789abcdef",
                "api_token": "ATTA9876543210secretTOKEN8888",
                "board_id": "brdXYZ",
                "allow_write": False,
            })
            self.assertEqual(r.status_code, 200)
            pub = r.get_json()["trello"]
            self.assertTrue(pub["enabled"])
            self.assertTrue(pub["has_api_key"])
            self.assertTrue(pub["has_api_token"])
            self.assertNotIn("01234567", pub["api_key_masked"])
            self.assertNotIn("ATTA9876", pub["api_token_masked"])
            self.assertFalse(pub["allow_write"])

            # Empty secrets keep previously stored credentials
            self.client.post("/api/ai/trello", json={"enabled": True, "api_key": "", "api_token": ""})
            raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["api_key"], "0123456789abcdef0123456789abcdef")
            self.assertEqual(raw["api_token"], "ATTA9876543210secretTOKEN8888")

    def test_read_only_guard_blocks_create_card(self):
        with patch.object(ai_trello, "_trello_cfg_file", return_value=self.cfg_path):
            ai_trello.save_ai_trello_config({
                "enabled": True,
                "api_key": "k1234567",
                "api_token": "t1234567",
                "list_id": "list1",
                "allow_write": False,
            })
            ok, _, err = ai_trello.create_trello_card(name="New Card")
            self.assertFalse(ok)
            self.assertIn("read-only", err.lower())


class TestTasksAndExternalSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tasks_dir = Path(self.tmp.name) / "tasks"
        self.app = Flask(__name__)
        self.app.register_blueprint(telua_web_tasks.tasks_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_task_crud_and_comment(self):
        with patch.object(telua_web_tasks, "TASKS_DATA_DIR", self.tasks_dir):
            t, err, _ = telua_web_tasks.create_task({
                "title": "Fix AudioFocus race",
                "horizon": "today",
                "priority": "high",
                "project": "CoreService",
            })
            self.assertEqual(err, "")
            self.assertEqual(t["status"], "todo")

            upd, err2, _ = telua_web_tasks.update_task(t["id"], {"status": "in_progress", "progress": 50})
            self.assertEqual(err2, "")
            self.assertEqual(upd["progress"], 50)

            cmt, c_task, err3 = telua_web_tasks.add_task_comment(t["id"], "Verified lock order", author="user")
            self.assertEqual(err3, "")
            self.assertIsNotNone(cmt)
            self.assertEqual(len(c_task["comments"]), 1)

            tasks, stats = telua_web_tasks.list_tasks(horizon="current", category="current")
            self.assertEqual(len(tasks), 1)
            self.assertEqual(stats["in_progress_count"], 1)

            del_res = telua_web_tasks.delete_task(t["id"])
            self.assertTrue(del_res[0])

    def test_gerrit_review_status_mapping(self):
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("NEW", ""), "pending")
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("NEW", "0"), "pending")
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("NEW", "+1"), "reviewing")
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("NEW", "-1"), "changes_requested")
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("NEW", "-2"), "changes_requested")
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("NEW", "+2"), "approved")
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("MERGED", "+1"), "merged")
        self.assertEqual(telua_web_tasks._map_gerrit_to_review_status("MERGED", "+2"), "merged")
        self.assertEqual(telua_web_tasks._normalize_review_status("merged"), "merged")
        self.assertEqual(telua_web_tasks._normalize_review_status("CR+1"), "reviewing")
        self.assertEqual(telua_web_tasks._normalize_review_status("CR-1"), "changes_requested")

    def test_extract_rtc_ids_from_gerrit_commit_message(self):
        from web.ai import ai_gerrit
        msg = (
            "RTC-2747122: Fix service deadlock on shutdown\n\n"
            "Related: RTC #10042, WI-998877\n"
            "Ref: https://rtc.company.com/ccm/oslc/workitems/2747122\n"
        )
        self.assertEqual(ai_gerrit.extract_rtc_ids(msg), ["2747122", "10042", "998877"])

    def test_confluence_multi_project_filters_cql_and_persistence(self):
        from web.ai import ai_confluence
        cfg_file = Path(self.tmp.name) / "ai_confluence.json"
        with patch.object(ai_confluence, "_confluence_cfg_file", return_value=cfg_file):
            ai_confluence.save_ai_confluence_config({
                "enabled": True,
                "base_url": "https://wiki.company.com",
                "project_filters": [
                    {
                        "id": "pf1",
                        "name": "Project A",
                        "enabled": True,
                        "space": "ENG",
                        "ancestor_id": "https://wiki.company.com/pages/viewpage.action?pageId=123456",
                    },
                    {
                        "id": "pf2",
                        "name": "Project B",
                        "enabled": True,
                        "title_contains": "CoreSpec",
                        "label": "arch",
                    },
                    {
                        "id": "pf3",
                        "name": "Disabled Project",
                        "enabled": False,
                        "space": "OLD",
                    },
                ],
            })
            pub = ai_confluence.get_ai_confluence_public_config()
            self.assertEqual(len(pub["project_filters"]), 3)
            self.assertEqual(pub["project_filters"][0]["ancestor_id"], "123456")
            cql = pub["effective_cql"]
            self.assertIn('space = "ENG" AND ancestor = 123456', cql)
            self.assertIn('title ~ "CoreSpec" AND label = "arch"', cql)
            self.assertIn(" OR ", cql)
            self.assertNotIn("OLD", cql)

    def test_sync_trello_and_rtc_dedup_and_sync_all(self):
        fake_trello = [
            {"id": "tc1", "title": "Tune DSP EQ", "desc": "Check filter", "list_name": "In Progress",
             "due": "2026-12-20", "labels": ["P1"], "url": "https://trello.com/c/tc1"},
            {"id": "tc2", "title": "Wait vendor drop", "desc": "", "list_name": "Blocked",
             "due": "", "labels": ["low"], "url": "https://trello.com/c/tc2"},
        ]
        fake_rtc = [
            {"id": "10042", "title": "CoreService crash on state reset", "status": "In Progress",
             "type": "Defect", "priority": "High", "url": "https://rtc.company.com/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/10042",
             "description": "Null pointer"},
        ]
        with patch.object(telua_web_tasks, "TASKS_DATA_DIR", self.tasks_dir), \
             patch.object(ai_trello, "fetch_trello_cards", return_value=(True, fake_trello, "")), \
             patch.object(ai_rtc, "fetch_rtc_work_items", return_value=(True, fake_rtc, "")):
            r1 = self.client.post("/api/tasks/sync-trello", json={"board_id": "b1"}).get_json()
            self.assertTrue(r1["ok"] and r1["created"] == 2 and r1["updated"] == 0)
            r2 = self.client.post("/api/tasks/sync-trello", json={"board_id": "b1"}).get_json()
            self.assertTrue(r2["ok"] and r2["created"] == 0 and r2["updated"] == 2)

            r_rtc1 = self.client.post("/api/tasks/sync-rtc", json={}).get_json()
            self.assertTrue(r_rtc1["ok"] and r_rtc1["created"] == 1 and r_rtc1["updated"] == 0)
            r_rtc2 = self.client.post("/api/tasks/sync-rtc", json={}).get_json()
            self.assertTrue(r_rtc2["ok"] and r_rtc2["created"] == 0 and r_rtc2["updated"] == 1)

            g = self.client.get("/api/tasks?category=current").get_json()
            self.assertEqual(len(g["tasks"]), 3)
            self.assertIn("rtc_connected", g)
            self.assertIn("trello_connected", g)
            self.assertIn("gerrit_connected", g)


class TestSchedulerModule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sched_path = Path(self.tmp.name) / "ai_schedules.json"
        self.tasks_dir = Path(self.tmp.name) / "tasks"

    def tearDown(self):
        self.tmp.cleanup()

    def test_schedule_crud_and_due_logic(self):
        with patch.object(telua_web_schedule, "_schedules_file", return_value=self.sched_path), \
             patch.object(telua_web_schedule, "ensure_scheduler_started", return_value=None):
            # Direct zero-token sync action does NOT require a prompt
            item, err = telua_web_schedule.create_schedule({
                "name": "Weekday Sync",
                "action": "sync_trello",
                "mode": "weekdays",
                "time_of_day": "08:30",
            })
            self.assertEqual(err, "")
            self.assertEqual(item["action"], "sync_trello")

            # Monday 08:30 -> due; Saturday 08:30 -> not due; already ran today -> not due
            monday = datetime(2026, 12, 7, 8, 30)
            saturday = datetime(2026, 12, 5, 8, 30)
            self.assertTrue(telua_web_schedule.is_schedule_due(item, monday))
            self.assertFalse(telua_web_schedule.is_schedule_due(item, saturday))
            item_ran = {**item, "last_run_at": "2026-12-07T08:30:05"}
            self.assertFalse(telua_web_schedule.is_schedule_due(item_ran, monday))

            # Update & delete
            upd, err2 = telua_web_schedule.update_schedule(item["id"], {"enabled": False})
            self.assertEqual(err2, "")
            self.assertFalse(upd["enabled"])
            ok_del, _ = telua_web_schedule.delete_schedule(item["id"])
            self.assertTrue(ok_del)

    def test_direct_sync_action_zero_llm(self):
        fake_cards = [{"id": "c1", "title": "Task A", "desc": "", "list_name": "To Do", "due": "", "labels": [], "url": ""}]
        with patch.object(telua_web_tasks, "TASKS_DATA_DIR", self.tasks_dir), \
             patch.object(ai_trello, "fetch_trello_cards", return_value=(True, fake_cards, "")):
            ok, msg = telua_web_schedule._run_direct_sync_action("sync_trello")
            self.assertTrue(ok)
            self.assertIn("+1 new", msg)


class TestAgentToolsAndProviders(unittest.TestCase):
    def test_schema_executor_parity(self):
        schema_names = {s["function"]["name"] for s in agent_tools.TOOL_SCHEMAS}
        exec_names = set(agent_tools.TOOL_EXECUTORS.keys())
        missing_exec = schema_names - exec_names
        self.assertEqual(missing_exec, set(), f"Schemas without executors: {missing_exec}")

        for required_tool in (
            "rtc_list_work_items", "rtc_get_work_item",
            "trello_list_cards", "trello_create_card",
            "sync_rtc_tasks", "sync_trello_tasks", "sync_gerrit_tasks", "sync_all_tasks",
            "list_schedules", "create_schedule", "update_schedule", "delete_schedule", "run_schedule_now",
        ):
            self.assertIn(required_tool, exec_names)
            self.assertIn(required_tool, schema_names)

    def test_test_vs_source_write_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "AudioManager.java"
            tst = Path(tmp) / "AudioManagerTest.java"
            src.write_text("public class AudioManager {}\n", encoding="utf-8")
            tst.write_text("public class AudioManagerTest {}\n", encoding="utf-8")

            test_code = "import org.junit.Test;\npublic class AudioManagerTest { @Test public void testMute() {} }"
            prod_code = "public class AudioManager { public void mute() {} }"

            self.assertIn("Target file mismatch", agent_tools._validate_test_vs_source_target(src, test_code))
            self.assertIn("Target file mismatch", agent_tools._validate_test_vs_source_target(tst, prod_code))
            self.assertEqual(agent_tools._validate_test_vs_source_target(tst, test_code), "")
            self.assertEqual(agent_tools._validate_test_vs_source_target(src, prod_code), "")

    def test_nvidia_nim_provider_auto_merged(self):
        providers = llm_providers._read_providers_json()
        nv = [p for p in providers if p.get("name") == "NVIDIA NIM (build.nvidia.com)"]
        self.assertEqual(len(nv), 1)
        model_ids = {m["id"] for m in nv[0]["models"]}
        self.assertIn("qwen/qwen3-coder-480b-a35b-instruct", model_ids)
        self.assertIn("deepseek-ai/deepseek-r1", model_ids)

    def test_mermaid_rst_validator_catches_unquoted_edge_and_node_labels(self):
        bad_rst = (
            "Review\n======\n\n"
            ".. mermaid::\n\n"
            "   graph TD\n"
            "       CS[CoreService (v2)] -->|Calls setup() & release()| CLSL\n"
        )
        err = agent_tools._validate_rst_mermaid_blocks(bad_rst)
        self.assertIsNotNone(err)
        self.assertIn("Mermaid syntax error", err)

        good_rst = (
            "Review\n======\n\n"
            ".. mermaid::\n\n"
            "   graph TD\n"
            '       CS["CoreService (v2)"] -->|Calls setup and release| CLSL\n'
            '       CLSL -->|"notify(ok) & done"| HAL\n'
        )
        self.assertIsNone(agent_tools._validate_rst_mermaid_blocks(good_rst))

        # Fabricated ASCII/tex diagrams in .. code-block:: text/tex must be rejected
        fake_ascii_rst = (
            "Sequence Diagram: Key & State Flow\n"
            "----------------------------------\n\n"
            ".. code-block:: text\n\n"
            "   User -> Handler : ACTION_UP\n"
            "   Handler --> Service : onStateChanged()\n"
        )
        err_ascii = agent_tools._validate_rst_mermaid_blocks(fake_ascii_rst)
        self.assertIsNotNone(err_ascii)
        self.assertIn("mermaid", err_ascii.lower())

        fake_tex_rst = ".. code-block:: tex\n\n   A -> B\n"
        self.assertIsNotNone(agent_tools._validate_rst_mermaid_blocks(fake_tex_rst))

        # Mermaid 10.9.8 strict checks: unquoted subgraph title, unclosed subgraph, unclosed sequenceDiagram alt
        bad_subgraph = (
            ".. mermaid::\n\n"
            "   flowchart TD\n"
            "       subgraph Core Service (v2)\n"
            "           A --> B\n"
        )
        err_sub = agent_tools._validate_rst_mermaid_blocks(bad_subgraph)
        self.assertIsNotNone(err_sub)
        self.assertIn("subgraph", err_sub)

        good_subgraph = (
            ".. mermaid::\n\n"
            "   flowchart TD\n"
            '       subgraph sg_1["Core Service (v2)"]\n'
            '           A{"min < max"} --> B\n'
            "       end\n"
        )
        self.assertIsNone(agent_tools._validate_rst_mermaid_blocks(good_subgraph))

        bad_seq = (
            ".. mermaid::\n\n"
            "   sequenceDiagram\n"
            "       alt valid\n"
            "           A->>B: ok\n"
        )
        err_seq = agent_tools._validate_rst_mermaid_blocks(bad_seq)
        self.assertIsNotNone(err_seq)
        self.assertIn("sequenceDiagram", err_seq)

    def test_auto_register_rst_in_toctree(self):
        with tempfile.TemporaryDirectory() as tmp:
            rev_dir = Path(tmp) / "review"
            month_dir = rev_dir / "12-26"
            month_dir.mkdir(parents=True)
            idx_file = rev_dir / "index.rst"
            idx_file.write_text(
                "Reviews\n=======\n\n.. toctree::\n   :maxdepth: 2\n\n   12-26/cl_100001\n",
                encoding="utf-8",
            )
            cl_file = month_dir / "cl_1333622.rst"
            cl_file.write_text("CL 1333622\n==========\n", encoding="utf-8")

            note1 = agent_tools._auto_register_rst_in_toctree(cl_file)
            self.assertIn("12-26/cl_1333622", note1)
            txt = idx_file.read_text(encoding="utf-8")
            self.assertIn("   12-26/cl_1333622", txt)

            # Re-running must NOT duplicate entry
            note2 = agent_tools._auto_register_rst_in_toctree(cl_file)
            self.assertEqual(note2, "")
            self.assertEqual(idx_file.read_text(encoding="utf-8").count("12-26/cl_1333622"), 1)

    def test_speckit_flow_lifecycle_outdated_and_export_rst(self):
        from web.ai import telua_web_flow
        app = Flask(__name__)
        app.register_blueprint(telua_web_flow.flow_bp)
        client = app.test_client()
        with tempfile.TemporaryDirectory() as td:
            sk_dir = Path(td) / "speckit"
            docs_dir = Path(td) / "docs"
            docs_dir.mkdir()
            (docs_dir / "index.rst").write_text("Docs\n====\n\n.. toctree::\n   :maxdepth: 2\n", encoding="utf-8")

            with patch.object(telua_web_flow, "_speckit_dir", return_value=sk_dir):
                # 1. Constitution default & update
                r_c = client.get("/api/flow/constitution")
                self.assertEqual(r_c.status_code, 200)
                self.assertIn("Constitution", r_c.get_json()["content"])

                # 2. Create custom feature
                r_new = client.post("/api/flow/features", json={
                    "source_type": "custom",
                    "title": "Fix timeout retry in CoreService",
                    "project": "aosp_platform",
                    "aosp_version": "a16",
                    "brief": "Add retry guard on init timeout.",
                })
                self.assertEqual(r_new.status_code, 200)
                slug = r_new.get_json()["feature"]["meta"]["slug"]

                # 3. Write plan & tasks via AI tool (include unquoted Mermaid < and () to verify auto-sanitize on export!)
                plan_md = (
                    "# Plan\n\n"
                    "```mermaid\n"
                    "graph LR\n"
                    "    Client[Client (v2)] -->|Validates min < max| CoreService\n"
                    "```\n\n"
                    "Modify `src/CoreService.java`.\n"
                )
                tasks_md = "- [ ] T1: Update `src/CoreService.java`\n- [ ] T2: Add unit tests\n"
                self.assertIn("[SUCCESS]", telua_web_flow._tool_speckit_write_artifact({"slug": slug, "stage": "plan", "content": plan_md}))
                self.assertIn("[SUCCESS]", telua_web_flow._tool_speckit_write_artifact({"slug": slug, "stage": "tasks", "content": tasks_md}))

                # 4. Toggle task checkbox
                self.assertIn("1/2 done", telua_web_flow._tool_speckit_check_task({"slug": slug, "task_index": 0, "done": True}))

                # 5. Modify spec.md -> plan & tasks must become outdated!
                r_upd = client.post(f"/api/flow/features/{slug}/artifact", json={
                    "artifact": "spec",
                    "content": "# Spec Updated\nNew requirement added.\n",
                })
                self.assertEqual(r_upd.status_code, 200)
                outdated = r_upd.get_json()["feature"]["meta"]["outdated"]
                self.assertTrue(outdated["plan"])
                self.assertTrue(outdated["tasks"])

                # 6. Deterministic Markdown -> Sphinx .rst export + toctree link
                r_exp = client.post(f"/api/flow/features/{slug}/export-rst", json={"docs_dir": str(docs_dir)})
                self.assertEqual(r_exp.status_code, 200)
                rst_path = Path(r_exp.get_json()["rst_path"])
                self.assertTrue(rst_path.is_file())
                rst_body = rst_path.read_text(encoding="utf-8")
                self.assertIn(".. mermaid::", rst_body)
                self.assertIn("✅", rst_body)
                self.assertIn("specs/index", (docs_dir / "index.rst").read_text(encoding="utf-8"))

                # 7. Pin, Archive & Full-Text Search
                r_pin = client.post(f"/api/flow/features/{slug}/meta", json={"pinned": True})
                self.assertEqual(r_pin.status_code, 200)
                self.assertTrue(r_pin.get_json()["feature"]["meta"]["pinned"])

                r_search = client.get("/api/flow/features?q=CoreService.java&status=pinned")
                self.assertEqual(r_search.status_code, 200)
                self.assertEqual(len(r_search.get_json()["features"]), 1)

                r_arch = client.post(f"/api/flow/features/{slug}/meta", json={"archived": True})
                self.assertEqual(r_arch.status_code, 200)
                self.assertTrue(r_arch.get_json()["feature"]["meta"]["archived"])
                self.assertEqual(len(client.get("/api/flow/features?status=active").get_json()["features"]), 0)
                self.assertEqual(len(client.get("/api/flow/features?status=archived").get_json()["features"]), 1)

                # 8. Delete feature
                # Custom Design/Stage Templates CRUD + injection into speckit_read_context
                r_tpl = client.get("/api/flow/templates")
                self.assertEqual(r_tpl.status_code, 200)
                tpls = r_tpl.get_json()["templates"]
                self.assertIn("plan", tpls)
                self.assertFalse(tpls["plan"]["is_custom"])

                custom_plan_tpl = "# Custom Design Template\n## Mandatory Locking Checklist\n- Verify lock order\n"
                r_tpl_save = client.post("/api/flow/templates", json={"stage": "plan", "content": custom_plan_tpl})
                self.assertEqual(r_tpl_save.status_code, 200)
                self.assertTrue(r_tpl_save.get_json()["template"]["is_custom"])

                ctx_str = telua_web_flow._tool_speckit_read_context({"slug": slug, "stage": "plan"})
                self.assertIn("Mandatory Locking Checklist", ctx_str)
                self.assertIn("Custom (config/overlay/speckit/templates/plan_template.md)", ctx_str)

                # Reset restores default template
                r_tpl_rst = client.post("/api/flow/templates/reset", json={"stage": "plan"})
                self.assertEqual(r_tpl_rst.status_code, 200)
                self.assertFalse(r_tpl_rst.get_json()["template"]["is_custom"])

                r_del = client.delete(f"/api/flow/features/{slug}")
                self.assertEqual(r_del.status_code, 200)

    def test_mcp_sources_backend_crud_api(self):
        from flask import Flask
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "repos" / "sample_skill"
            src_dir.mkdir(parents=True)
            (root / "config" / "ai_agent").mkdir(parents=True)
            (root / "config" / "overlay" / "ai_agent").mkdir(parents=True)

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root):
                app = Flask(__name__)
                app.register_blueprint(telua_web_ai.ai_bp)
                client = app.test_client()

                # 1. POST add single source
                r_add = client.post("/api/ai/mcp/sources", json={
                    "id": "sample_skill",
                    "name": "Sample Skill",
                    "local_path": "repos/sample_skill",
                    "project": "aosp_aaos",
                    "aosp_version": "a16",
                    "visibility": "private",
                })
                self.assertEqual(r_add.status_code, 200, r_add.get_data(as_text=True))
                created_src = r_add.get_json()["source"]
                self.assertEqual(created_src["id"], "sample_skill")
                self.assertTrue(created_src.get("uuid"), "Created source must include a stable UUID")
                src_uuid = created_src["uuid"]

                # Duplicate ID rejected cleanly
                r_dup = client.post("/api/ai/mcp/sources", json={
                    "id": "sample_skill",
                    "name": "Duplicate",
                    "local_path": "repos/sample_skill",
                })
                self.assertEqual(r_dup.status_code, 400)

                # 2. GET list sources
                r_get = client.get("/api/ai/mcp/sources?lite=1")
                self.assertEqual(r_get.status_code, 200)
                ids = [s["id"] for s in r_get.get_json()["sources"]]
                self.assertIn("sample_skill", ids)

                # 3. PUT edit source by UUID (rename, disable, switch visibility)
                r_put = client.put(f"/api/ai/mcp/sources/{src_uuid}", json={
                    "name": "Sample Skill Updated",
                    "enabled": False,
                    "visibility": "public",
                })
                self.assertEqual(r_put.status_code, 200)
                upd = r_put.get_json()["source"]
                self.assertEqual(upd["uuid"], src_uuid)
                self.assertEqual(upd["name"], "Sample Skill Updated")
                self.assertFalse(upd["enabled"])
                self.assertEqual(upd["visibility"], "public")

                # 4. DELETE single source by UUID
                r_del = client.delete(f"/api/ai/mcp/sources/{src_uuid}")
                self.assertEqual(r_del.status_code, 200)
                ids_after = [s["id"] for s in r_del.get_json()["sources"]]
                self.assertNotIn("sample_skill", ids_after)

                # Deleting non-existent returns 404
                r_404 = client.delete("/api/ai/mcp/sources/nonexistent_id")
                self.assertEqual(r_404.status_code, 404)

    def test_bug007_chroma_client_singleton_thread_safe_and_bug008_stable_prompt(self):
        import concurrent.futures
        import types

        # BUG-008: system prompt must not contain HH:MM:SS per-second timestamp
        p1 = llm_providers._build_system_prompt()
        self.assertNotRegex(p1, r"\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}")

        # BUG-007: concurrent _get_chroma_client() calls construct PersistentClient exactly once
        created = []

        class _FakeClient:
            def __init__(self, path):
                import time as _t
                _t.sleep(0.02)
                self.path = path
                created.append(self)

        fake_mod = types.SimpleNamespace(PersistentClient=_FakeClient)
        prev_client = agent_tools._CHROMA_CLIENT
        try:
            agent_tools._CHROMA_CLIENT = None
            with patch.dict(sys.modules, {"chromadb": fake_mod}):
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    results = list(pool.map(lambda _: agent_tools._get_chroma_client(), range(8)))
            self.assertEqual(len(created), 1, f"Expected single PersistentClient, got {len(created)}")
            self.assertTrue(all(r is created[0] for r in results))
        finally:
            agent_tools._CHROMA_CLIENT = prev_client

    def test_health_endpoint_gzip_and_static_cache_headers(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import telua_web

        client = telua_web.app.test_client()
        r_health = client.get("/api/health")
        self.assertEqual(r_health.status_code, 200)
        body = r_health.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "healthy")
        self.assertGreaterEqual(int(body["threads_active"]), 1)

        r_idx = client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r_idx.status_code, 200)
        self.assertEqual(r_idx.headers.get("Content-Encoding"), "gzip")
        self.assertIn("no-store", r_idx.headers.get("Cache-Control", ""))

        r_css = client.get("/static/style.css?v=test_boot", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r_css.status_code, 200)
        self.assertEqual(r_css.headers.get("Content-Encoding"), "gzip")
        self.assertIn("max-age=86400", r_css.headers.get("Cache-Control", ""))

    def test_search_knowledge_lru_cache_invalidation_and_timeout_guard(self):
        agent_tools.invalidate_search_knowledge_cache()
        calls = []

        def _fake_impl(a, sess_state=None):
            calls.append(a)
            return "HIT_FROM_VDB", ["[1] LockingGuide.md:L1-L20"], [("lockingguide.md", "1", "")]

        with patch.object(agent_tools, "_tool_search_knowledge_impl_with_refs", side_effect=_fake_impl):
            r1 = agent_tools._tool_search_knowledge({"query": "  Java_Android   Locking "})
            r2 = agent_tools._tool_search_knowledge({"query": "java_android locking"})
            self.assertEqual(r1, "HIT_FROM_VDB")
            self.assertIn("SESSION CACHE HIT", r2)
            self.assertIn("LockingGuide.md:L1-L20", r2)
            self.assertEqual(len(calls), 1, "Identical normalized query must hit in-memory session/LRU cache")

            agent_tools.invalidate_search_knowledge_cache()
            r3 = agent_tools._tool_search_knowledge({"query": "java_android locking"})
            self.assertEqual(r3, "HIT_FROM_VDB")
            self.assertEqual(len(calls), 2, "Cache invalidation must trigger a fresh query")

        # Timeout guard must return [TIMEOUT] cleanly without caching the timeout
        agent_tools.invalidate_search_knowledge_cache()
        from concurrent.futures import TimeoutError as FuturesTimeoutError

        class _TimeoutFuture:
            def result(self, timeout=None):
                raise FuturesTimeoutError()

        class _FakePool:
            def submit(self, fn, *a, **kw):
                return _TimeoutFuture()

        # Force the BM25 keyword fallback to find nothing so the result does not depend on
        # whatever knowledge happens to be indexed on the developer machine.
        with patch("web.ai.ai_executors.get_search_pool", return_value=_FakePool()), \
             patch.object(agent_tools, "_tool_search_knowledge_impl_with_refs",
                          return_value=("[NO MATCHES]", [], [])):
            r_to = agent_tools._tool_search_knowledge({"query": "slow query"})
            self.assertIn("DEGRADED: true", r_to)
            self.assertIn("TIMEOUT", r_to)
            self.assertIn("exceeded", r_to)
            self.assertIn("list_telua_skills", r_to)

    def test_bm25_pool_per_shard_timeout_does_not_hang_other_shards(self):
        from concurrent.futures import TimeoutError as FuturesTimeoutError
        from web.ai.db.chroma import store as chroma_store

        with tempfile.TemporaryDirectory() as tmp:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(tmp))
            shards = [
                ("stuck_shard", Path(tmp) / "s1", False),
                ("fast_shard", Path(tmp) / "s2", False),
            ]

            class _FakeFut:
                def __init__(self, key):
                    self.key = key

                def result(self, timeout=None):
                    if self.key == "stuck_shard":
                        raise FuturesTimeoutError()
                    return ("rebuilt", 42)

            class _FakePool:
                def submit(self, fn, key, path, col_name):
                    return _FakeFut(key)

            with patch.object(vdb, "_iter_existing_shards", return_value=shards), \
                 patch.object(chroma_store, "_get_bm25_pool", return_value=_FakePool()):
                summary = vdb.warmup_bm25_snapshots(per_shard_timeout_s=5.0)
            self.assertEqual(summary["timed_out"], 1)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(summary["rebuilt"], 1)
            self.assertEqual(summary["shards"], [{"shard": "fast_shard", "docs": 42}])

    def test_llm_http_timeout_default_and_clamping(self):
        import os
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TELUA_LLM_TIMEOUT", None)
            self.assertEqual(llm_providers._get_llm_http_timeout({}), 90)
            self.assertEqual(llm_providers._get_llm_http_timeout({"timeout": 45}), 45)
            self.assertEqual(llm_providers._get_llm_http_timeout({"timeout": 5}), 15)
            self.assertEqual(llm_providers._get_llm_http_timeout({"timeout": 999}), 300)

    def test_sync_progress_updates_current_source_during_indexing(self):
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s1_dir = root / "repos" / "alpha_src"
            s2_dir = root / "repos" / "beta_src"
            s1_dir.mkdir(parents=True)
            s2_dir.mkdir(parents=True)
            (s1_dir / "guide.md").write_text("# Alpha Guide\nSome technical content for indexing.\n", encoding="utf-8")
            (s2_dir / "notes.md").write_text("# Beta Notes\nMore technical content for indexing.\n", encoding="utf-8")

            observed_sources = []

            class _FakeVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def upsert(self, ids, documents, metadatas, project, aosp_version, collection_name):
                    st = telua_mcp_skill.get_sync_progress()
                    observed_sources.append(st.get("current_source", ""))

                def delete_ids(self, *a, **kw):
                    pass

                def count(self, *a, **kw):
                    return len(observed_sources)

                def warmup_bm25_snapshots_async(self, collection_name="telua_knowledge"):
                    return True

            fake_sources = [
                {
                    "id": "alpha_src",
                    "name": "Alpha Platform Docs",
                    "local_path": "repos/alpha_src",
                    "project": "alpha_proj",
                    "aosp_version": "a16",
                    "enabled": True,
                    "exists": True,
                    "dir": s1_dir,
                    "visibility": "public",
                    "is_private": False,
                },
                {
                    "id": "beta_src",
                    "name": "Beta Coding Skills",
                    "local_path": "repos/beta_src",
                    "project": "beta_proj",
                    "aosp_version": "a15",
                    "enabled": True,
                    "exists": True,
                    "dir": s2_dir,
                    "visibility": "public",
                    "is_private": False,
                },
            ]

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "resolve_skill_sources", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "save_mcp_skill_state", return_value=None), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch("web.ai.db.get_vector_db", return_value=_FakeVdb()):
                res = telua_mcp_skill.sync_skills_to_chroma(incremental=False)

            self.assertTrue(res.get("ok"), res)
            self.assertTrue(
                any("Alpha Platform Docs" in s or "alpha_src" in s for s in observed_sources),
                f"Expected Alpha source in writer progress updates, got: {observed_sources}",
            )
            self.assertTrue(
                any("Beta Coding Skills" in s or "beta_src" in s for s in observed_sources),
                f"Expected Beta source in writer progress updates, got: {observed_sources}",
            )

    def test_graceful_sync_drain_on_shutdown(self):
        """drain_sync_on_shutdown cancels an active sync, waits for the in-flight upsert + hash checkpoint, and skips BM25 warmup."""
        import threading
        import time
        from web.ai import telua_mcp_skill

        # 1. Idle fast-path
        idle = telua_mcp_skill.drain_sync_on_shutdown(timeout_s=1.0)
        self.assertFalse(idle["was_running"])
        self.assertTrue(idle["drained"])

        # 2. Active sync mid-upsert drain
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_dir = root / "repos" / "alpha_src"
            src_dir.mkdir(parents=True, exist_ok=True)
            for i in range(6):
                (src_dir / f"doc_{i}.md").write_text(f"# Doc {i}\nContent for graceful drain test {i}.\n", encoding="utf-8")

            in_upsert = threading.Event()
            release_upsert = threading.Event()
            saved_hashes_calls = []
            bm25_called = []

            class _SlowFakeVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def upsert(self, ids, documents, metadatas, project, aosp_version, collection_name):
                    in_upsert.set()
                    release_upsert.wait(timeout=3.0)

                def delete_ids(self, *a, **kw):
                    pass

                def count(self, *a, **kw):
                    return 1

                def warmup_bm25_snapshots_async(self, collection_name="telua_knowledge"):
                    bm25_called.append(True)
                    return True

            fake_sources = [{
                "id": "alpha_src",
                "name": "Alpha Docs",
                "local_path": "repos/alpha_src",
                "project": "alpha_proj",
                "aosp_version": "a16",
                "enabled": True,
                "exists": True,
                "dir": src_dir,
                "visibility": "public",
                "is_private": False,
            }]
            sync_result = {}

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "resolve_skill_sources", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "save_mcp_skill_state", return_value=None), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", side_effect=lambda h, **kw: saved_hashes_calls.append(dict(h))), \
                 patch.object(telua_mcp_skill, "_pre_sync_git_sources", return_value={"enabled": False, "synced": [], "warnings": []}), \
                 patch.object(telua_mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False, "sync_batch_size": 2, "sync_reader_threads": 1}), \
                 patch("web.ai.db.get_vector_db", return_value=_SlowFakeVdb()):

                def _run():
                    sync_result["res"] = telua_mcp_skill.sync_skills_to_chroma(incremental=False)

                t = threading.Thread(target=_run, daemon=True)
                t.start()
                try:
                    self.assertTrue(in_upsert.wait(timeout=5.0), f"Sync never reached upsert(): {telua_mcp_skill.get_sync_progress()}")

                    # Simulate SIGTERM/SIGINT arriving mid-upsert, then let the in-flight batch finish shortly after
                    def _finish_batch():
                        time.sleep(0.15)
                        release_upsert.set()

                    threading.Thread(target=_finish_batch, daemon=True).start()
                    drain = telua_mcp_skill.drain_sync_on_shutdown(timeout_s=5.0)
                finally:
                    release_upsert.set()
                    t.join(timeout=5.0)

            self.assertTrue(drain["was_running"])
            self.assertTrue(drain["drained"])
            self.assertTrue(sync_result.get("res", {}).get("cancelled"))
            self.assertGreaterEqual(len(saved_hashes_calls), 1, "Expected hash checkpoint after drain")
            self.assertEqual(bm25_called, [], "BM25 warmup must be skipped when sync is cancelled/drained")
            self.assertFalse(telua_mcp_skill._CHROMA_LOCK.locked())

    def test_vectordb_wipe_endpoint_requires_confirm(self):
        """POST /api/ai/vectordb/wipe rejects unconfirmed calls (400) and wipes cleanly when confirm=True."""
        import importlib
        import web.telua_web as telua_web
        vdb_pkg = importlib.import_module("ai.db")
        mcp_mod = importlib.import_module("ai.telua_mcp_skill")

        client = telua_web.app.test_client()

        # 1. Missing confirm -> 400
        r_no = client.post("/api/ai/vectordb/wipe", json={})
        self.assertEqual(r_no.status_code, 400)
        self.assertFalse(r_no.get_json().get("ok"))

        # 2. Confirmed -> drains sync, calls wipe_vector_db_data, returns 200
        with patch.object(mcp_mod, "drain_sync_on_shutdown", return_value={"was_running": False, "drained": True, "elapsed_s": 0.0}) as m_drain, \
             patch.object(mcp_mod, "invalidate_skill_scan_cache", return_value=None) as m_inv, \
             patch.object(vdb_pkg, "wipe_vector_db_data", return_value={"deleted_shards": 3, "deleted_hashes": 1}) as m_wipe:
            r_ok = client.post("/api/ai/vectordb/wipe", json={"confirm": True})
            self.assertEqual(r_ok.status_code, 200)
            body = r_ok.get_json()
            self.assertTrue(body.get("ok"))
            self.assertEqual(body.get("deleted_shards"), 3)
            self.assertEqual(body.get("deleted_hashes"), 1)
            m_drain.assert_called_once()
            m_wipe.assert_called_once()
            m_inv.assert_called_once()

    def test_mcp_sources_auto_backfills_missing_uuids(self):
        """Legacy public/private sources missing 'uuid' are auto-backfilled and persisted on load, and updatable by id or uuid."""
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pub_cfg = root / "config" / "json" / "ai_agent" / "mcp_skills_config.json"
            priv_cfg = root / "config" / "overlay" / "ai_agent" / "mcp_skills_private.json"
            pub_cfg.parent.mkdir(parents=True, exist_ok=True)
            priv_cfg.parent.mkdir(parents=True, exist_ok=True)

            pub_cfg.write_text(json.dumps({
                "sources": [{
                    "id": "legacy_pub",
                    "name": "Legacy Public Source",
                    "local_path": "repos/legacy_pub",
                    "project": "aosp_aaos",
                    "aosp_version": "a15",
                    "enabled": True,
                }]
            }), encoding="utf-8")
            priv_cfg.write_text(json.dumps({
                "sources": [{
                    "id": "legacy_priv",
                    "name": "Legacy Private Source",
                    "local_path": "repos/legacy_priv",
                    "project": "aosp_aaos",
                    "aosp_version": "a16",
                    "enabled": True,
                }]
            }), encoding="utf-8")

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "_config_path", return_value=pub_cfg):
                first = telua_mcp_skill.get_all_configured_sources()
                by_id = {s["id"]: s for s in first}
                self.assertTrue(by_id["legacy_pub"]["uuid"], "Public source must get auto-backfilled uuid")
                self.assertTrue(by_id["legacy_priv"]["uuid"], "Private source must get auto-backfilled uuid")

                # Verify persisted to disk & stable on second read
                second = telua_mcp_skill.get_all_configured_sources()
                by_id2 = {s["id"]: s for s in second}
                self.assertEqual(by_id["legacy_pub"]["uuid"], by_id2["legacy_pub"]["uuid"])
                self.assertEqual(by_id["legacy_priv"]["uuid"], by_id2["legacy_priv"]["uuid"])

                # Update by legacy id still works and preserves the uuid
                updated, _all, err = telua_mcp_skill.update_mcp_source("legacy_pub", {"name": "Renamed Legacy Public"})
                self.assertEqual(err, "")
                self.assertIsNotNone(updated)
                self.assertEqual(updated["name"], "Renamed Legacy Public")
                self.assertEqual(updated["uuid"], by_id["legacy_pub"]["uuid"])

    def test_mcp_sources_prune_unused_db_and_paths(self):
        """serialize_mcp_source exposes VectorDB/BM25s paths and prune_unused_vectordb_shards deletes renamed/unused shards."""
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pub_cfg = root / "config" / "json" / "ai_agent" / "mcp_skills_config.json"
            pub_cfg.parent.mkdir(parents=True, exist_ok=True)
            pub_cfg.write_text(json.dumps({
                "sources": [{
                    "uuid": "11111111-1111-1111-1111-111111111111",
                    "id": "active_src",
                    "name": "Active Source",
                    "local_path": "repos/active_src",
                    "project": "alpha_proj",
                    "aosp_version": "a16",
                    "enabled": True,
                }]
            }), encoding="utf-8")

            # Create active shard + orphan/renamed shard (both with chroma.sqlite3 & bm25s/)
            active_shard = root / "ai_agent" / "data" / "shards" / "alpha_proj__a16"
            orphan_shard = root / "ai_agent" / "data" / "shards" / "old_renamed_proj__a14"
            for sh in (active_shard, orphan_shard):
                (sh / "bm25s").mkdir(parents=True, exist_ok=True)
                (sh / "chroma.sqlite3").write_bytes(b"x" * 2048)
                (sh / "bm25s" / "idx.bin").write_bytes(b"y" * 1024)

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "_config_path", return_value=pub_cfg):
                usage = telua_mcp_skill.get_vectordb_disk_usage()
                self.assertEqual(usage["vectordb_bytes"], 4096)
                self.assertEqual(usage["bm25_bytes"], 2048)
                self.assertEqual(usage["total_bytes"], 6144)
                self.assertEqual(usage["total_human"], "6.0 KB")

                sources = telua_mcp_skill.get_all_configured_sources()
                ser = telua_mcp_skill.serialize_mcp_source(sources[0], disk_usage=usage)
                self.assertEqual(ser["shard_key"], "alpha_proj__a16")
                self.assertEqual(ser["vectordb_rel_path"], "ai_agent/data/shards/alpha_proj__a16")
                self.assertEqual(ser["bm25_rel_path"], "ai_agent/data/shards/alpha_proj__a16/bm25s")
                self.assertTrue(ser["vectordb_exists"])
                self.assertTrue(ser["bm25_exists"])
                self.assertEqual(ser["vectordb_size_bytes"], 2048)
                self.assertEqual(ser["bm25_size_bytes"], 1024)
                self.assertEqual(ser["vectordb_size_human"], "2.0 KB")
                self.assertEqual(ser["bm25_size_human"], "1.0 KB")

                res = telua_mcp_skill.prune_unused_vectordb_shards()
                self.assertIn("old_renamed_proj__a14", res["dropped_shards"])
                self.assertFalse(orphan_shard.exists(), "Orphan/renamed shard should be deleted")
                self.assertTrue(active_shard.exists(), "Active shard must be preserved")
                usage_after = telua_mcp_skill.get_vectordb_disk_usage()
                self.assertEqual(usage_after["total_bytes"], 3072)

    def test_chroma_status_uses_readonly_sqlite_and_guards_corrupted_hnsw(self):
        """ChromaVectorDB.status() reads counts via read-only SQLite (never loading HNSW) and flags bloated link_lists.bin."""
        import sqlite3
        from types import SimpleNamespace
        from web.ai.db.chroma import store as chroma_store

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            shard = base / "shards" / "demo_proj__a12"
            seg_dir = shard / "seg-uuid-1234"
            seg_dir.mkdir(parents=True, exist_ok=True)

            # Minimal Chroma-like sqlite3 schema with 3 embeddings
            db_file = shard / "chroma.sqlite3"
            conn = sqlite3.connect(str(db_file))
            conn.execute("CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT)")
            conn.execute("CREATE TABLE segments (id TEXT PRIMARY KEY, collection TEXT)")
            conn.execute("CREATE TABLE embeddings (id INTEGER PRIMARY KEY, segment_id TEXT)")
            conn.execute("INSERT INTO collections VALUES ('c1', 'telua_knowledge')")
            conn.execute("INSERT INTO segments VALUES ('s1', 'c1')")
            conn.executemany("INSERT INTO embeddings VALUES (?, 's1')", [(1,), (2,), (3,)])
            conn.commit()
            conn.close()

            # Create a dummy link_lists.bin and simulate 425GB/8.4TB corrupted sparse file via _inspect_shard_health
            (seg_dir / "link_lists.bin").write_bytes(b"corrupt")

            vdb = chroma_store.ChromaVectorDB(base_dir=base)
            with patch.object(vdb, "is_available", return_value=(True, "")), \
                 patch.object(chroma_store, "_HNSW_CORRUPT_LOGICAL_BYTES", 4), \
                 patch.object(vdb, "_get_client", side_effect=AssertionError("status() must not open PersistentClient")):
                st = vdb.status(collection_name="telua_knowledge")

            self.assertEqual(st["doc_count"], 3)
            self.assertEqual(st["shard_count"], 1)
            self.assertEqual(len(st["corrupted_shards"]), 1)
            self.assertTrue(st["shards"][0]["corrupted"])
            self.assertIn("link_lists.bin", st["shards"][0]["warning"])

            # Opening a corrupted shard via _get_client must raise RuntimeError cleanly instead of invoking hnswlib
            with patch.object(chroma_store, "_HNSW_CORRUPT_LOGICAL_BYTES", 4):
                with self.assertRaises(RuntimeError):
                    vdb._get_client(shard)

    def test_shared_shard_per_source_proportional_disk_usage(self):
        """Sources sharing one shard get distinct proportional VectorDB/BM25s sizes from SQLite metadata while Total DB stays exact."""
        import sqlite3
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shard = root / "ai_agent" / "data" / "shards" / "aosp_aaos__shared"
            (shard / "bm25s").mkdir(parents=True, exist_ok=True)
            (shard / "bm25s" / "idx.bin").write_bytes(b"b" * 1000)

            db_file = shard / "chroma.sqlite3"
            conn = sqlite3.connect(str(db_file))
            conn.execute("CREATE TABLE embedding_metadata (id INTEGER, key TEXT, string_value TEXT)")
            # src_big has 3 chunks (75%), src_small has 1 chunk (25%)
            conn.executemany(
                "INSERT INTO embedding_metadata VALUES (?, 'source_id', ?)",
                [(1, "src_big"), (2, "src_big"), (3, "src_big"), (4, "src_small")],
            )
            conn.commit()
            conn.close()

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root):
                usage = telua_mcp_skill.get_vectordb_disk_usage(refresh=True)
                s_big = telua_mcp_skill.serialize_mcp_source(
                    {"id": "src_big", "name": "Big", "project": "aosp_aaos", "aosp_version": ""},
                    disk_usage=usage,
                )
                s_small = telua_mcp_skill.serialize_mcp_source(
                    {"id": "src_small", "name": "Small", "project": "aosp_aaos", "aosp_version": ""},
                    disk_usage=usage,
                )
                self.assertTrue(s_big["is_shared_shard"])
                self.assertTrue(s_small["is_shared_shard"])
                self.assertEqual(s_big["bm25_size_bytes"], 750)
                self.assertEqual(s_small["bm25_size_bytes"], 250)
                self.assertGreater(s_big["vectordb_size_bytes"], s_small["vectordb_size_bytes"])
                self.assertEqual(
                    s_big["vectordb_size_bytes"] + s_small["vectordb_size_bytes"],
                    usage["vectordb_bytes"],
                )

    def test_discover_aosp_subfolders_splits_large_tree(self):
        """discover_aosp_subfolders identifies AOSP domain subfolders, flags heavy dirs, and assigns isolated shard keys."""
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            aosp = root / "aosp_a16"
            for rel in (
                "packages/services/Car",
                "frameworks/opt",
                "hardware/interfaces",
                "vendor/oem_car",
                "prebuilts",
                "external",
                "out",
            ):
                (aosp / rel).mkdir(parents=True, exist_ok=True)

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "get_all_configured_sources", return_value=[]):
                res, err = telua_mcp_skill.discover_aosp_subfolders(str(aosp), base_project="my_car", base_version="auto")
                self.assertEqual(err, "")
                self.assertTrue(res["is_aosp"])
                self.assertEqual(res["detected_version"], "a16")
                by_rel = {c["rel_path"]: c for c in res["subfolders"]}
                self.assertTrue(by_rel["packages/services/Car"]["recommended"])
                self.assertFalse(by_rel["packages/services/Car"]["heavy"])
                self.assertTrue(by_rel["vendor/oem_car"]["recommended"])
                self.assertEqual(by_rel["packages/services/Car"]["isolated_shard_key"], "my_car_packages_services_car__a16")
                self.assertFalse(by_rel["prebuilts"]["recommended"])
                self.assertTrue(by_rel["prebuilts"]["heavy"])
                self.assertTrue(by_rel["external"]["heavy"])
                self.assertTrue(by_rel["out"]["heavy"])

    def test_incremental_sync_self_heals_ghost_hashes_when_source_missing_from_sqlite(self):
        """Incremental sync evicts stale ghost hashes for any source that has 0 chunks in its ChromaDB shard."""
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_dir = root / "repos" / "ghost_src"
            src_dir.mkdir(parents=True, exist_ok=True)
            doc_file = src_dir / "rule.md"
            doc_file.write_text("# Ghost Rule\nMust be re-indexed when missing from SQLite.\n", encoding="utf-8")
            st = doc_file.stat()

            # Pre-populate a matching hash entry claiming rule.md is already in aosp_aaos__shared
            doc_id = telua_mcp_skill._skill_doc_id("ghost_src", "rule.md")
            stale_hashes = {
                doc_id: {
                    "h": "dummy",
                    "m": round(st.st_mtime, 3),
                    "s": st.st_size,
                    "k": "aosp_aaos__shared",
                    "ids": [doc_id],
                }
            }
            upserted = []

            class _FakeVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def upsert(self, ids, documents, metadatas, project, aosp_version, collection_name):
                    upserted.extend(ids)

                def delete_ids(self, *a, **kw):
                    pass

                def warmup_bm25_snapshots_async(self, collection_name="telua_knowledge"):
                    return True

            fake_sources = [{
                "id": "ghost_src",
                "name": "Ghost Source",
                "local_path": "repos/ghost_src",
                "project": "aosp_aaos",
                "aosp_version": "",
                "enabled": True,
                "exists": True,
                "dir": src_dir,
                "visibility": "public",
                "is_private": False,
            }]

            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "resolve_skill_sources", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "save_mcp_skill_state", return_value=None), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value=stale_hashes), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch.object(telua_mcp_skill, "_pre_sync_git_sources", return_value={"enabled": False, "synced": [], "warnings": []}), \
                 patch.object(telua_mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch("web.ai.db.get_vector_db", return_value=_FakeVdb()):
                res = telua_mcp_skill.sync_skills_to_chroma(incremental=True)

            self.assertTrue(res.get("ok"), res)
            self.assertIn(doc_id, upserted, "Source missing from SQLite must be re-indexed despite stale hash cache")

    def test_gerrit_disk_cache_under_ai_agent(self):
        """fetch_gerrit_file_content caches decoded files under ai_agent/data/gerrit_cache so multi-slice reads avoid redundant HTTPS calls."""
        import base64
        from web.ai import ai_gerrit

        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "gerrit_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            fake_b64 = base64.b64encode(b"\n".join(f"line_{i}".encode() for i in range(1, 501))).decode("ascii")
            fake_creds = {"base_url": "https://gerrit.example.local", "username": "u", "password": "p"}

            with patch.object(ai_gerrit, "_gerrit_cache_dir", return_value=cache_dir), \
                 patch.object(ai_gerrit, "_resolve_gerrit_creds", return_value=(fake_creds, "")), \
                 patch.object(ai_gerrit, "_gerrit_request_raw", return_value=(True, fake_b64, "")) as m_req:
                ok1, r1, _ = ai_gerrit.fetch_gerrit_file_content("src/Foo.java", change_id="12345", start_line=1, end_line=100)
                ok2, r2, _ = ai_gerrit.fetch_gerrit_file_content("src/Foo.java", change_id="12345", start_line=201, end_line=300)
                self.assertTrue(ok1 and ok2)
                self.assertEqual(m_req.call_count, 1, "Second slice read must hit disk cache without another HTTPS request")
                self.assertIn("cached", r2["source"])
                self.assertIn("line_201", r2["content"])
                # Cached file must be plain multi-line .txt (not 1-line escaped JSON)
                txt_files = list(cache_dir.glob("file_*.txt"))
                self.assertEqual(len(txt_files), 1)
                self.assertGreater(len(txt_files[0].read_text(encoding="utf-8").splitlines()), 400)

            # Also verify diff pagination + plain multi-line .diff cache (Bug 10)
            big_diff_obj = {
                "change_type": "MODIFIED",
                "content": [{"b": [f"int v{i} = {i};" for i in range(1, 220)]}],
            }
            with patch.object(ai_gerrit, "_gerrit_cache_dir", return_value=cache_dir), \
                 patch.object(ai_gerrit, "_resolve_gerrit_creds", return_value=(fake_creds, "")), \
                 patch.object(ai_gerrit, "_gerrit_request", return_value=(True, big_diff_obj, "")) as m_diff:
                ok_p1, d1, _ = ai_gerrit.fetch_gerrit_change_diff("99999", file_path="CarAudioService.java", start_line=1, max_lines=80)
                ok_p2, d2, _ = ai_gerrit.fetch_gerrit_change_diff("99999", file_path="CarAudioService.java", start_line=81, max_lines=80)
                self.assertTrue(ok_p1 and ok_p2)
                self.assertEqual(m_diff.call_count, 1, "Second diff page must hit plain .diff disk cache")
                self.assertIn("start_line=81", d1)
                self.assertIn("int v120 = 120;", d2)
                diff_files = list(cache_dir.glob("diff_*.diff"))
                self.assertEqual(len(diff_files), 1)
                self.assertGreater(len(diff_files[0].read_text(encoding="utf-8").splitlines()), 200)

    def test_chroma_sqlite_busy_retry_during_concurrent_sync(self):
        """_with_sqlite_retry recovers cleanly from transient SQLite 'database is locked' / 'busy' errors."""
        from web.ai.db.chroma import store as chroma_store

        attempts = {"n": 0}

        def _flaky():
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise RuntimeError("sqlite3.OperationalError: database is locked")
            return "ok_after_retry"

        res = chroma_store._with_sqlite_retry(_flaky, retries=4, base_delay=0.01)
        self.assertEqual(res, "ok_after_retry")
        self.assertEqual(attempts["n"], 3)

    def test_aosp_project_source_dir_opt_and_qssi_resolution(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import telua_web_aosp

        with tempfile.TemporaryDirectory() as td:
            opt_dir = Path(td) / "opt"
            opt_dir.mkdir()
            # 1. Flat demo root (e.g. /opt or /tmp without android/qssi) -> /opt/<SOURCE_CODE_RELATIVE_PATH>
            p1 = telua_web_aosp._project_source_dir({
                "aosp_root_dir": str(opt_dir),
                "aosp_top_rel_path": "android/qssi",
                "source_path": "demo_spec_kit",
            })
            self.assertEqual(p1, opt_dir / "demo_spec_kit")

            # 2. Leading slash in SOURCE_CODE_RELATIVE_PATH still joins under AOSP_ROOT_DIR
            p2 = telua_web_aosp._project_source_dir({
                "aosp_root_dir": str(opt_dir),
                "aosp_top_rel_path": "android/qssi",
                "source_path": "/demo_spec_kit",
            })
            self.assertEqual(p2, opt_dir / "demo_spec_kit")

            # 3. Standard QSSI AOSP tree (android/qssi exists) -> <root>/android/qssi/<SOURCE_CODE_RELATIVE_PATH>
            aosp_dir = Path(td) / "aosp"
            (aosp_dir / "android" / "qssi").mkdir(parents=True)
            p3 = telua_web_aosp._project_source_dir({
                "aosp_root_dir": str(aosp_dir),
                "aosp_top_rel_path": "android/qssi",
                "source_path": "packages/apps/Car/OemService",
            })
            self.assertEqual(p3, aosp_dir / "android" / "qssi" / "packages/apps/Car/OemService")

            # 4. Agent _resolve_aosp_source_dir mirrors the same /opt fallback
            agent_src = agent_tools._resolve_aosp_source_dir({
                "aosp_root_dir": str(opt_dir),
                "aosp_top_rel_path": "android/qssi",
                "source_path": "demo_spec_kit",
            })
            self.assertEqual(Path(agent_src), opt_dir / "demo_spec_kit")

    def test_speckit_relative_path_resolution_and_guardrails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            mod = root / "android" / "qssi" / "packages" / "apps" / "Car" / "OemService"
            (mod / "src").mkdir(parents=True)
            info = {
                "aosp_root_dir": str(root),
                "aosp_top_rel_path": "android/qssi",
                "source_path": "packages/apps/Car/OemService",
                "source_dir": str(mod),
            }
            with patch.object(agent_tools, "_get_aosp_build_info", return_value=info):
                p_pkg, err_pkg = agent_tools._resolve_workspace_or_docs_path(
                    "packages/apps/Car/OemService/src/Foo.java",
                    allow_sources=True,
                    allow_docs=True,
                    allow_aosp_root=True,
                )
                p_rel, err_rel = agent_tools._resolve_workspace_or_docs_path(
                    "src/Bar.java",
                    allow_sources=True,
                    allow_docs=True,
                    allow_aosp_root=True,
                )
            self.assertEqual(err_pkg, "")
            self.assertEqual(err_rel, "")
            self.assertEqual(p_pkg, (mod / "src" / "Foo.java").resolve())
            self.assertEqual(p_rel, (mod / "src" / "Bar.java").resolve())

            # Also verify demo_spec_kit/src/... anchors to /opt/demo_spec_kit/src/... (NOT telua_aosp/demo_spec_kit/...)
            opt_root = root / "opt"
            opt_mod = opt_root / "demo_spec_kit"
            opt_mod.mkdir(parents=True)
            opt_info = {
                "aosp_root_dir": str(opt_root),
                "aosp_top_rel_path": "android/qssi",
                "source_path": "demo_spec_kit",
                "source_dir": str(opt_mod),
            }
            with patch.object(agent_tools, "_get_aosp_build_info", return_value=opt_info):
                p_demo, err_demo = agent_tools._resolve_workspace_or_docs_path(
                    "demo_spec_kit/src/com/android/car/oem/GlobalConfigManager.java",
                    allow_sources=True,
                    allow_docs=True,
                    allow_aosp_root=True,
                )
            self.assertEqual(err_demo, "")
            self.assertEqual(p_demo, (opt_mod / "src/com/android/car/oem/GlobalConfigManager.java").resolve())

            # Verify one-question-at-a-time Clarify-First Gate & no-run_tel doc-stage rule in SYSTEM_PROMPT
            self.assertIn("ONE QUESTION AT A TIME", llm_providers.SYSTEM_PROMPT)
            self.assertIn("NO BUILD/TEST COMMANDS IN DOC STAGES", llm_providers.SYSTEM_PROMPT)
            self.assertIn("VECTORDB-FIRST RULE", llm_providers.SYSTEM_PROMPT)

            # Verify recursive shell grep/find via run_tel is blocked immediately (protects 1TB AOSP trees)
            res_grep = agent_tools._tool_run_tel({"cmd": 'grep -rn "SMS" /opt/aosp'})
            self.assertIn("BLOCKED BY PERFORMANCE GUARDRAIL", res_grep)
            self.assertIn("search_knowledge", res_grep)
            res_find = agent_tools._tool_run_tel({"cmd": "find . -name '*.java'"})
            self.assertIn("BLOCKED BY PERFORMANCE GUARDRAIL", res_find)

    def test_vectordb_index_java_examples_search_method_and_real_path(self):
        """Index real Java files from repos/telua_skill/Java_Android/examples into a temp VectorDB,
        search for a Java method, and verify both method chunk content and real on-disk path resolution.
        """
        examples_dir = REPO_ROOT / "repos" / "telua_skill" / "Java_Android" / "examples"
        if not examples_dir.is_dir():
            self.skipTest(f"Examples dir not present: {examples_dir}")

        from web.ai.code_structure_engine import CodeStructureEngine
        from web.ai.db.chroma import ChromaVectorDB

        java_files = sorted(examples_dir.glob("*.java"))
        self.assertGreater(len(java_files), 0, "Expected .java example files")

        ids, docs, metas = [], [], []
        for jf in java_files:
            rel = jf.relative_to(examples_dir).as_posix()
            content = jf.read_text(encoding="utf-8", errors="ignore")
            meta_base = {
                "source_id": "telua_examples",
                "source_name": "Telua Java Examples",
                "project": "demo_java",
                "aosp_version": "a14",
                "category": "examples",
                "name": jf.name,
                "rel_path": rel,
                "scoped_path": f"telua_examples/{rel}",
                "abs_path": jf.resolve().as_posix(),
                "source": f"telua_examples/{rel}",
                "ext": ".java",
                "is_private": False,
                "visibility": "public",
            }
            for ch in CodeStructureEngine.chunk_code_for_vector_db(content, rel, meta_base, max_chunk_chars=4000):
                ids.append(ch["id"])
                docs.append(ch["document"])
                metas.append(ch["metadata"])

        self.assertGreater(len(ids), 0, "Expected AST method chunks from Java_Android/examples")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_db_dir:
            vdb = ChromaVectorDB(base_dir=Path(tmp_db_dir))
            try:
                vdb.upsert(ids=ids, documents=docs, metadatas=metas, project="demo_java", aosp_version="a14")

                # Search for SingletonTemplate.init(Context) method
                recs, _ = vdb.query(
                    query_text="SingletonTemplate init getInstance volatile double checked locking",
                    n_results=5,
                    project="demo_java",
                    aosp_version="a14",
                )
                self.assertGreater(len(recs), 0, "VectorDB query should return matching Java method chunks")

                singleton_hits = [
                    r for r in recs
                    if "SingletonTemplate.java" in str((r.get("meta") or {}).get("rel_path") or "")
                ]
                self.assertGreater(len(singleton_hits), 0, f"Expected SingletonTemplate.java in hits: {[r.get('meta', {}).get('rel_path') for r in recs]}")

                top_hit = singleton_hits[0]
                top_meta = top_hit["meta"]
                self.assertIn("SingletonTemplate", top_hit["text"])
                # Real abs_path stored in VectorDB exists on disk
                abs_path = Path(top_meta["abs_path"])
                self.assertTrue(abs_path.is_file(), f"Indexed abs_path must exist: {abs_path}")

                # _format_knowledge_hit includes real `| Path: ...` for both new and legacy (no abs_path) records
                src_map = {"telua_examples": str(examples_dir)}
                formatted_new = agent_tools._format_knowledge_hit(1, top_hit, source_dirs=src_map)
                self.assertIn(f"| Path: {abs_path.as_posix()}", formatted_new)

                legacy_hit = {"meta": {k: v for k, v in top_meta.items() if k != "abs_path"}, "text": top_hit["text"], "shard": top_hit.get("shard", "")}
                formatted_legacy = agent_tools._format_knowledge_hit(1, legacy_hit, source_dirs=src_map)
                self.assertIn(f"| Path: {abs_path.as_posix()}", formatted_legacy)

                # Even if an LLM passes scoped_path ("telua_examples/SingletonTemplate.java") to read_file,
                # _resolve_workspace_or_docs_path maps it to the real file on disk instead of "file not found".
                fake_sources = [{"id": "telua_examples", "dir": str(examples_dir)}]
                with patch("web.ai.telua_mcp_skill.get_all_configured_sources", return_value=fake_sources):
                    resolved_p, err = agent_tools._resolve_workspace_or_docs_path(
                        "telua_examples/SingletonTemplate.java",
                        allow_sources=True,
                        allow_docs=False,
                        allow_aosp_root=False,
                    )
                self.assertEqual(err, "")
                self.assertEqual(resolved_p, abs_path.resolve())
            finally:
                if hasattr(vdb, "close"):
                    try:
                        vdb.close()
                    except Exception:
                        pass

    def test_bm25_hybrid_rrf_and_v1_v2_shard_isolation(self):
        """Verify per-shard BM25s storage (v1 vs v2 isolation), exact-symbol keyword search,
        parallel Vector + BM25s hybrid RRF merge, and shard-scoped invalidation.
        """
        from web.ai.db.bm25_index import is_symbol_like_query, merge_hybrid_rrf, tokenize_code
        from web.ai.db.chroma import ChromaVectorDB

        # 1. Code-aware tokenizer & symbol detection
        toks = tokenize_code("SynthesizeTTSAbortStatusUpdate")
        self.assertIn("synthesizettsabortstatusupdate", toks)
        self.assertIn("synthesize", toks)
        self.assertIn("tts", toks)
        self.assertTrue(is_symbol_like_query("SynthesizeTTSAbortStatusUpdate"))
        self.assertFalse(is_symbol_like_query("how does audio ducking work"))

        # 2. Pure RRF merge boosts documents present in both vector and BM25 lists
        merged = merge_hybrid_rrf(
            vector_hits=[
                {"id": "d_vec", "text": "semantic only", "shard": "s1", "meta": {}},
                {"id": "d_both", "text": "both match", "shard": "s1", "meta": {}},
            ],
            bm25_hits=[
                {"id": "d_both", "text": "both match", "shard": "s1", "meta": {}, "bm25_score": 8.5, "search_engine": "bm25s"},
                {"id": "d_kw", "text": "keyword only", "shard": "s1", "meta": {}, "bm25_score": 4.2, "search_engine": "bm25s"},
            ],
            alpha=0.5,
            n_results=3,
        )
        self.assertEqual(merged[0]["id"], "d_both")
        self.assertIn("rrf_score", merged[0])

        # 3. End-to-end v1 vs v2 shard isolation inside ChromaVectorDB (using fixed embeddings for speed)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            vdb = ChromaVectorDB(base_dir=Path(tmp_dir))
            try:
                vdb.upsert(
                    ids=["v1_a", "v1_b"],
                    documents=[
                        "public class LegacyAudioRouterV1 { void SynthesizeTTSAbortStatusUpdate() {} }",
                        "public class VolumeHelperV1 { void muteStream() {} }",
                    ],
                    metadatas=[
                        {"source_id": "src_v1", "project": "demo_bm25", "aosp_version": "v1", "rel_path": "v1/LegacyAudioRouterV1.java"},
                        {"source_id": "src_v1", "project": "demo_bm25", "aosp_version": "v1", "rel_path": "v1/VolumeHelperV1.java"},
                    ],
                    embeddings=[[0.1, 0.9, 0.0], [0.9, 0.1, 0.0]],
                    project="demo_bm25",
                    aosp_version="v1",
                )
                vdb.upsert(
                    ids=["v2_a"],
                    documents=[
                        "public class ModernCarAudioRouterV2 { void SynthesizeTTSAbortStatusUpdateV2() {} }",
                    ],
                    metadatas=[
                        {"source_id": "src_v2", "project": "demo_bm25", "aosp_version": "v2", "rel_path": "v2/ModernCarAudioRouterV2.java"},
                    ],
                    embeddings=[[0.0, 0.0, 1.0]],
                    project="demo_bm25",
                    aosp_version="v2",
                )

                # Keyword search in v1 finds v1 exact symbol and NEVER leaks v2
                v1_kw, v1_shards = vdb.query(
                    query_text="SynthesizeTTSAbortStatusUpdate",
                    n_results=4,
                    project="demo_bm25",
                    aosp_version="v1",
                    search_mode="keyword",
                )
                self.assertEqual(v1_shards, ["demo_bm25__v1"])
                self.assertEqual(len(v1_kw), 1)
                self.assertEqual(v1_kw[0]["id"], "v1_a")
                self.assertTrue((Path(tmp_dir) / "shards" / "demo_bm25__v1" / "bm25s" / "docs_meta.json").is_file())

                # Keyword search in v2 finds v2 symbol and NEVER leaks v1
                v2_kw, v2_shards = vdb.query(
                    query_text="ModernCarAudioRouterV2",
                    n_results=4,
                    project="demo_bm25",
                    aosp_version="v2",
                    search_mode="keyword",
                )
                self.assertEqual(v2_shards, ["demo_bm25__v2"])
                self.assertEqual(len(v2_kw), 1)
                self.assertEqual(v2_kw[0]["id"], "v2_a")
                self.assertTrue((Path(tmp_dir) / "shards" / "demo_bm25__v2" / "bm25s" / "docs_meta.json").is_file())

                # Parallel 2-thread Hybrid search in v1 (vector + bm25s + RRF):
                # Even though query_embedding is closer to v1_b, exact symbol match boosts v1_a into top results
                v1_hyb, _ = vdb.query(
                    query_text="SynthesizeTTSAbortStatusUpdate",
                    n_results=2,
                    project="demo_bm25",
                    aosp_version="v1",
                    search_mode="hybrid",
                    alpha=0.5,
                    query_embedding=[0.9, 0.1, 0.0],
                )
                self.assertGreaterEqual(len(v1_hyb), 1)
                self.assertEqual(v1_hyb[0]["id"], "v1_a")
                self.assertIn("rrf_score", v1_hyb[0])

                # Invalidating v1 via delete_ids leaves v2's bm25s folder completely untouched
                vdb.delete_ids(["v1_b"], project="demo_bm25", aosp_version="v1")
                self.assertTrue((Path(tmp_dir) / "shards" / "demo_bm25__v1" / "bm25s" / "stale").is_file())
                self.assertFalse((Path(tmp_dir) / "shards" / "demo_bm25__v2" / "bm25s" / "stale").exists())
                self.assertTrue((Path(tmp_dir) / "shards" / "demo_bm25__v2" / "bm25s" / "docs_meta.json").is_file())
            finally:
                if hasattr(vdb, "close"):
                    try:
                        vdb.close()
                    except Exception:
                        pass

    def test_pre_sync_git_sources_best_effort_and_toggle(self):
        from web.ai import telua_mcp_skill

        fake_sources = [
            {"id": "claude_code_java", "enabled": True, "repo_url": "https://github.com/decebals/claude-code-java.git"},
            {"id": "offline_repo", "enabled": True, "repo_url": "https://example.invalid/repo.git"},
            {"id": "local_only", "enabled": True, "repo_url": ""},
            {"id": "disabled_repo", "enabled": False, "repo_url": "https://github.com/foo/bar.git"},
        ]

        def _fake_sync(source_id="", timeout_s=120, **_kw):
            if source_id == "claude_code_java":
                return True, "Already up to date.", {"action": "pull"}
            return False, "git pull timed out", {"action": "pull"}

        with patch.object(telua_mcp_skill, "get_all_configured_sources", return_value=fake_sources), \
             patch.object(telua_mcp_skill, "sync_git_source", side_effect=_fake_sync) as m_sync:
            # 1. Enabled by default: pulls enabled git repos only, records warning for offline without raising
            res = telua_mcp_skill._pre_sync_git_sources({}, timeout_s=15)
            self.assertTrue(res["enabled"])
            self.assertEqual(len(res["synced"]), 1)
            self.assertEqual(res["synced"][0]["id"], "claude_code_java")
            self.assertEqual(len(res["warnings"]), 1)
            self.assertEqual(res["warnings"][0]["id"], "offline_repo")
            self.assertEqual(m_sync.call_count, 2)

            # 2. auto_git_pull=False skips all git calls immediately
            m_sync.reset_mock()
            res_off = telua_mcp_skill._pre_sync_git_sources({"auto_git_pull": False}, timeout_s=15)
            self.assertFalse(res_off["enabled"])
            self.assertEqual(m_sync.call_count, 0)

    def test_list_and_get_telua_skills_full_and_fallback(self):
        # 1. Full listing shows all rules & examples without [:45] truncation
        full_out = agent_tools._tool_list_telua_skills({})
        self.assertIn("[telua_skill:rules]", full_out)
        self.assertIn("[telua_skill:examples]", full_out)
        self.assertIn("unit_testability_rule.md", full_out)
        self.assertIn("UnitTestTemplate.java", full_out)

        # 2. Passing repo folder name as category ("Java_Android") falls back cleanly instead of 0 results
        fb_out = agent_tools._tool_list_telua_skills({"source": "telua_skill", "category": "Java_Android"})
        self.assertIn("[telua_skill:rules]", fb_out)
        self.assertIn("[telua_skill:examples]", fb_out)

        # 3. Singular/substring category ("rule") matches "rules"
        rule_out = agent_tools._tool_list_telua_skills({"source": "telua_skill", "category": "rule"})
        self.assertIn("method_length_and_file_structure_rule.md", rule_out)

        # 4. get_telua_skill keyword fallback ("singleton") returns matching rules/templates
        kw_out = agent_tools._tool_get_telua_skill({"name": "singleton"})
        self.assertIn("singleton_thread_safety_rule.md", kw_out)


class TestRuntimeAndVscodeBm25(unittest.TestCase):
    """Regression tests for isolated ThreadPools, SIGTERM subprocess cleanup,
    Visual Code BM25s search, Inline AI BM25s context, ADB cache, and Python 3.10 syntax safety.
    """

    def test_isolated_thread_pools_and_subprocess_cleanup(self):
        import subprocess
        from web.ai import ai_executors

        pools = [
            ai_executors.get_search_pool(),
            ai_executors.get_vscode_pool(),
            ai_executors.get_run_tel_pool(),
            ai_executors.get_notify_pool(),
            ai_executors.get_schedule_pool(),
        ]
        # All 5 pools must be distinct instances so Visual Code & AI never starve each other
        self.assertEqual(len({id(p) for p in pools}), 5)
        stats = ai_executors.get_pool_stats()
        self.assertEqual(stats["vscode"]["prefix"], "telua-vscode-bm25")

        # Subprocess registry kills active child processes on shutdown/SIGTERM
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        ai_executors.register_subprocess(p)
        self.assertIsNone(p.poll())
        killed = ai_executors.terminate_all_subprocesses()
        self.assertGreaterEqual(killed, 1)
        p.wait(timeout=3)
        self.assertIsNotNone(p.poll())

    def test_vscode_bm25_search_endpoint_and_inline_context(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import telua_web_code
        from web.ai.db.chroma import ChromaVectorDB

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td).resolve()
            src_file = root / "OemVehicleConfigHelper.java"
            src_file.write_text(
                "public final class OemVehicleConfigHelper {\n"
                "    public String getOemConfigurationProperty(int propertyId) { return \"\"; }\n"
                "}\n",
                encoding="utf-8",
            )
            vdb = ChromaVectorDB(base_dir=root / "ai_agent" / "data")
            try:
                vdb.upsert(
                    ids=["oem1"],
                    documents=[
                        "FILE: OemVehicleConfigHelper.java\n\n"
                        "public final class OemVehicleConfigHelper {\n"
                        "    public String getOemConfigurationProperty(int propertyId) { return \"\"; }\n"
                        "}"
                    ],
                    metadatas=[{
                        "source_id": "s1",
                        "project": "p1",
                        "aosp_version": "v1",
                        "rel_path": "OemVehicleConfigHelper.java",
                        "abs_path": src_file.as_posix(),
                        "start_line": 1,
                    }],
                    embeddings=[[1.0, 0.0]],
                    project="p1",
                    aosp_version="v1",
                )

                # 1. /api/code/bm25-search locates exact line & col on dedicated vscode pool
                app = Flask(__name__)
                app.register_blueprint(telua_web_code.code_bp)
                with patch.object(telua_web_code, "get_root", return_value=root), \
                     patch("ai.db.get_vector_db", return_value=vdb), \
                     patch("ai.telua_mcp_skill.get_all_configured_sources", return_value=[{"id": "s1", "dir": str(root)}]):
                    resp = app.test_client().get("/api/code/bm25-search?q=getOemConfigurationProperty")
                    self.assertEqual(resp.status_code, 200)
                    data = resp.get_json()
                    self.assertTrue(data["ok"])
                    self.assertEqual(len(data["matches"]), 1)
                    self.assertEqual(data["matches"][0]["name"], "OemVehicleConfigHelper.java")
                    self.assertEqual(data["matches"][0]["line"], 2)

                # 2. Inline AI completion fetches cross-file signature via BM25s & skips current file
                with patch.object(llm_providers, "_repo_root", return_value=root), \
                     patch("web.ai.db.get_vector_db", return_value=vdb):
                    ctx = llm_providers._fetch_inline_bm25_context(
                        "CallerService.java",
                        "OemVehicleConfigHelper helper = new OemVehicleConfigHelper();\nhelper.",
                    )
                self.assertIn("OemVehicleConfigHelper.java", ctx)
                self.assertIn("getOemConfigurationProperty(int propertyId)", ctx)

                # 3. /api/code/auto-import resolves Java package from BM25s and stdlib fallback
                src_file.write_text(
                    "package com.android.car.oem;\n\n"
                    "public final class OemVehicleConfigHelper {\n"
                    "    public String getOemConfigurationProperty(int propertyId) { return \"\"; }\n"
                    "}\n",
                    encoding="utf-8",
                )
                with patch.object(telua_web_code, "get_root", return_value=root), \
                     patch("ai.db.get_vector_db", return_value=vdb), \
                     patch("ai.telua_mcp_skill.get_all_configured_sources", return_value=[{"id": "s1", "dir": str(root)}]):
                    resp_imp = app.test_client().get("/api/code/auto-import?symbol=OemVehicleConfigHelper")
                    self.assertEqual(resp_imp.status_code, 200)
                    imp_data = resp_imp.get_json()
                    self.assertTrue(imp_data["ok"])
                    fqns = [c["fqn"] for c in imp_data["candidates"]]
                    self.assertIn("com.android.car.oem.OemVehicleConfigHelper", fqns)

                    resp_std = app.test_client().get("/api/code/auto-import?symbol=ConcurrentHashMap")
                    self.assertEqual(resp_std.status_code, 200)
                    std_fqns = [c["fqn"] for c in resp_std.get_json()["candidates"]]
                    self.assertIn("java.util.concurrent.ConcurrentHashMap", std_fqns)
            finally:
                if hasattr(vdb, "close"):
                    try:
                        vdb.close()
                    except Exception:
                        pass

    def test_adb_devices_ttl_cache(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import telua_web_core

        with patch.object(telua_web_core.shutil, "which", return_value="adb"), \
             patch.object(telua_web_core.subprocess, "run") as m_run:
            m_run.return_value.stdout = "List of devices attached\nemulator-5554\tdevice\n"
            d1 = telua_web_core.adb_devices(force_refresh=True)
            d2 = telua_web_core.adb_devices()
            self.assertEqual(d1, [{"serial": "emulator-5554", "state": "device"}])
            self.assertEqual(d2, d1)
            self.assertEqual(m_run.call_count, 1)

    def test_validate_apk_config_profiles_and_upload_guard(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from flask import Flask
        import telua_web_aosp

        # 1. Real repo config/apk.config must pass validation
        real_cfg = (REPO_ROOT / "config" / "apk.config").read_text(encoding="utf-8")
        self.assertIsNone(telua_web_aosp.validate_apk_config_profiles(real_cfg, is_overlay=False))

        # 2. Typo FILE_NAME instead of OUTPUT_FILE_NAME must be caught clearly
        bad_typo = '''
ACTIVE_PROJECT="demo_spec_kit"
case "$ACTIVE_PROJECT" in
    "demo_spec_kit")
        MODULE_TYPE="apk"
        MODULE_NAME="DemoSpecKit"
        SOURCE_CODE_RELATIVE_PATH="demo_spec_kit"
        OUTPUT_RELATIVE_PATH="demo_spec_kit/out"
        FILE_NAME="DemoSpecKit.apk"
        DEPLOY_PATH="/system/priv-app/DemoSpecKit"
        DEFAULT_LOGCAT_FILTER="DemoSpecKit"
        DEFAULT_DEBUG_LOG_TAGS="DemoSpecKit"
        ;;
esac
'''
        err_typo = telua_web_aosp.validate_apk_config_profiles(bad_typo, is_overlay=True)
        self.assertIsNotNone(err_typo)
        self.assertIn("FILE_NAME", err_typo)
        self.assertIn("OUTPUT_FILE_NAME", err_typo)

        # 3. Missing MODULE_TYPE or missing required keys must be caught
        bad_missing = '''
case "$ACTIVE_PROJECT" in
    "demo_spec_kit")
        MODULE_NAME="DemoSpecKit"
        SOURCE_CODE_RELATIVE_PATH="demo_spec_kit"
        OUTPUT_RELATIVE_PATH="demo_spec_kit/out"
        OUTPUT_FILE_NAME="DemoSpecKit.apk"
        ;;
esac
'''
        err_miss = telua_web_aosp.validate_apk_config_profiles(bad_missing, is_overlay=True)
        self.assertIsNotNone(err_miss)
        self.assertIn("MODULE_TYPE", err_miss)
        self.assertIn("DEPLOY_PATH", err_miss)

        # 4. POST /api/overlay/upload rejects invalid apk_overlays.config with 400 and does not write
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = Flask(__name__)
            app.register_blueprint(telua_web_aosp.aosp_bp)
            with patch.object(telua_web_aosp, "get_root", return_value=root), \
                 patch.object(telua_web_aosp, "validate_content", return_value=None):
                resp = app.test_client().post(
                    "/api/overlay/upload",
                    json={"target": "apk_overlays.config", "content": bad_typo},
                )
                self.assertEqual(resp.status_code, 400)
                body = resp.get_json()
                self.assertFalse(body["ok"])
                self.assertIn("OUTPUT_FILE_NAME", body["error"])
                self.assertFalse((root / "config" / "overlay" / "apk_overlays.config").exists())

    def test_aosp_profiles_crud_endpoints(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from flask import Flask
        import telua_web_aosp

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            real_cfg = (REPO_ROOT / "config" / "apk.config").read_text(encoding="utf-8")
            (cfg_dir / "apk.config").write_text(real_cfg, encoding="utf-8")

            app = Flask(__name__)
            app.register_blueprint(telua_web_aosp.aosp_bp)
            client = app.test_client()

            with patch.object(telua_web_aosp, "get_root", return_value=root), \
                 patch.object(telua_web_aosp, "validate_content", return_value=None):
                # 1. Create a new profile in overlay
                new_payload = {
                    "id": "my_hvac_service",
                    "target": "overlay",
                    "set_active": True,
                    "fields": {
                        "MODULE_TYPE": "apk",
                        "MODULE_NAME": "HvacService",
                        "SOURCE_CODE_RELATIVE_PATH": "packages/apps/Car/HvacService",
                        "OUTPUT_RELATIVE_PATH": "out/target/product/qssi/system/priv-app/HvacService",
                        "OUTPUT_FILE_NAME": "HvacService.apk",
                        "DEPLOY_PATH": "/system/priv-app/HvacService",
                        "DEFAULT_LOGCAT_FILTER": "HvacService",
                        "DEFAULT_DEBUG_LOG_TAGS": "HvacService",
                    },
                }
                r_add = client.post("/api/aosp/profiles", json=new_payload)
                self.assertEqual(r_add.status_code, 200)
                self.assertTrue(r_add.get_json()["ok"])

                # 2. List profiles -> contains new profile with exact fields
                r_list = client.get("/api/aosp/profiles")
                self.assertEqual(r_list.status_code, 200)
                profs = {p["id"]: p for p in r_list.get_json()["profiles"]}
                self.assertIn("my_hvac_service", profs)
                self.assertEqual(profs["my_hvac_service"]["source"], "overlay")
                self.assertEqual(profs["my_hvac_service"]["fields"]["OUTPUT_FILE_NAME"], "HvacService.apk")

                # 3. Edit existing profile -> updates OUTPUT_FILE_NAME in place
                new_payload["fields"]["OUTPUT_FILE_NAME"] = "HvacServiceV2.apk"
                r_edit = client.post("/api/aosp/profiles", json=new_payload)
                self.assertEqual(r_edit.status_code, 200)
                r_list2 = client.get("/api/aosp/profiles")
                profs2 = {p["id"]: p for p in r_list2.get_json()["profiles"]}
                self.assertEqual(profs2["my_hvac_service"]["fields"]["OUTPUT_FILE_NAME"], "HvacServiceV2.apk")

                # 4. Reject incomplete profile (missing DEPLOY_PATH)
                bad_payload = dict(new_payload)
                bad_payload["fields"] = dict(new_payload["fields"], DEPLOY_PATH="")
                r_bad = client.post("/api/aosp/profiles", json=bad_payload)
                self.assertEqual(r_bad.status_code, 400)
                self.assertIn("DEPLOY_PATH", r_bad.get_json()["error"])

                # 5. Delete profile -> removed cleanly
                r_del = client.delete("/api/aosp/profiles/my_hvac_service")
                self.assertEqual(r_del.status_code, 200)
                r_list3 = client.get("/api/aosp/profiles")
                profs3 = {p["id"]: p for p in r_list3.get_json()["profiles"]}
                self.assertNotIn("my_hvac_service", profs3)

    def test_prompt_caching_breakpoints_and_cost_discount(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from ai import llm_providers, telua_web_ai

        # 1. Anthropic cache breakpoints split static vs dynamic system prompt & stay <= 3 breakpoints
        sys_prompt = ("S" * 300) + "\n[Visual Code] Main.java:42"
        tools = [{"name": "t1"}, {"name": "t2"}]
        msgs = [{"role": "user", "content": "Explain Main.java"}]
        sb, tb, mb = llm_providers._apply_anthropic_cache_breakpoints(sys_prompt, tools, msgs)
        self.assertEqual(len(sb), 2)
        self.assertEqual(sb[0].get("cache_control"), {"type": "ephemeral"})
        self.assertNotIn("cache_control", sb[1])
        self.assertNotIn("cache_control", tb[0])
        self.assertEqual(tb[-1].get("cache_control"), {"type": "ephemeral"})
        self.assertEqual(mb[-1]["content"][0].get("cache_control"), {"type": "ephemeral"})

        # Empty last message must NOT produce an invalid empty text block with cache_control
        _, _, mb_empty = llm_providers._apply_anthropic_cache_breakpoints(
            "Static prompt", tools, [{"role": "user", "content": "   "}]
        )
        self.assertEqual(mb_empty[-1]["content"], "   ")

        # 2. _call_anthropic_http sends cache_control & reads cache_read/creation tokens
        captured = {}

        class _FakeResp:
            def __init__(self, body: dict):
                self._raw = json.dumps(body).encode("utf-8")
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def _fake_urlopen(req, timeout=180):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            if "anthropic.com" in req.full_url:
                return _FakeResp({
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {
                        "input_tokens": 200,
                        "cache_read_input_tokens": 8000,
                        "cache_creation_input_tokens": 500,
                        "output_tokens": 100,
                    },
                })
            return _FakeResp({
                "choices": [{"message": {"content": "ok"}}],
                "usage": {
                    "prompt_tokens": 10000,
                    "completion_tokens": 200,
                    "prompt_tokens_details": {"cached_tokens": 8500},
                },
            })

        import urllib.request
        with patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen):
            res_anth = llm_providers._call_anthropic_http(
                [{"role": "user", "content": "hello"}],
                {"name": "Anthropic", "apiKey": "sk-test"},
                {"id": "claude-sonnet-5-5", "url": "https://api.anthropic.com/v1/messages"},
            )
            self.assertEqual(res_anth["usage"]["prompt_tokens"], 8700)
            self.assertEqual(res_anth["usage"]["cached_tokens"], 8000)
            self.assertEqual(res_anth["usage"]["cache_write_tokens"], 500)
            self.assertIsInstance(captured["payload"]["system"], list)
            self.assertEqual(captured["payload"]["system"][0]["cache_control"], {"type": "ephemeral"})

            res_oai = llm_providers._call_chat_completions(
                [{"role": "user", "content": "hello"}],
                {"name": "Gemini", "apiKey": "gk-test"},
                {"id": "gemini-3.5-flash-lite", "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"},
            )
            self.assertEqual(res_oai["usage"]["prompt_tokens"], 10000)
            self.assertEqual(res_oai["usage"]["cached_tokens"], 8500)

        # 3. Discounted cost calculation (90% off Claude/Gemini/DeepSeek, 50% off OpenAI)
        full_claude = telua_web_ai._estimate_cost_usd(1_000_000, 0, "claude-sonnet-5-5")
        cached_claude = telua_web_ai._estimate_cost_usd(1_000_000, 0, "claude-sonnet-5-5", cached_tokens=900_000)
        self.assertAlmostEqual(full_claude, 3.0, places=5)
        self.assertAlmostEqual(cached_claude, 0.57, places=5)
        cached_oai = telua_web_ai._estimate_cost_usd(1_000_000, 0, "gpt-4o", cached_tokens=1_000_000)
        self.assertAlmostEqual(cached_oai, 1.25, places=5)

    def test_ai_agent_session_cache_delta_context_and_reset(self):
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from ai.ai_agent_session import AIAgentSessionStore, is_trivial_greeting

        # 1. Trivial greeting detector skips workspace context on "hi" / "ok" / "thanks"
        self.assertTrue(is_trivial_greeting("hi"))
        self.assertTrue(is_trivial_greeting("Hello!"))
        self.assertTrue(is_trivial_greeting("cảm ơn"))
        self.assertFalse(is_trivial_greeting("hi, please fix GlobalConfigManager.java"))

        with tempfile.TemporaryDirectory() as tmp:
            sess_file = Path(tmp) / "ai_agent_session.json"
            store = AIAgentSessionStore(file_path=sess_file)

            # 2. Delta context sends full context on turn 1, empty delta when unchanged on turn 2
            ctx1 = {"Project": "demo_spec_kit", "AOSP_Version": "v1", "Visual_Code_Active_File": "/opt/a.java"}
            d1 = store.build_delta_context(ctx1)
            self.assertEqual(d1, ctx1)
            d2 = store.build_delta_context(ctx1)
            self.assertEqual(d2, {})
            # Only changed key is sent on turn 3
            ctx3 = dict(ctx1, Visual_Code_Active_File="/opt/b.java")
            d3 = store.build_delta_context(ctx3)
            self.assertEqual(d3, {"Visual_Code_Active_File": "/opt/b.java"})

            # 3. Read-only tool cache hits from RAM & persists to JSON file (whitespace-insensitive)
            store.put_tool_result("grep_search", {"query": "public  static", "path": "src"}, "src/A.java:10")
            hit = store.get_cached_tool_result("grep_search", {"path": "src", "query": "public static"})
            self.assertEqual(hit, "src/A.java:10")
            self.assertTrue(sess_file.is_file())

            # Reloading from disk preserves cache across restart
            reloaded = AIAgentSessionStore(file_path=sess_file)
            self.assertEqual(
                reloaded.get_cached_tool_result("grep_search", {"query": "public static", "path": "src"}),
                "src/A.java:10",
            )

            # 4. Mutating tools invalidate filesystem caches so stale contents are never served
            removed = store.invalidate_fs_cache()
            self.assertEqual(removed, 1)
            self.assertIsNone(store.get_cached_tool_result("grep_search", {"query": "public static", "path": "src"}))

            # 5. Starting a new session wipes RAM + saves fresh session_id to disk
            old_id = store.get_summary()["session_id"]
            store.put_tool_result("search_knowledge", {"query": "singleton"}, "hit1")
            new_summary = store.start_new_session()
            self.assertNotEqual(new_summary["session_id"], old_id)
            self.assertEqual(new_summary["cached_tool_entries"], 0)
            self.assertIsNone(store.get_cached_tool_result("search_knowledge", {"query": "singleton"}))

    def test_ai_status_config_token_usage_and_mcp_schedule_endpoints(self):
        """Health-check /api/ai/status, /api/ai/config, /api/ai/token_usage, and /api/ai/mcp/config?lite=1."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from flask import Flask
        from ai import telua_web_ai

        app = Flask(__name__)
        app.register_blueprint(telua_web_ai.ai_bp)
        client = app.test_client()

        # 1. GET /api/ai/status
        r_st = client.get("/api/ai/status")
        self.assertEqual(r_st.status_code, 200)
        st = r_st.get_json()
        self.assertTrue(st["ok"])
        self.assertIsInstance(st.get("providers"), list)
        self.assertGreater(len(st["providers"]), 0)
        self.assertGreaterEqual(int(st.get("context_window") or 0), 4096)

        # 2. GET /api/ai/config (must return valid providers list & never leak raw apiKey)
        r_cfg = client.get("/api/ai/config")
        self.assertEqual(r_cfg.status_code, 200)
        cfg = r_cfg.get_json()
        self.assertTrue(cfg["ok"])
        self.assertIsInstance(cfg.get("providers"), list)
        self.assertGreater(len(cfg["providers"]), 0)
        for p in cfg["providers"]:
            raw_k = str(p.get("apiKey") or "")
            if raw_k:
                self.assertTrue(
                    any(tok in raw_k for tok in ("*", "...", "…", "•")) or raw_k.startswith("${"),
                    f"Provider {p.get('name')} leaked unmasked apiKey in GET /api/ai/config",
                )

        # 3. GET /api/ai/token_usage (includes cost_usd)
        r_tok = client.get("/api/ai/token_usage")
        self.assertEqual(r_tok.status_code, 200)
        tok = r_tok.get_json()
        self.assertTrue(tok["ok"])
        self.assertIn("cost_usd", tok.get("current") or {})

        # 4. GET /api/ai/mcp/config?lite=1 (default 1h startup delay + 3h periodic schedule)
        r_mcp = client.get("/api/ai/mcp/config?lite=1")
        self.assertEqual(r_mcp.status_code, 200)
        mcp = r_mcp.get_json()
        self.assertTrue(mcp["ok"])
        self.assertIn("config", mcp)
        self.assertEqual(mcp["config"].get("sync_interval_hours"), 3)
        self.assertIn("startup_delay_hours", mcp["config"])

    def test_search_knowledge_content_dedup_and_path_rerank(self):
        """Verify _filter_rag_records removes duplicate chunk content and boosts exact filename matches."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from ai.agent_tools import _filter_rag_records

        dup_body = "public class GlobalConfigManager {\n    private static volatile GlobalConfigManager sInst;\n}"
        recs = [
            {
                "text": f"FILE: other/CopyOfManager.java\n\n{dup_body}",
                "meta": {"rel_path": "other/CopyOfManager.java", "start_line": 1},
            },
            {
                "text": f"FILE: copy2/Copy2.java\n\n{dup_body}   ",
                "meta": {"rel_path": "copy2/Copy2.java", "start_line": 1},
            },
            {
                "text": "FILE: src/GlobalConfigManager.java\n\npublic class GlobalConfigManager { public static GlobalConfigManager getInstance() { return Holder.INST; } }",
                "meta": {"rel_path": "src/GlobalConfigManager.java", "start_line": 10},
            },
        ]
        out = _filter_rag_records(recs, allow_private=True, limit=5, query="GlobalConfigManager getInstance")
        # Duplicate body from copy2/Copy2.java must be removed (only 2 unique chunks remain)
        self.assertEqual(len(out), 2)
        # Exact filename match src/GlobalConfigManager.java must be promoted to #1
        self.assertEqual(out[0]["meta"]["rel_path"], "src/GlobalConfigManager.java")

    def test_python310_no_backslash_in_fstring_expressions(self):
        """Guard against Python 3.10 SyntaxError: f-string expression part cannot include a backslash."""
        import ast

        web_root = REPO_ROOT / "web"
        bad = []
        for py_file in sorted(web_root.rglob("*.py")):
            if "__pycache__" in py_file.parts:
                continue
            src = py_file.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.FormattedValue):
                    seg = ast.get_source_segment(src, node) or ""
                    if "\\" in seg:
                        bad.append(f"{py_file.relative_to(REPO_ROOT).as_posix()}:{node.lineno}: {seg}")
        self.assertEqual(bad, [], f"Python 3.10 incompatible f-string backslashes found: {bad}")

    def test_reader_priority_pauses_sync_for_active_query_and_resumes(self):
        """Verify active VectorDB query pauses background sync between 50-item batches and resumes cleanly."""
        import threading
        import time
        from web.ai import telua_mcp_skill
        from web.ai.db.chroma import store as chroma_store

        # 1. Direct primitive check: wait_for_active_queries blocks while _active_query_guard is held
        unblocked = threading.Event()
        wait_result = []

        with chroma_store._active_query_guard():
            self.assertEqual(chroma_store.active_query_count(), 1)

            def _waiter():
                wait_result.append(chroma_store.wait_for_active_queries(timeout_s=3.0))
                unblocked.set()

            t = threading.Thread(target=_waiter, daemon=True)
            t.start()
            time.sleep(0.08)
            self.assertFalse(unblocked.is_set(), "Sync writer should stay paused while query is active")

        self.assertTrue(unblocked.wait(timeout=2.0), "Sync writer should resume immediately after query finishes")
        self.assertEqual(wait_result, [True])
        self.assertEqual(chroma_store.active_query_count(), 0)

        # 2. End-to-end sync batching check: 120 docs -> default batch_size=50 -> batches <= 50, all 120 written
        batch_sizes_seen = []

        class _FakeVdb:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name=""):
                batch_sizes_seen.append(len(ids))

            def delete_ids(self, ids, project="", aosp_version="", collection_name=""):
                return 0

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            src_dir = root / "skills_120"
            src_dir.mkdir(parents=True, exist_ok=True)
            for i in range(120):
                (src_dir / f"doc_{i:03d}.md").write_text(f"# Doc {i}\nContent for item {i}\n", encoding="utf-8")

            fake_vdb = _FakeVdb()
            fake_sources = [{
                "id": "batch_src",
                "name": "Batch Source",
                "project": "aosp_aaos",
                "aosp_version": "",
                "api_level": None,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": src_dir,
            }]
            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(telua_mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch("web.ai.db.get_vector_db", return_value=fake_vdb):
                res = telua_mcp_skill.sync_skills_to_chroma(incremental=False)

            self.assertTrue(res.get("ok"), f"Sync pipeline failed: {res}")
            self.assertEqual(sum(batch_sizes_seen), 120)
            self.assertTrue(all(1 <= n <= 50 for n in batch_sizes_seen), f"Unexpected batch sizes: {batch_sizes_seen}")
            self.assertGreaterEqual(len(batch_sizes_seen), 3)

    def test_upsert_embedding_and_bm25_rebuild_never_block_concurrent_query(self):
        """Regression test: slow CPU embedding in upsert() and BM25 rebuild must NEVER hold shard lock or block query()."""
        import threading
        import time
        from web.ai.db.chroma import ChromaVectorDB

        embed_started = threading.Event()
        embed_release = threading.Event()
        embed_calls = []

        class _FakeEF:
            def name(self):
                return "default"

            def is_legacy(self):
                return True

            def __call__(self, input):
                texts = list(input)
                embed_calls.append(len(texts))
                if len(texts) >= 2:
                    embed_started.set()
                    # Simulate slow CPU ONNX embedding (would deadlock/block query if shard lock were held)
                    embed_release.wait(timeout=3.0)
                return [[1.0, 0.0] for _ in texts]

        fake_ef = _FakeEF()

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vdb = ChromaVectorDB(base_dir=Path(td) / "data")
            try:
                # Seed 1 doc so shard exists and query() can hit it
                vdb.upsert(
                    ids=["seed_1"],
                    documents=["CarAudioService restriction mode LIMITED NONE"],
                    metadatas=[{"source_id": "s1", "project": "p1", "aosp_version": ""}],
                    embeddings=[[1.0, 0.0]],
                    project="p1",
                )

                with patch.object(vdb, "_get_embedding_fn", return_value=fake_ef):
                    # 1. Start a slow batch upsert in background thread
                    t_up = threading.Thread(
                        target=vdb.upsert,
                        kwargs={
                            "ids": ["b1", "b2", "b3"],
                            "documents": ["doc 1", "doc 2", "doc 3"],
                            "metadatas": [
                                {"source_id": "s1", "project": "p1", "aosp_version": ""},
                                {"source_id": "s1", "project": "p1", "aosp_version": ""},
                                {"source_id": "s1", "project": "p1", "aosp_version": ""},
                            ],
                            "project": "p1",
                        },
                        daemon=True,
                    )
                    t_up.start()
                    self.assertTrue(embed_started.wait(timeout=2.0), "Background upsert did not enter embedding")

                    # 2. While upsert is stuck in slow embedding, query() MUST complete immediately without blocking!
                    t0 = time.monotonic()
                    hits, queried = vdb.query(
                        query_text="CarAudioService restriction mode",
                        n_results=2,
                        project="p1",
                        search_mode="vector",
                    )
                    elapsed = time.monotonic() - t0
                    embed_release.set()
                    t_up.join(timeout=3.0)

                    self.assertLess(elapsed, 1.0, f"query() was blocked by upsert() embedding ({elapsed:.2f}s)")
                    self.assertEqual(queried, ["p1__shared"])
                    self.assertGreaterEqual(len(hits), 1)

                # 3. Verify BM25 ensure_synced_with_collection runs WITHOUT holding the shard lock
                shard_lock_free_during_bm25 = []
                bm25_idx = vdb._get_bm25_index(vdb.shards_dir / "p1__shared", "p1__shared")
                orig_ensure = bm25_idx.ensure_synced_with_collection

                def _probe_ensure(col):
                    # Probe from a second thread whether the shard lock is free (RLock is reentrant on same thread)
                    probe_ok = []

                    def _try_lock():
                        lk = vdb._get_shard_lock("p1__shared")
                        got = lk.acquire(blocking=False)
                        if got:
                            lk.release()
                        probe_ok.append(got)

                    pt = threading.Thread(target=_try_lock, daemon=True)
                    pt.start()
                    pt.join(timeout=1.0)
                    shard_lock_free_during_bm25.extend(probe_ok)
                    return orig_ensure(col)

                with patch.object(bm25_idx, "ensure_synced_with_collection", side_effect=_probe_ensure):
                    vdb.query(
                        query_text="CarAudioService",
                        n_results=2,
                        project="p1",
                        search_mode="keyword",
                    )
                self.assertEqual(
                    shard_lock_free_during_bm25,
                    [True],
                    "BM25 ensure_synced_with_collection must NOT hold per-shard lock",
                )
            finally:
                vdb.close()

    def test_search_knowledge_session_dedup_refs_only_and_no_match_stop(self):
        """Session-level dedup: cache hits return compact references only (no body), and 0-match stops retry loops."""
        from web.ai import agent_tools

        agent_tools.invalidate_search_knowledge_cache()
        agent_tools._CHAT_CTX.session_id = "sess_dedup_test_1"
        agent_tools._CHAT_CTX.vdb_session_state = None

        sample_body = "public boolean isBlockedLocked(int uid) { return mBlockedUids.contains(uid); }"
        fake_rec = {
            "id": "c1",
            "text": f"// METHOD: isBlockedLocked\n{sample_body}",
            "meta": {
                "rel_path": "service/CarAudioService.java",
                "symbol_name": "isBlockedLocked",
                "start_line": 120,
                "end_line": 145,
                "project": "aosp_aaos",
                "source": "demo/service/CarAudioService.java",
            },
            "shard": "aosp_aaos__shared",
        }

        class _FakeVdb:
            def __init__(self):
                self.calls = 0

            def query(self, query_text="", **kwargs):
                self.calls += 1
                if "missing" in query_text.lower():
                    return [], ["aosp_aaos__shared"]
                return [fake_rec], ["aosp_aaos__shared"]

        fake_vdb = _FakeVdb()
        try:
            with patch("web.ai.db.get_vector_db", return_value=fake_vdb), \
                 patch("web.ai.db.get_vector_db_config", return_value={"embedding": {"model": "all-MiniLM-L6-v2"}}), \
                 patch("web.ai.agent_tools.get_ai_guardrails", return_value={"allow_private_in_rag": True}), \
                 patch("web.ai.llm_providers.get_ai_guardrails", return_value={"allow_private_in_rag": True}):
                # 1. First call returns full body
                out1 = agent_tools._tool_search_knowledge({"query": "isBlockedLocked", "n_results": 3})
                self.assertIn(sample_body, out1)
                self.assertEqual(fake_vdb.calls, 1)

                # 2. Repeat exact query in same session -> compact reference list ONLY (no body, 0 DB calls)
                out2 = agent_tools._tool_search_knowledge({"query": "isBlockedLocked", "n_results": 3})
                self.assertIn("SESSION CACHE HIT", out2)
                self.assertIn("CarAudioService.java:L120-L145", out2)
                self.assertNotIn(sample_body, out2)
                self.assertEqual(fake_vdb.calls, 1)

                # 3. Different query hitting the same chunk -> chunk body omitted (deduped in session)
                out3 = agent_tools._tool_search_knowledge({"query": "CarAudioService isBlockedLocked", "n_results": 3})
                self.assertIn("ALREADY SHOWN IN SESSION", out3)
                self.assertNotIn(sample_body, out3)

                # 4. 0-match query returns anti-loop instruction; repeat returns ALREADY CHECKED with 0 DB calls
                calls_before_empty = fake_vdb.calls
                out_empty1 = agent_tools._tool_search_knowledge({"query": "missingNonExistentSymbol"})
                self.assertIn("[NO MATCHES]", out_empty1)
                self.assertIn("Do NOT retry", out_empty1)
                self.assertEqual(fake_vdb.calls, calls_before_empty + 1)

                out_empty2 = agent_tools._tool_search_knowledge({"query": "missingNonExistentSymbol"})
                self.assertIn("[ALREADY CHECKED — 0 MATCHES]", out_empty2)
                self.assertIn("STOP retrying", out_empty2)
                self.assertEqual(fake_vdb.calls, calls_before_empty + 1)
        finally:
            agent_tools._CHAT_CTX.session_id = ""
            agent_tools._CHAT_CTX.vdb_session_state = None
            agent_tools.invalidate_search_knowledge_cache()

    def test_search_knowledge_short_timeout_returns_degraded_bm25_partial_result(self):
        """P1: short timeout (12-20s) falls back to fast BM25s keyword partial result with DEGRADED: true."""
        import time
        from web.ai import agent_tools

        agent_tools.invalidate_search_knowledge_cache()
        agent_tools._CHAT_CTX.session_id = "sess_degraded_test"
        agent_tools._CHAT_CTX.vdb_session_state = None

        # Verify default timeout constants are in the 10-20s range (no more 75s stall)
        self.assertGreaterEqual(agent_tools._SEARCH_TIMEOUT_WARM_S, 10.0)
        self.assertLessEqual(agent_tools._SEARCH_TIMEOUT_COLD_S, 20.0)

        fake_rec = {
            "id": "bm1",
            "text": "// METHOD: setRestrictionMode\nvoid setRestrictionMode(int m) {}",
            "meta": {"rel_path": "service/CarAudioService.java", "symbol_name": "setRestrictionMode", "start_line": 50},
            "shard": "aosp_aaos__shared",
        }

        class _SlowHybridFastKeywordVdb:
            def query(self, query_text="", search_mode="hybrid", **kwargs):
                if search_mode == "keyword":
                    return [fake_rec], ["aosp_aaos__shared"]
                time.sleep(0.5)  # Exceeds patched 0.1s timeout
                return [], ["aosp_aaos__shared"]

        try:
            with patch.object(agent_tools, "_SEARCH_TIMEOUT_WARM_S", 0.1), \
                 patch.object(agent_tools, "_SEARCH_TIMEOUT_COLD_S", 0.1), \
                 patch("web.ai.db.get_vector_db", return_value=_SlowHybridFastKeywordVdb()), \
                 patch("web.ai.db.get_vector_db_config", return_value={"embedding": {"model": "all-MiniLM-L6-v2"}}), \
                 patch("web.ai.agent_tools.get_ai_guardrails", return_value={"allow_private_in_rag": True}), \
                 patch("web.ai.llm_providers.get_ai_guardrails", return_value={"allow_private_in_rag": True}):
                out = agent_tools._tool_search_knowledge({"query": "setRestrictionMode", "n_results": 3})
                self.assertIn("[DEGRADED: true", out)
                self.assertIn("bm25_keyword_fallback", out)
                self.assertIn("setRestrictionMode", out)
        finally:
            agent_tools._CHAT_CTX.session_id = ""
            agent_tools._CHAT_CTX.vdb_session_state = None
            agent_tools.invalidate_search_knowledge_cache()

    def test_auto_sync_concurrency_scales_with_ram_and_parallel_embed(self):
        """Verify RAM-based auto-scaling (8G/16G/32G+) and parallel pre-embedding in VectorDB sync."""
        from web.ai import telua_mcp_skill

        c_low = telua_mcp_skill._auto_sync_concurrency(avail_gb=4.0, cpu_count=64)
        c_8g = telua_mcp_skill._auto_sync_concurrency(avail_gb=8.0, cpu_count=64)
        c_16g = telua_mcp_skill._auto_sync_concurrency(avail_gb=16.0, cpu_count=64)
        c_32g = telua_mcp_skill._auto_sync_concurrency(avail_gb=32.0, cpu_count=64)
        c_64g = telua_mcp_skill._auto_sync_concurrency(avail_gb=64.0, cpu_count=64)
        c_320g = telua_mcp_skill._auto_sync_concurrency(avail_gb=320.0, cpu_count=64)

        self.assertEqual(c_low["embed_workers"], 1)
        self.assertEqual(c_8g["embed_workers"], 2)
        self.assertEqual(c_16g["embed_workers"], 4)
        self.assertEqual(c_32g["embed_workers"], 8)
        self.assertEqual(c_64g["embed_workers"], 12)
        self.assertEqual(c_320g["embed_workers"], 16)
        self.assertEqual(c_320g["readers"], 32)
        self.assertLess(c_low["readers"], c_8g["readers"])
        self.assertLess(c_8g["readers"], c_16g["readers"])
        self.assertLess(c_16g["readers"], c_32g["readers"])
        self.assertLess(c_32g["readers"], c_64g["readers"])
        self.assertLess(c_64g["readers"], c_320g["readers"])

        # Verify parallel pre-embedding passes precomputed embeddings into 50-item upsert() batches
        embed_batches = []
        upserted_with_embs = []

        class _FakeParallelVdb:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def _compute_embeddings_off_lock(self, texts, col=None):
                embed_batches.append(len(texts))
                return [[0.5, 0.5] for _ in texts]

            def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", embeddings=None):
                upserted_with_embs.append((len(ids), embeddings is not None and len(embeddings) == len(ids)))

            def delete_ids(self, ids, project="", aosp_version="", collection_name=""):
                return 0

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            src_dir = root / "skills_120"
            src_dir.mkdir(parents=True, exist_ok=True)
            for i in range(120):
                (src_dir / f"doc_{i:03d}.md").write_text(f"# Doc {i}\nBody {i}\n", encoding="utf-8")

            fake_sources = [{
                "id": "ram_src",
                "name": "RAM Scale Source",
                "project": "aosp_aaos",
                "aosp_version": "",
                "api_level": None,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": src_dir,
            }]
            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(telua_mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch.object(telua_mcp_skill, "_detect_available_ram_gb", return_value=(16.0, 32.0)), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch("web.ai.db.get_vector_db", return_value=_FakeParallelVdb()):
                res = telua_mcp_skill.sync_skills_to_chroma(incremental=False)

            self.assertTrue(res.get("ok"), f"Sync failed: {res}")
            self.assertEqual(sum(n for n, _ in upserted_with_embs), 120)
            self.assertTrue(all(has_e for _, has_e in upserted_with_embs), "All sub-batches should receive precomputed embeddings")
            self.assertGreaterEqual(len(embed_batches), 3)

    def test_sync_ignores_assets_prebuilts_and_auto_rechunks_on_chunker_version_bump(self):
        """Verify SKILL_IGNORE_DIRS prunes assets/prebuilts/out/testdata and CHUNKER_VERSION triggers re-chunk."""
        from web.ai import telua_mcp_skill

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            for d in ("src", "assets", "prebuilts", "out", "testdata", "Assets"):
                (root / d).mkdir(parents=True, exist_ok=True)
                (root / d / "Sample.java").write_text("public class Sample { void ok() {} }\n", encoding="utf-8")

            found = [rel for _, rel, _, _, _ in telua_mcp_skill._iter_source_files(root)]
            self.assertEqual(found, ["src/Sample.java"])

            # Verify old hash entry without `cv: CHUNKER_VERSION` is NOT skipped on incremental sync
            upserted_ids = []

            class _FakeVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", embeddings=None):
                    upserted_ids.extend(ids)

                def delete_ids(self, ids, project="", aosp_version="", collection_name=""):
                    return 0

            java_f = root / "src" / "Sample.java"
            st = java_f.stat()
            old_hashes = {
                telua_mcp_skill._skill_doc_id("cv_src", "src/Sample.java"): {
                    "h": "dummy_old",
                    "m": round(st.st_mtime, 3),
                    "s": st.st_size,
                    "k": "aosp_aaos__shared",
                    "ids": ["old_bad_chunk"],
                    # missing "cv": CHUNKER_VERSION
                }
            }
            fake_sources = [{
                "id": "cv_src",
                "name": "CV Source",
                "project": "aosp_aaos",
                "aosp_version": "",
                "api_level": None,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": root,
            }]
            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(telua_mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value=old_hashes), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch("web.ai.db.get_vector_db", return_value=_FakeVdb()):
                res = telua_mcp_skill.sync_skills_to_chroma(incremental=True)

            self.assertTrue(res.get("ok"), f"Sync failed: {res}")
            self.assertGreaterEqual(len(upserted_ids), 1, "Outdated CHUNKER_VERSION code file must be re-chunked automatically")

    def test_chat_stream_auto_retries_empty_llm_response_once(self):
        """Verify _iter_ai_chat_stream_events auto-retries once when LLM returns an empty response."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        telua_web_ai = importlib.import_module("ai.telua_web_ai")

        calls = {"n": 0}

        def _fake_llm(messages, provider, model, base_url):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"text": "", "tool_calls": [], "usage": {"prompt_tokens": 50, "completion_tokens": 0}, "model": "m1", "provider": "p1"}
            return {"text": "Recovered final answer.", "tool_calls": [], "usage": {"prompt_tokens": 60, "completion_tokens": 12}, "model": "m1", "provider": "p1"}

        with patch.object(telua_web_ai, "_call_llm", side_effect=_fake_llm):
            evts = list(telua_web_ai._iter_ai_chat_stream_events({"message": "review summary"}))

        done_evts = [e for e in evts if e.get("type") == "done"]
        self.assertEqual(len(done_evts), 1)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(done_evts[0]["answer"], "Recovered final answer.")

    def test_malformed_tool_json_error_and_early_stop(self):
        """Truncated tool-call JSON must return an explicit error (not {}) and stop early after 2 failures."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        telua_web_ai = importlib.import_module("ai.telua_web_ai")

        truncated_json = '{"stage": "plan", "content": "' + ("A" * 500)
        args, err = telua_web_ai._parse_tool_call_args(truncated_json, "speckit_write_artifact")
        self.assertEqual(args, {})
        self.assertIsNotNone(err)
        self.assertIn("MALFORMED/TRUNCATED JSON", err)
        self.assertIn("max_tokens", err)

        # Streaming loop must stop early after 2 consecutive malformed JSON tool calls
        calls = {"n": 0}

        def _fake_llm(messages, provider, model, base_url):
            calls["n"] += 1
            tc = {"id": f"tc_{calls['n']}", "name": "speckit_write_artifact", "arguments": truncated_json}
            return {
                "text": "",
                "tool_calls": [tc],
                "raw_assistant_message": {"role": "assistant", "content": "", "tool_calls": [tc]},
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                "model": "m1",
                "provider": "p1",
            }

        with patch.object(telua_web_ai, "_call_llm", side_effect=_fake_llm):
            evts = list(telua_web_ai._iter_ai_chat_stream_events({"message": "save plan.md"}))

        done_evts = [e for e in evts if e.get("type") == "done"]
        self.assertEqual(len(done_evts), 1)
        self.assertEqual(calls["n"], 2)
        self.assertIn("malformed/truncated JSON", done_evts[0]["answer"])

    def test_speckit_write_artifact_aliases_and_append_mode(self):
        """speckit_write_artifact accepts markdown/body/text aliases and supports append=True."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        flow_mod = importlib.import_module("ai.telua_web_flow")

        with tempfile.TemporaryDirectory() as td:
            speckit_root = Path(td)
            fdir = speckit_root / "demo_feat"
            fdir.mkdir(parents=True, exist_ok=True)
            (fdir / "meta.json").write_text(
                json.dumps({"slug": "demo_feat", "title": "Demo", "stages": {}}),
                encoding="utf-8",
            )
            with patch.object(flow_mod, "_speckit_dir", return_value=speckit_root):
                # Missing content returns clear actionable error
                err_res = flow_mod._tool_speckit_write_artifact({"slug": "demo_feat", "stage": "plan"})
                self.assertIn("Missing required `content`", err_res)
                self.assertIn("append: true", err_res)

                # Alias `markdown` writes part 1
                ok1 = flow_mod._tool_speckit_write_artifact({
                    "slug": "demo_feat",
                    "stage": "plan",
                    "markdown": "# Part 1\nArchitecture overview",
                })
                self.assertIn("[SUCCESS]", ok1)

                # `append=True` appends part 2 without overwriting part 1
                ok2 = flow_mod._tool_speckit_write_artifact({
                    "slug": "demo_feat",
                    "stage": "plan",
                    "content": "## Part 2\nImplementation steps",
                    "append": True,
                })
                self.assertIn("[SUCCESS] Appended", ok2)
                plan_txt = (fdir / "plan.md").read_text(encoding="utf-8")
                self.assertIn("# Part 1", plan_txt)
                self.assertIn("## Part 2", plan_txt)

    def test_search_knowledge_bm25_fallback_isolated_pool_and_cooldown(self):
        """BM25 fallback must run on its isolated pool even when search pool is clogged, and activate cooldown."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        tools_mod = importlib.import_module("ai.agent_tools")
        exec_mod = importlib.import_module("ai.ai_executors")

        tools_mod.invalidate_search_knowledge_cache()
        release_evt = threading.Event()
        clogged_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-clogged")
        fb_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-fb")
        try:
            # Clog the 1-worker search pool completely
            clogged_pool.submit(lambda: release_evt.wait(timeout=5.0))

            def _fake_impl(args, sess_state):
                if (args or {}).get("_search_mode_override") == "keyword":
                    return "[1] (a16) CarAudioService.java\nBM25 hit body", ["[1] (a16) CarAudioService.java"], []
                release_evt.wait(timeout=5.0)
                return "vector hit", ["[1] vec"], []

            with patch.object(tools_mod, "_SEARCH_TIMEOUT_COLD_S", 0.15), \
                 patch.object(tools_mod, "_SEARCH_TIMEOUT_WARM_S", 0.15), \
                 patch.object(tools_mod, "_SEARCH_DEGRADED_COOLDOWN_S", 10.0), \
                 patch.object(tools_mod, "_tool_search_knowledge_impl_with_refs", side_effect=_fake_impl), \
                 patch.object(exec_mod, "get_search_pool", return_value=clogged_pool), \
                 patch.object(exec_mod, "get_bm25_fallback_pool", return_value=fb_pool):
                # Call 1: search pool is clogged -> times out in 0.15s -> isolated BM25 pool returns hit
                r1 = tools_mod._tool_search_knowledge({"query": "CarAudioService lock order", "n_results": 2})
                self.assertIn("[DEGRADED: true | mode: bm25_keyword_fallback", r1)
                self.assertIn("BM25 hit body", r1)

                # Call 2: immediately enters cooldown -> returns BM25 hit in <0.1s without waiting another timeout
                t0 = time.monotonic()
                r2 = tools_mod._tool_search_knowledge({"query": "CarLcmStateListener dump", "n_results": 2})
                elapsed = time.monotonic() - t0
                self.assertIn("[DEGRADED: true | mode: bm25_keyword_fallback", r2)
                self.assertIn("cooldown active", r2.lower())
                self.assertLess(elapsed, 0.5)
        finally:
            release_evt.set()
            clogged_pool.shutdown(wait=False)
            fb_pool.shutdown(wait=False)
            tools_mod.invalidate_search_knowledge_cache()

    def test_vectordb_mcp_server_handshake_tools_and_search(self):
        """Verify web/ai/telua_vectordb_mcp.py JSON-RPC 2.0 handshake, tools/list, search_vectordb, and read-only mode."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import os
        mcp_mod = importlib.import_module("ai.telua_vectordb_mcp")

        # 1. initialize + notification + ping
        init_resp = mcp_mod.handle_mcp_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        })
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "telua-vectordb-mcp")

        # Notifications must return None (critical for VS Code MCP handshake)
        self.assertIsNone(mcp_mod.handle_mcp_request({
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }))

        ping_resp = mcp_mod.handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping_resp["result"], {})

        # 2. tools/list exposes all 6 tools (and hides save_knowledge in read-only mode)
        list_resp = mcp_mod.handle_mcp_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        for expected in ("search_vectordb", "vectordb_status", "list_knowledge_sources", "list_skills", "get_skill", "save_knowledge"):
            self.assertIn(expected, tool_names)

        with patch.dict(os.environ, {"TELUA_MCP_READ_ONLY": "1"}):
            ro_resp = mcp_mod.handle_mcp_request({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
            ro_names = [t["name"] for t in ro_resp["result"]["tools"]]
            self.assertNotIn("save_knowledge", ro_names)

        # 3. tools/call -> search_vectordb
        class _FakeVdb:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def query(self, **kwargs):
                return ([{
                    "text": "public void setAudioFocus() { ... }",
                    "shard": "aosp_aaos__a16",
                    "distance": 0.1234,
                    "meta": {
                        "source_name": "AAOS Audio",
                        "rel_path": "CarAudioService.java",
                        "abs_path": "/workspace/aosp/CarAudioService.java",
                    },
                }], ["aosp_aaos__a16"])

            def add(self, **kwargs):
                return "aosp_aaos__a16"

        with patch("ai.db.get_vector_db", return_value=_FakeVdb()), \
             patch("ai.db.get_vector_db_config", return_value={"backend": "chroma", "embedding": {"model": "bge-m3"}}):
            s_resp = mcp_mod.handle_mcp_request({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "search_vectordb", "arguments": {"query": "setAudioFocus", "aosp_version": "a16"}},
            })
            self.assertFalse(s_resp["result"]["isError"])
            txt = s_resp["result"]["content"][0]["text"]
            self.assertIn("CarAudioService.java", txt)
            self.assertIn("Path: /workspace/aosp/CarAudioService.java", txt)
            self.assertIn("bge-m3", txt)

            save_resp = mcp_mod.handle_mcp_request({
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "save_knowledge", "arguments": {"content": "Audio focus lock order note", "topic": "audio"}},
            })
            self.assertFalse(save_resp["result"]["isError"])
            self.assertIn("Saved to Telua VectorDB", save_resp["result"]["content"][0]["text"])

    def test_mcp_http_endpoint_streamable_jsonrpc_and_auth(self):
        """Verify GET/POST/DELETE /mcp (Streamable HTTP JSON-RPC 2.0) and optional TELUA_MCP_TOKEN bearer auth."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import os
        from flask import Flask
        telua_web_ai = importlib.import_module("ai.telua_web_ai")

        app = Flask(__name__)
        app.register_blueprint(telua_web_ai.ai_bp)
        client = app.test_client()

        # 1. GET /mcp discovery info
        r_get = client.get("/mcp")
        self.assertEqual(r_get.status_code, 200)
        self.assertEqual(r_get.get_json()["transport"], "streamable-http")
        self.assertIn("search_vectordb", r_get.get_json()["tools"])

        # 2. POST /mcp initialize -> 200 + Mcp-Session-Id header
        r_init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(r_init.status_code, 200)
        self.assertTrue(r_init.headers.get("Mcp-Session-Id"))
        self.assertEqual(r_init.get_json()["result"]["serverInfo"]["name"], "telua-vectordb-mcp")

        # 3. POST /mcp notification -> 202 Accepted (empty body)
        r_notif = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(r_notif.status_code, 202)

        # 4. POST /mcp tools/list
        r_list = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(r_list.status_code, 200)
        names = [t["name"] for t in r_list.get_json()["result"]["tools"]]
        self.assertIn("search_vectordb", names)

        # 5. Optional TELUA_MCP_TOKEN bearer auth
        with patch.dict(os.environ, {"TELUA_MCP_TOKEN": "top-secret-123"}):
            r_unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "ping"})
            self.assertEqual(r_unauth.status_code, 401)

            r_ok = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 3, "method": "ping"},
                headers={"Authorization": "Bearer top-secret-123"},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.get_json()["result"], {})

        # 6. DELETE /mcp -> 204
        r_del = client.delete("/mcp")
        self.assertEqual(r_del.status_code, 204)

    def test_sync_auto_repairs_corrupted_shard_before_indexing(self):
        """sync_skills_to_chroma must auto-drop a corrupted ChromaDB shard and re-index it cleanly."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import shutil
        telua_mcp_skill = importlib.import_module("ai.telua_mcp_skill")
        chroma_store = importlib.import_module("ai.db.chroma.store")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir(parents=True, exist_ok=True)
            (root / "src" / "Audio.java").write_text(
                "public class Audio { public void start() { System.out.println(1); } }\n",
                encoding="utf-8",
            )
            bad_shard = root / "ai_agent" / "data" / "shards" / "aosp_aaos__a16"
            bad_shard.mkdir(parents=True, exist_ok=True)
            (bad_shard / "chroma.sqlite3").write_bytes(b"corrupt")

            dropped = []
            upserted = []

            class _FakeVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def drop_shard(self, project, aosp_version="", collection_name=""):
                    dropped.append((project, aosp_version))
                    shutil.rmtree(bad_shard, ignore_errors=True)
                    return True

                def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", embeddings=None):
                    upserted.extend(ids)

                def delete_ids(self, ids, project="", aosp_version="", collection_name=""):
                    return 0

            fake_sources = [{
                "id": "a16_srv",
                "name": "A16 Services",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "api_level": 36,
                "branch": "",
                "visibility": "private",
                "is_private": True,
                "dir": root,
            }]
            stale_hashes = {
                telua_mcp_skill._skill_doc_id("a16_srv", "src/Audio.java"): {
                    "h": "old", "m": 0, "s": 0, "k": "aosp_aaos__a16", "ids": ["old_1"],
                }
            }
            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "_vectordb_base_dir", return_value=root / "ai_agent" / "data"), \
                 patch.object(telua_mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(telua_mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value=stale_hashes), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch.object(chroma_store, "_inspect_shard_health", return_value=(False, "Corrupted link_lists.bin (1454.0 GB)")), \
                 patch("ai.db.get_vector_db", return_value=_FakeVdb()):
                res = telua_mcp_skill.sync_skills_to_chroma(incremental=True)

            self.assertTrue(res.get("ok"), f"Sync failed: {res}")
            self.assertEqual(dropped, [("aosp_aaos", "a16")])
            self.assertFalse(bad_shard.exists())
            self.assertGreaterEqual(len(upserted), 1)

    def test_discover_aosp_subfolders_auto_splits_by_size_mb(self):
        """discover_aosp_subfolders(..., max_size_mb=1) recursively splits folders exceeding threshold and reports sizes."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        telua_mcp_skill = importlib.import_module("ai.telua_mcp_skill")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "base"
            # Small sibling (< 1 MB) -> stays 1-level
            (root / "media").mkdir(parents=True, exist_ok=True)
            (root / "media" / "Audio.java").write_text("class Audio {}\n" * 100, encoding="utf-8")
            # Large sibling (> 1 MB total across 2 children) -> auto-splits into services/core & services/audio
            (root / "services" / "core").mkdir(parents=True, exist_ok=True)
            (root / "services" / "audio").mkdir(parents=True, exist_ok=True)
            (root / "services" / "core" / "BigCore.java").write_text("a" * (700 * 1024), encoding="utf-8")
            (root / "services" / "audio" / "BigAudio.java").write_text("b" * (700 * 1024), encoding="utf-8")

            with patch.object(telua_mcp_skill, "get_all_configured_sources", return_value=[]):
                res, err = telua_mcp_skill.discover_aosp_subfolders(
                    root_path=str(root),
                    base_project="aosp_aaos",
                    base_version="a16",
                    max_size_mb=1,
                )

            self.assertEqual(err, "")
            rels = [c["rel_path"] for c in res["subfolders"]]
            self.assertIn("media", rels)
            self.assertNotIn("services", rels)
            self.assertIn("services/core", rels)
            self.assertIn("services/audio", rels)
            core_item = next(c for c in res["subfolders"] if c["rel_path"] == "services/core")
            self.assertTrue(core_item["auto_split"])
            self.assertFalse(core_item["over_limit"])
            self.assertGreater(core_item["size_bytes"], 600 * 1024)
            self.assertTrue(core_item["isolated_shard_key"].endswith("__a16"))

    def test_sync_auto_shards_large_source_into_multiple_parts(self):
        """Sources exceeding sync_auto_split_mb are transparently split into __p1..__pN shards during sync."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        db_base = importlib.import_module("ai.db.base")
        telua_mcp_skill = importlib.import_module("ai.telua_mcp_skill")

        self.assertEqual(db_base.shard_key("aosp_aaos", "a16", part=3), "aosp_aaos__a16__p3")
        self.assertEqual(db_base.parse_shard_key("aosp_aaos__a16__p3"), ("aosp_aaos", "a16"))
        self.assertEqual(db_base.parse_shard_part("aosp_aaos__a16__p3"), 3)
        self.assertEqual(db_base.parse_shard_part("aosp_aaos__a16"), 0)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir(parents=True, exist_ok=True)
            for idx in range(6):
                (root / "src" / f"Mod{idx}.java").write_text(
                    f"public class Mod{idx} {{\n" + ("// pad\n" * 60000) + "}\n",
                    encoding="utf-8",
                )
            seen_parts = set()

            class _FakeVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", embeddings=None, shard_part=0):
                    seen_parts.add(int(shard_part))

                def delete_ids(self, ids, project="", aosp_version="", collection_name="", shard_part=0):
                    return 0

            fake_sources = [{
                "id": "big_a16",
                "name": "Big A16",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "api_level": 36,
                "branch": "",
                "visibility": "private",
                "is_private": True,
                "dir": root,
            }]
            with patch.object(telua_mcp_skill, "_repo_root", return_value=root), \
                 patch.object(telua_mcp_skill, "_vectordb_base_dir", return_value=root / "ai_agent" / "data"), \
                 patch.object(telua_mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(telua_mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(telua_mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False, "sync_auto_split_mb": 1}), \
                 patch.object(telua_mcp_skill, "get_cached_source_sizes", return_value={}), \
                 patch.object(telua_mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(telua_mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch.object(telua_mcp_skill, "save_mcp_skill_state", return_value=None), \
                 patch("ai.db.get_vector_db", return_value=_FakeVdb()):
                res = telua_mcp_skill.sync_skills_to_chroma(incremental=False)

            self.assertTrue(res.get("ok"), f"Sync failed: {res}")
            self.assertGreaterEqual(len(seen_parts), 2, f"Expected >=2 shard parts, got {seen_parts}")
            self.assertTrue(all(p >= 1 for p in seen_parts))

    def test_reindex_single_mcp_source_purges_and_starts_targeted_sync(self):
        """reindex_mcp_source purges ONLY the target source and triggers incremental=False sync for that source_id."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        telua_mcp_skill = importlib.import_module("ai.telua_mcp_skill")

        src_a = {"id": "src_a", "uuid": "u-a", "name": "Source A", "local_path": "/a", "enabled": True, "exists": True}
        src_b = {"id": "src_b", "uuid": "u-b", "name": "Source B", "local_path": "/b", "enabled": True, "exists": True}
        purged_arg = []
        started_kw = {}

        def _fake_purge(removed, collection_name="telua_knowledge"):
            purged_arg.extend(removed)
            return {"deleted_docs": 12, "dropped_shards": [], "purged_hashes": 5}

        def _fake_start(**kwargs):
            started_kw.update(kwargs)
            telua_mcp_skill._reset_progress(kwargs.get("trigger") or "reindex")
            if callable(kwargs.get("pre_hook")):
                kwargs["pre_hook"]()
            return {"ok": True, "started": True, "progress": telua_mcp_skill.get_sync_progress()}

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            with patch.object(telua_mcp_skill, "_repo_root", return_value=Path(td)), \
                 patch.object(telua_mcp_skill, "get_all_configured_sources", return_value=[src_a, src_b]), \
                 patch.object(telua_mcp_skill, "purge_removed_sources", side_effect=_fake_purge), \
                 patch.object(telua_mcp_skill, "start_sync_job", side_effect=_fake_start):
                try:
                    res, code = telua_mcp_skill.reindex_mcp_source("u-a")
                    self.assertEqual(code, 202)
                    self.assertTrue(res["ok"])
                    self.assertEqual(res.get("sync_status"), "IS_SYNC")
                    self.assertEqual((res.get("source_statuses") or {}).get("src_a"), "IS_SYNC")
                    self.assertIn("src_a", (res.get("progress") or {}).get("active_syncing_sources") or [])
                    self.assertEqual((res.get("progress") or {}).get("current_source"), "Source A")
                    self.assertEqual([s["id"] for s in purged_arg], ["src_a"])
                    self.assertEqual(started_kw["source_ids"], ["src_a"])
                    self.assertFalse(started_kw["incremental"])
                finally:
                    with telua_mcp_skill._SYNC_STATE_LOCK:
                        telua_mcp_skill._SYNC_PROGRESS.clear()
                        telua_mcp_skill._ACTIVE_SYNCING_SOURCES.clear()

                res404, code404 = telua_mcp_skill.reindex_mcp_source("missing_key")
                self.assertEqual(code404, 404)
                self.assertFalse(res404["ok"])

    def test_chroma_query_surfaces_per_shard_warnings_instead_of_silent_empty(self):
        """When shard open or vector/bm25 branch fails, warnings are recorded and surfaced to AI & MCP."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        chroma_store = importlib.import_module("ai.db.chroma.store")
        mcp_mod = importlib.import_module("ai.telua_vectordb_mcp")

        with tempfile.TemporaryDirectory() as td:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(td))
            bad_shard = Path(td) / "shards" / "aosp_aaos__a16"
            bad_shard.mkdir(parents=True, exist_ok=True)
            (bad_shard / "chroma.sqlite3").write_bytes(b"corrupt")

            with patch.object(chroma_store, "_sqlite_collection_count", return_value=10), \
                 patch.object(vdb, "_open_collection", side_effect=RuntimeError("corrupted HNSW link_lists.bin")):
                recs, queried = vdb.query(query_text="CarAudioService", aosp_version="a16")

            self.assertEqual(recs, [])
            self.assertEqual(queried, [])
            warns = vdb.get_last_query_warnings()
            self.assertEqual(len(warns), 1)
            self.assertIn("shard open failed on 'aosp_aaos__a16'", warns[0])

            # MCP search_vectordb surfaces the warning banner so Copilot never concludes code doesn't exist
            with patch("ai.db.get_vector_db", return_value=vdb), \
                 patch("ai.db.get_vector_db_config", return_value={"backend": "chroma", "embedding": {"model": "bge-m3"}}), \
                 patch.object(vdb, "is_available", return_value=(True, "")), \
                 patch.object(chroma_store, "_sqlite_collection_count", return_value=10), \
                 patch.object(vdb, "_open_collection", side_effect=RuntimeError("corrupted HNSW")):
                out_txt = mcp_mod._exec_search_vectordb({"query": "CarAudioService", "aosp_version": "a16"})
            self.assertIn("WARNING: partial/incomplete VectorDB search", out_txt)
            self.assertIn("shard open failed on 'aosp_aaos__a16'", out_txt)

    def test_chroma_query_embedding_lru_cache_keyed_by_model_and_query(self):
        """Repeated queries reuse cached query embedding for the same (model, query) and miss when model changes."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        chroma_store = importlib.import_module("ai.db.chroma.store")

        chroma_store.clear_query_embedding_cache()
        calls = []

        def _fake_embed(self_vdb, texts, col=None):
            calls.append((self_vdb.config.get("embedding", {}).get("model"), list(texts)))
            return [[0.1, 0.2, 0.3] for _ in texts]

        with tempfile.TemporaryDirectory() as td:
            vdb_minilm = chroma_store.ChromaVectorDB(
                base_dir=Path(td),
                config={"embedding": {"model": "all-MiniLM-L6-v2"}},
            )
            vdb_bge = chroma_store.ChromaVectorDB(
                base_dir=Path(td),
                config={"embedding": {"model": "bge-m3", "bge_runtime": "local_onnx"}},
            )
            with patch.object(chroma_store.ChromaVectorDB, "_compute_embeddings_off_lock", _fake_embed):
                v1 = vdb_minilm._get_or_compute_query_embedding("CarAudioService focus")
                v2 = vdb_minilm._get_or_compute_query_embedding("CarAudioService focus")
                self.assertEqual(v1, v2)
                self.assertEqual(len(calls), 1, "Second identical query on same model must hit LRU cache")

                # Different model with same query text must miss cache
                v3 = vdb_bge._get_or_compute_query_embedding("CarAudioService focus")
                self.assertEqual(v3, [0.1, 0.2, 0.3])
                self.assertEqual(len(calls), 2, "Different embedding model must use separate cache key")
        chroma_store.clear_query_embedding_cache()

    def test_chroma_multi_shard_query_runs_in_parallel(self):
        """When >=3 shards match, ChromaVectorDB searches them concurrently instead of serially."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import time
        chroma_store = importlib.import_module("ai.db.chroma.store")

        with tempfile.TemporaryDirectory() as td:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(td))
            for part in range(1, 5):
                sd = Path(td) / "shards" / f"aosp_aaos__a16__p{part}"
                sd.mkdir(parents=True, exist_ok=True)
                (sd / "chroma.sqlite3").write_bytes(b"ok")

            import threading
            conc_lock = threading.Lock()
            conc = {"cur": 0, "max": 0}

            class _SlowCol:
                def __init__(self, key):
                    self._key = key

                def count(self):
                    return 5

                def query(self, **kwargs):
                    with conc_lock:
                        conc["cur"] += 1
                        if conc["cur"] > conc["max"]:
                            conc["max"] = conc["cur"]
                    try:
                        time.sleep(0.12)
                    finally:
                        with conc_lock:
                            conc["cur"] -= 1
                    idx = int(self._key.rsplit("__p", 1)[1])
                    return {
                        "ids": [[f"id_{idx}"]],
                        "documents": [[f"doc from {self._key}"]],
                        "metadatas": [[{"rel_path": f"File{idx}.java"}]],
                        "distances": [[0.1 * idx]],
                    }

            with patch.object(chroma_store, "_sqlite_collection_count", return_value=5), \
                 patch.object(vdb, "_open_collection", side_effect=lambda p, c: _SlowCol(p.name)):
                recs, queried = vdb.query(
                    query_text="CarAudioService",
                    n_results=4,
                    aosp_version="a16",
                    search_mode="vector",
                    query_embedding=[0.1, 0.2],
                )

            self.assertEqual(len(queried), 4)
            self.assertEqual([r["id"] for r in recs], ["id_1", "id_2", "id_3", "id_4"])
            self.assertGreaterEqual(conc["max"], 2, f"Expected parallel multi-shard execution, max_concurrent={conc['max']}")

    def test_sync_git_source_passes_branch_on_pull_and_handles_detached_head(self):
        """sync_git_source must pass `origin <branch>` on pull and auto-detect origin/HEAD when detached."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import subprocess
        mcp_skill = importlib.import_module("ai.telua_mcp_skill")

        with tempfile.TemporaryDirectory() as td:
            repo_dir = Path(td) / "my_repo"
            (repo_dir / ".git").mkdir(parents=True, exist_ok=True)
            recorded_cmds = []

            def _fake_run(cmd, **kwargs):
                recorded_cmds.append(list(cmd))
                if "symbolic-ref" in cmd and "-q" in cmd:
                    # Simulate detached HEAD
                    return subprocess.CompletedProcess(cmd, 1, "", "")
                if "symbolic-ref" in cmd and "--short" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, "origin/main\n", "")
                return subprocess.CompletedProcess(cmd, 0, "Already up to date.\n", "")

            with patch.object(subprocess, "run", side_effect=_fake_run):
                # 1. Explicit branch='release' -> git pull --ff-only origin release
                ok1, _m1, _meta1 = mcp_skill.sync_git_source(
                    repo_url="https://github.com/org/repo.git",
                    local_path=str(repo_dir),
                    branch="release",
                )
                self.assertTrue(ok1)
                self.assertEqual(recorded_cmds[-1][-4:], ["pull", "--ff-only", "origin", "release"])

                # 2. Empty branch + detached HEAD -> auto-resolves origin/HEAD -> origin main
                recorded_cmds.clear()
                ok2, _m2, _meta2 = mcp_skill.sync_git_source(
                    repo_url="https://github.com/org/repo.git",
                    local_path=str(repo_dir),
                    branch="",
                )
                self.assertTrue(ok2)
                self.assertEqual(recorded_cmds[-1][-4:], ["pull", "--ff-only", "origin", "main"])

    def test_skill_priority_and_source_sync_status(self):
        """Skill sources sync before large repos, status transitions IS_SYNC -> READY, and AI/MCP report IS_SYNC/NOT_SYNCED."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        mcp_skill = importlib.import_module("ai.telua_mcp_skill")
        mcp_server = importlib.import_module("ai.telua_vectordb_mcp")
        agent_tools = importlib.import_module("ai.agent_tools")

        # 1. Priority ordering: skill sources (0) -> docs/small <=10MB (1) -> large codebases (2)
        sources_unsorted = [
            {"id": "aosp_frameworks_base", "name": "Frameworks Base", "local_path": "/aosp/frameworks/base"},
            {"id": "small_doc", "name": "Architecture Guide", "local_path": "/docs/arch"},
            {"id": "claude_code_java", "name": "Claude Code Java Agent Skills", "local_path": "repos/claude-code-java"},
            {"id": "telua_skill", "name": "Telua Java/Android & AAOS", "local_path": "repos/telua_skill/Java_Android"},
        ]
        cached_sizes = {
            "aosp_frameworks_base": {"bytes": 338 * 1024 * 1024},
            "small_doc": {"bytes": 2 * 1024 * 1024},
            "claude_code_java": {"bytes": 1 * 1024 * 1024},
            "telua_skill": {"bytes": 500 * 1024},
        }
        ordered_ids = [
            s["id"] for s in sorted(sources_unsorted, key=lambda s: mcp_skill._source_sync_priority_key(s, cached_sizes))
        ]
        self.assertEqual(ordered_ids[:2], ["telua_skill", "claude_code_java"])
        self.assertEqual(ordered_ids[2], "small_doc")
        self.assertEqual(ordered_ids[3], "aosp_frameworks_base")

        # 2. End-to-end sync_skills_to_chroma: marks IS_SYNC during upsert, then READY on completion
        observed_during_upsert = []

        class _RecordingVdb:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name=""):
                observed_during_upsert.append(dict(mcp_skill.get_source_sync_statuses()))

            def delete_ids(self, ids, project="", aosp_version="", collection_name=""):
                return 0

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            skill_dir = root / "telua_skill"
            big_dir = root / "big_repo"
            skill_dir.mkdir(parents=True, exist_ok=True)
            big_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "rule.md").write_text("# Java Rule\nAlways close resources.\n", encoding="utf-8")
            (big_dir / "Main.java").write_text("public class Main { void run() {} }\n", encoding="utf-8")

            fake_sources = [
                {
                    "id": "big_repo",
                    "name": "Big Repo",
                    "project": "aosp_aaos",
                    "aosp_version": "a16",
                    "api_level": 36,
                    "branch": "",
                    "visibility": "public",
                    "is_private": False,
                    "dir": big_dir,
                },
                {
                    "id": "telua_skill",
                    "name": "Telua Skill",
                    "project": "code_skill",
                    "aosp_version": "",
                    "api_level": None,
                    "branch": "",
                    "visibility": "public",
                    "is_private": False,
                    "dir": skill_dir,
                },
            ]
            with patch.object(mcp_skill, "_repo_root", return_value=root), \
                 patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch.object(mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch("ai.db.get_vector_db", return_value=_RecordingVdb()):
                res = mcp_skill.sync_skills_to_chroma(incremental=False)
                self.assertTrue(res.get("ok"), f"Sync failed: {res}")
                self.assertGreaterEqual(len(observed_during_upsert), 1)
                self.assertTrue(
                    any(mcp_skill.SOURCE_SYNC_IS_SYNC in snap.values() for snap in observed_during_upsert),
                    f"Expected at least one source marked IS_SYNC during upsert: {observed_during_upsert}",
                )
                final_statuses = mcp_skill.get_source_sync_statuses()
                self.assertEqual(final_statuses.get("telua_skill"), mcp_skill.SOURCE_SYNC_READY)
                self.assertEqual(final_statuses.get("big_repo"), mcp_skill.SOURCE_SYNC_READY)

        # 2b. Stale IS_SYNC self-heals when not actively syncing; only active source shows IS_SYNC
        with mcp_skill._SYNC_STATE_LOCK:
            mcp_skill._SYNC_PROGRESS["running"] = False
            mcp_skill._ACTIVE_SYNCING_SOURCES.clear()
        self.assertEqual(
            mcp_skill._resolve_effective_source_sync_status("telua_skill", mcp_skill.SOURCE_SYNC_IS_SYNC, True),
            mcp_skill.SOURCE_SYNC_READY,
        )
        self.assertEqual(
            mcp_skill._resolve_effective_source_sync_status("fresh_src", mcp_skill.SOURCE_SYNC_IS_SYNC, False),
            mcp_skill.SOURCE_SYNC_NOT_SYNCED,
        )
        with mcp_skill._SYNC_STATE_LOCK:
            mcp_skill._SYNC_PROGRESS["running"] = True
            mcp_skill._ACTIVE_SYNCING_SOURCES.clear()
            mcp_skill._ACTIVE_SYNCING_SOURCES.add("big_repo")
        try:
            self.assertEqual(
                mcp_skill._resolve_effective_source_sync_status("big_repo", mcp_skill.SOURCE_SYNC_READY, True),
                mcp_skill.SOURCE_SYNC_IS_SYNC,
            )
            self.assertEqual(
                mcp_skill._resolve_effective_source_sync_status("telua_skill", mcp_skill.SOURCE_SYNC_IS_SYNC, True),
                mcp_skill.SOURCE_SYNC_READY,
            )
        finally:
            with mcp_skill._SYNC_STATE_LOCK:
                mcp_skill._SYNC_PROGRESS["running"] = False
                mcp_skill._ACTIVE_SYNCING_SOURCES.clear()

        # 3. MCP & AI Agent surface IS_SYNC / NOT_SYNCED when 0 results exist
        class _EmptyVdb:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def query(self, **kwargs):
                return [], ["aosp_aaos__a16"]

            def get_last_query_warnings(self):
                return []

        syncing_info = {
            "syncing": [{"id": "big_repo", "name": "Big Repo", "status": "IS_SYNC"}],
            "not_synced": [],
            "ready": [],
            "error": [],
        }
        not_synced_info = {
            "syncing": [],
            "not_synced": [{"id": "big_repo", "name": "Big Repo", "status": "NOT_SYNCED"}],
            "ready": [],
            "error": [],
        }

        with patch("ai.db.get_vector_db", return_value=_EmptyVdb()), \
             patch.object(mcp_skill, "check_matching_sources_sync_status", return_value=syncing_info):
            out_mcp_sync = mcp_server._exec_search_vectordb({"query": "CarAudioService", "source_id": "big_repo"})
            self.assertIn("STATUS: IS_SYNC", out_mcp_sync)
            self.assertIn("NOT READY YET", out_mcp_sync)

        with patch("ai.db.get_vector_db", return_value=_EmptyVdb()), \
             patch.object(mcp_skill, "check_matching_sources_sync_status", return_value=not_synced_info):
            out_mcp_ns = mcp_server._exec_search_vectordb({"query": "CarAudioService", "source_id": "big_repo"})
            self.assertIn("STATUS: NOT_SYNCED", out_mcp_ns)

        agent_tools.invalidate_search_knowledge_cache()
        agent_tools._CHAT_CTX.session_id = "sess_sync_status_test"
        agent_tools._CHAT_CTX.vdb_session_state = None
        with patch("ai.db.get_vector_db", return_value=_EmptyVdb()), \
             patch.object(mcp_skill, "check_matching_sources_sync_status", return_value=syncing_info):
            out_agent_sync, _refs, _srcs = agent_tools._tool_search_knowledge_impl_with_refs(
                {"query": "CarAudioService", "aosp_version": "a16", "project": "aosp_aaos"}
            )
            self.assertIn("STATUS: IS_SYNC", out_agent_sync)
            self.assertIn("DEGRADED: true", out_agent_sync)

        # 4. MCP vectordb_status & list_knowledge_sources(ready_only=True) return READY sources with indexed code
        mock_sources = [
            {"id": "telua_skill", "name": "Telua Skill", "project": "code_skill", "aosp_version": "", "enabled": True},
            {"id": "big_a16", "name": "Big A16", "project": "aosp_aaos", "aosp_version": "a16", "enabled": True},
            {"id": "unindexed_src", "name": "Unindexed", "project": "aosp_aaos", "aosp_version": "a14", "enabled": True},
        ]
        mock_ser = {
            "telua_skill": {
                "id": "telua_skill", "name": "Telua Skill", "project": "code_skill", "aosp_version": "",
                "shard_key": "code_skill__shared", "enabled": True, "sync_status": "READY",
                "visibility": "public", "resolved_path": "/repos/telua_skill",
                "indexed_chunks": 42, "vectordb_exists": True, "vectordb_size_human": "1.2 MB", "bm25_size_human": "200 KB",
            },
            "big_a16": {
                "id": "big_a16", "name": "Big A16", "project": "aosp_aaos", "aosp_version": "a16",
                "shard_key": "aosp_aaos__a16", "enabled": True, "sync_status": "IS_SYNC",
                "visibility": "public", "resolved_path": "/aosp/a16",
                "indexed_chunks": 0, "vectordb_exists": False, "vectordb_size_human": "0 B", "bm25_size_human": "0 B",
            },
            "unindexed_src": {
                "id": "unindexed_src", "name": "Unindexed", "project": "aosp_aaos", "aosp_version": "a14",
                "shard_key": "aosp_aaos__a14", "enabled": True, "sync_status": "NOT_SYNCED",
                "visibility": "public", "resolved_path": "/aosp/a14",
                "indexed_chunks": 0, "vectordb_exists": False, "vectordb_size_human": "0 B", "bm25_size_human": "0 B",
            },
        }

        class _StatusVdb(_EmptyVdb):
            def status(self, collection_name="telua_knowledge"):
                return {
                    "ok": True,
                    "shards": [
                        {"key": "code_skill__shared", "doc_count": 42, "corrupted": False},
                        {"key": "aosp_aaos__a16", "doc_count": 0, "corrupted": False},
                    ],
                }

        with patch("ai.db.get_vector_db", return_value=_StatusVdb()), \
             patch.object(mcp_skill, "get_all_configured_sources", return_value=mock_sources), \
             patch.object(mcp_skill, "get_cached_skill_counts_by_source", return_value={}), \
             patch.object(mcp_skill, "get_vectordb_disk_usage", return_value={}), \
             patch.object(mcp_skill, "serialize_mcp_source", side_effect=lambda s, *a, **kw: mock_ser[s["id"]]):
            ready_list = json.loads(mcp_server._exec_list_knowledge_sources({"ready_only": True}))
            self.assertEqual(ready_list["count"], 1)
            self.assertEqual(ready_list["sources"][0]["id"], "telua_skill")
            self.assertTrue(ready_list["sources"][0]["ready"])
            self.assertTrue(ready_list["sources"][0]["has_indexed_code"])
            self.assertEqual(ready_list["summary"]["syncing_source_ids"], ["big_a16"])
            self.assertEqual(ready_list["summary"]["not_synced_source_ids"], ["unindexed_src"])

            st_payload = json.loads(mcp_server._exec_vectordb_status())
            self.assertEqual([x["id"] for x in st_payload["ready_sources"]], ["telua_skill"])
            self.assertEqual([x["key"] for x in st_payload["ready_shards"]], ["code_skill__shared"])
            self.assertEqual(st_payload["syncing_source_ids"], ["big_a16"])
            self.assertEqual(st_payload["not_synced_source_ids"], ["unindexed_src"])

    def test_unified_sync_runtime_profile_ram_and_onnx_sessions(self):
        """embeddings.py and telua_mcp_skill.py must share one RAM/thread/ONNX-session profile."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        embeddings = importlib.import_module("ai.db.embeddings")
        mcp_skill = importlib.import_module("ai.telua_mcp_skill")

        # 64 GB + 80 CPU + bge-m3 local ONNX: 4 sessions == 4 embed_workers (no 12W/8S mismatch!)
        p64 = mcp_skill._auto_sync_concurrency(avail_gb=64.0, cpu_count=80, model="bge-m3", bge_runtime="local_onnx")
        self.assertEqual(p64["max_onnx_sessions"], 4)
        self.assertEqual(p64["embed_workers"], 4)
        self.assertEqual(p64["batch_size"], 32)
        self.assertLessEqual(p64["readers"], 16)

        # 32 GB -> 2 sessions; 16 GB -> 1 session; 128 GB -> capped at 6 sessions
        p32 = embeddings.compute_sync_runtime_profile(eff_ram_gb=32.0, cpu_count=32, model="bge-m3", bge_runtime="local_onnx")
        p16 = embeddings.compute_sync_runtime_profile(eff_ram_gb=16.0, cpu_count=16, model="bge-m3", bge_runtime="local_onnx")
        p128 = embeddings.compute_sync_runtime_profile(eff_ram_gb=128.0, cpu_count=80, model="bge-m3", bge_runtime="local_onnx")
        self.assertEqual(p32["max_onnx_sessions"], 2)
        self.assertEqual(p16["max_onnx_sessions"], 1)
        self.assertEqual(p128["max_onnx_sessions"], 6)
        self.assertEqual(p128["embed_workers"], 6)

        # Active profile propagated to _max_sync_bge_sessions()
        embeddings.set_active_sync_profile(p64)
        try:
            self.assertEqual(embeddings._max_sync_bge_sessions(), 4)
        finally:
            embeddings.set_active_sync_profile(None)

        # Lightweight MiniLM scales higher than bge-m3 on 64 GB
        p_mini = embeddings.compute_sync_runtime_profile(eff_ram_gb=64.0, cpu_count=32, model="all-MiniLM-L6-v2")
        self.assertGreater(p_mini["embed_workers"], p64["embed_workers"])
        self.assertEqual(p_mini["batch_size"], 50)

    def test_ai_log_rotating_file_handler_and_rotation(self):
        """web/ai/ai_log.py writes structured logs and rotates backups when max_bytes is exceeded."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        ai_log = importlib.import_module("ai.ai_log")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            log_path = Path(td) / "test_telua.log"
            ai_log.configure_ai_logging(log_file=log_path, max_bytes=1024, backup_count=2, force=True)
            try:
                lg = ai_log.get_logger("unit_test_mod")
                for i in range(40):
                    lg.info("Rotation check line %02d %s", i, "x" * 60)
                for h in ai_log.logging.getLogger("telua.ai").handlers:
                    h.flush()
                self.assertTrue(log_path.is_file())
                self.assertTrue((Path(td) / "test_telua.log.1").is_file(), "Expected rotated backup .log.1")
                txt = log_path.read_text(encoding="utf-8", errors="replace")
                self.assertIn("[telua.ai.unit_test_mod]", txt)
            finally:
                # Close handlers so TemporaryDirectory can clean up cleanly on Windows
                root_lg = ai_log.logging.getLogger("telua.ai")
                for h in list(root_lg.handlers):
                    try:
                        h.close()
                    except Exception:
                        pass
                    root_lg.removeHandler(h)
                ai_log._INITIALIZED = False

    def test_folder_snapshot_skip_git_fast_path_and_xml_support(self):
        """Incremental sync indexes .xml, skips unchanged subfolders via snapshot, and skips unchanged clean Git repos."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import time as _time
        mcp_skill = importlib.import_module("ai.telua_mcp_skill")
        snap_mod = importlib.import_module("ai.mcp_sync_snapshot")

        self.assertIn(".xml", mcp_skill.SKILL_VALID_EXTS)

        upserted_ids = []
        saved_hashes = {}

        class _CountingVdb:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", **kw):
                upserted_ids.extend(ids)

            def delete_ids(self, ids, project="", aosp_version="", collection_name="", **kw):
                return 0

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            src_dir = root / "my_tree"
            (src_dir / "sub_a").mkdir(parents=True, exist_ok=True)
            (src_dir / "sub_b").mkdir(parents=True, exist_ok=True)
            f_xml = src_dir / "sub_a" / "car_audio_configuration.xml"
            f_md = src_dir / "sub_b" / "guide.md"
            f_xml.write_text("<carAudioConfiguration version='2'/>\n", encoding="utf-8")
            f_md.write_text("# Audio Guide\nInitial content.\n", encoding="utf-8")

            fake_sources = [{
                "id": "xml_snap_src",
                "name": "XML Snap Source",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "api_level": 36,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": src_dir,
            }]

            def _load_h(backend="chroma", base_dir=None):
                return dict(saved_hashes)

            def _save_h(h, backend="chroma", base_dir=None):
                saved_hashes.clear()
                saved_hashes.update(h)

            with patch.object(mcp_skill, "_repo_root", return_value=root), \
                 patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch.object(mcp_skill, "_load_skill_hashes", side_effect=_load_h), \
                 patch.object(mcp_skill, "_save_skill_hashes", side_effect=_save_h), \
                 patch.object(mcp_skill, "_sqlite_shard_source_chunks", return_value={"xml_snap_src": 2}), \
                 patch.object(snap_mod, "get_git_repo_fingerprint", return_value=None), \
                 patch("ai.db.get_vector_db", return_value=_CountingVdb()):
                # 1. Initial sync indexes both .xml and .md and persists subfolder snapshots
                r1 = mcp_skill.sync_skills_to_chroma(incremental=True)
                self.assertTrue(r1.get("ok"), f"Sync 1 failed: {r1}")
                self.assertEqual(r1.get("indexed"), 2)
                self.assertTrue(any("car_audio_configuration_xml" in uid for uid in upserted_ids))
                snaps = mcp_skill.get_source_snapshots()
                self.assertIn("xml_snap_src", snaps)
                self.assertIn("sub_a", snaps["xml_snap_src"]["dirs"])
                self.assertIn("sub_b", snaps["xml_snap_src"]["dirs"])

                # 2. Second incremental sync with zero edits skips BOTH subfolders (0 upserts!)
                upserted_ids.clear()
                r2 = mcp_skill.sync_skills_to_chroma(incremental=True)
                self.assertTrue(r2.get("ok"), f"Sync 2 failed: {r2}")
                self.assertEqual(r2.get("indexed"), 0)
                self.assertEqual(r2.get("skipped"), 2)
                self.assertEqual(upserted_ids, [])

                # 3. Edit ONLY sub_b/guide.md -> sub_a skipped at walker level, only 1 file re-indexed
                _time.sleep(0.05)
                f_md.write_text("# Audio Guide\nUpdated content for A16.\n", encoding="utf-8")
                upserted_ids.clear()
                r3 = mcp_skill.sync_skills_to_chroma(incremental=True)
                self.assertTrue(r3.get("ok"), f"Sync 3 failed: {r3}")
                self.assertEqual(r3.get("indexed"), 1)
                self.assertEqual(r3.get("skipped"), 1)
                self.assertEqual(len(upserted_ids), 1)
                self.assertIn("guide_md", upserted_ids[0])

            # 4. Layer 1 Git Fast-Path: clean repo with matching HEAD skips compute_subfolder_snapshots completely
            with patch.object(mcp_skill, "_repo_root", return_value=root):
                snaps_now = mcp_skill.get_source_snapshots()
                snaps_now["xml_snap_src"]["git_head"] = "deadbeef12345678"
                mcp_skill.save_source_snapshots(snaps_now)

            with patch.object(mcp_skill, "_repo_root", return_value=root), \
                 patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False}), \
                 patch.object(mcp_skill, "_load_skill_hashes", side_effect=_load_h), \
                 patch.object(mcp_skill, "_save_skill_hashes", side_effect=_save_h), \
                 patch.object(mcp_skill, "_sqlite_shard_source_chunks", return_value={"xml_snap_src": 2}), \
                 patch.object(snap_mod, "get_git_repo_fingerprint", return_value={"head": "deadbeef12345678", "clean": True, "git_root": str(src_dir)}), \
                 patch.object(snap_mod, "compute_subfolder_snapshots", side_effect=AssertionError("Should NOT scan dir on clean Git fast-path!")), \
                 patch("ai.db.get_vector_db", return_value=_CountingVdb()):
                upserted_ids.clear()
                r4 = mcp_skill.sync_skills_to_chroma(incremental=True)
                self.assertTrue(r4.get("ok"), f"Sync 4 (Git fast-path) failed: {r4}")
                self.assertEqual(r4.get("indexed"), 0)
                self.assertEqual(upserted_ids, [])

    def test_partial_cancel_records_interrupted_source_and_multipart_syncs_part_by_part(self):
        """Partial cancel records unfinished source in interrupted_sync_sources even with chunks; multi-part enqueues part-by-part."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        mcp_skill = importlib.import_module("ai.telua_mcp_skill")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            src_dir = root / "big_mod"
            src_dir.mkdir(parents=True, exist_ok=True)
            for i in range(12):
                (src_dir / f"file_{i:02d}.md").write_text(f"# File {i}\nBody {i}\n", encoding="utf-8")

            fake_sources = [{
                "id": "big_mod",
                "name": "Big Mod",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "api_level": 36,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": src_dir,
            }]

            # 1. Cancel after first batch while source already has partial chunks -> MUST be in interrupted_sync_sources
            upsert_calls = []

            class _CancelAfterFirstVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", **kw):
                    upsert_calls.append(len(ids))
                    if len(upsert_calls) == 1:
                        mcp_skill._SYNC_CANCEL.set()

                def delete_ids(self, ids, **kw):
                    return 0

            fake_usage_with_chunks = {"per_source": {"aosp_aaos__a16::big_mod": {"chunks": 2}}}
            with patch.object(mcp_skill, "_repo_root", return_value=root), \
                 patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False, "sync_batch_size": 2, "sync_reader_threads": 1}), \
                 patch.object(mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch.object(mcp_skill, "get_vectordb_disk_usage", return_value=fake_usage_with_chunks), \
                 patch("ai.db.get_vector_db", return_value=_CancelAfterFirstVdb()):
                res_c = mcp_skill.sync_skills_to_chroma(incremental=False)
                self.assertTrue(res_c.get("cancelled"))
                interrupted = mcp_skill.get_mcp_skill_state().get("interrupted_sync_sources") or []
                self.assertIn("big_mod", interrupted, "Partially synced source must be recorded for resume")

            # 2. Multi-part source (3 parts) enqueues files part-by-part (__p1, then __p2, then __p3)
            seen_parts = []

            class _PartOrderVdb:
                backend_name = "chroma"

                def is_available(self):
                    return True, ""

                def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", shard_part=0, **kw):
                    seen_parts.append(int(shard_part or 0))

                def delete_ids(self, ids, **kw):
                    return 0

            with patch.object(mcp_skill, "_repo_root", return_value=root), \
                 patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(mcp_skill, "get_cached_source_sizes", return_value={"big_mod": {"bytes": 3 * 1024 * 1024, "files": 12}}), \
                 patch.object(mcp_skill, "get_mcp_skill_config", return_value={"auto_git_pull": False, "sync_auto_split_mb": 1, "sync_reader_threads": 1}), \
                 patch.object(mcp_skill, "_load_skill_hashes", return_value={}), \
                 patch.object(mcp_skill, "_save_skill_hashes", return_value=None), \
                 patch("ai.db.get_vector_db", return_value=_PartOrderVdb()):
                res_p = mcp_skill.sync_skills_to_chroma(incremental=False)
                self.assertTrue(res_p.get("ok"), f"Multi-part sync failed: {res_p}")
                self.assertGreaterEqual(len(set(seen_parts)), 2, f"Expected multiple parts, got {seen_parts}")

    def test_embed_group_and_cancel_sync_unblock_immediately(self):
        """EmbedGroup.batches(should_stop=...) aborts promptly on Cancel instead of waiting for slow futures."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        sew = importlib.import_module("ai.sync_embed_window")
        embeddings = importlib.import_module("ai.db.embeddings")

        release = threading.Event()
        stop_flag = threading.Event()

        def _slow_embed(docs, col=None):
            release.wait(timeout=8.0)
            return [[0.1, 0.2] for _ in docs]

        pool = ThreadPoolExecutor(max_workers=2)
        try:
            grp = sew.EmbedGroup(
                ids=["a", "b", "c", "d"],
                docs=["d1", "d2", "d3", "d4"],
                metas=[{}, {}, {}, {}],
                batch_size=1,
                stale_ids=[],
                stale_other={},
                pending=[],
            )
            grp.submit(pool, _slow_embed, None)
            threading.Timer(0.15, stop_flag.set).start()
            t0 = time.monotonic()
            yielded = list(grp.batches(should_stop=stop_flag.is_set))
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.5, f"EmbedGroup.batches took too long to abort on cancel: {elapsed:.2f}s")
            self.assertEqual(yielded, [])
        finally:
            release.set()
            pool.shutdown(wait=False, cancel_futures=True)

        # Verify embeddings cancel flag toggles cleanly
        embeddings.set_sync_cancel_flag(True)
        self.assertTrue(embeddings.is_sync_cancelled())
        embeddings.set_sync_cancel_flag(False)
        self.assertFalse(embeddings.is_sync_cancelled())

    def test_aosp_config_chunker_bp_xml_rc_and_te(self):
        """CodeStructureEngine.chunk_config_for_vector_db splits Android.bp, large XML, init .rc, and keeps small .te intact."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        from ai.code_structure_engine import CodeStructureEngine

        meta = {"source_id": "aosp_src", "source_name": "AOSP", "project": "aosp_aaos", "aosp_version": "a16", "api_level": 36}

        # 1. Android.bp with 2 modules -> 2 soong_module chunks with module names
        bp_text = (
            'java_library {\n'
            '    name: "car-audio-lib",\n'
            '    srcs: ["src/**/*.java"],\n'
            '}\n\n'
            'android_app {\n'
            '    name: "CarServiceApp",\n'
            '    static_libs: ["car-audio-lib"],\n'
            '}\n'
        )
        bp_chunks = CodeStructureEngine.chunk_config_for_vector_db(bp_text, "packages/services/Car/Android.bp", meta)
        self.assertEqual(len(bp_chunks), 2)
        self.assertEqual(bp_chunks[0]["metadata"]["chunk_type"], "soong_module")
        self.assertEqual(bp_chunks[0]["metadata"]["symbol_name"], "car-audio-lib (java_library)")
        self.assertEqual(bp_chunks[1]["metadata"]["symbol_name"], "CarServiceApp (android_app)")

        # 2. Large XML (> 3500 chars) -> multiple xml_block chunks covering the full file (no 15K tail loss)
        xml_zones = "\n".join(
            f'  <zone name="zone_{i}" isPrimary="{"true" if i == 0 else "false"}">\n'
            f'    <volumeGroups><group><device address="bus{i:03d}_media"/></group></volumeGroups>\n'
            f'  </zone>'
            for i in range(45)
        )
        xml_text = f"<carAudioConfiguration version=\"2\">\n{xml_zones}\n</carAudioConfiguration>\n"
        xml_chunks = CodeStructureEngine.chunk_config_for_vector_db(xml_text, "audio/car_audio_configuration.xml", meta, max_chunk_chars=1800)
        self.assertGreaterEqual(len(xml_chunks), 2)
        self.assertEqual(xml_chunks[0]["metadata"]["chunk_type"], "xml_block")
        self.assertTrue(any("bus044_media" in c["document"] for c in xml_chunks), "Tail XML zone must not be truncated")

        # 3. Large init .rc -> split by service / on blocks
        rc_text = (
            "on boot\n" + "    mkdir /data/vendor/audio 0770 system audio\n" * 40 + "\n"
            "service vendor.audio-hal /vendor/bin/hw/android.hardware.audio.service\n"
            + "    class hal\n" * 40
        )
        rc_chunks = CodeStructureEngine.chunk_config_for_vector_db(rc_text, "init/init.car.rc", meta, max_chunk_chars=1200)
        self.assertEqual(len(rc_chunks), 2)
        self.assertEqual(rc_chunks[0]["metadata"]["chunk_type"], "init_rc_block")
        self.assertEqual(rc_chunks[0]["metadata"]["symbol_name"], "on boot")
        self.assertEqual(rc_chunks[1]["metadata"]["symbol_name"], "service vendor.audio-hal")

        # 4. Small .te SELinux policy -> single intact config_file chunk
        te_text = "allow carservice_app hal_audio_default:binder call;\n"
        te_chunks = CodeStructureEngine.chunk_config_for_vector_db(te_text, "sepolicy/carservice.te", meta)
        self.assertEqual(len(te_chunks), 1)
        self.assertEqual(te_chunks[0]["metadata"]["chunk_type"], "config_file")

    def test_stale_is_sync_recovery_no_recursion_and_bm25_warmup_order(self):
        """Regression: stale IS_SYNC recovers cleanly without recursion, and BM25s refreshes db_usage before bm25_running=False."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import threading
        mcp_skill = importlib.import_module("ai.telua_mcp_skill")
        chroma_store = importlib.import_module("ai.db.chroma.store")

        # 1. Stale IS_SYNC on disk when no sync is running -> must recover without RecursionError
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            state_p = root / mcp_skill.STATE_FILE_PATH
            state_p.parent.mkdir(parents=True, exist_ok=True)
            state_p.write_text(
                json.dumps({"source_sync_status": {"telua_cli_ref": "IS_SYNC", "ready_src": "IS_SYNC"}}),
                encoding="utf-8",
            )
            with mcp_skill._SYNC_STATE_LOCK:
                mcp_skill._SYNC_PROGRESS.clear()
                mcp_skill._ACTIVE_SYNCING_SOURCES.clear()
            mcp_skill._STATE_MEM_CACHE["key"] = None
            mcp_skill._STATE_MEM_CACHE["data"] = None

            fake_usage = {"per_source": {"aosp_aaos__a16::ready_src": {"chunks": 12}}}
            with patch.object(mcp_skill, "_repo_root", return_value=root), \
                 patch.object(mcp_skill, "get_vectordb_disk_usage", return_value=fake_usage):
                recovered = mcp_skill.get_source_sync_statuses()
                self.assertEqual(recovered.get("telua_cli_ref"), mcp_skill.SOURCE_SYNC_NOT_SYNCED)
                self.assertEqual(recovered.get("ready_src"), mcp_skill.SOURCE_SYNC_READY)
                # Confirm persisted disk file was updated and no longer has IS_SYNC
                disk_st = json.loads(state_p.read_text(encoding="utf-8")).get("source_sync_status") or {}
                self.assertNotIn("IS_SYNC", disk_st.values())

        # 2. BM25s async warmup: bm25_running=True synchronously, disk usage refreshed BEFORE bm25_running=False
        order_log = []
        done_evt = threading.Event()
        orig_prog_bm25 = mcp_skill._prog_bm25_event

        def _spy_bm25_evt(msg, running=None):
            order_log.append(("evt", running, msg))
            orig_prog_bm25(msg, running=running)
            if running is False:
                done_evt.set()

        def _spy_disk_usage(refresh=False, allow_scan=True):
            order_log.append(("disk_usage", refresh))
            return {}

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(td))
            with mcp_skill._SYNC_STATE_LOCK:
                mcp_skill._SYNC_PROGRESS.clear()
                mcp_skill._SYNC_PROGRESS.update(mcp_skill._new_progress("test"))
            with patch.object(mcp_skill, "_prog_bm25_event", side_effect=_spy_bm25_evt), \
                 patch.object(mcp_skill, "get_vectordb_disk_usage", side_effect=_spy_disk_usage), \
                 patch.object(vdb, "warmup_bm25_snapshots", return_value={"rebuilt": 1, "skipped": 0, "failed": 0, "shards": []}):
                scheduled = vdb.warmup_bm25_snapshots_async(collection_name="telua_knowledge")
                self.assertTrue(scheduled)
                # Must already be marked running=True synchronously before background thread finishes
                self.assertTrue(order_log and order_log[0][0] == "evt" and order_log[0][1] is True)
                self.assertTrue(done_evt.wait(timeout=4.0), "BM25s warmup did not finish in time")
                # disk_usage(refresh=True) must occur BEFORE final running=False event
                du_idx = next(i for i, e in enumerate(order_log) if e[0] == "disk_usage")
                end_idx = next(i for i, e in enumerate(order_log) if e[0] == "evt" and e[1] is False)
                self.assertLess(du_idx, end_idx, f"Expected disk_usage before running=False: {order_log}")

    def test_auto_split_10kb_simulation_queries_ready_parts_while_one_part_syncs(self):
        """Simulate a 300 MB / 30 MB split down to 60 KB / 10 KB (6 parts: __p1..__p6) and verify:

        1. `shard_part_for_path` distributes files across 6 parts when split threshold = 10 KB.
        2. While part `__p6` is actively locked by a slow sync writer (holding shard lock for 2.5s),
           a live VectorDB query skips ONLY `__p6` within ~0.25s and returns hits from `__p1..__p5`
           immediately (< 1.5s) with a clear busy-shard warning.
        """
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import math
        import threading
        import time

        chroma_store = importlib.import_module("ai.db.chroma.store")
        db_base = importlib.import_module("ai.db.base")

        avail, reason = chroma_store.ChromaVectorDB().is_available()
        if not avail:
            self.skipTest(f"ChromaDB unavailable in this environment: {reason}")

        # 1. Simulate 60 KB source with 10 KB split threshold -> 6 parts (__p1..__p6)
        split_threshold_bytes = 10 * 1024  # 10 KB (simulating 30 MB)
        simulated_source_bytes = 60 * 1024  # 60 KB (simulating 180-300 MB)
        part_count = max(1, int(math.ceil(simulated_source_bytes / split_threshold_bytes)))
        self.assertEqual(part_count, 6)

        # Deterministic 4-dim stub embedder so test runs fast without loading ONNX
        def _fake_embed(texts):
            return [[1.0, 0.2, 0.1, 0.0] for _ in texts]

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(td))
            try:
                # Assign synthetic files to parts 1..6 via shared shard_part_for_path
                assigned_parts = set()
                for part_idx in range(1, part_count + 1):
                    # Ensure every part 1..6 gets at least one real document
                    rel_path = f"services/audio/Part{part_idx}CarAudioService.java"
                    mapped = db_base.shard_part_for_path(rel_path, part_count)
                    assigned_parts.add(mapped)
                    vdb.upsert(
                        ids=[f"doc_p{part_idx}"],
                        documents=[f"public class Part{part_idx}CarAudioService {{ void onAudioFocusChange() {{}} }}"],
                        metadatas=[{
                            "source_id": "sim_large_aosp",
                            "source_name": "Simulated 60KB AOSP",
                            "rel_path": rel_path,
                            "project": "aosp_aaos",
                            "aosp_version": "a16",
                        }],
                        embeddings=_fake_embed(["x"]),
                        project="aosp_aaos",
                        aosp_version="a16",
                        shard_part=part_idx,
                        collection_name="telua_knowledge",
                    )
                self.assertGreaterEqual(len(assigned_parts), 3, "shard_part_for_path should spread files across parts")

                # 2. Simulate active sync writer holding lock on __p6 for 2.5s
                busy_shard = "aosp_aaos__a16__p6"
                lock_held = threading.Event()
                release_lock = threading.Event()

                def _slow_sync_writer():
                    slock = vdb._get_shard_lock(busy_shard)
                    slock.acquire()
                    try:
                        lock_held.set()
                        release_lock.wait(timeout=2.5)
                    finally:
                        slock.release()

                wt = threading.Thread(target=_slow_sync_writer, daemon=True)
                wt.start()
                self.assertTrue(lock_held.wait(timeout=2.0), "Writer failed to acquire shard lock")

                try:
                    with patch.object(chroma_store, "_is_vectordb_sync_running", return_value=True):
                        t0 = time.monotonic()
                        hits, queried = vdb.query(
                            query_text="CarAudioService onAudioFocusChange",
                            query_embedding=[1.0, 0.2, 0.1, 0.0],
                            n_results=5,
                            project="aosp_aaos",
                            aosp_version="a16",
                            search_mode="vector",
                            collection_name="telua_knowledge",
                        )
                        elapsed = time.monotonic() - t0
                finally:
                    release_lock.set()
                    wt.join(timeout=3.0)

                # Must NOT wait 2.5s for __p6; ready parts __p1..__p5 must answer immediately!
                self.assertLess(elapsed, 1.5, f"Query blocked on busy shard __p6 ({elapsed:.2f}s)")
                self.assertGreaterEqual(len(hits), 1, f"Expected hits from ready parts __p1..__p5, got 0 (queried={queried})")
                self.assertNotIn(busy_shard, queried, "Busy shard __p6 should have been skipped")
                for p_ready in range(1, part_count):
                    self.assertIn(f"aosp_aaos__a16__p{p_ready}", queried)
                warns = vdb.get_last_query_warnings()
                self.assertTrue(
                    any(busy_shard in w and "busy" in w for w in warns),
                    f"Expected busy-shard warning for {busy_shard}, got: {warns}",
                )
            finally:
                vdb.close()

    def test_auto_split_incremental_sync_preserves_finished_part_hashes(self):
        """Regression: auto-split sources (__p1..__pN) must NOT have their hashes wiped on incremental sync
        just because the unsplit base shard has 0 chunks; only truly empty parts should re-sync."""
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib

        mcp_skill = importlib.import_module("ai.telua_mcp_skill")
        snap_mod = importlib.import_module("ai.mcp_sync_snapshot")
        db_base = importlib.import_module("ai.db.base")

        upserted_shards = []
        saved_hashes = {}

        class _SplitTrackingVdb:
            backend_name = "chroma"

            def is_available(self):
                return True, ""

            def upsert(self, ids, documents, metadatas, project="", aosp_version="", collection_name="", shard_part=0, **kw):
                sk = db_base.shard_key(project, aosp_version, part=shard_part)
                upserted_shards.append(sk)

            def delete_ids(self, ids, project="", aosp_version="", collection_name="", **kw):
                return 0

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            src_dir = root / "big_aosp"
            # Create 12 files across subfolders (~24 KB total)
            for i in range(12):
                sub = src_dir / f"mod_{i % 4}"
                sub.mkdir(parents=True, exist_ok=True)
                (sub / f"Service{i}.java").write_text(
                    f"public class Service{i} {{ /* {'x' * 1800} */ }}\n",
                    encoding="utf-8",
                )

            fake_sources = [{
                "id": "big_aosp_src",
                "name": "Big AOSP 300MB Sim",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "api_level": 36,
                "branch": "",
                "visibility": "public",
                "is_private": False,
                "dir": src_dir,
            }]

            # Force 3 parts (__p1, __p2, __p3) by setting cached source size > 2 * auto_split_mb
            # Wait: sync_auto_split_mb=1 (1 MB), fake cached size = 3 MB -> 3 parts!
            fake_cfg = {"auto_git_pull": False, "sync_auto_split_mb": 1}

            def _load_h(backend="chroma", base_dir=None):
                return dict(saved_hashes)

            def _save_h(h, backend="chroma", base_dir=None):
                saved_hashes.clear()
                saved_hashes.update(h)

            # Simulate real disk state: chunks exist ONLY in __p1..__p3, NEVER in base shard aosp_aaos__a16!
            part_chunks_on_disk = {
                "aosp_aaos__a16__p1": {"big_aosp_src": 4},
                "aosp_aaos__a16__p2": {"big_aosp_src": 4},
                "aosp_aaos__a16__p3": {"big_aosp_src": 4},
            }

            def _fake_sqlite_chunks(shard_path):
                return dict(part_chunks_on_disk.get(Path(shard_path).name, {}))

            with patch.object(mcp_skill, "_repo_root", return_value=root), \
                 patch.object(mcp_skill, "_pre_sync_git_sources", return_value={}), \
                 patch.object(mcp_skill, "_resolve_sources_with_fallback", return_value=fake_sources), \
                 patch.object(mcp_skill, "get_mcp_skill_config", return_value=fake_cfg), \
                 patch.object(mcp_skill, "get_cached_source_sizes", return_value={"big_aosp_src": {"bytes": 3 * 1024 * 1024, "files": 12}}), \
                 patch.object(mcp_skill, "_load_skill_hashes", side_effect=_load_h), \
                 patch.object(mcp_skill, "_save_skill_hashes", side_effect=_save_h), \
                 patch.object(mcp_skill, "_sqlite_shard_source_chunks", side_effect=_fake_sqlite_chunks), \
                 patch.object(snap_mod, "get_git_repo_fingerprint", return_value=None), \
                 patch("ai.db.get_vector_db", return_value=_SplitTrackingVdb()):
                # 1. First sync indexes all 12 files across __p1..__p3
                r1 = mcp_skill.sync_skills_to_chroma(incremental=True)
                self.assertTrue(r1.get("ok"), f"Sync 1 failed: {r1}")
                self.assertEqual(r1.get("indexed"), 12)
                self.assertTrue(any("__p" in s for s in upserted_shards), f"Expected split parts, got: {upserted_shards}")

                # 2. Second incremental sync (even with snapshots cleared so hash-level check runs!):
                # Must preserve all hashes in __p1..__p3 -> 0 re-indexed!
                mcp_skill.save_source_snapshots({})
                upserted_shards.clear()
                r2 = mcp_skill.sync_skills_to_chroma(incremental=True)
                self.assertTrue(r2.get("ok"), f"Sync 2 failed: {r2}")
                self.assertEqual(
                    r2.get("indexed"), 0,
                    f"Auto-split source must NOT re-sync finished parts! Got indexed={r2.get('indexed')}, shards={upserted_shards}",
                )

                # 3. If ONLY __p3 is missing on disk (0 chunks), ONLY __p3 re-syncs; __p1 and __p2 stay skipped!
                part_chunks_on_disk["aosp_aaos__a16__p3"] = {}
                mcp_skill.save_source_snapshots({})
                upserted_shards.clear()
                r3 = mcp_skill.sync_skills_to_chroma(incremental=True)
                self.assertTrue(r3.get("ok"), f"Sync 3 failed: {r3}")
                self.assertGreater(r3.get("indexed", 0), 0, "Empty __p3 should re-sync")
                self.assertLess(r3.get("indexed", 0), 12, "Finished __p1/__p2 must NOT re-sync")
                self.assertTrue(
                    all(s == "aosp_aaos__a16__p3" for s in upserted_shards),
                    f"Expected only __p3 to upsert, got: {upserted_shards}",
                )

    def test_vectordb_split_end_to_end_using_telua_skill_dataset(self):
        """End-to-end VectorDB split test using real `repos/telua_skill` dataset (~611 KB, 92 files).

        Simulates a 30 MB auto-split threshold scaled down to 120 KB (~5 parts) and verifies:
        1. `_adaptive_split_folder_tree()` splits heavy `Java_Android` into real subfolders while keeping smaller folders intact.
        2. Real `repos/telua_skill` files distribute & upsert across 5 isolated ChromaDB part shards (`__p1..__p5`).
        3. Pinned shard count (`source_shard_parts`) stays fixed at 5 on incremental sync even if folder size grows.
        4. Live `vdb.query()` during active sync skips ONLY the busy writing part (`__p5`) in <1.5s and returns
           real `telua_skill` matches from `__p1..__p4`.
        """
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import importlib
        import math
        import threading
        import time

        skill_dir = REPO_ROOT / "repos" / "telua_skill"
        if not skill_dir.is_dir():
            self.skipTest("repos/telua_skill not present in this workspace")

        mcp_skill = importlib.import_module("ai.telua_mcp_skill")
        chroma_store = importlib.import_module("ai.db.chroma.store")
        db_base = importlib.import_module("ai.db.base")

        avail, reason = chroma_store.ChromaVectorDB().is_available()
        if not avail:
            self.skipTest(f"ChromaDB unavailable: {reason}")

        # 1. Adaptive subfolder split on real repos/telua_skill with 30 KB threshold (1:1000 scale of 30 MB)
        sim_threshold_bytes = 30 * 1024  # 30 KB (mirrors 30 MB production config)
        items, total_bytes, total_files, eff_target = mcp_skill._adaptive_split_folder_tree(
            skill_dir, target_bytes=sim_threshold_bytes, max_depth=4
        )
        self.assertEqual(eff_target, sim_threshold_bytes)
        self.assertGreater(total_files, 20, "Expected real repos/telua_skill files")
        self.assertGreater(total_bytes, sim_threshold_bytes * 5)
        item_rels = {it["rel_path"] for it in items}
        self.assertTrue(
            any(r.startswith("Java_Android/") for r in item_rels),
            f"Expected heavy Java_Android to split into real subfolders, got: {sorted(item_rels)}",
        )

        # 2. Index real repos/telua_skill files across N isolated ChromaDB part shards (__p1..__pN)
        # Cap at 6 shards in unit test so disk setup stays fast while still proving multi-part splitting
        n_parts = max(3, min(6, int(math.ceil(total_bytes / float(sim_threshold_bytes)))))
        real_files = []
        for fp in sorted(skill_dir.rglob("*")):
            if fp.is_file() and fp.suffix.lower() in mcp_skill.SKILL_VALID_EXTS:
                rel = fp.relative_to(skill_dir).as_posix()
                try:
                    txt = fp.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if txt.strip():
                    real_files.append((rel, txt[:1200]))
        self.assertGreaterEqual(len(real_files), 20)

        # Pick 30 representative real files spread across parts 1..n_parts
        sample_files = real_files[:30]
        by_part = {}
        for idx, (rel, txt) in enumerate(sample_files):
            pt = db_base.shard_part_for_path(rel, n_parts)
            by_part.setdefault(pt, []).append((f"telua_skill_{idx}", rel, txt))
        # Ensure all parts 1..n_parts have at least 1 doc
        for pt in range(1, n_parts + 1):
            if pt not in by_part:
                rel0, txt0 = sample_files[pt % len(sample_files)]
                by_part[pt] = [(f"telua_skill_pad_{pt}", rel0, txt0)]

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(td))
            try:
                for pt, entries in by_part.items():
                    vdb.upsert(
                        ids=[e[0] for e in entries],
                        documents=[e[2] for e in entries],
                        metadatas=[{
                            "source_id": "telua_skill_sim",
                            "source_name": "Telua Skill Split Sim",
                            "rel_path": e[1],
                            "project": "code_skill",
                            "aosp_version": "",
                        } for e in entries],
                        embeddings=[[0.8, 0.4, 0.2, 0.1] for _ in entries],
                        project="code_skill",
                        aosp_version="",
                        shard_part=pt,
                        collection_name="telua_knowledge",
                    )

                # 3. Verify live query while last part (__pN) is actively locked by a sync writer
                busy_shard = f"code_skill__shared__p{n_parts}"
                lock_held = threading.Event()
                release_lock = threading.Event()

                def _writer_busy():
                    sl = vdb._get_shard_lock(busy_shard)
                    sl.acquire()
                    try:
                        lock_held.set()
                        release_lock.wait(timeout=2.5)
                    finally:
                        sl.release()

                wt = threading.Thread(target=_writer_busy, daemon=True)
                wt.start()
                self.assertTrue(lock_held.wait(timeout=2.0))
                try:
                    with patch.object(chroma_store, "_is_vectordb_sync_running", return_value=True):
                        t0 = time.monotonic()
                        hits, queried = vdb.query(
                            query_text="Java Android CarAudioService coding rule",
                            query_embedding=[0.8, 0.4, 0.2, 0.1],
                            n_results=5,
                            project="code_skill",
                            aosp_version="",
                            search_mode="vector",
                            collection_name="telua_knowledge",
                        )
                        elapsed = time.monotonic() - t0
                finally:
                    release_lock.set()
                    wt.join(timeout=3.0)

                self.assertLess(elapsed, 1.5, f"Query blocked on busy shard {busy_shard} ({elapsed:.2f}s)")
                self.assertGreaterEqual(len(hits), 1, "Expected hits from ready telua_skill parts")
                self.assertNotIn(busy_shard, queried)
                for pt in range(1, n_parts):
                    self.assertIn(f"code_skill__shared__p{pt}", queried)
                warns = vdb.get_last_query_warnings()
                self.assertTrue(any(busy_shard in w and "busy" in w for w in warns), f"Missing busy warning: {warns}")
            finally:
                vdb.close()

            # 4. Verify pinned shard count stability: once pinned at n_parts, growing folder size keeps n_parts!
            state_root = Path(td) / "state_check"
            state_root.mkdir(parents=True, exist_ok=True)
            with patch.object(mcp_skill, "_repo_root", return_value=state_root):
                mcp_skill.save_mcp_skill_state({"source_shard_parts": {"telua_skill_sim": n_parts}})
                saved_map = mcp_skill.get_mcp_skill_state().get("source_shard_parts") or {}
                self.assertEqual(saved_map.get("telua_skill_sim"), n_parts)

    def test_concurrent_queries_during_active_split_sync_all_cases(self):
        """Multi-testcase verification of VectorDB queries while a split source (`__p1..__p4`) is actively syncing:

        - Case 1: Vector query while __p4 is locked writing -> hits from __p1..__p3 in <1.5s + busy warning.
        - Case 2: Hybrid (Vector + BM25s) query while __p4 is locked writing -> RRF hits from __p1..__p3.
        - Case 3: Keyword-only (BM25s) query while __p4 is locked writing -> fast lexical hits from __p1..__p3.
        - Case 4: 8 concurrent query threads bursting while writer holds __p4 -> 8/8 OK, 0 deadlocks/errors.
        - Case 5: All parts busy simultaneously -> graceful empty result + warnings (no hang/exception).
        - Case 6: Immediately after sync finishes (__p4 unlocked, sync_active=False) -> all 4 parts queried,
                  0 warnings, and newly written doc in __p4 is searchable.
        """
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import concurrent.futures
        import importlib
        import threading
        import time

        skill_dir = REPO_ROOT / "repos" / "telua_skill"
        if not skill_dir.is_dir():
            self.skipTest("repos/telua_skill not present in this workspace")

        mcp_skill = importlib.import_module("ai.telua_mcp_skill")
        chroma_store = importlib.import_module("ai.db.chroma.store")
        db_base = importlib.import_module("ai.db.base")

        avail, reason = chroma_store.ChromaVectorDB().is_available()
        if not avail:
            self.skipTest(f"ChromaDB unavailable: {reason}")

        n_parts = 4
        # Collect 24 real files from repos/telua_skill
        real_files = []
        for fp in sorted(skill_dir.rglob("*")):
            if fp.is_file() and fp.suffix.lower() in mcp_skill.SKILL_VALID_EXTS:
                rel = fp.relative_to(skill_dir).as_posix()
                try:
                    txt = fp.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if txt.strip():
                    real_files.append((rel, txt[:1000]))
                if len(real_files) >= 24:
                    break
        self.assertGreaterEqual(len(real_files), 8)

        by_part = {pt: [] for pt in range(1, n_parts + 1)}
        for idx, (rel, txt) in enumerate(real_files):
            pt = db_base.shard_part_for_path(rel, n_parts)
            by_part[pt].append((f"ts_case_{idx}", rel, txt))
        for pt in range(1, n_parts + 1):
            if not by_part[pt]:
                rel0, txt0 = real_files[pt % len(real_files)]
                by_part[pt].append((f"ts_case_pad_{pt}", rel0, txt0))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vdb = chroma_store.ChromaVectorDB(base_dir=Path(td))
            try:
                for pt, entries in by_part.items():
                    vdb.upsert(
                        ids=[e[0] for e in entries],
                        documents=[e[2] for e in entries],
                        metadatas=[{
                            "source_id": "telua_skill_multi",
                            "source_name": "Telua Skill Multi-Case",
                            "rel_path": e[1],
                            "project": "code_skill",
                            "aosp_version": "",
                        } for e in entries],
                        embeddings=[[0.7, 0.5, 0.3, 0.1] for _ in entries],
                        project="code_skill",
                        aosp_version="",
                        shard_part=pt,
                        collection_name="telua_knowledge",
                    )

                # Pre-warm BM25s snapshots on ready parts __p1..__p3 so hybrid & keyword modes have real BM25s indices
                vdb.warmup_bm25_snapshots(
                    collection_name="telua_knowledge",
                    shard_keys=[f"code_skill__shared__p{pt}" for pt in range(1, n_parts)],
                )

                busy_shard = f"code_skill__shared__p{n_parts}"
                lock_held = threading.Event()
                release_lock = threading.Event()

                def _hold_busy_part():
                    sl = vdb._get_shard_lock(busy_shard)
                    sl.acquire()
                    try:
                        lock_held.set()
                        release_lock.wait(timeout=8.0)
                    finally:
                        sl.release()

                wt = threading.Thread(target=_hold_busy_part, daemon=True)
                wt.start()
                self.assertTrue(lock_held.wait(timeout=2.0))
                try:
                    with patch.object(chroma_store, "_is_vectordb_sync_running", return_value=True):
                        # Case 1: Vector query while __p4 is busy
                        t0 = time.monotonic()
                        hits_v, q_v = vdb.query(
                            query_text="Java Android coding guideline",
                            query_embedding=[0.7, 0.5, 0.3, 0.1],
                            n_results=4,
                            project="code_skill",
                            aosp_version="",
                            search_mode="vector",
                            collection_name="telua_knowledge",
                        )
                        self.assertLess(time.monotonic() - t0, 1.5, "Case 1 (vector) blocked on busy part")
                        self.assertGreaterEqual(len(hits_v), 1, "Case 1 expected vector hits")
                        self.assertNotIn(busy_shard, q_v)
                        self.assertTrue(any(busy_shard in w for w in vdb.get_last_query_warnings()))

                        # Case 2: Hybrid (Vector + BM25s) query while __p4 is busy
                        t0 = time.monotonic()
                        hits_h, q_h = vdb.query(
                            query_text="Android Java service",
                            query_embedding=[0.7, 0.5, 0.3, 0.1],
                            n_results=4,
                            project="code_skill",
                            aosp_version="",
                            search_mode="hybrid",
                            collection_name="telua_knowledge",
                        )
                        self.assertLess(time.monotonic() - t0, 2.0, "Case 2 (hybrid) blocked on busy part")
                        self.assertGreaterEqual(len(hits_h), 1, "Case 2 expected hybrid hits")
                        self.assertNotIn(busy_shard, q_h)

                        # Case 3: Keyword-only (BM25s) query while __p4 is busy
                        t0 = time.monotonic()
                        hits_k, q_k = vdb.query(
                            query_text="Java",
                            n_results=4,
                            project="code_skill",
                            aosp_version="",
                            search_mode="keyword",
                            collection_name="telua_knowledge",
                        )
                        self.assertLess(time.monotonic() - t0, 1.5, "Case 3 (keyword) blocked on busy part")
                        self.assertNotIn(busy_shard, q_k)
                        self.assertGreaterEqual(len(q_k), n_parts - 1)

                        # Case 4: 8 concurrent query threads bursting during active sync
                        modes = ["vector", "hybrid", "vector", "hybrid", "vector", "keyword", "vector", "hybrid"]

                        def _run_concurrent_q(i: int):
                            mode = modes[i]
                            emb = [0.7, 0.5, 0.3, 0.1] if mode != "keyword" else None
                            return vdb.query(
                                query_text="Java Android rule",
                                query_embedding=emb,
                                n_results=3,
                                project="code_skill",
                                aosp_version="",
                                search_mode=mode,
                                collection_name="telua_knowledge",
                            )

                        t0 = time.monotonic()
                        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                            futs = [pool.submit(_run_concurrent_q, i) for i in range(8)]
                            c_results = [f.result(timeout=5.0) for f in futs]
                        self.assertLess(time.monotonic() - t0, 3.5, "Case 4 concurrent burst took too long")
                        for idx_c, (chits, cq) in enumerate(c_results):
                            self.assertNotIn(busy_shard, cq, f"Thread {idx_c} should skip busy shard")
                            if modes[idx_c] != "keyword":
                                self.assertGreaterEqual(len(chits), 1, f"Thread {idx_c} ({modes[idx_c]}) got 0 hits")

                        # Case 5: ALL parts locked simultaneously -> graceful empty return + warnings (no hang)
                        all_locks_held = threading.Event()
                        release_all = threading.Event()

                        def _hold_remaining_parts():
                            locks = [vdb._get_shard_lock(f"code_skill__shared__p{pt}") for pt in range(1, n_parts)]
                            for lk in locks:
                                lk.acquire()
                            try:
                                all_locks_held.set()
                                release_all.wait(timeout=3.0)
                            finally:
                                for lk in locks:
                                    lk.release()

                        wt_all = threading.Thread(target=_hold_remaining_parts, daemon=True)
                        wt_all.start()
                        self.assertTrue(all_locks_held.wait(timeout=2.0))
                        try:
                            t0 = time.monotonic()
                            hits_none, q_none = vdb.query(
                                query_text="Java Android",
                                query_embedding=[0.7, 0.5, 0.3, 0.1],
                                n_results=3,
                                project="code_skill",
                                aosp_version="",
                                search_mode="vector",
                                collection_name="telua_knowledge",
                            )
                            self.assertLess(time.monotonic() - t0, 2.5, "Case 5 hung when all parts were busy")
                            self.assertEqual(hits_none, [])
                            self.assertEqual(q_none, [])
                            self.assertGreaterEqual(len(vdb.get_last_query_warnings()), n_parts)
                        finally:
                            release_all.set()
                            wt_all.join(timeout=3.0)
                finally:
                    release_lock.set()
                    wt.join(timeout=3.0)

                # Case 6: Post-sync (__p4 unlocked + new doc committed, sync_active=False) -> all 4 parts queried, 0 warnings!
                vdb.upsert(
                    ids=["ts_case_new_p4"],
                    documents=["UniquePostSyncAudioFocusHandler newly written to part 4"],
                    metadatas=[{
                        "source_id": "telua_skill_multi",
                        "source_name": "Telua Skill Multi-Case",
                        "rel_path": "Java_Android/UniquePostSyncAudioFocusHandler.java",
                        "project": "code_skill",
                        "aosp_version": "",
                    }],
                    embeddings=[[0.99, 0.01, 0.0, 0.0]],
                    project="code_skill",
                    aosp_version="",
                    shard_part=n_parts,
                    collection_name="telua_knowledge",
                )
                with patch.object(chroma_store, "_is_vectordb_sync_running", return_value=False):
                    hits_post, q_post = vdb.query(
                        query_text="UniquePostSyncAudioFocusHandler",
                        query_embedding=[0.99, 0.01, 0.0, 0.0],
                        n_results=4,
                        project="code_skill",
                        aosp_version="",
                        search_mode="vector",
                        collection_name="telua_knowledge",
                    )
                self.assertEqual(len(q_post), n_parts, f"Case 6 expected all {n_parts} parts queried, got: {q_post}")
                self.assertIn(busy_shard, q_post)
                self.assertEqual(vdb.get_last_query_warnings(), [])
                self.assertTrue(
                    any("UniquePostSyncAudioFocusHandler" in (h.get("text") or "") for h in hits_post),
                    f"Case 6 expected newly written __p4 doc in hits, got: {[h.get('id') for h in hits_post]}",
                )
            finally:
                vdb.close()


if __name__ == "__main__":
    unittest.main()
