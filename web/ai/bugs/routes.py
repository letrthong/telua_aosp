"""Flask routes for /api/bugs/* registered on bugs_bp (extracted from telua_web_bugs.py)."""

from datetime import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import jsonify, request

from ..telua_web_bugs import bugs_bp


def _bugs_facade():
    """Late import of telua_web_bugs so unittest mock.patch on telua_web_bugs always applies."""
    from .. import telua_web_bugs as bm
    return bm


@bugs_bp.get("/api/bugs")
def api_bugs_list():
    _bm = _bugs_facade()
    DEFAULT_BUG_TEMPLATES = _bm.DEFAULT_BUG_TEMPLATES
    list_bugs = _bm.list_bugs
    q = request.args.get("q", "")
    sev = request.args.get("severity", "")
    inc_arch = str(request.args.get("include_archived", "")).lower() in ("1", "true", "yes")
    items = list_bugs(query=q, severity=sev, include_archived=inc_arch)
    return jsonify({"ok": True, "bugs": items, "count": len(items), "templates": DEFAULT_BUG_TEMPLATES})


@bugs_bp.post("/api/bugs")
def api_bugs_create():
    _bm = _bugs_facade()
    create_bug = _bm.create_bug
    list_bugs = _bm.list_bugs
    data = request.get_json(silent=True) or {}
    bug, err = create_bug(data)
    if err or not bug:
        return jsonify({"ok": False, "error": err or "Failed to create bug."}), 400
    return jsonify({"ok": True, "bug": bug, "bugs": list_bugs()})


@bugs_bp.get("/api/bugs/<slug>")
def api_bugs_get(slug: str):
    _bm = _bugs_facade()
    read_bug = _bm.read_bug
    bug = read_bug(slug)
    if not bug:
        return jsonify({"ok": False, "error": f"Bug '{slug}' not found."}), 404
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.delete("/api/bugs/<slug>")
def api_bugs_delete(slug: str):
    _bm = _bugs_facade()
    delete_bug = _bm.delete_bug
    list_bugs = _bm.list_bugs
    ok, err = delete_bug(slug)
    if not ok:
        return jsonify({"ok": False, "error": err}), 404
    return jsonify({"ok": True, "bugs": list_bugs()})


@bugs_bp.post("/api/bugs/<slug>/artifact")
def api_bugs_save_artifact(slug: str):
    _bm = _bugs_facade()
    update_bug_artifact = _bm.update_bug_artifact
    data = request.get_json(silent=True) or {}
    stage = str(data.get("stage") or "").strip().lower()
    content = data.get("content")
    stage_state = data.get("stage_state")
    bug, err = update_bug_artifact(slug, stage, content=content, stage_state=stage_state)
    if err or not bug:
        status = 404 if "not found" in str(err).lower() else 400
        return jsonify({"ok": False, "error": err or "Failed to save artifact."}), status
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.post("/api/bugs/<slug>/reject-stage")
def api_bugs_reject_stage(slug: str):
    _bm = _bugs_facade()
    reject_bug_stage = _bm.reject_bug_stage
    data = request.get_json(silent=True) or {}
    bug, err = reject_bug_stage(slug, str(data.get("stage") or ""), str(data.get("reason") or ""))
    if err or not bug:
        return jsonify({"ok": False, "error": err or "Failed to reject stage."}), 400
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.post("/api/bugs/<slug>/reopen")
def api_bugs_reopen(slug: str):
    _bm = _bugs_facade()
    reopen_bug_final_stage = _bm.reopen_bug_final_stage
    bug, err = reopen_bug_final_stage(slug)
    if err or not bug:
        return jsonify({"ok": False, "error": err or "Failed to re-open bug."}), 400
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.post("/api/bugs/<slug>/toggle-task")
def api_bugs_toggle_task(slug: str):
    _bm = _bugs_facade()
    toggle_bug_fix_task = _bm.toggle_bug_fix_task
    data = request.get_json(silent=True) or {}
    try:
        idx = int(data.get("index", -1))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid task index."}), 400
    done = data.get("done")
    bug, err = toggle_bug_fix_task(slug, idx, done=None if done is None else bool(done))
    if err or not bug:
        return jsonify({"ok": False, "error": err or "Failed to toggle task."}), 400
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.post("/api/bugs/<slug>/export-docs")
def api_bugs_export_docs(slug: str):
    _bm = _bugs_facade()
    export_bug_to_docs = _bm.export_bug_to_docs
    read_bug = _bm.read_bug
    res, err = export_bug_to_docs(slug)
    if err or not res:
        return jsonify({"ok": False, "error": err or "Failed to export bug to Docs."}), 400
    return jsonify({"ok": True, **res, "bug": read_bug(slug)})


@bugs_bp.post("/api/bugs/<slug>/pull-logcat")
def api_bugs_pull_logcat(slug: str):
    _bm = _bugs_facade()
    pull_adb_logcat_snippet = _bm.pull_adb_logcat_snippet
    data = request.get_json(silent=True) or {}
    lines_limit = int(data.get("lines") or 120)
    snippet, err = pull_adb_logcat_snippet(lines_limit=lines_limit)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "logcat": snippet})


@bugs_bp.post("/api/bugs/<slug>/compare-logcat")
def api_bugs_compare_logcat(slug: str):
    """Compare an OK logcat vs FAIL logcat in-memory (raw files are NEVER saved to disk)
    and optionally append the compact diff report to evidence.md.
    """
    _bm = _bugs_facade()
    analyze_logcat_diff = _bm.analyze_logcat_diff
    read_bug = _bm.read_bug
    update_bug_artifact = _bm.update_bug_artifact
    bug = read_bug(slug)
    if not bug:
        return jsonify({"ok": False, "error": f"Bug '{slug}' not found."}), 404

    if request.files:
        ok_f = request.files.get("ok_file")
        fail_f = request.files.get("fail_file")
        ok_text = ok_f.read().decode("utf-8", errors="replace") if ok_f else ""
        fail_text = fail_f.read().decode("utf-8", errors="replace") if fail_f else ""
        tags = str(request.form.get("tags") or "")
        keywords = str(request.form.get("keywords") or "")
        min_level = str(request.form.get("min_level") or "I")
        append_ev = str(request.form.get("append_to_evidence", "1")).lower() not in ("0", "false", "no")
    else:
        data = request.get_json(silent=True) or {}
        ok_text = str(data.get("ok_text") or "")
        fail_text = str(data.get("fail_text") or "")
        tags = str(data.get("tags") or "")
        keywords = str(data.get("keywords") or "")
        min_level = str(data.get("min_level") or "I")
        append_ev = bool(data.get("append_to_evidence", True))

    if not fail_text.strip():
        return jsonify({"ok": False, "error": "Please select at least the FAIL / Buggy logcat file."}), 400

    # Support BOTH: 2-file differential mode (OK vs FAIL) AND 1-file filtered import mode (FAIL only)
    if ok_text.strip():
        diff_res = analyze_logcat_diff(
            ok_text=ok_text,
            fail_text=fail_text,
            tags=tags,
            keywords=keywords,
            min_level=min_level,
        )
    else:
        diff_res = analyze_logcat_diff(
            ok_text="",
            fail_text=fail_text,
            tags=tags,
            keywords=keywords,
            min_level=min_level,
        )
        diff_res["markdown"] = diff_res["markdown"].replace(
            "### ⚖️ Differential Logcat Summary (OK vs FAIL)",
            "### 📂 Filtered Logcat Evidence (Single File)",
        )
    updated_bug = bug
    if append_ev:
        cur_ev = (bug.get("artifacts", {}).get("evidence") or "").rstrip()
        new_ev = f"{cur_ev}\n\n{diff_res['markdown']}" if cur_ev else diff_res["markdown"]
        updated_bug, err = update_bug_artifact(slug, "evidence", content=new_ev)
        if err:
            return jsonify({"ok": False, "error": err}), 400

    return jsonify({"ok": True, "diff": diff_res, "bug": updated_bug})

