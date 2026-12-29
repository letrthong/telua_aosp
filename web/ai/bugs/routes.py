"""Flask routes for /api/bugs/* registered on bugs_bp (extracted from telua_web_bugs.py)."""

from typing import Any, Dict

from flask import jsonify, request

from ..telua_web_bugs import bugs_bp


def _safe_int(value: Any, default: int, lo: int, hi: int) -> int:
    """Parse untrusted JSON/form int; fall back to default and clamp (avoid HTTP 500 on bad input)."""
    try:
        v = int(float(value)) if value not in (None, "") else default
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _safe_float(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        v = float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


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
    lines_limit = _safe_int(data.get("lines"), 120, 20, 500)
    serial = str(data.get("serial") or "").strip()
    snippet, err = pull_adb_logcat_snippet(lines_limit=lines_limit, serial=serial)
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


@bugs_bp.get("/api/bugs/dumpsys/presets")
def api_bugs_dumpsys_presets():
    """Return read-only presets parsed from const_dumpsys.config, const_car.config, const_multi_cli.config."""
    _bm = _bugs_facade()
    load_dumpsys_presets = _bm.load_dumpsys_presets
    repo_root = _bm._repo_root()
    return jsonify(load_dumpsys_presets(repo_root))


@bugs_bp.post("/api/bugs/dumpsys/capture")
def api_bugs_dumpsys_capture():
    """Step 1 / Step 3 helper: capture `adb shell dumpsys <target>` from connected DUT."""
    _bm = _bugs_facade()
    capture_adb_dumpsys = _bm.capture_adb_dumpsys
    data = request.get_json(silent=True) or {}
    target = str(data.get("target") or "").strip()
    serial = str(data.get("serial") or "").strip()
    timeout_s = _safe_int(data.get("timeout_s"), 15, 3, 60)
    text, err = capture_adb_dumpsys(target=target, serial=serial, timeout_s=timeout_s)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({
        "ok": True,
        "target": target,
        "text": text,
        "line_count": len(text.splitlines()),
    })


@bugs_bp.post("/api/bugs/dumpsys/run-step")
def api_bugs_dumpsys_run_step():
    """Step 2 helper: execute an allowlisted ADB trigger command on DUT between BEFORE & AFTER dumps."""
    _bm = _bugs_facade()
    run_adb_step_cmd = _bm.run_adb_step_cmd
    data = request.get_json(silent=True) or {}
    step_cmd = str(data.get("step_cmd") or "").strip()
    serial = str(data.get("serial") or "").strip()
    wait_s = _safe_float(data.get("wait_s"), 1.0, 0.0, 15.0)
    timeout_s = _safe_int(data.get("timeout_s"), 30, 3, 90)
    res = run_adb_step_cmd(remote_cmd=step_cmd, serial=serial, wait_s=wait_s, timeout_s=timeout_s)
    status = 200 if res.get("ok") else 400
    return jsonify({"ok": bool(res.get("ok")), "step_result": res, "error": res.get("error", "")}), status


@bugs_bp.post("/api/bugs/<slug>/compare-dumpsys")
def api_bugs_compare_dumpsys(slug: str):
    """Compare dumpsys BEFORE vs AFTER (manual/offline OR auto 3-step via ADB)
    and optionally append compact diff markdown to `evidence` or `verify`.
    """
    _bm = _bugs_facade()
    diff_dumpsys = _bm.diff_dumpsys
    run_3step_dumpsys_compare = _bm.run_3step_dumpsys_compare
    read_bug = _bm.read_bug
    update_bug_artifact = _bm.update_bug_artifact

    is_scratch = slug == "_scratch"
    bug = None if is_scratch else read_bug(slug)
    if not is_scratch and not bug:
        return jsonify({"ok": False, "error": f"Bug '{slug}' not found."}), 404

    if request.files:
        bf = request.files.get("before_file")
        af = request.files.get("after_file")
        before_text = bf.read().decode("utf-8", errors="replace") if bf else ""
        after_text = af.read().decode("utf-8", errors="replace") if af else ""
        mode = "manual"
        target = str(request.form.get("target") or "").strip()
        step_cmd = ""
        serial = ""
        section = str(request.form.get("section") or "").strip()
        normalize = str(request.form.get("normalize", "1")).lower() not in ("0", "false", "no")
        wait_s = 1.5
        append_stage = str(request.form.get("append_stage") or "").strip().lower()
    else:
        data = request.get_json(silent=True) or {}
        mode = str(data.get("mode") or "manual").strip().lower()
        target = str(data.get("target") or "").strip()
        step_cmd = str(data.get("step_cmd") or "").strip()
        serial = str(data.get("serial") or "").strip()
        section = str(data.get("section") or "").strip()
        normalize = bool(data.get("normalize", True))
        wait_s = _safe_float(data.get("wait_s"), 1.5, 0.0, 15.0)
        before_text = str(data.get("before_text") or "")
        after_text = str(data.get("after_text") or "")
        append_stage = str(data.get("append_stage") or "").strip().lower()
        if not append_stage and data.get("append_to_evidence"):
            append_stage = "evidence"

    step_result = None
    if mode == "auto_3step":
        run_res = run_3step_dumpsys_compare(
            target=target,
            step_cmd=step_cmd,
            serial=serial,
            section=section,
            normalize=normalize,
            wait_s=wait_s,
        )
        if not run_res.get("ok"):
            return jsonify(run_res), 400
        before_text = run_res.get("before_text", "")
        after_text = run_res.get("after_text", "")
        step_result = run_res.get("step_result")
        diff_res = run_res.get("diff") or {}
    else:
        if not before_text.strip() and not after_text.strip():
            return jsonify({"ok": False, "error": "Provide BEFORE and AFTER dumpsys snapshots first."}), 400
        diff_res = diff_dumpsys(
            before_text=before_text,
            after_text=after_text,
            section=section,
            normalize=normalize,
            target=target,
        )

    updated_bug = bug
    if append_stage in ("evidence", "verify") and bug is not None:
        cur_md = (bug.get("artifacts", {}).get(append_stage) or "").rstrip()
        md_snippet = diff_res.get("markdown") or ""
        if step_cmd and mode == "auto_3step":
            md_snippet = f"- **Step 2 Trigger:** `{step_cmd}`\n{md_snippet}"
        new_md = f"{cur_md}\n\n{md_snippet}" if cur_md else md_snippet
        updated_bug, err = update_bug_artifact(slug, append_stage, content=new_md)
        if err:
            return jsonify({"ok": False, "error": err}), 400

    payload: Dict[str, Any] = {"ok": True, "diff": diff_res, "bug": updated_bug}
    if mode == "auto_3step":
        payload["before_text"] = before_text
        payload["after_text"] = after_text
        payload["step_result"] = step_result
    return jsonify(payload)


