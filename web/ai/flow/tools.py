"""AI Agent Tools for Spec-Kit (speckit_read_context / speckit_write_artifact / speckit_check_task)."""

from __future__ import annotations

import json

from . import storage as _st
from .templates import get_effective_stage_template


def _load_active_template_hint(stage: str = "") -> str:
    """Return the active Spec-Kit template (Custom Overlay > Upstream > Built-in) for the requested or active stage."""
    st = str(stage or _st._ACTIVE_CONTEXT.get("stage") or "").strip().lower()
    key_map = {"specify": "spec", "spec": "spec", "plan": "plan", "replan": "plan", "tasks": "tasks"}
    target_key = key_map.get(st, "plan")
    tpl = get_effective_stage_template(target_key)
    excerpt = str(tpl.get("content") or "")[:2400]
    return (
        f"--- Active Design/Stage Template for `{target_key}.md` [{tpl.get('source')}] ---\n"
        f"(Follow these required sections & structure when authoring `{target_key}.md`)\n"
        f"{excerpt}"
    )


def _tool_speckit_list_features(args: dict) -> str:
    """List Spec-Kit features with status, task progress, and exact on-disk directory paths."""
    q = str(args.get("query") or "").strip()
    status = str(args.get("status") or "active").strip().lower()
    project = str(args.get("project") or "").strip()
    feats, counts, _ = _st.list_features(query=q, status_filter=status, project_filter=project)
    base_dir = _st._speckit_dir().resolve()
    const_path = (base_dir / "constitution.md").as_posix()
    lines = [
        f"=== SPEC-KIT FEATURES ({len(feats)} shown / {counts.get('total', 0)} total) ===",
        f"Spec-Kit Root: `{base_dir.as_posix()}`",
        f"Constitution: `{const_path}`",
    ]
    if not feats:
        lines.append("(No matching Spec-Kit features found.)")
        return "\n".join(lines)
    for m in feats[:30]:
        slug = m.get("slug") or ""
        fdir = (base_dir / slug).as_posix()
        prog = f"{m.get('tasks_done', 0)}/{m.get('tasks_total', 0)}"
        lines.append(
            f"- `{slug}` — **{m.get('title') or slug}** "
            f"[project={m.get('project') or '-'}, target={m.get('aosp_version') or '-'}, tasks={prog}] "
            f"· dir: `{fdir}`"
        )
    return "\n".join(lines)


def _tool_speckit_read_context(args: dict) -> str:
    slug = str(args.get("slug") or _st._ACTIVE_CONTEXT.get("slug") or "").strip()
    const_txt = _st.get_constitution()
    template_hint = _load_active_template_hint(str(args.get("stage") or ""))
    if not slug:
        feats, _, _ = _st.list_features(status_filter="active")
        if feats:
            slug = feats[0]["slug"]
        else:
            extra = f"\n\n{template_hint}" if template_hint else ""
            return f"=== SPEC-KIT CONSTITUTION ===\n{const_txt[:2500]}{extra}\n\n(No active Spec-Kit feature workspace found yet.)"

    data, err = _st.get_feature(slug)
    if err or not data:
        return f"[ERROR] {err}"
    meta = data["meta"]
    arts = data["artifacts"]
    last_rej = meta.get("last_reject") or {}
    rej_line = (
        f"Last Reject Note: rejected from `{last_rej.get('from_stage')}` -> `{last_rej.get('to_stage')}` "
        f"at {last_rej.get('at')} — Reason: {last_rej.get('reason') or '(none provided)'}"
        if last_rej else ""
    )
    workspace_line = ""
    try:
        from ..agent_tools import _get_aosp_build_info
        from ..ai_path import resolve_aosp_source_dir_str
        aosp_info = _get_aosp_build_info() or {}
        aosp_root = str(aosp_info.get("aosp_root_dir") or "").strip()
        src_dir = resolve_aosp_source_dir_str(aosp_info)
        if aosp_root or src_dir:
            workspace_line = f"Workspace Paths: AOSP_ROOT_DIR=`{aosp_root or '-'}` | Active Source Dir=`{src_dir or '-'}`"
    except Exception:
        workspace_line = ""

    fdir, _ = _st._safe_feature_dir(slug)
    artifact_paths_line = ""
    if fdir is not None:
        base_dir = _st._speckit_dir().resolve()
        artifact_paths_line = (
            f"Artifact Paths: dir=`{fdir.as_posix()}` | "
            f"constitution=`{(base_dir / 'constitution.md').as_posix()}` | "
            f"spec=`{(fdir / 'spec.md').as_posix()}` | "
            f"plan=`{(fdir / 'plan.md').as_posix()}` | "
            f"tasks=`{(fdir / 'tasks.md').as_posix()}` | "
            f"verify=`{(fdir / 'verify.md').as_posix()}`"
        )

    out = [
        f"=== SPEC-KIT FEATURE: {slug} ({meta.get('title')}) ===",
        f"Project: {meta.get('project') or '-'} | Target: {meta.get('aosp_version') or '-'} | RTC: {meta.get('rtc_id') or '-'} | Gerrit CL: {meta.get('gerrit_cl') or '-'}",
        f"Stage States: {json.dumps(meta.get('stage_states') or {})}",
        f"Outdated Flags: {json.dumps(meta.get('outdated') or {})}",
    ]
    if artifact_paths_line:
        out.append(artifact_paths_line)
    if workspace_line:
        out.append(workspace_line)
    if rej_line:
        out.append(rej_line)
    out.extend([
        "",
        "--- constitution.md ---",
        const_txt[:2200],
        "",
        "--- spec.md ---",
        (arts.get("spec") or "(empty)")[:3500],
        "",
        "--- plan.md ---",
        (arts.get("plan") or "(empty)")[:3500],
        "",
        "--- tasks.md ---",
        (arts.get("tasks") or "(empty)")[:2500],
    ])
    if template_hint:
        out.extend(["", template_hint])
    return "\n".join(out)


def _tool_speckit_write_artifact(args: dict) -> str:
    slug = str(args.get("slug") or _st._ACTIVE_CONTEXT.get("slug") or "").strip()
    stage = str(args.get("stage") or args.get("artifact") or "").strip().lower()
    append = bool(args.get("append", False))
    content = args.get("content")
    if content is None:
        for alias in ("markdown", "body", "text"):
            if args.get(alias) is not None:
                content = args.get(alias)
                break
    missing_msg = (
        "[ERROR] Missing required `content` argument for `speckit_write_artifact`. "
        "Provide non-empty Markdown in `content` (keep it concise, or split large documents "
        "into 2 calls using `append: true` for the second part). Do NOT retry without `content`."
    )
    if stage == "constitution":
        if content is None or not str(content).strip():
            return missing_msg
        new_text = str(content)
        if append:
            existing = _st.get_constitution()
            new_text = (existing.rstrip() + "\n\n" + new_text.lstrip()) if existing.strip() else new_text
        saved = _st.save_constitution(new_text)
        return (
            f"[SUCCESS] {'Appended to' if append else 'Saved'} Spec-Kit `constitution.md` ({len(saved)} chars total) to disk. "
            "Do NOT call `speckit_write_artifact` again for this stage unless appending another part — summarize the result for the user now."
        )
    stage_alias = {"specify": "spec", "spec": "spec", "plan": "plan", "tasks": "tasks", "verify": "verify"}
    art = stage_alias.get(stage, "")
    if not slug:
        return "[ERROR] Missing feature `slug` (no active Spec-Kit feature selected)."
    if not art:
        return "[ERROR] Invalid `stage` (expected 'constitution', 'spec', 'plan', 'tasks', or 'verify')."
    if content is None or not str(content).strip():
        return missing_msg
    new_text = str(content)
    if append:
        fdir, f_err = _st._safe_feature_dir(slug)
        if f_err or fdir is None:
            return f"[ERROR] {f_err}"
        art_path = fdir / f"{art}.md"
        existing = art_path.read_text(encoding="utf-8", errors="replace") if art_path.is_file() else ""
        new_text = (existing.rstrip() + "\n\n" + new_text.lstrip()) if existing.strip() else new_text
    data, err = _st.save_feature_artifact(slug, art, content=new_text, stage_state="draft")
    if err or not data:
        return f"[ERROR] {err}"
    return (
        f"[SUCCESS] {'Appended to' if append else 'Saved'} Spec-Kit `{slug}/{art}.md` ({len(new_text)} chars total) to disk. "
        "User can review & approve in the Flow tab. "
        "Do NOT call `speckit_write_artifact` again for this stage unless appending another part — present a concise summary to the user now."
    )


def _tool_speckit_check_task(args: dict) -> str:
    slug = str(args.get("slug") or _st._ACTIVE_CONTEXT.get("slug") or "").strip()
    if not slug:
        return "[ERROR] Missing feature `slug`."
    try:
        idx = int(args.get("task_index", 0))
    except (TypeError, ValueError):
        return "[ERROR] `task_index` must be an integer (0-based)."
    done = bool(args.get("done", True))
    data, err = _st.toggle_task_checkbox(slug, idx, done=done)
    if err or not data:
        return f"[ERROR] {err}"
    m = data["meta"]
    return f"[SUCCESS] Marked task #{idx} as {'DONE [x]' if done else 'TODO [ ]'} in `{slug}/tasks.md` ({m['tasks_done']}/{m['tasks_total']} done)."
