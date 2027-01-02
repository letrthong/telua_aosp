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
#
# telua_web_flow.py — Flask Blueprint & Facade for Tab Flow (Spec-Kit++)
#   Modular implementation lives under web/ai/flow/:
#     - flow/storage.py    : Config, Constitution, Upstream sync, Feature CRUD
#     - flow/templates.py  : Stage templates (Custom > Upstream > Built-in)
#     - flow/rst_export.py : Deterministic Markdown -> Sphinx .rst exporter
#     - flow/runner.py     : Stage 06 Build / Deploy / Unit Test runner
#     - flow/tools.py      : AI Agent speckit_* tools
# ==============================================================================

from flask import Blueprint, jsonify, request

from .flow.rst_export import (
    _ensure_toctree_entry,
    _markdown_to_rst_body,
    _md_inline_to_rst,
    _sanitize_mermaid_block_lines,
    export_feature_to_rst,
)
from .flow.runner import (
    _ACTIVE_RUN_META,
    _ACTIVE_RUN_PROC,
    _RUN_LOCK,
    run_feature_verification_cmd,
    stop_active_verification_cmd,
)
from .flow.storage import (
    _ACTIVE_CONTEXT,
    _ARTIFACT_FOOTER_RE,
    _DEFAULT_CONSTITUTION,
    _DEFAULT_FLOW_CFG,
    _FLOW_LOCK,
    VALID_ARTIFACTS,
    VALID_STAGE_STATES,
    VALID_STAGES,
    _now_iso,
    _read_feature_unlocked,
    _repo_root,
    _safe_feature_dir,
    _sha1_short,
    _slugify,
    _speckit_dir,
    _stamp_artifact_footer,
    _sync_feature_progress_to_task,
    create_feature,
    delete_feature,
    get_constitution,
    get_feature,
    get_flow_config,
    list_features,
    open_or_create_feature_for_task,
    reject_feature_stage,
    reopen_feature_final_stage,
    save_constitution,
    save_feature_artifact,
    save_flow_config,
    sync_upstream_speckit,
    toggle_task_checkbox,
    update_feature_meta_flags,
)
from .flow.templates import (
    DEFAULT_STAGE_TEMPLATES,
    TEMPLATE_STAGES,
    _find_upstream_template,
    _templates_dir,
    get_effective_stage_template,
    get_stage_templates,
    reset_stage_template,
    save_stage_template,
)
from .flow.tools import (
    _load_active_template_hint,
    _tool_speckit_check_task,
    _tool_speckit_read_context,
    _tool_speckit_write_artifact,
)

flow_bp = Blueprint("flow", __name__)


# ------------------------------------------------------------------------------
# Flask Routes (/api/flow/*)
# ------------------------------------------------------------------------------

@flow_bp.get("/api/flow/config")
def api_flow_config_get():
    return jsonify({"ok": True, "config": get_flow_config()})


@flow_bp.post("/api/flow/config")
def api_flow_config_post():
    data = request.get_json(silent=True) or {}
    cfg = save_flow_config(data)
    return jsonify({"ok": True, "config": cfg})


@flow_bp.post("/api/flow/sync-upstream")
def api_flow_sync_upstream():
    ok, info, err = sync_upstream_speckit()
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, **info, "config": get_flow_config()})


@flow_bp.get("/api/flow/constitution")
def api_flow_constitution_get():
    return jsonify({"ok": True, "content": get_constitution()})


@flow_bp.post("/api/flow/constitution")
def api_flow_constitution_post():
    data = request.get_json(silent=True) or {}
    txt = save_constitution(str(data.get("content") or ""))
    return jsonify({"ok": True, "content": txt})


@flow_bp.get("/api/flow/templates")
def api_flow_templates_get():
    return jsonify({"ok": True, "templates": get_stage_templates()})


@flow_bp.post("/api/flow/templates")
def api_flow_templates_post():
    data = request.get_json(silent=True) or {}
    tpl, err = save_stage_template(str(data.get("stage") or ""), str(data.get("content") or ""))
    if err or not tpl:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "template": tpl, "templates": get_stage_templates()})


@flow_bp.post("/api/flow/templates/reset")
def api_flow_templates_reset():
    data = request.get_json(silent=True) or {}
    tpl, err = reset_stage_template(str(data.get("stage") or ""))
    if err or not tpl:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "template": tpl, "templates": get_stage_templates()})


@flow_bp.get("/api/flow/active-context")
def api_flow_active_context_get():
    with _FLOW_LOCK:
        snap = dict(_ACTIVE_CONTEXT)
    return jsonify({"ok": True, **snap})


@flow_bp.post("/api/flow/active-context")
def api_flow_active_context_post():
    data = request.get_json(silent=True) or {}
    with _FLOW_LOCK:
        if "slug" in data:
            _ACTIVE_CONTEXT["slug"] = str(data.get("slug") or "").strip()
        if "stage" in data:
            _ACTIVE_CONTEXT["stage"] = str(data.get("stage") or "specify").strip()
        snap = dict(_ACTIVE_CONTEXT)
    return jsonify({"ok": True, **snap})


@flow_bp.get("/api/flow/features")
def api_flow_features_list():
    q = request.args.get("q", "").strip()
    st_f = request.args.get("status", "").strip()
    proj_f = request.args.get("project", "").strip()
    feats, counts, projects = list_features(query=q, status_filter=st_f, project_filter=proj_f)
    return jsonify({
        "ok": True,
        "features": feats,
        "counts": counts,
        "projects": projects,
        "active_slug": _ACTIVE_CONTEXT.get("slug") or "",
        "config": get_flow_config(),
    })


@flow_bp.post("/api/flow/features/<slug>/meta")
def api_flow_feature_meta(slug):
    data = request.get_json(silent=True) or {}
    feat, err = update_feature_meta_flags(
        slug,
        pinned=data.get("pinned") if "pinned" in data else None,
        archived=data.get("archived") if "archived" in data else None,
    )
    if err or not feat:
        return jsonify({"ok": False, "error": err}), 404
    return jsonify({"ok": True, "feature": feat})


@flow_bp.post("/api/flow/open-for-task/<task_id>")
def api_flow_open_for_task(task_id):
    feat, created, err = open_or_create_feature_for_task(task_id)
    if err or not feat:
        return jsonify({"ok": False, "error": err or "Failed to open Flow feature for task."}), 400
    return jsonify({"ok": True, "feature": feat, "created": created})


@flow_bp.post("/api/flow/features")
def api_flow_features_create():
    data = request.get_json(silent=True) or {}
    feat, err = create_feature(data)
    if err or not feat:
        return jsonify({"ok": False, "error": err or "Failed to create feature."}), 400
    return jsonify({"ok": True, "feature": feat})


@flow_bp.get("/api/flow/features/<slug>")
def api_flow_feature_get(slug):
    feat, err = get_feature(slug)
    if err or not feat:
        return jsonify({"ok": False, "error": err}), 404
    _ACTIVE_CONTEXT["slug"] = slug
    return jsonify({"ok": True, "feature": feat})


@flow_bp.delete("/api/flow/features/<slug>")
def api_flow_feature_delete(slug):
    ok, err = delete_feature(slug)
    if not ok:
        return jsonify({"ok": False, "error": err}), 404
    return jsonify({"ok": True, "deleted": slug})


@flow_bp.post("/api/flow/features/<slug>/artifact")
def api_flow_feature_artifact(slug):
    data = request.get_json(silent=True) or {}
    exp_mtime = data.get("expected_mtime")
    if exp_mtime is not None:
        try:
            exp_mtime = float(exp_mtime)
        except (TypeError, ValueError):
            exp_mtime = None
    feat, err = save_feature_artifact(
        slug,
        artifact=str(data.get("artifact") or ""),
        content=data.get("content"),
        stage_state=data.get("stage_state"),
        stage_name=data.get("stage_name"),
        expected_mtime=exp_mtime,
    )
    if err or not feat:
        if str(err).startswith("CONFLICT:"):
            return jsonify({"ok": False, "conflict": True, "error": err}), 409
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "feature": feat})


@flow_bp.post("/api/flow/features/<slug>/reject-stage")
def api_flow_feature_reject_stage(slug):
    data = request.get_json(silent=True) or {}
    stage_name = str(data.get("stage_name") or "").strip()
    reason = str(data.get("reason") or "").strip()
    feat, prev_stage, err = reject_feature_stage(slug, stage_name, reason=reason)
    if err or not feat:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "prev_stage": prev_stage, "feature": feat})


@flow_bp.post("/api/flow/features/<slug>/reopen")
def api_flow_feature_reopen(slug):
    feat, err = reopen_feature_final_stage(slug)
    if err or not feat:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "feature": feat})


@flow_bp.post("/api/flow/features/<slug>/tasks/toggle")
def api_flow_feature_task_toggle(slug):
    data = request.get_json(silent=True) or {}
    try:
        idx = int(data.get("index", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid task index."}), 400
    done = data.get("done")
    feat, err = toggle_task_checkbox(slug, idx, done=None if done is None else bool(done))
    if err or not feat:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "feature": feat})


@flow_bp.post("/api/flow/features/<slug>/resync-rtc")
def api_flow_feature_resync_rtc(slug):
    feat, err = get_feature(slug)
    if err or not feat:
        return jsonify({"ok": False, "error": err}), 404
    rtc_id = str(feat["meta"].get("rtc_id") or "").strip()
    if not rtc_id:
        return jsonify({"ok": False, "error": "This feature has no linked IBM RTC Work Item ID."}), 400
    from .ai_rtc import fetch_rtc_work_item_comments, fetch_rtc_work_item_detail
    ok, item, rerr = fetch_rtc_work_item_detail(rtc_id)
    if not ok:
        return jsonify({"ok": False, "error": rerr}), 400
    c_ok, comments, _ = fetch_rtc_work_item_comments(rtc_id, limit=10)
    sync_block = [
        f"\n---\n## 🔄 IBM RTC Re-Sync ({_now_iso()}) — RTC {rtc_id}",
        f"- **Title**: {item.get('title') or '-'}",
        f"- **Status / Priority / Owner**: {item.get('status') or '-'} | {item.get('priority') or '-'} | {item.get('owner') or '-'}",
        "",
        item.get("description") or "(no description)",
    ]
    if c_ok and comments:
        sync_block.append("\n### Latest Comments")
        for c in comments:
            sync_block.append(f"- **[{c.get('created') or '-'}] {c.get('author') or 'user'}**: {c.get('text') or ''}")
    new_spec = (feat["artifacts"].get("spec") or "").rstrip() + "\n" + "\n".join(sync_block) + "\n"
    upd, uerr = save_feature_artifact(slug, "spec", content=new_spec, stage_state="draft", stage_name="specify")
    if uerr or not upd:
        return jsonify({"ok": False, "error": uerr}), 400
    return jsonify({"ok": True, "feature": upd})


@flow_bp.post("/api/flow/features/<slug>/export-rst")
def api_flow_feature_export_rst(slug):
    data = request.get_json(silent=True) or {}
    docs_dir = str(data.get("docs_dir") or "").strip() or None
    mark_done = data.get("mark_report_done")
    res, err = export_feature_to_rst(
        slug,
        docs_dir=docs_dir,
        mark_report_done=None if mark_done is None else bool(mark_done),
    )
    if err or not res:
        return jsonify({"ok": False, "error": err}), 400
    feat, _ = get_feature(slug)
    return jsonify({"ok": True, **res, "feature": feat})


@flow_bp.post("/api/flow/features/<slug>/run")
def api_flow_feature_run(slug):
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "build").strip().lower()
    ok, res, err = run_feature_verification_cmd(slug, action)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    feat, _ = get_feature(slug)
    return jsonify({"ok": True, **res, "feature": feat})


@flow_bp.post("/api/flow/run/stop")
def api_flow_run_stop():
    ok, msg = stop_active_verification_cmd()
    return jsonify({"ok": ok, "message": msg})


__all__ = [
    "flow_bp",
    "VALID_ARTIFACTS",
    "VALID_STAGES",
    "VALID_STAGE_STATES",
    "TEMPLATE_STAGES",
    "DEFAULT_STAGE_TEMPLATES",
    "get_flow_config",
    "save_flow_config",
    "get_constitution",
    "save_constitution",
    "sync_upstream_speckit",
    "list_features",
    "get_feature",
    "create_feature",
    "save_feature_artifact",
    "reject_feature_stage",
    "reopen_feature_final_stage",
    "toggle_task_checkbox",
    "update_feature_meta_flags",
    "delete_feature",
    "open_or_create_feature_for_task",
    "get_effective_stage_template",
    "get_stage_templates",
    "save_stage_template",
    "reset_stage_template",
    "export_feature_to_rst",
    "run_feature_verification_cmd",
    "stop_active_verification_cmd",
    "_tool_speckit_read_context",
    "_tool_speckit_write_artifact",
    "_tool_speckit_check_task",
]
