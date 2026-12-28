"""BI Studio, Visual Code, Tasks, and Schedules tools extracted from agent_tools.py."""

from datetime import datetime
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _tools_facade():
    """Late import of agent_tools so unittest mock.patch on agent_tools always applies."""
    try:
        from .. import agent_tools as at
    except ImportError:
        import agent_tools as at
    return at


def _tool_bi_get_active_data(_args: dict) -> str:
    """Read active BI Studio dataset summary, column stats, sample rows, and current visuals."""
    try:
        from telua_web_bi import get_bi_ai_context
    except Exception as exc:
        return f"[ERROR] BI Studio module not available: {exc}"

    ctx = get_bi_ai_context()
    if not ctx.get("enabled"):
        return (
            "[ERROR] BI Studio '🤖 AI Analyze' is currently OFF. "
            "Please open the '📊 BI Studio' tab, load/upload a dataset, and tick the '🤖 AI Analyze' checkbox first."
        )
    if not ctx.get("columns") and not ctx.get("total_rows"):
        return "[ERROR] BI Studio '🤖 AI Analyze' is ON, but no dataset is loaded yet. Upload or select an Excel/CSV file in BI Studio."

    lines = [
        f"BI Studio Active Dataset: {ctx.get('source_name') or '(unnamed)'} | Sheet: {ctx.get('active_sheet') or 'default'}",
        f"Rows: {ctx.get('filtered_rows', 0)} filtered / {ctx.get('total_rows', 0)} total (updated {ctx.get('updated_at')})",
        "",
        "Columns & Statistics:",
    ]
    for c in (ctx.get("columns") or []):
        cname = c.get("name", "")
        ctype = c.get("type", "string")
        if ctype == "number":
            lines.append(
                f"  - {cname} (number): sum={c.get('sum')}, avg={c.get('avg')}, min={c.get('min')}, max={c.get('max')}, non_empty={c.get('count')}"
            )
        else:
            top = c.get("top_values") or []
            top_str = ", ".join(f"{t.get('value')}({t.get('count')})" for t in top[:6]) if top else ""
            lines.append(f"  - {cname} ({ctype}, unique={c.get('unique', 0)}): {top_str}")

    visuals = ctx.get("visuals") or []
    lines.append("")
    lines.append(f"Existing Charts on Dashboard ({len(visuals)}):")
    for v in visuals:
        lines.append(f"  - [{v.get('type')}] '{v.get('title')}' (x={v.get('x', '')}, y={v.get('y', '')}, agg={v.get('agg', '')})")

    samples = ctx.get("sample_rows") or []
    if samples:
        lines.append("")
        lines.append(f"Sample Rows (first {len(samples)}):")
        for i, row in enumerate(samples[:8], 1):
            lines.append(f"  {i}. {json.dumps(row, ensure_ascii=False)[:260]}")

    return "\n".join(lines)


def _tool_bi_add_chart(args: dict) -> str:
    """Create a new chart in BI Studio without overwriting existing manual charts."""
    try:
        from telua_web_bi import get_bi_ai_context, enqueue_bi_ai_visual
    except Exception as exc:
        return f"[ERROR] BI Studio module not available: {exc}"

    ctx = get_bi_ai_context()
    if not ctx.get("enabled"):
        return "[ERROR] BI Studio '🤖 AI Analyze' is OFF. Tick '🤖 AI Analyze' in the BI Studio tab first."

    col_names = [str(c.get("name") or "") for c in (ctx.get("columns") or []) if c.get("name")]
    vtype = str(args.get("type") or "bar").strip().lower()
    x_col = str(args.get("x") or "").strip()
    y_col = str(args.get("y") or "").strip()
    if vtype != "table":
        if not x_col:
            return f"[ERROR] Missing 'x' column name. Available columns: {', '.join(col_names)}"
        if col_names and x_col not in col_names:
            return f"[ERROR] Column '{x_col}' not found in BI dataset. Available columns: {', '.join(col_names)}"
        if y_col and col_names and y_col not in col_names:
            return f"[ERROR] Column '{y_col}' not found in BI dataset. Available columns: {', '.join(col_names)}"

    vis = enqueue_bi_ai_visual(args)
    return (
        f"[SUCCESS] Added new BI Studio chart '{vis['title']}' (id={vis['id']}, type={vis['type']}, "
        f"x={vis.get('x', '')}, y={vis.get('y', '')}, agg={vis.get('agg', '')}). "
        f"Switch to the '📊 BI Studio' tab to view it (all manual charts are preserved)."
    )


def _tool_vscode_get_active_file(_args: dict) -> str:
    """Return the currently open file, cursor line, selected text, and code snippet from Visual Code tab."""
    try:
        from telua_web_code import get_code_ai_context
    except Exception as exc:
        return f"[ERROR] Visual Code module not available: {exc}"

    ctx = get_code_ai_context()
    af = ctx.get("active_file")
    if not isinstance(af, dict) or not af.get("path"):
        return "[INFO] No file is currently open in the '🧩 Visual Code' tab."

    parts = [
        f"Active Visual Code File: {af['path']}",
        f"Absolute Path: {af.get('abs_path') or '(relative to workspace root)'}",
        f"Root: {af.get('root')} | Language: {af.get('language')} | Cursor: Ln {af.get('line', 1)}, Col {af.get('col', 1)} | Total Lines: {af.get('total_lines', 0)} | Unsaved: {af.get('dirty', False)}",
    ]
    open_files = ctx.get("open_files") or []
    if open_files:
        parts.append(f"Open Tabs ({len(open_files)}): {', '.join(open_files)}")
    if af.get("selected_text"):
        parts.append(f"\n--- Selected Code ---\n{af['selected_text']}")
    if af.get("content_snippet"):
        parts.append(f"\n--- File Content Snippet ---\n{af['content_snippet']}")
    return "\n".join(parts)


def _tool_list_tasks(args: dict) -> str:
    """List personal tasks or team Gerrit review tickets from the Tasks tab."""
    from ..telua_web_tasks import list_tasks as _list_tasks
    horizon = str(args.get("horizon") or "current").strip()
    status = str(args.get("status") or "").strip()
    category = str(args.get("category") or "all").strip()
    year = str(args.get("year") or "").strip()
    month = str(args.get("month") or "").strip()
    today_only = bool(args.get("today_only", False))
    include_done = bool(args.get("include_done", True))
    if (year or month) and not args.get("horizon"):
        horizon = "all"
    tasks, stats = _list_tasks(
        horizon=horizon,
        status=status,
        today_only=today_only,
        include_done=include_done,
        year=year,
        month=month,
        category=category,
    )
    period_lbl = f", month={month}" if month else (f", year={year}" if year else "")
    cat_lbl = f", category={category}" if category else ""
    header = (
        f"=== TASKS SUMMARY (scope={horizon}{cat_lbl}{period_lbl}) ===\n"
        f"Today: {stats['today_done']}/{stats['today_count']} done (avg {stats['today_avg_progress']}%) | "
        f"Current Sprint (1-2w): {stats['sprint_done']}/{stats['sprint_count']} done (avg {stats['sprint_avg_progress']}%) | "
        f"3-Month Roadmap: {stats['quarter_count']} task(s) | "
        f"Review Tasks: {stats.get('review_open', 0)} open / {stats.get('review_total', 0)} total | "
        f"In-Progress: {stats['in_progress_count']} | Blocked: {stats['blocked_count']}\n"
    )
    if not tasks:
        return header + "(No tasks matched this filter.)"
    lines = []
    for t in tasks:
        cat = t.get("category") or "current"
        today_tag = " [TODAY]" if (t.get("is_today") or t.get("horizon") == "today") else ""
        due = f" due:{t['due_date']}" if t.get("due_date") else ""
        done_at = f" done:{t['completed_at'][:10]}" if t.get("completed_at") else ""
        proj = f" proj:{t['project']}" if t.get("project") else ""
        cmts = t.get("comments") or []
        cmt_info = f" comments:{len(cmts)}" if cmts else ""
        rev_info = ""
        if cat == "review":
            cl = f" CL:{t['gerrit_change_id']}" if t.get("gerrit_change_id") else ""
            owner = f" owner:{t['review_owner']}" if t.get("review_owner") else ""
            rst = f" review:{t.get('review_status', 'pending')}"
            doc = f" doc:{t['review_doc_path']}" if t.get("review_doc_path") else ""
            rev_info = f" [REVIEW{cl}{owner}{rst}{doc}]"
        notes = f" — {t['notes'][:120]}" if t.get("notes") else ""
        lines.append(
            f"- [{t['id']}]{rev_info} ({t['horizon']}{today_tag} | {t['status']} {t['progress']}% | {t['priority']}){due}{done_at}{proj}{cmt_info}: "
            f"{t['title']}{notes}"
        )
    return header + "\n".join(lines)


def _tool_create_task(args: dict) -> str:
    """Create a new task in Current Tasks or a team Review Ticket in Review Tasks."""
    from ..telua_web_tasks import create_task as _create_task
    payload = dict(args or {})
    if not str(payload.get("due_date") or "").strip():
        if bool(payload.get("is_today")) or str(payload.get("horizon") or "").strip().lower() == "today":
            payload["due_date"] = datetime.now().strftime("%Y-%m-%d")
    task, err, _ = _create_task(payload, created_by="ai")
    if err or not task:
        return f"[ERROR] {err}"
    due_str = f", due_date={task['due_date']}" if task.get("due_date") else ""
    cat = task.get("category") or "current"
    rev_str = ""
    if cat == "review":
        rev_str = f", category=review, cl={task.get('gerrit_change_id') or '-'}, review_status={task.get('review_status', 'pending')}"
        if task.get("review_doc_path"):
            rev_str += f", review_doc_path={task['review_doc_path']}"
    return (
        f"[SUCCESS] Created task {task['id']}: '{task['title']}' "
        f"(horizon={task['horizon']}, is_today={task['is_today']}, status={task['status']}, "
        f"progress={task['progress']}%, priority={task['priority']}{due_str}{rev_str})"
    )


def _tool_sync_rtc_tasks(args: dict) -> str:
    """Pull work items from IBM RTC and upsert them into Tasks -> Current Tasks."""
    from ..telua_web_tasks import sync_rtc_work_items_to_tasks
    query = str((args or {}).get("query") or "").strip()
    project_area = str((args or {}).get("project_area") or "").strip()
    limit = max(1, min(int((args or {}).get("limit") or 25), 50))
    ok, res, err = sync_rtc_work_items_to_tasks(query=query, limit=limit, project_area=project_area)
    if not ok:
        return f"[ERROR] IBM RTC sync failed: {err}"
    return (
        f"[SUCCESS] IBM RTC synced into Current Tasks: fetched={res.get('total_fetched', 0)}, "
        f"created={res.get('created', 0)}, updated={res.get('updated', 0)}."
    )


def _tool_sync_trello_tasks(args: dict) -> str:
    """Pull open cards from Trello and upsert them into Tasks -> Current Tasks."""
    from ..telua_web_tasks import sync_trello_cards_to_tasks
    board_id = str((args or {}).get("board_id") or "").strip()
    list_id = str((args or {}).get("list_id") or "").strip()
    limit = max(1, min(int((args or {}).get("limit") or 25), 60))
    ok, res, err = sync_trello_cards_to_tasks(board_id=board_id, list_id=list_id, limit=limit)
    if not ok:
        return f"[ERROR] Trello sync failed: {err}"
    return (
        f"[SUCCESS] Trello synced into Current Tasks: fetched={res.get('total_fetched', 0)}, "
        f"created={res.get('created', 0)}, updated={res.get('updated', 0)}."
    )


def _tool_sync_gerrit_tasks(args: dict) -> str:
    """Pull open Gerrit CLs and upsert them into Tasks -> Review Tasks."""
    from ..telua_web_tasks import sync_gerrit_review_tasks
    query = str((args or {}).get("query") or "reviewer:self status:open").strip()
    limit = max(1, min(int((args or {}).get("limit") or 20), 50))
    ok, res, err = sync_gerrit_review_tasks(query=query, limit=limit)
    if not ok:
        return f"[ERROR] Gerrit sync failed: {err}"
    return (
        f"[SUCCESS] Gerrit synced into Review Tasks: fetched={res.get('total_fetched', 0)}, "
        f"created={res.get('created', 0)}, updated={res.get('updated', 0)}."
    )


def _tool_sync_all_tasks(args: dict) -> str:
    """Sync all enabled external task sources (IBM RTC, Trello, Gerrit) in one call."""
    from ..telua_web_tasks import sync_all_external_tasks
    sources = (args or {}).get("sources") if isinstance((args or {}).get("sources"), list) else None
    limit = max(1, min(int((args or {}).get("limit") or 25), 50))
    results = sync_all_external_tasks(sources=sources, limit=limit)
    lines = ["=== EXTERNAL TASKS SYNC RESULTS ==="]
    for src, info in results.items():
        if info.get("ok"):
            lines.append(
                f"- {src.upper()}: OK (fetched={info.get('total_fetched', 0)}, "
                f"+{info.get('created', 0)} new, {info.get('updated', 0)} updated)"
            )
        elif info.get("skipped"):
            lines.append(f"- {src.upper()}: SKIPPED ({info.get('reason', 'not configured')})")
        else:
            lines.append(f"- {src.upper()}: ERROR ({info.get('error', 'unknown')})")
    return "\n".join(lines)


def _tool_list_schedules(args: dict) -> str:
    """List all scheduled AI / sync jobs."""
    from ..telua_web_schedule import list_schedules as _list_schedules
    items = _list_schedules()
    if not items:
        return "=== AI SCHEDULES (0) ===\n(No schedules configured yet.)"
    lines = [f"=== AI SCHEDULES ({len(items)}) ==="]
    for s in items:
        state = "ON" if s.get("enabled") else "OFF"
        mode = s.get("mode", "daily")
        timing = f"every {s.get('interval_minutes', 60)}m" if mode == "interval" else f"{mode} @ {s.get('time_of_day', '08:30')}"
        action = s.get("action") or "ai_prompt"
        last = f" last={s['last_status']}({s['last_run_at']})" if s.get("last_run_at") else ""
        lines.append(
            f"- [{s['id']}] ({state} | {timing} | action={action}){last}: {s.get('name', '')} — {str(s.get('prompt', ''))[:100]}"
        )
    return "\n".join(lines)


def _tool_create_schedule(args: dict) -> str:
    """Create a recurring scheduled job (AI prompt or zero-token direct sync)."""
    from ..telua_web_schedule import create_schedule as _create_schedule
    item, err = _create_schedule(dict(args or {}))
    if err or not item:
        return f"[ERROR] {err}"
    mode = item.get("mode", "daily")
    timing = f"every {item.get('interval_minutes', 60)}m" if mode == "interval" else f"{mode} @ {item.get('time_of_day', '08:30')}"
    return (
        f"[SUCCESS] Created schedule {item['id']}: '{item['name']}' "
        f"(action={item.get('action', 'ai_prompt')}, timing={timing}, enabled={item.get('enabled')}, "
        f"notify_telegram={item.get('notify_telegram')})"
    )


def _tool_update_schedule(args: dict) -> str:
    """Update or enable/disable an existing scheduled job."""
    from ..telua_web_schedule import update_schedule as _update_schedule
    sid = str((args or {}).get("schedule_id") or (args or {}).get("id") or "").strip()
    item, err = _update_schedule(sid, dict(args or {}))
    if err or not item:
        return f"[ERROR] {err}"
    return (
        f"[SUCCESS] Updated schedule {item['id']}: '{item['name']}' "
        f"(action={item.get('action', 'ai_prompt')}, mode={item.get('mode')}, "
        f"time={item.get('time_of_day')}, interval={item.get('interval_minutes')}m, enabled={item.get('enabled')})"
    )


def _tool_delete_schedule(args: dict) -> str:
    """Delete a scheduled job by ID."""
    from ..telua_web_schedule import delete_schedule as _delete_schedule
    sid = str((args or {}).get("schedule_id") or (args or {}).get("id") or "").strip()
    ok, err = _delete_schedule(sid)
    if not ok:
        return f"[ERROR] {err}"
    return f"[SUCCESS] Deleted schedule {sid}."


def _tool_run_schedule_now(args: dict) -> str:
    """Trigger an existing scheduled job immediately in the background."""
    from ..telua_web_schedule import trigger_schedule_async
    sid = str((args or {}).get("schedule_id") or (args or {}).get("id") or "").strip()
    ok, msg = trigger_schedule_async(sid)
    if not ok:
        return f"[ERROR] {msg}"
    return f"[SUCCESS] Triggered schedule {sid} immediately ({msg})."


def _tool_update_task(args: dict) -> str:
    """Update an existing task's status, progress (0-100%), is_today pin, horizon, notes, or optional comment."""
    from ..telua_web_tasks import add_task_comment as _add_task_comment, update_task as _update_task
    tid = str(args.get("task_id") or args.get("id") or "").strip()
    task, err, _ = _update_task(tid, args)
    if err or not task:
        return f"[ERROR] {err}"
    cmt_text = str(args.get("comment") or "").strip()
    cmt_note = ""
    if cmt_text:
        c, _, c_err = _add_task_comment(tid, cmt_text, author="ai")
        if c and not c_err:
            cmt_note = f", added AI comment {c['id']}"
    return (
        f"[SUCCESS] Updated task {task['id']}: '{task['title']}' -> "
        f"status={task['status']}, progress={task['progress']}%, horizon={task['horizon']}, is_today={task['is_today']}{cmt_note}"
    )


def _tool_add_task_comment(args: dict) -> str:
    """Add a comment (tagged author='ai') to an existing task."""
    from ..telua_web_tasks import add_task_comment as _add_task_comment
    tid = str(args.get("task_id") or args.get("id") or "").strip()
    text = str(args.get("comment") or args.get("text") or "").strip()
    comment, task, err = _add_task_comment(tid, text, author="ai")
    if err or not comment:
        return f"[ERROR] {err}"
    return f"[SUCCESS] Added AI comment ({comment['id']}) to task {tid} ('{task['title'] if task else tid}')"

