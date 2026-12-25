#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
#
# telua_web_tasks.py — Task Manager blueprint & AI Agent task helpers
#
# Storage layout under ai_agent/data/task/ (git-ignored):
#   ai_agent/data/task/
#   ├── active.json           # Open tasks (today / sprint_2w / quarter_3m)
#   └── <YYYY>/
#       └── <YYYY-MM>.json    # Completed (done) tasks archived by completion month
#
# Manages personal engineering tasks across horizons:
#   - today      : Today's focus ("Hôm nay làm gì")
#   - sprint_2w  : Current 1-2 week sprint
#   - quarter_3m : 3-month roadmap / backlog
# ==============================================================================

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, jsonify, request

from .ai_config_paths import REPO_ROOT, overlay_file as _ai_overlay_file

tasks_bp = Blueprint("tasks", __name__)

TASKS_DATA_DIR = REPO_ROOT / "ai_agent" / "data" / "task"

_TASKS_LOCK = threading.Lock()
VALID_HORIZONS = ("today", "sprint_2w", "quarter_3m")
VALID_STATUSES = ("todo", "in_progress", "blocked", "done")
VALID_PRIORITIES = ("high", "medium", "low")
VALID_CATEGORIES = ("current", "review")
VALID_REVIEW_STATUSES = ("pending", "reviewing", "changes_requested", "approved", "merged")

_PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
_STATUS_RANK = {"in_progress": 0, "blocked": 1, "todo": 2, "done": 3}
_YEAR_RE = re.compile(r"^\d{4}$")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _tasks_root() -> Path:
    return TASKS_DATA_DIR


def _active_file() -> Path:
    return _tasks_root() / "active.json"


def _archive_file(ym: str) -> Path:
    year = ym[:4]
    return _tasks_root() / year / f"{ym}.json"


def _now_iso() -> str:
    from .ai_utils import now_iso
    return now_iso(utc=False)


def _current_ym() -> str:
    return datetime.now().strftime("%Y-%m")


def _task_ym(task: dict) -> str:
    for key in ("completed_at", "updated_at", "created_at"):
        val = str(task.get(key) or "").strip()
        if len(val) >= 7 and _MONTH_RE.match(val[:7]):
            return val[:7]
    return _current_ym()


def _read_json_list(path: Path) -> List[dict]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("tasks"), list):
            return data["tasks"]
        if isinstance(data, list):
            return data
    except Exception:
        return []
    return []


def _write_json_list(path: Path, tasks: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": _now_iso(),
        "tasks": tasks,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


def _migrate_legacy_unlocked() -> None:
    """One-time split of legacy single tasks.json into active.json + YYYY/YYYY-MM.json."""
    root = _tasks_root()
    candidates = [root / "tasks.json", _ai_overlay_file("tasks.json")]
    for legacy in candidates:
        if not legacy.is_file():
            continue
        items = _read_json_list(legacy)
        if items:
            active = _read_json_list(_active_file())
            active_ids = {t.get("id") for t in active}
            by_month: Dict[str, List[dict]] = {}
            for t in items:
                tid = t.get("id")
                if t.get("status") == "done":
                    ym = _task_ym(t)
                    if not t.get("completed_at"):
                        t["completed_at"] = t.get("updated_at") or t.get("created_at") or _now_iso()
                    by_month.setdefault(ym, []).append(t)
                elif tid not in active_ids:
                    active.append(t)
                    active_ids.add(tid)
            _write_json_list(_active_file(), active)
            for ym, m_tasks in by_month.items():
                af = _archive_file(ym)
                existing = _read_json_list(af)
                existing_ids = {x.get("id") for x in existing}
                for t in m_tasks:
                    if t.get("id") not in existing_ids:
                        existing.append(t)
                        existing_ids.add(t.get("id"))
                _write_json_list(af, existing)
        try:
            legacy.unlink()
        except OSError:
            pass


def _iter_archive_files_unlocked(year: str = "", month: str = "") -> List[Path]:
    """Return archive files matching optional year ('2026') or month ('2026-11'), newest first."""
    root = _tasks_root()
    if month and _MONTH_RE.match(month):
        p = _archive_file(month)
        return [p] if p.is_file() else []
    if not root.is_dir():
        return []
    files: List[Path] = []
    year_dirs = []
    if year and _YEAR_RE.match(year):
        yd = root / year
        if yd.is_dir():
            year_dirs = [yd]
    else:
        for entry in root.iterdir():
            if entry.is_dir() and _YEAR_RE.match(entry.name):
                year_dirs.append(entry)
    for yd in sorted(year_dirs, key=lambda d: d.name, reverse=True):
        for f in sorted(yd.glob("*.json"), key=lambda x: x.name, reverse=True):
            if _MONTH_RE.match(f.stem):
                files.append(f)
    return files


def list_available_periods() -> dict:
    """List available archive years & months (newest first, always including current period)."""
    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        files = _iter_archive_files_unlocked()
    cur_ym = _current_ym()
    cur_y = cur_ym[:4]
    years = {cur_y}
    months = {cur_ym}
    for f in files:
        if _MONTH_RE.match(f.stem):
            months.add(f.stem)
            years.add(f.stem[:4])
    return {
        "years": sorted(years, reverse=True),
        "months": sorted(months, reverse=True),
        "current_year": cur_y,
        "current_month": cur_ym,
    }


def _clamp_progress(val, default: int = 0) -> int:
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(0, min(100, n))


def _normalize_horizon(val: Optional[str], default: str = "sprint_2w") -> str:
    s = str(val or "").strip().lower()
    aliases = {
        "today": "today",
        "day": "today",
        "sprint": "sprint_2w",
        "sprint_2w": "sprint_2w",
        "week": "sprint_2w",
        "1w": "sprint_2w",
        "2w": "sprint_2w",
        "1-2w": "sprint_2w",
        "quarter": "quarter_3m",
        "quarter_3m": "quarter_3m",
        "3m": "quarter_3m",
        "roadmap": "quarter_3m",
    }
    return aliases.get(s, default if default in VALID_HORIZONS else "sprint_2w")


def _normalize_status(val: Optional[str], default: str = "todo") -> str:
    s = str(val or "").strip().lower().replace(" ", "_").replace("-", "_")
    if s in VALID_STATUSES:
        return s
    if s in ("wip", "doing", "active"):
        return "in_progress"
    if s in ("completed", "complete", "finished"):
        return "done"
    return default if default in VALID_STATUSES else "todo"


def _normalize_priority(val: Optional[str], default: str = "medium") -> str:
    s = str(val or "").strip().lower()
    if s in VALID_PRIORITIES:
        return s
    if s in ("p0", "p1", "urgent", "critical"):
        return "high"
    if s in ("p3", "minor"):
        return "low"
    return default if default in VALID_PRIORITIES else "medium"


def _normalize_category(val: Optional[str], default: str = "current") -> str:
    s = str(val or "").strip().lower()
    if s in ("review", "reviews", "gerrit", "code_review", "pr"):
        return "review"
    if s in ("current", "task", "tasks", "general"):
        return "current"
    return default if default in VALID_CATEGORIES else "current"


def _normalize_review_status(val: Optional[str], default: str = "pending") -> str:
    s = str(val or "").strip().lower().replace(" ", "_").replace("-", "_")
    if s in VALID_REVIEW_STATUSES:
        return s
    if s in ("in_review", "wip", "doing", "cr+1", "+1"):
        return "reviewing"
    if s in ("need_fix", "needs_work", "rejected", "cr_1", "cr_2", "_1", "_2"):
        return "changes_requested"
    if s in ("lgtm", "cr+2", "+2"):
        return "approved"
    if s in ("merged", "submitted", "done"):
        return "merged"
    return default if default in VALID_REVIEW_STATUSES else "pending"


def _map_gerrit_to_review_status(gerrit_status: str, cr: str) -> str:
    """Map live Gerrit CL status & Code-Review score (-2/-1/0/+1/+2/MERGED) to review_status."""
    st = str(gerrit_status or "").strip().upper()
    score = str(cr or "").strip()
    if st == "MERGED":
        return "merged"
    if score in ("-1", "-2"):
        return "changes_requested"
    if score == "+2":
        return "approved"
    if score == "+1":
        return "reviewing"
    return "pending"


def _sync_status_and_progress(task: dict, status_explicit: bool, progress_explicit: bool) -> None:
    """Keep status, progress, and completed_at consistent."""
    prog = _clamp_progress(task.get("progress", 0))
    status = _normalize_status(task.get("status", "todo"))

    if progress_explicit and not status_explicit:
        if prog >= 100:
            status = "done"
            prog = 100
        elif prog > 0 and status in ("todo", "done"):
            status = "in_progress"
        elif prog == 0 and status == "done":
            status = "todo"
    elif status_explicit and not progress_explicit:
        if status == "done":
            prog = 100
        elif status == "todo" and prog == 100:
            prog = 0
    else:
        if status == "done" and prog < 100:
            prog = 100
        elif prog >= 100 and status != "done":
            status = "done"

    task["status"] = status
    task["progress"] = prog
    if status == "done":
        if not task.get("completed_at"):
            task["completed_at"] = _now_iso()
    else:
        task["completed_at"] = ""


def _sort_tasks(tasks: List[dict]) -> List[dict]:
    return sorted(
        tasks,
        key=lambda t: (
            _STATUS_RANK.get(t.get("status", "todo"), 2),
            0 if t.get("is_today") else 1,
            _PRIORITY_RANK.get(t.get("priority", "medium"), 1),
            t.get("due_date") or "9999-99-99",
            t.get("created_at") or "",
        ),
    )


def compute_task_stats(tasks: List[dict]) -> dict:
    cur_tasks = [t for t in tasks if _normalize_category(t.get("category")) == "current"]
    rev_tasks = [t for t in tasks if _normalize_category(t.get("category")) == "review"]

    today_tasks = [t for t in cur_tasks if t.get("is_today") or t.get("horizon") == "today"]
    sprint_tasks = [t for t in cur_tasks if t.get("horizon") in ("today", "sprint_2w")]
    quarter_tasks = [t for t in cur_tasks if t.get("horizon") == "quarter_3m"]

    def _avg(lst: List[dict]) -> int:
        if not lst:
            return 0
        return int(round(sum(_clamp_progress(x.get("progress", 0)) for x in lst) / len(lst)))

    return {
        "total": len(cur_tasks),
        "today_count": len(today_tasks),
        "today_done": sum(1 for t in today_tasks if t.get("status") == "done"),
        "today_avg_progress": _avg(today_tasks),
        "sprint_count": len(sprint_tasks),
        "sprint_done": sum(1 for t in sprint_tasks if t.get("status") == "done"),
        "sprint_avg_progress": _avg(sprint_tasks),
        "quarter_count": len(quarter_tasks),
        "quarter_done": sum(1 for t in quarter_tasks if t.get("status") == "done"),
        "quarter_avg_progress": _avg(quarter_tasks),
        "in_progress_count": sum(1 for t in cur_tasks if t.get("status") == "in_progress"),
        "blocked_count": sum(1 for t in cur_tasks if t.get("status") == "blocked"),
        "review_total": len(rev_tasks),
        "review_open": sum(1 for t in rev_tasks if t.get("status") != "done"),
        "review_done": sum(1 for t in rev_tasks if t.get("status") == "done"),
    }


def _load_scope_tasks_unlocked(year: str = "", month: str = "", include_done: bool = True) -> Tuple[List[dict], List[dict]]:
    """Return (pool_for_filter, stats_pool).

    - Default (no year/month): active.json + current month's archive (fast daily view).
    - Month ('YYYY-MM') or Year ('YYYY'): matching archive files + active tasks matching that period.
    """
    _migrate_legacy_unlocked()
    active = _read_json_list(_active_file())
    cur_archive = _read_json_list(_archive_file(_current_ym()))
    stats_pool = active + cur_archive

    y = str(year or "").strip()
    m = str(month or "").strip()
    if m and _MONTH_RE.match(m):
        archived = _read_json_list(_archive_file(m))
        active_in_month = [
            t for t in active
            if str(t.get("created_at") or "").startswith(m)
            or str(t.get("due_date") or "").startswith(m)
        ]
        pool = active_in_month + (archived if include_done else [])
        return pool, active_in_month + archived

    if y and _YEAR_RE.match(y):
        archived = []
        for af in _iter_archive_files_unlocked(year=y):
            archived.extend(_read_json_list(af))
        active_in_year = [
            t for t in active
            if str(t.get("created_at") or "").startswith(y)
            or str(t.get("due_date") or "").startswith(y)
        ]
        pool = active_in_year + (archived if include_done else [])
        return pool, active_in_year + archived

    # Default current working set: active.json + current month completed tasks
    pool = active + (cur_archive if include_done else [])
    return pool, stats_pool


def list_tasks(
    horizon: str = "",
    status: str = "",
    today_only: bool = False,
    include_done: bool = True,
    year: str = "",
    month: str = "",
    category: str = "",
) -> Tuple[List[dict], dict]:
    with _TASKS_LOCK:
        pool, stats_pool = _load_scope_tasks_unlocked(year=year, month=month, include_done=include_done)
    stats = compute_task_stats(stats_pool)

    h = str(horizon or "").strip().lower()
    st = str(status or "").strip().lower()
    cat = str(category or "").strip().lower()
    filtered = []
    for t in pool:
        t_cat = _normalize_category(t.get("category"))
        if cat and cat != "all":
            if t_cat != _normalize_category(cat):
                continue
        if not include_done and t.get("status") == "done":
            continue
        if today_only and not (t.get("is_today") or t.get("horizon") == "today"):
            continue
        if h and h != "all" and t_cat != "review":
            if h == "current":
                if t.get("horizon") not in ("today", "sprint_2w") and not t.get("is_today"):
                    continue
            elif h == "today":
                if not (t.get("is_today") or t.get("horizon") == "today"):
                    continue
            else:
                norm_h = _normalize_horizon(h, default=h)
                if t.get("horizon") != norm_h:
                    continue
        if st and st != "all":
            if t.get("status") != _normalize_status(st, default=st):
                continue
        filtered.append(t)

    return _sort_tasks(filtered), stats


def create_task(payload: dict, created_by: str = "user") -> Tuple[Optional[dict], str, dict]:
    title = str(payload.get("title") or "").strip()
    if not title:
        return None, "Missing task 'title'.", {}

    category = _normalize_category(payload.get("category"), default="current")
    gerrit_change_id = str(payload.get("gerrit_change_id") or "").strip()[:80]
    if gerrit_change_id and not payload.get("category"):
        category = "review"

    horizon = _normalize_horizon(payload.get("horizon"), default="today" if category == "review" else "sprint_2w")
    is_today = bool(payload.get("is_today", False)) or (horizon == "today")
    status_explicit = "status" in payload and payload.get("status") is not None
    progress_explicit = "progress" in payload and payload.get("progress") is not None

    now = _now_iso()
    task = {
        "id": "tsk_" + uuid.uuid4().hex[:8],
        "category": category,
        "title": title[:240],
        "horizon": horizon,
        "is_today": is_today,
        "status": _normalize_status(payload.get("status"), default="todo"),
        "progress": _clamp_progress(payload.get("progress", 0)),
        "priority": _normalize_priority(payload.get("priority"), default="medium"),
        "due_date": str(payload.get("due_date") or "").strip()[:20],
        "project": str(payload.get("project") or "").strip()[:120],
        "notes": str(payload.get("notes") or "").strip()[:2000],
        "created_by": "ai" if created_by == "ai" else "user",
        "created_at": now,
        "updated_at": now,
        "completed_at": "",
        "comments": [],
    }
    if category == "review" or gerrit_change_id:
        task["gerrit_change_id"] = gerrit_change_id
        task["gerrit_url"] = str(payload.get("gerrit_url") or "").strip()[:300]
        task["gerrit_branch"] = str(payload.get("gerrit_branch") or "").strip()[:80]
        task["gerrit_cr"] = str(payload.get("gerrit_cr") or "").strip()[:16]
        task["gerrit_verified"] = str(payload.get("gerrit_verified") or "").strip()[:16]
        task["review_owner"] = str(payload.get("review_owner") or "").strip()[:80]
        task["review_status"] = _normalize_review_status(payload.get("review_status"), default="pending")
        task["review_doc_path"] = str(payload.get("review_doc_path") or "").strip()[:260]

    _sync_status_and_progress(task, status_explicit, progress_explicit)

    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        # Deduplicate active review tickets by gerrit_change_id
        if category == "review" and gerrit_change_id:
            active = _read_json_list(_active_file())
            for idx, existing in enumerate(active):
                if (
                    _normalize_category(existing.get("category")) == "review"
                    and str(existing.get("gerrit_change_id") or "").strip() == gerrit_change_id
                ):
                    merged = dict(existing)
                    merged["title"] = task["title"]
                    if task.get("project"):
                        merged["project"] = task["project"]
                    if task.get("gerrit_url"):
                        merged["gerrit_url"] = task["gerrit_url"]
                    if task.get("gerrit_branch"):
                        merged["gerrit_branch"] = task["gerrit_branch"]
                    if task.get("gerrit_cr"):
                        merged["gerrit_cr"] = task["gerrit_cr"]
                    if task.get("gerrit_verified"):
                        merged["gerrit_verified"] = task["gerrit_verified"]
                    if task.get("review_owner"):
                        merged["review_owner"] = task["review_owner"]
                    if task.get("review_doc_path"):
                        merged["review_doc_path"] = task["review_doc_path"]
                    if payload.get("review_status"):
                        merged["review_status"] = task["review_status"]
                    if payload.get("notes"):
                        merged["notes"] = task["notes"]
                    merged["updated_at"] = now
                    active[idx] = merged
                    _write_json_list(_active_file(), active)
                    _, stats_pool = _load_scope_tasks_unlocked()
                    return merged, "", compute_task_stats(stats_pool)

        if task["status"] == "done":
            af = _archive_file(_task_ym(task))
            archived = _read_json_list(af)
            archived.append(task)
            _write_json_list(af, archived)
        else:
            active = _read_json_list(_active_file())
            active.append(task)
            _write_json_list(_active_file(), active)
        _, stats_pool = _load_scope_tasks_unlocked()
        stats = compute_task_stats(stats_pool)
    return task, "", stats


def _find_task_location_unlocked(tid: str) -> Tuple[Optional[Path], List[dict], int]:
    """Locate a task in active.json or any YYYY/YYYY-MM.json archive."""
    af = _active_file()
    active = _read_json_list(af)
    for idx, t in enumerate(active):
        if t.get("id") == tid:
            return af, active, idx
    for path in _iter_archive_files_unlocked():
        items = _read_json_list(path)
        for idx, t in enumerate(items):
            if t.get("id") == tid:
                return path, items, idx
    return None, [], -1


def update_task(task_id: str, payload: dict) -> Tuple[Optional[dict], str, dict]:
    tid = str(task_id or "").strip()
    if not tid:
        return None, "Missing 'task_id'.", {}

    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        src_path, src_list, idx = _find_task_location_unlocked(tid)
        if src_path is None or idx < 0:
            return None, f"Task not found: {tid}", {}

        target = dict(src_list[idx])
        if "title" in payload and str(payload["title"]).strip():
            target["title"] = str(payload["title"]).strip()[:240]
        if "horizon" in payload and payload["horizon"] is not None:
            target["horizon"] = _normalize_horizon(payload["horizon"], default=target.get("horizon", "sprint_2w"))
            if target["horizon"] == "today" and "is_today" not in payload:
                target["is_today"] = True
        if "is_today" in payload and payload["is_today"] is not None:
            target["is_today"] = bool(payload["is_today"])
        if "priority" in payload and payload["priority"] is not None:
            target["priority"] = _normalize_priority(payload["priority"], default=target.get("priority", "medium"))
        if "due_date" in payload and payload["due_date"] is not None:
            target["due_date"] = str(payload["due_date"]).strip()[:20]
        if "project" in payload and payload["project"] is not None:
            target["project"] = str(payload["project"]).strip()[:120]
        if "notes" in payload and payload["notes"] is not None:
            target["notes"] = str(payload["notes"]).strip()[:2000]
        if "flow_slug" in payload and payload["flow_slug"] is not None:
            target["flow_slug"] = str(payload["flow_slug"]).strip()[:80]
        if "category" in payload and payload["category"] is not None:
            target["category"] = _normalize_category(payload["category"], default=target.get("category", "current"))
        if "gerrit_change_id" in payload and payload["gerrit_change_id"] is not None:
            target["gerrit_change_id"] = str(payload["gerrit_change_id"]).strip()[:80]
        if "gerrit_url" in payload and payload["gerrit_url"] is not None:
            target["gerrit_url"] = str(payload["gerrit_url"]).strip()[:300]
        if "gerrit_branch" in payload and payload["gerrit_branch"] is not None:
            target["gerrit_branch"] = str(payload["gerrit_branch"]).strip()[:80]
        if "gerrit_cr" in payload and payload["gerrit_cr"] is not None:
            target["gerrit_cr"] = str(payload["gerrit_cr"]).strip()[:16]
        if "gerrit_verified" in payload and payload["gerrit_verified"] is not None:
            target["gerrit_verified"] = str(payload["gerrit_verified"]).strip()[:16]
        if "review_owner" in payload and payload["review_owner"] is not None:
            target["review_owner"] = str(payload["review_owner"]).strip()[:80]
        if "review_status" in payload and payload["review_status"] is not None:
            target["review_status"] = _normalize_review_status(
                payload["review_status"], default=target.get("review_status", "pending")
            )
        if "review_doc_path" in payload and payload["review_doc_path"] is not None:
            target["review_doc_path"] = str(payload["review_doc_path"]).strip()[:260]

        status_explicit = "status" in payload and payload.get("status") is not None
        progress_explicit = "progress" in payload and payload.get("progress") is not None
        if status_explicit:
            target["status"] = _normalize_status(payload["status"], default=target.get("status", "todo"))
        if progress_explicit:
            target["progress"] = _clamp_progress(payload["progress"], default=target.get("progress", 0))
        if status_explicit or progress_explicit:
            _sync_status_and_progress(target, status_explicit, progress_explicit)

        target["updated_at"] = _now_iso()
        dst_path = _archive_file(_task_ym(target)) if target["status"] == "done" else _active_file()

        if dst_path == src_path:
            src_list[idx] = target
            _write_json_list(src_path, src_list)
        else:
            # Move seamlessly between active.json and YYYY/YYYY-MM.json
            src_list.pop(idx)
            _write_json_list(src_path, src_list)
            dst_list = _read_json_list(dst_path)
            dst_list.append(target)
            _write_json_list(dst_path, dst_list)

        _, stats_pool = _load_scope_tasks_unlocked()
        stats = compute_task_stats(stats_pool)
        return dict(target), "", stats


def delete_task(task_id: str) -> Tuple[bool, str, dict]:
    tid = str(task_id or "").strip()
    if not tid:
        return False, "Missing 'task_id'.", {}
    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        src_path, src_list, idx = _find_task_location_unlocked(tid)
        if src_path is None or idx < 0:
            return False, f"Task not found: {tid}", {}
        src_list.pop(idx)
        _write_json_list(src_path, src_list)
        _, stats_pool = _load_scope_tasks_unlocked()
        stats = compute_task_stats(stats_pool)
    return True, "", stats


def add_task_comment(task_id: str, text: str, author: str = "user") -> Tuple[Optional[dict], Optional[dict], str]:
    """Append a comment (tagged author='user' or 'ai') to a task in active.json or archive."""
    tid = str(task_id or "").strip()
    body = str(text or "").strip()
    if not tid:
        return None, None, "Missing 'task_id'."
    if not body:
        return None, None, "Missing comment 'text'."
    norm_author = "ai" if str(author or "").strip().lower() == "ai" else "user"

    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        src_path, src_list, idx = _find_task_location_unlocked(tid)
        if src_path is None or idx < 0:
            return None, None, f"Task not found: {tid}"
        target = dict(src_list[idx])
        comments = list(target.get("comments") or [])
        now = _now_iso()
        comment = {
            "id": "cmt_" + uuid.uuid4().hex[:8],
            "author": norm_author,
            "text": body[:2000],
            "created_at": now,
        }
        comments.append(comment)
        target["comments"] = comments
        target["updated_at"] = now
        src_list[idx] = target
        _write_json_list(src_path, src_list)
        return comment, dict(target), ""


def delete_task_comment(task_id: str, comment_id: str) -> Tuple[Optional[dict], str]:
    tid = str(task_id or "").strip()
    cid = str(comment_id or "").strip()
    if not tid or not cid:
        return None, "Missing 'task_id' or 'comment_id'."
    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        src_path, src_list, idx = _find_task_location_unlocked(tid)
        if src_path is None or idx < 0:
            return None, f"Task not found: {tid}"
        target = dict(src_list[idx])
        comments = list(target.get("comments") or [])
        new_comments = [c for c in comments if c.get("id") != cid]
        if len(new_comments) == len(comments):
            return None, f"Comment not found: {cid}"
        target["comments"] = new_comments
        target["updated_at"] = _now_iso()
        src_list[idx] = target
        _write_json_list(src_path, src_list)
        return dict(target), ""


def sync_gerrit_review_tasks(
    query: str = "reviewer:self status:open",
    limit: int = 20,
) -> Tuple[bool, dict, str]:
    """Pull open Gerrit CLs and upsert them into Review Tasks (deduplicated by gerrit_change_id)."""
    from .ai_gerrit import fetch_gerrit_changes

    q = str(query or "").strip() or "reviewer:self status:open"
    ok, changes, err = fetch_gerrit_changes(query=q, limit=limit)
    if not ok:
        return False, {}, err

    created_count = 0
    updated_count = 0
    now = _now_iso()

    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        active = _read_json_list(_active_file())
        by_cl = {}
        for idx, t in enumerate(active):
            if _normalize_category(t.get("category")) == "review":
                cid = str(t.get("gerrit_change_id") or "").strip()
                if cid:
                    by_cl[cid] = idx

        for ch in changes:
            num = str(ch.get("number") or ch.get("id") or "").strip()
            if not num:
                continue
            cr = str(ch.get("cr") or "").strip()
            verified = str(ch.get("verified") or "").strip()
            gerrit_st = str(ch.get("status") or "").strip().upper()
            rev_st = _map_gerrit_to_review_status(gerrit_st, cr)

            title = f"CL {num}: {ch.get('subject') or '(no subject)'}"[:240]
            ins = int(ch.get("insertions") or 0)
            dels = int(ch.get("deletions") or 0)
            summary_note = (
                f"Gerrit CL #{num} (+{ins}/-{dels}) · Branch: {ch.get('branch') or '-'} · "
                f"Status: {gerrit_st or 'NEW'} · Updated: {ch.get('updated') or '-'}"
            )

            if num in by_cl:
                idx = by_cl[num]
                existing = dict(active[idx])
                existing["title"] = title
                existing["project"] = str(ch.get("project") or existing.get("project") or "")[:120]
                existing["gerrit_url"] = str(ch.get("url") or existing.get("gerrit_url") or "")[:300]
                existing["gerrit_branch"] = str(ch.get("branch") or existing.get("gerrit_branch") or "")[:80]
                existing["gerrit_cr"] = cr
                existing["gerrit_verified"] = verified
                existing["gerrit_status"] = gerrit_st
                existing["review_owner"] = str(ch.get("owner") or existing.get("review_owner") or "")[:80]
                existing["review_status"] = rev_st
                if rev_st == "merged":
                    existing["status"] = "done"
                    existing["progress"] = 100
                    existing["completed_at"] = existing.get("completed_at") or now
                elif rev_st == "approved":
                    existing["status"] = "done"
                    existing["progress"] = 100
                    existing["completed_at"] = existing.get("completed_at") or now
                elif rev_st == "changes_requested" and existing.get("status") != "done":
                    existing["status"] = "blocked"
                elif rev_st == "reviewing" and existing.get("status") == "todo":
                    existing["status"] = "in_progress"
                if not existing.get("notes"):
                    existing["notes"] = summary_note
                existing["updated_at"] = now
                active[idx] = existing
                updated_count += 1
            else:
                init_status = "done" if rev_st in ("merged", "approved") else (
                    "blocked" if rev_st == "changes_requested" else (
                        "in_progress" if rev_st == "reviewing" else "todo"
                    )
                )
                new_task = {
                    "id": "tsk_" + uuid.uuid4().hex[:8],
                    "category": "review",
                    "title": title,
                    "horizon": "today",
                    "is_today": rev_st not in ("merged", "approved"),
                    "status": init_status,
                    "progress": 100 if init_status == "done" else (50 if init_status == "in_progress" else 0),
                    "priority": "high" if cr in ("-1", "-2") else "medium",
                    "due_date": "",
                    "project": str(ch.get("project") or "")[:120],
                    "notes": summary_note,
                    "gerrit_change_id": num,
                    "gerrit_url": str(ch.get("url") or "")[:300],
                    "gerrit_branch": str(ch.get("branch") or "")[:80],
                    "gerrit_cr": cr,
                    "gerrit_verified": verified,
                    "gerrit_status": gerrit_st,
                    "review_owner": str(ch.get("owner") or "")[:80],
                    "review_status": rev_st,
                    "review_doc_path": "",
                    "created_by": "ai",
                    "created_at": now,
                    "updated_at": now,
                    "completed_at": now if init_status == "done" else "",
                    "comments": [],
                }
                by_cl[num] = len(active)
                active.append(new_task)
                created_count += 1

        _write_json_list(_active_file(), active)
        _, stats_pool = _load_scope_tasks_unlocked()
        stats = compute_task_stats(stats_pool)

    return True, {
        "query": q,
        "total_fetched": len(changes),
        "created": created_count,
        "updated": updated_count,
        "stats": stats,
    }, ""


# ------------------------------------------------------------------------------
# REST API endpoints
# ------------------------------------------------------------------------------

@tasks_bp.get("/api/tasks")
def api_tasks_list():
    horizon = request.args.get("horizon", "current")
    status = request.args.get("status", "")
    category = request.args.get("category", "current").strip()
    year = request.args.get("year", "").strip()
    month = request.args.get("month", "").strip()
    today_only = request.args.get("today_only", "").lower() in ("1", "true", "yes")
    include_done = request.args.get("include_done", "1").lower() not in ("0", "false", "no")
    tasks, stats = list_tasks(
        horizon=horizon,
        status=status,
        today_only=today_only,
        include_done=include_done,
        year=year,
        month=month,
        category=category,
    )
    periods = list_available_periods()
    gerrit_connected = False
    try:
        from .ai_gerrit import get_ai_gerrit_public_config
        gcfg = get_ai_gerrit_public_config()
        gerrit_connected = bool(gcfg.get("enabled") and gcfg.get("base_url") and gcfg.get("has_password"))
    except Exception:
        gerrit_connected = False
    rtc_connected = False
    rtc_username = ""
    try:
        from .ai_rtc import get_ai_rtc_public_config
        rcfg = get_ai_rtc_public_config()
        rtc_connected = bool(rcfg.get("enabled") and rcfg.get("base_url") and rcfg.get("has_password"))
        rtc_username = str(rcfg.get("username") or "").strip()
    except Exception:
        rtc_connected = False
    trello_connected = False
    try:
        from .ai_trello import get_ai_trello_public_config
        tcfg = get_ai_trello_public_config()
        trello_connected = bool(
            tcfg.get("enabled")
            and tcfg.get("has_api_key")
            and tcfg.get("has_api_token")
            and (tcfg.get("board_id") or tcfg.get("list_id"))
        )
    except Exception:
        trello_connected = False
    resp = jsonify({
        "ok": True,
        "tasks": tasks,
        "stats": stats,
        "periods": periods,
        "gerrit_connected": gerrit_connected,
        "rtc_connected": rtc_connected,
        "rtc_username": rtc_username,
        "trello_connected": trello_connected,
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@tasks_bp.post("/api/tasks/sync-gerrit")
def api_tasks_sync_gerrit():
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "reviewer:self status:open").strip()
    limit = int(data.get("limit") or 20)
    ok, result, err = sync_gerrit_review_tasks(query=query, limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, **result, "periods": list_available_periods()})


def sync_rtc_work_items_to_tasks(
    query: str = "",
    limit: int = 20,
    project_area: str = "",
    only_my_items: Optional[bool] = None,
) -> Tuple[bool, dict, str]:
    """Pull IBM RTC Work Items and upsert them into Current Tasks (deduplicated by rtc_id)."""
    from .ai_rtc import fetch_rtc_work_items, get_ai_rtc_config

    rcfg = get_ai_rtc_config()
    rtc_user_lower = str(rcfg.get("username") or "").strip().lower()
    effective_only_mine = bool(only_my_items) if only_my_items is not None else bool(rcfg.get("only_my_items", True))

    override = {"only_my_items": bool(only_my_items)} if only_my_items is not None else None
    ok, items, err = fetch_rtc_work_items(
        query=query,
        limit=limit,
        project_area=project_area,
        override=override,
    )
    if not ok:
        return False, {}, err

    created_count = 0
    updated_count = 0
    now = _now_iso()

    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        active = _read_json_list(_active_file())
        by_rtc = {}
        for idx, t in enumerate(active):
            rid = str(t.get("rtc_id") or "").strip()
            if rid:
                by_rtc[rid] = idx

        for wi in items:
            wid = str(wi.get("id") or "").strip()
            if not wid:
                continue
            title = f"RTC #{wid}: {wi.get('title') or '(untitled)'}"[:240]
            prio_raw = str(wi.get("priority") or "").lower()
            prio = "high" if any(k in prio_raw for k in ("high", "critical", "blocker", "p1", "p0")) else (
                "low" if any(k in prio_raw for k in ("low", "minor", "p3")) else "medium"
            )
            st_raw = str(wi.get("status") or "").lower()
            st = "in_progress" if any(k in st_raw for k in ("progress", "started", "working", "active")) else (
                "blocked" if "block" in st_raw else "todo"
            )
            note_lines = [
                f"IBM RTC #{wid} ({wi.get('type') or 'WorkItem'} · {wi.get('status') or '-'})",
                f"Owner: {wi.get('owner') or '-'} · URL: {wi.get('url') or '-'}",
            ]
            if wi.get("description"):
                note_lines.append(wi["description"][:600])
            note_text = "\n".join(note_lines)[:2000]

            rtc_owner = str(wi.get("owner") or "").strip()
            rtc_is_mine = bool(
                effective_only_mine
                or (rtc_user_lower and rtc_owner and rtc_user_lower in rtc_owner.lower())
            )

            if wid in by_rtc:
                idx = by_rtc[wid]
                existing = dict(active[idx])
                existing["title"] = title
                existing["rtc_url"] = str(wi.get("url") or existing.get("rtc_url") or "")[:300]
                if rtc_owner:
                    existing["rtc_owner"] = rtc_owner[:120]
                existing["rtc_is_mine"] = rtc_is_mine
                if not existing.get("notes"):
                    existing["notes"] = note_text
                existing["updated_at"] = now
                active[idx] = existing
                updated_count += 1
            else:
                new_task = {
                    "id": "tsk_" + uuid.uuid4().hex[:8],
                    "category": "current",
                    "title": title,
                    "horizon": "sprint_2w",
                    "is_today": False,
                    "status": st,
                    "progress": 20 if st == "in_progress" else 0,
                    "priority": prio,
                    "due_date": "",
                    "project": str(wi.get("type") or "IBM-RTC")[:120],
                    "notes": note_text,
                    "rtc_id": wid,
                    "rtc_url": str(wi.get("url") or "")[:300],
                    "rtc_owner": rtc_owner[:120],
                    "rtc_is_mine": rtc_is_mine,
                    "created_by": "ai",
                    "created_at": now,
                    "updated_at": now,
                    "completed_at": "",
                    "comments": [],
                }
                by_rtc[wid] = len(active)
                active.append(new_task)
                created_count += 1

        _write_json_list(_active_file(), active)
        _, stats_pool = _load_scope_tasks_unlocked()
        stats = compute_task_stats(stats_pool)

    return True, {
        "total_fetched": len(items),
        "created": created_count,
        "updated": updated_count,
        "stats": stats,
    }, ""


@tasks_bp.post("/api/tasks/sync-rtc")
def api_tasks_sync_rtc():
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()
    project_area = str(data.get("project_area") or "").strip()
    limit = int(data.get("limit") or 20)
    only_my_items = data.get("only_my_items")
    if only_my_items is not None:
        only_my_items = bool(only_my_items)
    ok, result, err = sync_rtc_work_items_to_tasks(
        query=query,
        limit=limit,
        project_area=project_area,
        only_my_items=only_my_items,
    )
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, **result, "periods": list_available_periods()})


def sync_trello_cards_to_tasks(board_id: str = "", list_id: str = "", limit: int = 25) -> Tuple[bool, dict, str]:
    """Pull open Trello cards and upsert them into Current Tasks (deduplicated by trello_id)."""
    from .ai_trello import fetch_trello_cards

    ok, cards, err = fetch_trello_cards(board_id=board_id, list_id=list_id, limit=limit)
    if not ok:
        return False, {}, err

    created_count = 0
    updated_count = 0
    now = _now_iso()

    with _TASKS_LOCK:
        _migrate_legacy_unlocked()
        active = _read_json_list(_active_file())
        by_trello = {}
        for idx, t in enumerate(active):
            tid = str(t.get("trello_id") or "").strip()
            if tid:
                by_trello[tid] = idx

        for card in cards:
            cid = str(card.get("id") or "").strip()
            if not cid:
                continue
            title = str(card.get("title") or "(untitled card)")[:240]
            col_lower = str(card.get("list_name") or "").lower()
            if any(k in col_lower for k in ("doing", "progress", "active", "working")):
                st = "in_progress"
                prog = 30
            elif "block" in col_lower:
                st = "blocked"
                prog = 0
            else:
                st = "todo"
                prog = 0

            lbls_lower = " ".join(card.get("labels") or []).lower()
            prio = "high" if any(k in lbls_lower for k in ("high", "urgent", "red", "p0", "p1", "critical")) else (
                "low" if any(k in lbls_lower for k in ("low", "minor", "p3")) else "medium"
            )
            note_lines = [f"Trello ({card.get('list_name') or 'Board'}) · {card.get('url') or ''}"]
            if card.get("desc"):
                note_lines.append(card["desc"][:800])
            note_text = "\n".join(note_lines)[:2000]

            if cid in by_trello:
                idx = by_trello[cid]
                existing = dict(active[idx])
                existing["title"] = title
                if card.get("due"):
                    existing["due_date"] = card["due"]
                existing["trello_url"] = str(card.get("url") or existing.get("trello_url") or "")[:300]
                if not existing.get("notes"):
                    existing["notes"] = note_text
                existing["updated_at"] = now
                active[idx] = existing
                updated_count += 1
            else:
                new_task = {
                    "id": "tsk_" + uuid.uuid4().hex[:8],
                    "category": "current",
                    "title": title,
                    "horizon": "sprint_2w",
                    "is_today": False,
                    "status": st,
                    "progress": prog,
                    "priority": prio,
                    "due_date": str(card.get("due") or "")[:20],
                    "project": str(card.get("list_name") or "Trello")[:120],
                    "notes": note_text,
                    "trello_id": cid,
                    "trello_url": str(card.get("url") or "")[:300],
                    "created_by": "ai",
                    "created_at": now,
                    "updated_at": now,
                    "completed_at": "",
                    "comments": [],
                }
                by_trello[cid] = len(active)
                active.append(new_task)
                created_count += 1

        _write_json_list(_active_file(), active)
        _, stats_pool = _load_scope_tasks_unlocked()
        stats = compute_task_stats(stats_pool)

    return True, {
        "total_fetched": len(cards),
        "created": created_count,
        "updated": updated_count,
        "stats": stats,
    }, ""


@tasks_bp.post("/api/tasks/sync-trello")
def api_tasks_sync_trello():
    data = request.get_json(silent=True) or {}
    board_id = str(data.get("board_id") or "").strip()
    list_id = str(data.get("list_id") or "").strip()
    limit = int(data.get("limit") or 25)
    ok, result, err = sync_trello_cards_to_tasks(board_id=board_id, list_id=list_id, limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, **result, "periods": list_available_periods()})


def sync_all_external_tasks(sources: Optional[List[str]] = None, limit: int = 25) -> dict:
    """Sync all enabled external task sources (IBM RTC, Trello, Gerrit) in one call."""
    wanted = {str(s).strip().lower() for s in (sources or ["rtc", "trello", "gerrit"]) if str(s).strip()}
    results = {}

    if "rtc" in wanted:
        try:
            from .ai_rtc import get_ai_rtc_public_config
            rcfg = get_ai_rtc_public_config()
            if rcfg.get("enabled") and rcfg.get("base_url") and rcfg.get("has_password"):
                ok, res, err = sync_rtc_work_items_to_tasks(limit=limit)
                results["rtc"] = {"ok": ok, **res} if ok else {"ok": False, "error": err}
            else:
                results["rtc"] = {"ok": False, "skipped": True, "reason": "Not enabled/configured"}
        except Exception as exc:
            results["rtc"] = {"ok": False, "error": str(exc)}

    if "trello" in wanted:
        try:
            from .ai_trello import get_ai_trello_public_config
            tcfg = get_ai_trello_public_config()
            if tcfg.get("enabled") and tcfg.get("has_api_key") and tcfg.get("has_api_token") and (tcfg.get("board_id") or tcfg.get("list_id")):
                ok, res, err = sync_trello_cards_to_tasks(limit=limit)
                results["trello"] = {"ok": ok, **res} if ok else {"ok": False, "error": err}
            else:
                results["trello"] = {"ok": False, "skipped": True, "reason": "Not enabled/configured"}
        except Exception as exc:
            results["trello"] = {"ok": False, "error": str(exc)}

    if "gerrit" in wanted:
        try:
            from .ai_gerrit import get_ai_gerrit_public_config
            gcfg = get_ai_gerrit_public_config()
            if gcfg.get("enabled") and gcfg.get("base_url") and gcfg.get("has_password"):
                ok, res, err = sync_gerrit_review_tasks(limit=limit)
                results["gerrit"] = {"ok": ok, **res} if ok else {"ok": False, "error": err}
            else:
                results["gerrit"] = {"ok": False, "skipped": True, "reason": "Not enabled/configured"}
        except Exception as exc:
            results["gerrit"] = {"ok": False, "error": str(exc)}

    return results


@tasks_bp.post("/api/tasks/sync-all")
def api_tasks_sync_all():
    data = request.get_json(silent=True) or {}
    sources = data.get("sources") if isinstance(data.get("sources"), list) else None
    limit = int(data.get("limit") or 25)
    results = sync_all_external_tasks(sources=sources, limit=limit)
    return jsonify({"ok": True, "results": results, "periods": list_available_periods()})


@tasks_bp.post("/api/tasks")
def api_tasks_create():
    data = request.get_json(silent=True) or {}
    task, err, stats = create_task(data, created_by=str(data.get("created_by") or "user"))
    if err or task is None:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "task": task, "stats": stats, "periods": list_available_periods()}), 201


@tasks_bp.patch("/api/tasks/<task_id>")
def api_tasks_update(task_id: str):
    data = request.get_json(silent=True) or {}
    task, err, stats = update_task(task_id, data)
    if err or task is None:
        code = 404 if "not found" in err.lower() else 400
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "task": task, "stats": stats, "periods": list_available_periods()})


@tasks_bp.delete("/api/tasks/<task_id>")
def api_tasks_delete(task_id: str):
    ok, err, stats = delete_task(task_id)
    if not ok:
        return jsonify({"ok": False, "error": err}), 404
    return jsonify({"ok": True, "deleted": task_id, "stats": stats, "periods": list_available_periods()})


@tasks_bp.post("/api/tasks/<task_id>/comments")
def api_tasks_add_comment(task_id: str):
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or data.get("comment") or "").strip()
    author = str(data.get("author") or "user").strip().lower()
    comment, task, err = add_task_comment(task_id, text, author=author)
    if err or comment is None:
        code = 404 if "not found" in err.lower() else 400
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "comment": comment, "task": task}), 201


@tasks_bp.delete("/api/tasks/<task_id>/comments/<comment_id>")
def api_tasks_delete_comment(task_id: str, comment_id: str):
    task, err = delete_task_comment(task_id, comment_id)
    if err or task is None:
        return jsonify({"ok": False, "error": err}), 404
    return jsonify({"ok": True, "task": task})


_DEFAULT_DIGEST_FILTER: Dict[str, Any] = {
    "source": "all",
    "today_only": False,
    "unread_only": False,
    "senders": [],
    "groups": [],
    "keywords": [],
    "exclude_keywords": [],
    "limit": 20,
    "ai_instruction": (
        "Tóm tắt ngắn gọn theo nhóm chủ đề và người gửi. "
        "Ưu tiên các email/tin nhắn có yêu cầu hành động, bug, review code, hoặc deadline; "
        "bỏ qua thông báo tự động/quảng cáo không liên quan."
    ),
}


def _digest_filter_file() -> Path:
    return _ai_overlay_file("daily_digest_filter.json")


def _normalize_str_list(val: Any) -> List[str]:
    if isinstance(val, str):
        raw_items = re.split(r"[,;\n]+", val)
    elif isinstance(val, list):
        raw_items = [str(x or "") for x in val]
    else:
        return []
    out: List[str] = []
    seen = set()
    for item in raw_items:
        s = item.strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def get_digest_filter_config() -> Dict[str, Any]:
    with _TASKS_LOCK:
        cfg = dict(_DEFAULT_DIGEST_FILTER)
        p = _digest_filter_file()
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    src = str(loaded.get("source") or "all").strip().lower()
                    cfg["source"] = src if src in ("all", "email", "teams") else "all"
                    cfg["today_only"] = bool(loaded.get("today_only", False))
                    cfg["unread_only"] = bool(loaded.get("unread_only", False))
                    cfg["senders"] = _normalize_str_list(loaded.get("senders"))
                    cfg["groups"] = _normalize_str_list(loaded.get("groups"))
                    cfg["keywords"] = _normalize_str_list(loaded.get("keywords"))
                    cfg["exclude_keywords"] = _normalize_str_list(loaded.get("exclude_keywords"))
                    try:
                        cfg["limit"] = max(5, min(int(loaded.get("limit") or 20), 30))
                    except (TypeError, ValueError):
                        cfg["limit"] = 20
                    if isinstance(loaded.get("ai_instruction"), str):
                        cfg["ai_instruction"] = loaded["ai_instruction"].strip()
            except (OSError, ValueError):
                pass
        return cfg


def save_digest_filter_config(updates: dict) -> Dict[str, Any]:
    cfg = get_digest_filter_config()
    if isinstance(updates, dict):
        if "source" in updates:
            src = str(updates.get("source") or "all").strip().lower()
            cfg["source"] = src if src in ("all", "email", "teams") else "all"
        if "today_only" in updates:
            cfg["today_only"] = bool(updates.get("today_only"))
        if "unread_only" in updates:
            cfg["unread_only"] = bool(updates.get("unread_only"))
        if "senders" in updates:
            cfg["senders"] = _normalize_str_list(updates.get("senders"))
        if "groups" in updates:
            cfg["groups"] = _normalize_str_list(updates.get("groups"))
        if "keywords" in updates:
            cfg["keywords"] = _normalize_str_list(updates.get("keywords"))
        if "exclude_keywords" in updates:
            cfg["exclude_keywords"] = _normalize_str_list(updates.get("exclude_keywords"))
        if "limit" in updates:
            try:
                cfg["limit"] = max(5, min(int(updates.get("limit") or 20), 30))
            except (TypeError, ValueError):
                pass
        if "ai_instruction" in updates and updates["ai_instruction"] is not None:
            cfg["ai_instruction"] = str(updates["ai_instruction"]).strip()

    with _TASKS_LOCK:
        p = _digest_filter_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


@tasks_bp.get("/api/tasks/daily-digest/filter")
def api_tasks_digest_filter_get():
    resp = jsonify({"ok": True, "filter": get_digest_filter_config()})
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@tasks_bp.post("/api/tasks/daily-digest/filter")
def api_tasks_digest_filter_post():
    data = request.get_json(silent=True) or {}
    cfg = save_digest_filter_config(data)
    return jsonify({"ok": True, "filter": cfg})


@tasks_bp.get("/api/tasks/daily-digest")
def api_tasks_daily_digest():
    """Fetch recent Email (Outlook/Gmail) and MS Teams chats/messages for the Daily Digest sub-tab."""
    filter_cfg = get_digest_filter_config()
    try:
        limit = max(1, min(int(request.args.get("limit") or filter_cfg.get("limit") or 20), 30))
    except ValueError:
        limit = 20
    chat_id = str(request.args.get("chat_id") or "").strip()

    email_out: Dict[str, Any] = {
        "connected": False,
        "provider": "outlook",
        "items": [],
        "error": "",
    }
    try:
        from .ai_email import (
            fetch_gmail_messages,
            fetch_outlook_messages,
            get_ai_email_config,
        )
        ecfg = get_ai_email_config()
        active_prov = ecfg.get("active_provider") or "gmail"
        o_cfg = ecfg.get("outlook") or {}
        g_cfg = ecfg.get("gmail") or {}
        if active_prov == "outlook" or (o_cfg.get("enabled") and not g_cfg.get("enabled")):
            email_out["provider"] = "outlook"
            if o_cfg.get("enabled"):
                ok, msgs, err = fetch_outlook_messages(limit=limit)
                if ok:
                    email_out["connected"] = True
                    email_out["items"] = msgs
                else:
                    email_out["error"] = err or "Outlook fetch failed"
            else:
                email_out["error"] = "Outlook chưa bật trong AI Config → Email."
        else:
            email_out["provider"] = "gmail"
            if g_cfg.get("enabled"):
                ok, msgs, err = fetch_gmail_messages(limit=limit)
                if ok:
                    email_out["connected"] = True
                    email_out["items"] = msgs
                else:
                    email_out["error"] = err or "Gmail fetch failed"
            else:
                email_out["error"] = "Gmail chưa bật trong AI Config → Email."
    except Exception as exc:
        email_out["error"] = str(exc)

    teams_out: Dict[str, Any] = {
        "connected": False,
        "chats": [],
        "items": [],
        "error": "",
    }
    try:
        from .ai_teams import (
            fetch_teams_chats,
            fetch_teams_messages,
            get_ai_teams_config,
        )
        tcfg = get_ai_teams_config()
        if tcfg.get("enabled"):
            ok_c, chats, err_c = fetch_teams_chats(limit=limit)
            if ok_c:
                teams_out["connected"] = True
                teams_out["chats"] = chats
                if chat_id:
                    ok_m, msgs, err_m = fetch_teams_messages(chat_id=chat_id, limit=limit)
                    if ok_m:
                        topic_map = {c.get("chat_id"): c.get("topic") for c in chats}
                        for m in msgs:
                            m.setdefault("topic", topic_map.get(chat_id, ""))
                        teams_out["items"] = msgs
                    else:
                        teams_out["error"] = err_m
                else:
                    teams_out["items"] = [
                        {
                            "chat_id": c.get("chat_id", ""),
                            "from": c.get("last_sender") or c.get("topic") or "Unknown",
                            "topic": c.get("topic", ""),
                            "chat_type": c.get("chat_type", ""),
                            "date": c.get("last_date", ""),
                            "text": c.get("last_text", ""),
                        }
                        for c in chats
                    ]
            else:
                teams_out["error"] = err_c or "Teams fetch failed"
        else:
            teams_out["error"] = "MS Teams chưa bật trong AI Config → Notify."
    except Exception as exc:
        teams_out["error"] = str(exc)

    resp = jsonify({
        "ok": True,
        "email": email_out,
        "teams": teams_out,
        "filter": filter_cfg,
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp
