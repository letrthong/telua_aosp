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
# telua_web_flow.py — Spec-Kit++ (Spec-Driven Development) Backend for Tab Flow
#   - Storage: config/overlay/speckit/ (private, git-ignored)
#       * config.json              : Spec-Kit settings (upstream_url, auto_sync_days, ...)
#       * constitution.md          : Project-wide non-negotiable engineering rules
#       * upstream/                : Optional shallow clone of github/spec-kit (--depth 1)
#       * <feature-slug>/
#           - meta.json            : Feature metadata, stage states, spec_hash, export info
#           - spec.md              : Stage 02 — Functional specification & clarifications
#           - plan.md              : Stage 03 — Technical architecture & Mermaid diagrams
#           - tasks.md             : Stage 04 — Ordered executable checklist (- [ ] / - [x])
#           - verify.md            : Stage 06 — Build / Deploy / Unit Test logs & verdict
#   - Deterministic zero-token Markdown -> Sphinx .rst exporter (+ toctree auto-link)
#   - Real tel b / tel b -n / tel t runner with single-run lock & stop control
# ==============================================================================

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from flask import Blueprint, jsonify, request

flow_bp = Blueprint("flow", __name__)

_FLOW_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_ACTIVE_RUN_PROC: Optional[subprocess.Popen] = None
_ACTIVE_RUN_META: Dict[str, str] = {}
_ACTIVE_CONTEXT: Dict[str, str] = {"slug": "", "stage": "specify"}

VALID_ARTIFACTS = ("spec", "plan", "tasks", "verify")
VALID_STAGES = ("constitution", "specify", "plan", "tasks", "implement", "verify", "report")
VALID_STAGE_STATES = ("idle", "draft", "approved", "running", "done", "failed")

_DEFAULT_FLOW_CFG = {
    "upstream_url": "https://github.com/github/spec-kit.git",
    "auto_sync_days": 7,
    "last_synced_at": "",
    "auto_inject_to_ai": True,
    "docs_export_subdir": "specs",
}

_DEFAULT_CONSTITUTION = """# Project Engineering Constitution (Spec-Kit)

> Non-negotiable engineering principles enforced across all Specs, Plans, Tasks, and Implementations.

## 1. Architecture & Code Quality
- **Mandatory Telua Skills & Clean Code (VectorDB + MCP):** Before designing (`plan`) or writing code (`implement`), ALWAYS query VectorDB (`search_knowledge`, where `telua_skill` is indexed) and `get_telua_skill` to enforce Clean Code rules (max method/class line limits, modularity, naming, locking/thread-safety, error handling) and cite the applied rules.
- Follow existing module boundaries, AIDL/HAL contracts, and thread-safety/locking conventions.
- Always inspect surrounding class context (lifecycle, locks, error paths) before editing code.
- Prefer small, surgical, reviewable diffs over broad unrelated rewrites.

## 2. Spec-Driven Workflow Discipline
- Never jump straight into code before requirements and edge cases are documented in `spec.md`.
- Explicitly list open ambiguities under **Clarification Questions** rather than guessing.
- When requirements change mid-flight, update `spec.md` first, then re-align `plan.md` and `tasks.md`.

## 3. Unit Testing & Safety
- When writing or expanding Unit Tests, **never modify production source code** just to make tests pass.
- Verify code changes with real build (`tel b`) and unit tests (`tel t`) **only during Stage 06 (Build & Verify)** or when explicitly requested — NEVER run `tel b` / `tel t` during document stages (`constitution`, `specify`, `clarify`, `plan`, `tasks`).
- Never commit secrets, credentials, or internal host URLs into shared repository files.

## 4. Documentation & Traceability
- Keep Mermaid diagrams valid for Sphinx (`.. mermaid::`, quote labels containing `()` or `&`).
- Link every feature/fix back to its source ticket (IBM RTC / Gerrit CL / Task ID).
"""


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _speckit_dir() -> Path:
    d = _repo_root() / "config" / "overlay" / "speckit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha1_short(text: str) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8", errors="replace")).hexdigest()[:12]


def _slugify(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or "").strip().lower()).strip("_-")
    if not s:
        s = "feature_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    return s[:64]


def _safe_feature_dir(slug: str) -> Tuple[Optional[Path], str]:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", str(slug or "").strip())
    if not clean or clean in ("upstream", "templates", ".", ".."):
        return None, "Invalid feature slug."
    base = _speckit_dir().resolve()
    target = (base / clean).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None, "Invalid feature path."
    return target, ""


# ------------------------------------------------------------------------------
# Config & Constitution
# ------------------------------------------------------------------------------

def get_flow_config() -> dict:
    with _FLOW_LOCK:
        cfg = dict(_DEFAULT_FLOW_CFG)
        p = _speckit_dir() / "config.json"
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception:
                pass
        upstream_dir = _speckit_dir() / "upstream"
        cfg["upstream_cloned"] = (upstream_dir / ".git").exists() or upstream_dir.is_dir()
        return cfg


def save_flow_config(updates: dict) -> dict:
    if not isinstance(updates, dict):
        return get_flow_config()
    with _FLOW_LOCK:
        cfg = dict(_DEFAULT_FLOW_CFG)
        p = _speckit_dir() / "config.json"
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception:
                pass
        if "upstream_url" in updates and str(updates["upstream_url"] or "").strip():
            cfg["upstream_url"] = str(updates["upstream_url"]).strip()
        if "auto_sync_days" in updates:
            try:
                cfg["auto_sync_days"] = max(0, min(int(updates["auto_sync_days"]), 365))
            except (TypeError, ValueError):
                pass
        if "auto_inject_to_ai" in updates:
            cfg["auto_inject_to_ai"] = bool(updates["auto_inject_to_ai"])
        if "docs_export_subdir" in updates:
            sub = re.sub(r"[^a-zA-Z0-9/_-]", "", str(updates["docs_export_subdir"] or "").strip()).strip("/")
            cfg["docs_export_subdir"] = sub or "specs"
        if "last_synced_at" in updates:
            cfg["last_synced_at"] = str(updates["last_synced_at"] or "")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return cfg


def get_constitution() -> str:
    with _FLOW_LOCK:
        p = _speckit_dir() / "constitution.md"
        if not p.is_file():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(_DEFAULT_CONSTITUTION, encoding="utf-8")
            return _DEFAULT_CONSTITUTION
        return p.read_text(encoding="utf-8", errors="replace")


_ARTIFACT_FOOTER_RE = re.compile(
    r"\n*---\n\*Last updated:\s*\d{2}:\d{2}\s+\d{2}/\d{2}/\d{4}\*\s*$"
)


def _stamp_artifact_footer(content: str) -> str:
    """Append or refresh a clean `*Last updated: HH:MM dd/mm/yyyy*` footer at the end of a Flow artifact."""
    txt = str(content or "")
    if not txt.strip():
        return txt
    body = _ARTIFACT_FOOTER_RE.sub("", txt).rstrip()
    ts = datetime.now().strftime("%H:%M %d/%m/%Y")
    return f"{body}\n\n---\n*Last updated: {ts}*\n"


def save_constitution(content: str) -> str:
    with _FLOW_LOCK:
        p = _speckit_dir() / "constitution.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        txt = _stamp_artifact_footer(str(content or ""))
        p.write_text(txt, encoding="utf-8")
        return txt


def sync_upstream_speckit() -> Tuple[bool, dict, str]:
    """Shallow-clone or fast-forward pull github/spec-kit into config/overlay/speckit/upstream/."""
    cfg = get_flow_config()
    url = str(cfg.get("upstream_url") or _DEFAULT_FLOW_CFG["upstream_url"]).strip()
    if not url.startswith(("https://", "http://", "git@")):
        return False, {}, "Invalid upstream_url (expected https:// or git@ URL)."

    upstream = _speckit_dir() / "upstream"
    try:
        if (upstream / ".git").exists():
            proc = subprocess.run(
                ["git", "-C", str(upstream), "pull", "--ff-only", "--depth", "1"],
                capture_output=True,
                text=True,
                timeout=45,
            )
            action = "pull"
        else:
            if upstream.exists():
                shutil.rmtree(upstream, ignore_errors=True)
            proc = subprocess.run(
                ["git", "clone", "--depth", "1", url, str(upstream)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            action = "clone"
    except FileNotFoundError:
        return False, {}, "git binary not found in PATH."
    except subprocess.TimeoutExpired:
        return False, {}, "Timed out syncing upstream Spec-Kit repository (check network/proxy)."
    except Exception as exc:
        return False, {}, str(exc)

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "git command failed").strip()[:400]
        return False, {}, f"Spec-Kit upstream {action} failed: {err}"

    # List discovered template files
    tpls = []
    for p in sorted(upstream.rglob("*.md")):
        if ".git" in p.parts:
            continue
        rel = p.relative_to(upstream).as_posix()
        if "template" in rel.lower() or "memory" in rel.lower():
            tpls.append(rel)
    now = _now_iso()
    save_flow_config({"last_synced_at": now})
    return True, {
        "action": action,
        "synced_at": now,
        "templates_count": len(tpls),
        "templates": tpls[:20],
    }, ""


# ------------------------------------------------------------------------------
# Feature Workspaces CRUD
# ------------------------------------------------------------------------------

def _sync_feature_progress_to_task(meta: dict, link_only: bool = False) -> None:
    """Opt-in 2-way sync: if a feature is linked to a Current Task (`task_id`), update its flow_slug, progress & status."""
    tid = str((meta or {}).get("task_id") or "").strip()
    slug = str((meta or {}).get("slug") or "").strip()
    if not tid or not slug:
        return
    try:
        from .telua_web_tasks import update_task
        patch = {"flow_slug": slug}
        if not link_only:
            states = meta.get("stage_states") or {}
            total = int(meta.get("tasks_total") or 0)
            done = int(meta.get("tasks_done") or 0)
            if states.get("report") == "done" or states.get("verify") == "done":
                patch["progress"] = 100
                patch["status"] = "done"
            elif total > 0:
                pct = max(0, min(100, int(round((done * 100.0) / total))))
                patch["progress"] = pct
                if pct >= 100:
                    patch["status"] = "done"
                elif pct > 0:
                    patch["status"] = "in_progress"
        update_task(tid, patch)
    except Exception:
        pass


def open_or_create_feature_for_task(task_id: str) -> Tuple[Optional[dict], bool, str]:
    """Find existing Spec-Kit feature linked to `task_id`, or create & link a new one."""
    tid = str(task_id or "").strip()
    if not tid:
        return None, False, "Missing task_id."
    feats, _, _ = list_features()
    for m in feats:
        if str(m.get("task_id") or "").strip() == tid:
            feat, err = get_feature(m["slug"])
            if feat:
                _sync_feature_progress_to_task(feat["meta"], link_only=True)
                return feat, False, ""
    feat, err = create_feature({"source_type": "task", "task_id": tid})
    if err or not feat:
        return None, False, err
    return feat, True, ""


def _read_feature_unlocked(fdir: Path) -> Optional[dict]:
    meta_file = fdir / "meta.json"
    if not meta_file.is_file():
        return None
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return None
    except Exception:
        return None

    artifacts = {}
    for art in VALID_ARTIFACTS:
        p = fdir / f"{art}.md"
        artifacts[art] = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""

    spec_hash = _sha1_short(artifacts["spec"])
    plan_spec_hash = str(meta.get("plan_spec_hash") or "")
    tasks_spec_hash = str(meta.get("tasks_spec_hash") or "")

    outdated = {
        "plan": bool(artifacts["plan"].strip() and plan_spec_hash and plan_spec_hash != spec_hash),
        "tasks": bool(artifacts["tasks"].strip() and tasks_spec_hash and tasks_spec_hash != spec_hash),
    }

    # Count checklist progress in tasks.md
    done_cnt = len(re.findall(r"^\s*[-*]\s+\[[xX]\]", artifacts["tasks"], flags=re.MULTILINE))
    todo_cnt = len(re.findall(r"^\s*[-*]\s+\[ \]", artifacts["tasks"], flags=re.MULTILINE))
    total_cnt = done_cnt + todo_cnt

    # Check if exported .rst is out of sync with latest artifact edit
    exported_at = str(meta.get("exported_rst_at") or "")
    updated_at = str(meta.get("updated_at") or "")
    rst_out_of_sync = bool(exported_at and updated_at and updated_at > exported_at)

    meta["slug"] = fdir.name
    meta["pinned"] = bool(meta.get("pinned", False))
    meta["archived"] = bool(meta.get("archived", False))
    meta["spec_hash"] = spec_hash
    meta["outdated"] = outdated
    meta["tasks_done"] = done_cnt
    meta["tasks_total"] = total_cnt
    meta["rst_out_of_sync"] = rst_out_of_sync
    return {"meta": meta, "artifacts": artifacts}


def list_features(
    query: str = "",
    status_filter: str = "",
    project_filter: str = "",
) -> Tuple[List[dict], dict, List[str]]:
    """List Spec-Kit features with optional full-text search (title/RTC/CL/spec/plan/tasks), status & project filters."""
    q = str(query or "").strip().lower()
    st_f = str(status_filter or "").strip().lower()
    proj_f = str(project_filter or "").strip().lower()

    counts = {"total": 0, "active": 0, "pinned": 0, "outdated": 0, "failed": 0, "done": 0, "archived": 0}
    projects_set = set()
    matched: List[dict] = []

    with _FLOW_LOCK:
        base = _speckit_dir()
        for p in sorted(base.iterdir()):
            if not p.is_dir() or p.name in ("upstream", "templates"):
                continue
            data = _read_feature_unlocked(p)
            if not data:
                continue
            m = data["meta"]
            arts = data["artifacts"]
            states = m.get("stage_states") or {}
            is_arch = bool(m.get("archived"))
            is_pin = bool(m.get("pinned"))
            is_out = bool((m.get("outdated") or {}).get("plan") or (m.get("outdated") or {}).get("tasks"))
            is_fail = states.get("verify") == "failed"
            is_done = states.get("report") == "done" or states.get("verify") == "done"

            counts["total"] += 1
            if is_arch:
                counts["archived"] += 1
            else:
                counts["active"] += 1
                if is_pin:
                    counts["pinned"] += 1
                if is_out:
                    counts["outdated"] += 1
                if is_fail:
                    counts["failed"] += 1
                if is_done:
                    counts["done"] += 1
            if m.get("project"):
                projects_set.add(str(m["project"]))

            # Apply filters
            if st_f == "active" and is_arch:
                continue
            if st_f == "archived" and not is_arch:
                continue
            if st_f == "pinned" and (is_arch or not is_pin):
                continue
            if st_f == "outdated" and (is_arch or not is_out):
                continue
            if st_f == "failed" and (is_arch or not is_fail):
                continue
            if st_f == "done" and (is_arch or not is_done):
                continue
            if proj_f and str(m.get("project") or "").lower() != proj_f:
                continue

            if q:
                meta_hay = " ".join([
                    str(m.get("slug") or ""),
                    str(m.get("title") or ""),
                    str(m.get("rtc_id") or ""),
                    str(m.get("gerrit_cl") or ""),
                    str(m.get("project") or ""),
                    str(m.get("aosp_version") or ""),
                ]).lower()
                if q not in meta_hay:
                    body_hay = f"{arts.get('spec', '')}\n{arts.get('plan', '')}\n{arts.get('tasks', '')}".lower()
                    if q not in body_hay:
                        continue

            matched.append(m)

    # Sort: non-archived first, then pinned first, then most recently updated
    matched.sort(
        key=lambda x: (
            1 if x.get("archived") else 0,
            0 if x.get("pinned") else 1,
            str(x.get("updated_at") or ""),
        ),
        reverse=False,
    )
    # Within same (archived, pinned) bucket, sort updated_at descending
    matched.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    matched.sort(key=lambda x: (1 if x.get("archived") else 0, 0 if x.get("pinned") else 1))
    return matched, counts, sorted(projects_set)


def update_feature_meta_flags(slug: str, pinned: Optional[bool] = None, archived: Optional[bool] = None) -> Tuple[Optional[dict], str]:
    fdir, err = _safe_feature_dir(slug)
    if err or fdir is None:
        return None, err
    with _FLOW_LOCK:
        mf = fdir / "meta.json"
        if not mf.is_file():
            return None, f"Feature '{slug}' not found."
        meta = json.loads(mf.read_text(encoding="utf-8"))
        if pinned is not None:
            meta["pinned"] = bool(pinned)
        if archived is not None:
            meta["archived"] = bool(archived)
            if meta["archived"]:
                meta["pinned"] = False
        meta["updated_at"] = _now_iso()
        mf.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return _read_feature_unlocked(fdir), ""


def get_feature(slug: str) -> Tuple[Optional[dict], str]:
    fdir, err = _safe_feature_dir(slug)
    if err or fdir is None:
        return None, err
    with _FLOW_LOCK:
        data = _read_feature_unlocked(fdir)
        if not data:
            return None, f"Feature '{slug}' not found."
        return data, ""


def create_feature(payload: dict) -> Tuple[Optional[dict], str]:
    source_type = str(payload.get("source_type") or "custom").strip().lower()
    title = str(payload.get("title") or "").strip()
    brief = str(payload.get("brief") or "").strip()
    rtc_id = re.sub(r"[^0-9]", "", str(payload.get("rtc_id") or "").strip())
    gerrit_cl = re.sub(r"[^0-9]", "", str(payload.get("gerrit_cl") or "").strip())
    task_id = str(payload.get("task_id") or "").strip()
    project = str(payload.get("project") or "").strip()
    aosp_version = str(payload.get("aosp_version") or "").strip()
    source_url = ""
    extra_context = ""

    # Auto-ingest from IBM RTC
    if source_type == "rtc" and rtc_id:
        try:
            from .ai_rtc import fetch_rtc_work_item_detail, fetch_rtc_work_item_comments
            ok, item, err = fetch_rtc_work_item_detail(rtc_id)
            if ok and item:
                title = title or f"RTC {rtc_id}: {item.get('title') or '(untitled)'}"
                source_url = str(item.get("url") or "")
                desc = str(item.get("description") or "").strip()
                meta_lines = [
                    f"- **IBM RTC Work Item**: `RTC {rtc_id}`" + (f" ({source_url})" if source_url else ""),
                    f"- **Type / Status / Priority**: {item.get('type') or '-'} | {item.get('status') or '-'} | {item.get('priority') or '-'}",
                    f"- **Owner**: {item.get('owner') or '-'}",
                ]
                extra_context = "\n".join(meta_lines)
                if desc:
                    brief = f"{brief}\n\n{desc}".strip() if brief else desc
                c_ok, comments, _ = fetch_rtc_work_item_comments(rtc_id, limit=8)
                if c_ok and comments:
                    cmt_lines = ["\n### Recent IBM RTC Comments"]
                    for c in comments:
                        cmt_lines.append(f"- **[{c.get('created') or '-'}] {c.get('author') or 'user'}**: {c.get('text') or ''}")
                    extra_context += "\n" + "\n".join(cmt_lines)
            elif not title:
                title = f"RTC {rtc_id}"
                if err:
                    extra_context = f"- **RTC Fetch Note**: {err}"
        except Exception as exc:
            if not title:
                title = f"RTC {rtc_id}"
            extra_context = f"- **RTC Fetch Note**: {exc}"

    # Auto-ingest from Gerrit CL
    elif source_type == "gerrit" and gerrit_cl:
        try:
            from .ai_gerrit import fetch_gerrit_change_detail
            ok, d, err = fetch_gerrit_change_detail(gerrit_cl)
            if ok and d:
                title = title or f"CL {gerrit_cl}: {d.get('subject') or '(no subject)'}"
                project = project or str(d.get("project") or "")
                cmsg = str(d.get("commit_message") or "").strip()
                rtc_list = d.get("rtc_ids") or []
                if rtc_list and not rtc_id:
                    rtc_id = str(rtc_list[0])
                extra_context = (
                    f"- **Gerrit CL**: `CL #{gerrit_cl}` (Branch: `{d.get('branch') or '-'}` · Owner: `{d.get('owner') or '-'}`)\n"
                    f"- **Changed Files**: {', '.join((d.get('files') or [])[:15]) or '(none)'}"
                )
                if cmsg:
                    brief = f"{brief}\n\n{cmsg}".strip() if brief else cmsg
            elif not title:
                title = f"CL {gerrit_cl}"
        except Exception:
            if not title:
                title = f"CL {gerrit_cl}"

    # Auto-ingest from existing Telua Task
    elif source_type == "task" and task_id:
        try:
            from .telua_web_tasks import list_tasks
            tasks, _ = list_tasks(horizon="all", include_done=True)
            matched = next((t for t in tasks if t.get("id") == task_id), None)
            if matched:
                title = title or str(matched.get("title") or task_id)
                project = project or str(matched.get("project") or "")
                rtc_id = rtc_id or str(matched.get("rtc_id") or "")
                gerrit_cl = gerrit_cl or str(matched.get("gerrit_change_id") or "")
                source_url = str(matched.get("rtc_url") or matched.get("gerrit_url") or "")
                notes = str(matched.get("notes") or "").strip()
                if notes:
                    brief = f"{brief}\n\n{notes}".strip() if brief else notes
        except Exception:
            pass

    if not title:
        return None, "Feature title is required."

    base_slug = _slugify(
        (f"rtc_{rtc_id}_" if rtc_id else (f"cl_{gerrit_cl}_" if gerrit_cl else "")) + title[:40]
    )
    with _FLOW_LOCK:
        base = _speckit_dir()
        slug = base_slug
        suffix = 2
        while (base / slug).exists():
            slug = f"{base_slug[:56]}_{suffix}"
            suffix += 1
        fdir = base / slug
        fdir.mkdir(parents=True, exist_ok=True)

        now = _now_iso()
        spec_lines = [
            f"# Spec: {title}",
            "",
            "## Source Metadata",
            f"- **Feature Slug**: `{slug}`",
            f"- **Source Type**: `{source_type}`",
            f"- **Project / Target**: `{project or 'default'}` / `{aosp_version or 'default'}`",
        ]
        if extra_context:
            spec_lines.append(extra_context)
        spec_lines.extend([
            "",
            "## Problem Statement & Requirement (What & Why)",
            brief or "_(Describe the user requirement, bug symptoms, or expected behavior here, then click **Generate Spec with AI**.)_",
            "",
            "## Acceptance Criteria",
            "- [ ] AC-1: _(To be defined / generated from requirement)_",
            "",
            "## Edge Cases & Constraints",
            "- _(List boundary conditions, concurrency/lifecycle constraints, backward compatibility)_",
            "",
            "## Clarification Questions (Open Ambiguities)",
            "- _(None yet — click **Clarify** to ask AI Agent to surface ambiguities before planning)_",
            "",
        ])
        spec_text = _stamp_artifact_footer("\n".join(spec_lines))
        (fdir / "spec.md").write_text(spec_text, encoding="utf-8")
        (fdir / "plan.md").write_text("", encoding="utf-8")
        (fdir / "tasks.md").write_text("", encoding="utf-8")
        (fdir / "verify.md").write_text("", encoding="utf-8")

        meta = {
            "slug": slug,
            "title": title[:200],
            "source_type": source_type,
            "rtc_id": rtc_id,
            "gerrit_cl": gerrit_cl,
            "task_id": task_id,
            "source_url": source_url,
            "project": project[:80],
            "aosp_version": aosp_version[:40],
            "stage_states": {
                "constitution": "approved",
                "specify": "draft",
                "plan": "idle",
                "tasks": "idle",
                "implement": "idle",
                "verify": "idle",
                "report": "idle",
            },
            "plan_spec_hash": "",
            "tasks_spec_hash": "",
            "retry_count": 0,
            "exported_rst_path": "",
            "exported_rst_at": "",
            "created_at": now,
            "updated_at": now,
        }
        (fdir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _ACTIVE_CONTEXT["slug"] = slug
        _ACTIVE_CONTEXT["stage"] = "specify"
        created = _read_feature_unlocked(fdir)
    if created and created.get("meta"):
        _sync_feature_progress_to_task(created["meta"], link_only=True)
    return created, ""


def save_feature_artifact(
    slug: str,
    artifact: str,
    content: Optional[str] = None,
    stage_state: Optional[str] = None,
    stage_name: Optional[str] = None,
) -> Tuple[Optional[dict], str]:
    fdir, err = _safe_feature_dir(slug)
    if err or fdir is None:
        return None, err
    art = str(artifact or "").strip().lower()
    if art and art not in VALID_ARTIFACTS:
        return None, f"Invalid artifact '{art}' (expected one of {', '.join(VALID_ARTIFACTS)})."

    with _FLOW_LOCK:
        meta_file = fdir / "meta.json"
        if not meta_file.is_file():
            return None, f"Feature '{slug}' not found."
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        now = _now_iso()

        if art and content is not None:
            stamped = _stamp_artifact_footer(str(content))
            (fdir / f"{art}.md").write_text(stamped, encoding="utf-8")

        spec_text = (fdir / "spec.md").read_text(encoding="utf-8", errors="replace") if (fdir / "spec.md").is_file() else ""
        spec_hash = _sha1_short(spec_text)

        if art == "plan" and content is not None and str(content).strip():
            meta["plan_spec_hash"] = spec_hash
        if art == "tasks" and content is not None and str(content).strip():
            meta["tasks_spec_hash"] = spec_hash

        # Map artifact -> stage key
        art_to_stage = {"spec": "specify", "plan": "plan", "tasks": "tasks", "verify": "verify"}
        st_key = stage_name if stage_name in VALID_STAGES else art_to_stage.get(art, "")
        if st_key:
            states = meta.setdefault("stage_states", {})
            if stage_state in VALID_STAGE_STATES:
                states[st_key] = stage_state
                if stage_state in ("approved", "done"):
                    lr = meta.get("last_reject") or {}
                    if lr.get("to_stage") == st_key:
                        meta["last_reject"] = None
            elif content is not None and str(content).strip() and states.get(st_key) in (None, "", "idle"):
                states[st_key] = "draft"

        meta["updated_at"] = now
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        updated = _read_feature_unlocked(fdir)
    if updated and updated.get("meta") and (art in ("tasks", "verify") or stage_state in ("done", "approved")):
        _sync_feature_progress_to_task(updated["meta"], link_only=False)
    return updated, ""


def reject_feature_stage(slug: str, stage_name: str, reason: str = "") -> Tuple[Optional[dict], str, str]:
    """Reject a stage and roll back to the previous stage (marking previous stage as 'draft' for revision)."""
    st = str(stage_name or "").strip().lower()
    if st not in VALID_STAGES:
        return None, "", f"Invalid stage '{stage_name}'."
    idx = VALID_STAGES.index(st)
    if idx <= 0:
        return None, "", "Step 01 (Constitution) has no previous stage to return to."
    prev_stage = VALID_STAGES[idx - 1]
    clean_reason = str(reason or "").strip()[:500]
    fdir, err = _safe_feature_dir(slug)
    if err or fdir is None:
        return None, "", err
    with _FLOW_LOCK:
        meta_file = fdir / "meta.json"
        if not meta_file.is_file():
            return None, "", f"Feature '{slug}' not found."
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        states = meta.setdefault("stage_states", {})
        # Re-open previous stage as draft so it must be revised & re-approved
        states[prev_stage] = "draft"
        # Reset current & downstream stages so forward gate enforces re-approval
        stage_to_art = {"specify": "spec", "plan": "plan", "tasks": "tasks", "verify": "verify"}
        for s_key in VALID_STAGES[idx:]:
            art_name = stage_to_art.get(s_key)
            has_content = bool(art_name and (fdir / f"{art_name}.md").is_file() and (fdir / f"{art_name}.md").read_text(encoding="utf-8", errors="replace").strip())
            states[s_key] = "draft" if has_content else "idle"
        now = _now_iso()
        rec = {"from_stage": st, "to_stage": prev_stage, "reason": clean_reason, "at": now}
        meta["last_reject"] = rec
        hist = meta.get("reject_history") if isinstance(meta.get("reject_history"), list) else []
        hist.append(rec)
        meta["reject_history"] = hist[-20:]
        meta["updated_at"] = now
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _ACTIVE_CONTEXT["stage"] = prev_stage
        updated = _read_feature_unlocked(fdir)
    return updated, prev_stage, ""


def reopen_feature_final_stage(slug: str) -> Tuple[Optional[dict], str]:
    """Re-open Step 07 (report) on a completed feature so the user can revise or reject backward."""
    fdir, err = _safe_feature_dir(slug)
    if err or fdir is None:
        return None, err
    with _FLOW_LOCK:
        meta_file = fdir / "meta.json"
        if not meta_file.is_file():
            return None, f"Feature '{slug}' not found."
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        states = meta.setdefault("stage_states", {})
        states["report"] = "draft"
        meta["updated_at"] = _now_iso()
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _ACTIVE_CONTEXT["stage"] = "report"
        updated = _read_feature_unlocked(fdir)
    return updated, ""


def toggle_task_checkbox(slug: str, task_index: int, done: Optional[bool] = None) -> Tuple[Optional[dict], str]:
    fdir, err = _safe_feature_dir(slug)
    if err or fdir is None:
        return None, err
    with _FLOW_LOCK:
        p = fdir / "tasks.md"
        if not p.is_file():
            return None, f"tasks.md not found for '{slug}'."
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        cur_idx = 0
        matched = False
        for i, ln in enumerate(lines):
            m = re.match(r"^(\s*[-*]\s+\[)([ xX])(\]\s*.*)$", ln)
            if m:
                if cur_idx == int(task_index):
                    cur_done = m.group(2).lower() == "x"
                    new_done = (not cur_done) if done is None else bool(done)
                    lines[i] = f"{m.group(1)}{'x' if new_done else ' '}{m.group(3)}"
                    matched = True
                    break
                cur_idx += 1
        if not matched:
            return None, f"Task checkbox index {task_index} not found."
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")

        meta_file = fdir / "meta.json"
        if meta_file.is_file():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["updated_at"] = _now_iso()
            meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        updated = _read_feature_unlocked(fdir)
    if updated and updated.get("meta"):
        _sync_feature_progress_to_task(updated["meta"], link_only=False)
    return updated, ""


def delete_feature(slug: str) -> Tuple[bool, str]:
    fdir, err = _safe_feature_dir(slug)
    if err or fdir is None:
        return False, err
    with _FLOW_LOCK:
        if not fdir.is_dir():
            return False, f"Feature '{slug}' not found."
        shutil.rmtree(fdir)
        if _ACTIVE_CONTEXT.get("slug") == slug:
            _ACTIVE_CONTEXT["slug"] = ""
        return True, ""


# ------------------------------------------------------------------------------
# Deterministic Markdown -> Sphinx .rst Converter (0 LLM Tokens)
# ------------------------------------------------------------------------------

def _md_inline_to_rst(text: str) -> str:
    s = str(text or "")
    # Markdown links [label](url) -> `label <url>`_
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"`\1 <\2>`_", s)
    # Inline code `code` -> ``code`` (avoid doubling existing ``code``)
    s = re.sub(r"(?<!`)`([^`\n]+)`(?!`)", r"``\1``", s)
    return s


def _sanitize_mermaid_block_lines(block_lines: List[str]) -> List[str]:
    """Auto-quote unquoted Mermaid graph/flowchart edge & node labels containing (), [], {}, &, <, >."""
    non_empty = [bl.strip().lower() for bl in block_lines if bl.strip() and not bl.strip().startswith("%%")]
    if not non_empty:
        return block_lines
    is_graph = non_empty[0].startswith("graph ") or non_empty[0].startswith("flowchart ")
    if not is_graph:
        return block_lines

    def _fix_edge(m: re.Match) -> str:
        lbl = m.group(1).strip()
        if (lbl.startswith('"') and lbl.endswith('"')) or not re.search(r"[()\[\]{}&<>]", lbl):
            return m.group(0)
        safe = lbl.replace('"', "'")
        return f'|"{safe}"|'

    def _fix_node(m: re.Match) -> str:
        prefix = m.group(1)
        nlbl = m.group(2).strip()
        if (nlbl.startswith('"') and nlbl.endswith('"')) or not re.search(r"[(){}&<>]", nlbl):
            return m.group(0)
        safe = nlbl.replace('"', "'")
        return f'{prefix}["{safe}"]'

    cleaned: List[str] = []
    first_seen = False
    for bl in block_lines:
        st = bl.strip()
        if not st or st.startswith("%%"):
            cleaned.append(bl)
            continue
        if not first_seen:
            first_seen = True
            cleaned.append(bl)
            continue
        line_fixed = re.sub(r"\|([^|\n]+)\|", _fix_edge, bl)
        line_fixed = re.sub(r"(\b[A-Za-z_]\w*)\[([^\[\]\n]+)\]", _fix_node, line_fixed)
        cleaned.append(line_fixed)
    return cleaned


def _markdown_to_rst_body(md_text: str) -> str:
    """Convert Spec-Kit Markdown (headings, mermaid/code blocks, tables, checklists) into valid Sphinx RST."""
    lines = str(md_text or "").splitlines()
    out: List[str] = []
    i = 0
    heading_chars = {1: "=", 2: "-", 3: "~", 4: "^"}

    while i < len(lines):
        ln = lines[i]
        stripped = ln.strip()

        # Fenced code / mermaid blocks
        m_fence = re.match(r"^```(\S*)\s*$", stripped)
        if m_fence:
            lang = m_fence.group(1).strip().lower()
            i += 1
            block_lines: List[str] = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block_lines.append(lines[i])
                i += 1
            if i < len(lines):
                i += 1  # consume closing ```
            if lang == "mermaid":
                out.append(".. mermaid::")
                out.append("")
                for bl in _sanitize_mermaid_block_lines(block_lines):
                    out.append(f"   {bl}" if bl.strip() else "")
                out.append("")
            else:
                cb_lang = lang if lang and lang not in ("tex", "ascii") else "text"
                out.append(f".. code-block:: {cb_lang}")
                out.append("")
                for bl in block_lines:
                    out.append(f"   {bl}" if bl.strip() else "")
                out.append("")
            continue

        # Markdown headings (# / ## / ### / ####)
        m_head = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", stripped)
        if m_head:
            lvl = len(m_head.group(1))
            title = m_head.group(2).strip()
            ch = heading_chars.get(lvl, "~")
            out.append(title)
            out.append(ch * max(len(title), 6))
            out.append("")
            i += 1
            continue

        # Markdown tables (| a | b |)
        if stripped.startswith("|") and "|" in stripped[1:] and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            headers = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2  # skip header + separator
            rows: List[List[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cols = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                while len(cols) < len(headers):
                    cols.append("")
                rows.append(cols[:len(headers)])
                i += 1
            out.append(".. list-table::")
            out.append("   :header-rows: 1")
            out.append("")
            for r_idx, row in enumerate([headers] + rows):
                for c_idx, cell in enumerate(row):
                    prefix = "   * - " if c_idx == 0 else "     - "
                    out.append(f"{prefix}{_md_inline_to_rst(cell)}")
            out.append("")
            continue

        # Checklists (- [x] / - [ ])
        m_chk = re.match(r"^(\s*)[-*]\s+\[([ xX])\]\s+(.*)$", ln)
        if m_chk:
            indent = m_chk.group(1)
            mark = "✅" if m_chk.group(2).lower() == "x" else "☐"
            out.append(f"{indent}- {mark} {_md_inline_to_rst(m_chk.group(3))}")
            i += 1
            continue

        # Blockquote (> ...)
        if stripped.startswith(">"):
            out.append("   " + _md_inline_to_rst(stripped.lstrip(">").strip()))
            i += 1
            continue

        out.append(_md_inline_to_rst(ln))
        i += 1

    return "\n".join(out).strip() + "\n"


def _ensure_toctree_entry(index_path: Path, entry: str, title: str) -> None:
    if not index_path.is_file():
        index_path.parent.mkdir(parents=True, exist_ok=True)
        underline = "=" * max(len(title), 10)
        index_path.write_text(
            f"{title}\n{underline}\n\n.. toctree::\n   :maxdepth: 2\n\n   {entry}\n",
            encoding="utf-8",
        )
        return
    txt = index_path.read_text(encoding="utf-8", errors="replace")
    if re.search(rf"^\s*{re.escape(entry)}\s*$", txt, flags=re.MULTILINE):
        return
    m = re.search(r"(^\.\.\s+toctree::.*(?:\n[ \t]+:[^\n]+)*\n)", txt, flags=re.MULTILINE)
    if m:
        pos = m.end()
        new_txt = txt[:pos] + f"\n   {entry}\n" + txt[pos:].lstrip("\n")
    else:
        new_txt = txt.rstrip() + f"\n\n.. toctree::\n   :maxdepth: 2\n\n   {entry}\n"
    index_path.write_text(new_txt, encoding="utf-8")


def export_feature_to_rst(slug: str, docs_dir: Optional[str] = None) -> Tuple[Optional[dict], str]:
    """Deterministically compile spec.md + plan.md + tasks.md + verify.md into Sphinx .rst."""
    data, err = get_feature(slug)
    if err or not data:
        return None, err

    cfg = get_flow_config()
    subdir = str(cfg.get("docs_export_subdir") or "specs").strip("/") or "specs"

    root = _repo_root()
    if docs_dir and str(docs_dir).strip():
        raw_d = Path(str(docs_dir).strip())
        base_docs = raw_d if raw_d.is_absolute() else (root / raw_d)
    else:
        base_docs = root / "docs"
    base_docs = base_docs.resolve()
    if not base_docs.is_dir():
        return None, f"Active Docs Directory does not exist: {base_docs.as_posix()}"

    meta = data["meta"]
    arts = data["artifacts"]
    title = str(meta.get("title") or slug)
    underline = "=" * max(len(title), 12)

    sections = [
        f"{title}\n{underline}\n",
        ".. list-table:: Spec-Kit Metadata\n"
        "   :widths: 24 76\n"
        "   :header-rows: 1\n\n"
        "   * - Field\n"
        "     - Value\n"
        f"   * - **Feature Slug**\n     - ``{slug}``\n"
        f"   * - **Project / Target**\n     - ``{meta.get('project') or '-'}`` / ``{meta.get('aosp_version') or '-'}``\n"
        f"   * - **IBM RTC / Gerrit**\n     - ``RTC {meta.get('rtc_id') or '-'}`` · ``CL #{meta.get('gerrit_cl') or '-'}``\n"
        f"   * - **Tasks Progress**\n     - ``{meta.get('tasks_done', 0)}/{meta.get('tasks_total', 0)}``\n"
        f"   * - **Exported At**\n     - ``{_now_iso()}``\n",
    ]

    for sec_title, key in (
        ("Specification (What & Why)", "spec"),
        ("Technical Plan (Architecture & Impact)", "plan"),
        ("Execution Checklist (Tasks)", "tasks"),
        ("Build & Verification Report", "verify"),
    ):
        body = (arts.get(key) or "").strip()
        if not body:
            continue
        # Demote top-level # heading inside artifact so page has one H1
        body_demoted = re.sub(r"^#\s+", "## ", body, flags=re.MULTILINE)
        sections.append(f"{sec_title}\n{'-' * len(sec_title)}\n\n{_markdown_to_rst_body(body_demoted)}")

    rst_text = "\n\n".join(sections).strip() + "\n"

    # Validate Mermaid blocks using agent_tools guardrail
    try:
        from .agent_tools import _validate_rst_mermaid_blocks
        m_err = _validate_rst_mermaid_blocks(rst_text)
        if m_err:
            return None, m_err
    except Exception:
        pass

    target_rst = base_docs / subdir / f"{slug}.rst"
    target_rst.parent.mkdir(parents=True, exist_ok=True)
    target_rst.write_text(rst_text, encoding="utf-8")

    # Auto-link into specs/index.rst and root index.rst
    _ensure_toctree_entry(base_docs / subdir / "index.rst", slug, "Spec-Kit Specifications")
    root_idx = base_docs / "index.rst"
    if root_idx.is_file():
        _ensure_toctree_entry(root_idx, f"{subdir}/index", "Documentation")

    rel_rst = target_rst.relative_to(base_docs).as_posix()
    now = _now_iso()
    fdir, _ = _safe_feature_dir(slug)
    if fdir:
        with _FLOW_LOCK:
            mf = fdir / "meta.json"
            if mf.is_file():
                m_obj = json.loads(mf.read_text(encoding="utf-8"))
                m_obj["exported_rst_path"] = target_rst.as_posix()
                m_obj["exported_rst_rel"] = rel_rst
                m_obj["exported_rst_at"] = now
                m_obj.setdefault("stage_states", {})["report"] = "done"
                mf.write_text(json.dumps(m_obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "rst_path": target_rst.as_posix(),
        "rst_rel": rel_rst,
        "docs_dir": base_docs.as_posix(),
        "exported_at": now,
    }, ""


# ------------------------------------------------------------------------------
# Real Build / Deploy / Unit Test Runner (Stage 06)
# ------------------------------------------------------------------------------

def run_feature_verification_cmd(slug: str, action: str) -> Tuple[bool, dict, str]:
    """Run real `tel b`, `tel b -n`, or `tel t` for Stage 06 with single-run lock."""
    global _ACTIVE_RUN_PROC, _ACTIVE_RUN_META
    cmd_map = {
        "build": "tel b --start-deploy false -y",
        "deploy": "tel b -n",
        "test": "tel t",
    }
    act = str(action or "").strip().lower()
    if act not in cmd_map:
        return False, {}, "Invalid action (expected 'build', 'deploy', or 'test')."

    data, err = get_feature(slug)
    if err or not data:
        return False, {}, err

    with _RUN_LOCK:
        if _ACTIVE_RUN_PROC is not None and _ACTIVE_RUN_PROC.poll() is None:
            return False, {}, "Another verification command is already running. Click Stop first."

        shell_cmd = cmd_map[act]
        root = _repo_root()
        build_script = str(root / "build_apk.sh").replace("\\", "/")
        # Resolve active AOSP project source directory (AOSP config -> Visual Code project root -> toolkit root)
        run_cwd = str(root)
        try:
            from .agent_tools import _get_aosp_build_info, _resolve_aosp_source_dir
            info = _get_aosp_build_info()
            candidates = [
                _resolve_aosp_source_dir(info),
                str(info.get("aosp_root_dir") or "").strip(),
            ]
            try:
                from telua_web_code import get_code_roots
                for r in get_code_roots():
                    if r.get("id") == "project" and r.get("exists") and r.get("path"):
                        candidates.append(str(r["path"]).strip())
            except Exception:
                pass
            for cand in candidates:
                if cand and Path(cand).is_dir():
                    run_cwd = cand
                    break
        except Exception:
            pass
        safe_cwd = run_cwd.replace('"', '\\"')
        wrapped_cmd = (
            f'tel() {{ bash "{build_script}" "$@"; }}\n'
            f'telua() {{ bash "{build_script}" "$@"; }}\n'
            f'cd "{safe_cwd}" || exit 1\n'
            f"{shell_cmd}\n"
        )
        bash_bin = shutil.which("bash") or "bash"
        try:
            popen_kwargs = {
                "cwd": run_cwd,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if os.name != "nt":
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen([bash_bin, "-c", wrapped_cmd], **popen_kwargs)
            from .ai_executors import register_subprocess, unregister_subprocess
            register_subprocess(proc)
            _ACTIVE_RUN_PROC = proc
            _ACTIVE_RUN_META = {"slug": slug, "action": act, "cmd": shell_cmd, "cwd": run_cwd}
        except Exception as exc:
            return False, {}, f"Failed to launch `{shell_cmd}`: {exc}"

    def _kill_tree(p: subprocess.Popen) -> None:
        try:
            if os.name != "nt" and hasattr(os, "killpg"):
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    tail_buf: "deque[str]" = deque(maxlen=1500)
    start_t = time.monotonic()
    last_activity = [start_t]

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                last_activity[0] = time.monotonic()
                tail_buf.append(line)
        except Exception:
            pass

    t_read = threading.Thread(target=_reader, daemon=True)
    t_read.start()

    idle_timeout_s = 300.0
    max_total_s = 7200.0
    timeout_reason = ""
    try:
        while proc.poll() is None:
            now_t = time.monotonic()
            if (now_t - last_activity[0]) >= idle_timeout_s:
                timeout_reason = f"no output for {int(idle_timeout_s)}s (idle timeout)"
                break
            if (now_t - start_t) >= max_total_s:
                timeout_reason = f"exceeded max runtime ({int(max_total_s // 60)}m)"
                break
            time.sleep(0.15)

        if timeout_reason:
            _kill_tree(proc)
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            t_read.join(timeout=1.0)
            out = "".join(tail_buf) + f"\n[TIMEOUT] Command terminated ({timeout_reason})."
            rc = -1
        else:
            t_read.join(timeout=0.6)
            if t_read.is_alive():
                _kill_tree(proc)
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                t_read.join(timeout=0.5)
            else:
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
            out = "".join(tail_buf)
            rc = proc.returncode if proc.returncode is not None else -1
    finally:
        unregister_subprocess(proc)
        with _RUN_LOCK:
            _ACTIVE_RUN_PROC = None
            _ACTIVE_RUN_META = {}

    clean_out = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out or "").strip()
    tail = clean_out[-4000:]
    passed = rc == 0
    now = _now_iso()
    entry = (
        f"\n## [{now}] `{shell_cmd}` — {'PASS ✅' if passed else f'FAIL ❌ (exit {rc})'}\n\n"
        f"```text\n{tail or '(no output)'}\n```\n"
    )
    prev_verify = data["artifacts"].get("verify") or "# Verification Report\n"
    new_verify = (prev_verify.rstrip() + "\n" + entry).strip() + "\n"
    save_feature_artifact(
        slug,
        "verify",
        content=new_verify,
        stage_state="done" if passed else "failed",
        stage_name="verify",
    )
    return True, {
        "action": act,
        "cmd": shell_cmd,
        "cwd": run_cwd,
        "exit_code": rc,
        "passed": passed,
        "output": tail,
    }, ""


def stop_active_verification_cmd() -> Tuple[bool, str]:
    global _ACTIVE_RUN_PROC
    with _RUN_LOCK:
        if _ACTIVE_RUN_PROC is None or _ACTIVE_RUN_PROC.poll() is not None:
            return False, "No verification command is currently running."
        try:
            if os.name != "nt" and hasattr(os, "killpg"):
                os.killpg(_ACTIVE_RUN_PROC.pid, signal.SIGTERM)
            else:
                _ACTIVE_RUN_PROC.terminate()
        except Exception:
            try:
                _ACTIVE_RUN_PROC.terminate()
            except Exception:
                pass
        return True, "Termination signal sent to running command."


# ------------------------------------------------------------------------------
# Design & Stage Templates (Custom Overlay > Upstream Spec-Kit > Built-in)
# ------------------------------------------------------------------------------

TEMPLATE_STAGES = ("spec", "plan", "tasks")

DEFAULT_STAGE_TEMPLATES = {
    "spec": (
        "# Spec: <Feature Title>\n\n"
        "## 1. Problem Statement & Goals (What & Why)\n"
        "- Describe the problem, user impact, and desired outcome.\n"
        "- Explicitly list **In-Scope** and **Out-of-Scope** items.\n\n"
        "## 2. Functional Requirements\n"
        "- **FR-1**: ...\n"
        "- **FR-2**: ...\n\n"
        "## 3. Non-Functional Requirements & Constraints\n"
        "- Performance / latency / memory limits\n"
        "- Concurrency, lifecycle, permissions, and backward compatibility\n\n"
        "## 4. Acceptance Criteria\n"
        "- [ ] **AC-1**: Given ..., when ..., then ...\n"
        "- [ ] **AC-2**: ...\n\n"
        "## 5. Edge Cases & Failure Modes\n"
        "- Null/invalid inputs, timeouts, disconnect/reconnect, race conditions\n\n"
        "## 6. Open Questions / Clarifications\n"
        "- List any remaining ambiguities before moving to Design (`plan.md`).\n"
    ),
    "plan": (
        "# Design Plan: <Feature Title>\n\n"
        "# Part A — High-Level Design (HLD)\n\n"
        "## 1. Architecture Idea & Design Options (Alternatives & Trade-offs)\n"
        "- **Core Idea & Separation of Concerns (SoC):** concise summary of how this feature fits existing modules/services.\n\n"
        "### 1.1 Candidate Design Options\n"
        "| Option | Approach Summary | Pros | Cons / Risks | Complexity / Impact |\n"
        "|---|---|---|---|---|\n"
        "| **Option A (Recommended)** | _Approach description_ | _Key benefits_ | _Trade-offs_ | _Low / Med / High_ |\n"
        "| **Option B** | _Alternative approach_ | _Key benefits_ | _Trade-offs_ | _Low / Med / High_ |\n\n"
        "### 1.2 Chosen Approach & Rationale\n"
        "- **Selected Option:** Option A (confirmed with user)\n"
        "- **Why:** concise justification covering latency, coupling, thread-safety, backward compatibility, and maintainability.\n\n"
        "## 2. Requirement & End-to-End Flowchart (Mermaid)\n"
        "<!-- Show the complete requirement flow: trigger/input -> validation/decision branches -> main processing -> success / error / fallback outcomes. -->\n"
        "```mermaid\n"
        "flowchart TD\n"
        "    Start[\"Trigger / Requirement Input\"] --> Validate{\"Validate Input & Preconditions\"}\n"
        "    Validate -->|\"Invalid\"| Err[\"Handle Error / Return Status\"]\n"
        "    Validate -->|\"Valid\"| Core[\"Core Processing / State Update\"]\n"
        "    Core --> Check{\"Success?\"}\n"
        "    Check -->|\"Yes\"| Done[\"Notify Callers / Persist State\"]\n"
        "    Check -->|\"No\"| Fallback[\"Retry / Fallback & Log\"]\n"
        "```\n\n"
        "## 3. Detailed Component Diagram (Mermaid)\n"
        "<!-- Make this as detailed as possible: group components into subgraphs (Client/App, Binder/Service, Core Manager/Helper, HAL/Storage), include exact class names, interfaces/AIDL, callbacks, and data/control arrows. -->\n"
        "```mermaid\n"
        "flowchart LR\n"
        "    subgraph ClientLayer[\"Client / Caller Layer\"]\n"
        "        App[\"Caller / Activity / Test\"]\n"
        "    end\n"
        "    subgraph ServiceLayer[\"Service / IPC Layer\"]\n"
        "        Svc[\"TargetService (Binder/AIDL)\"]\n"
        "        Cb[\"ICallback / Listener\"]\n"
        "    end\n"
        "    subgraph CoreLayer[\"Core Logic & State Layer\"]\n"
        "        Mgr[\"CoreManager / Controller\"]\n"
        "        Helper[\"Helper / Repository / StateStore\"]\n"
        "    end\n"
        "    subgraph HalLayer[\"HAL / System / External Layer\"]\n"
        "        Hal[\"VHAL / SystemService / DB\"]\n"
        "    end\n"
        "    App -->|\"API call\"| Svc\n"
        "    Svc -->|\"Dispatch\"| Mgr\n"
        "    Mgr -->|\"Read / Write\"| Helper\n"
        "    Mgr -->|\"Hardware / System IPC\"| Hal\n"
        "    Mgr -.->|\"Async event\"| Cb\n"
        "    Cb -.->|\"Notify\"| App\n"
        "```\n\n"
        "# Part B — Low-Level Design (LLD)\n\n"
        "## 4. Class Diagram (Mermaid)\n"
        "<!-- Show key classes, interfaces, fields, public/private methods, and relationships (inheritance <|.. / <--, composition *--, aggregation o--, dependency -->). -->\n"
        "```mermaid\n"
        "classDiagram\n"
        "    class ITargetCallback {\n"
        "        <<interface>>\n"
        "        +onEvent(int status)\n"
        "    }\n"
        "    class TargetService {\n"
        "        -CoreManager mManager\n"
        "        +handleRequest(Request req) Result\n"
        "        +registerCallback(ITargetCallback cb)\n"
        "    }\n"
        "    class CoreManager {\n"
        "        -StateStore mStore\n"
        "        +process(Request req) Result\n"
        "        -validate(Request req) boolean\n"
        "    }\n"
        "    class StateStore {\n"
        "        -Map~String, Object~ mCache\n"
        "        +get(String key) Object\n"
        "        +put(String key, Object val)\n"
        "    }\n"
        "    TargetService *-- CoreManager : owns\n"
        "    CoreManager *-- StateStore : uses\n"
        "    TargetService --> ITargetCallback : notifies\n"
        "```\n\n"
        "## 5. Sequence Diagrams (Mermaid — Add Multiple Flows as Needed)\n"
        "<!-- Add as many sequence diagrams as needed to cover every key scenario: Happy Path, Error/Timeout, Concurrency/Binder Death, Reconnect, Init/Shutdown, etc. -->\n\n"
        "### 5.1 Primary / Happy-Path Sequence\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant Client\n"
        "    participant Service\n"
        "    participant Manager\n"
        "    participant HAL\n"
        "    Client->>Service: request(params)\n"
        "    Service->>Manager: handleRequest(params)\n"
        "    Manager->>HAL: execute()\n"
        "    HAL-->>Manager: result\n"
        "    Manager-->>Service: status OK\n"
        "    Service-->>Client: response\n"
        "```\n\n"
        "### 5.2 Error / Edge-Case / Concurrency Sequence (Add 5.3, 5.4... if needed)\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant Client\n"
        "    participant Service\n"
        "    participant Manager\n"
        "    Client->>Service: request(params)\n"
        "    Service->>Manager: handleRequest(params)\n"
        "    Note over Manager: Timeout / Invalid state / Lock contention\n"
        "    Manager-->>Service: error / fallback\n"
        "    Service-->>Client: error status\n"
        "```\n\n"
        "## 6. Transport Mechanism, APIs & Payload Contracts\n"
        "- **Delivery / Transport Mechanism:** exact IPC/transport channel (e.g., AIDL/Binder `oneway` vs two-way, Socket, Broadcast, HAL property, Message Queue, REST), sync vs async, timeout, retry & backpressure policy.\n"
        "- **Payload / Data Schema:** exact fields, types, units, size limits, serialization format, and correlation/request ID.\n"
        "- **API & Interface Changes:** new or modified methods, AIDL/Binder/REST interfaces, config keys, or state schemas.\n\n"
        "## 7. Impacted Files & Symbols\n"
        "- `path/to/FileA.java` (`ClassName.methodName`): purpose of change\n"
        "- `path/to/FileB.cpp` (`functionName`): purpose of change\n\n"
        "## 8. Threading, Locking & Lifecycle\n"
        "- Thread model, lock ordering, re-entrancy guards, startup/shutdown & binder death handling.\n\n"
        "## 9. Error Handling, Backward Compatibility & Risks\n"
        "- Fallback behavior, logging/metrics, migration notes, and rollback plan.\n\n"
        "## 10. Verification & Test Strategy\n"
        "### 10.1 Automated Tests (Unit / Integration / Instrumented)\n"
        "- Target test files & cases covering Happy Path, boundary/error, timeout, and concurrency scenarios.\n"
        "- Payload & delivery assertions: how automated tests verify data sent to the receiver (e.g., mock/spy verification, `ArgumentCaptor` payload checks, fake callback ACK).\n"
        "- Exact build & test commands (`tel b`, `tel t`, `atest <TestClass>`).\n\n"
        "### 10.2 Manual E2E Verification & Delivery Proof (Sender -> Receiver)\n"
        "- **Trigger:** exact steps or CLI/ADB command to initiate the action or send data.\n"
        "- **Correlated TX/RX Log Verification:** exact log tags and expected log patterns (e.g., `adb logcat -s <SenderTag> <ReceiverTag>` with matching request/correlation ID on both sender TX and receiver RX).\n"
        "- **State / ACK / Dumpsys Verification:** how to confirm the receiver actually applied the data beyond logs (e.g., `adb shell dumpsys <service>`, ACK callback return value, persisted state/property/UI counter).\n"
        "- **Failure / Negative Case:** how to simulate receiver unavailable/timeout/invalid payload and verify expected error handling.\n"
    ),
    "tasks": (
        "# Implementation Tasks: <Feature Title>\n\n"
        "## Phase 1 — Core Interfaces & Data Model\n"
        "- [ ] **T1**: Update interface/model in `path/to/InterfaceFile` (depends on: none)\n\n"
        "## Phase 2 — Business Logic & Integration\n"
        "- [ ] **T2**: Implement core logic, locking & structured TX/RX logs/dumpsys observability in `path/to/ServiceFile` (depends on: T1)\n"
        "- [ ] **T3**: Wire caller/handler updates in `path/to/CallerFile` (depends on: T2)\n\n"
        "## Phase 3 — Unit Tests & Verification\n"
        "- [ ] **T4**: Add/update automated unit/integration tests in `path/to/ServiceFileTest` verifying payload delivery, ACK, edge cases & errors (depends on: T2, T3)\n"
        "- [ ] **T5**: Run automated build/test (`tel b`, `tel t`) and manual E2E verification (`logcat` TX/RX + `dumpsys`/state check) confirming zero regressions (depends on: T4)\n"
    ),
}


def _templates_dir() -> Path:
    d = _speckit_dir() / "templates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find_upstream_template(stage: str) -> Tuple[Optional[Path], str]:
    upstream = _speckit_dir() / "upstream"
    if not upstream.is_dir():
        return None, ""
    for p in sorted(upstream.rglob("*.md")):
        if ".git" in p.parts:
            continue
        low = p.name.lower()
        if stage in low and ("template" in low or "templates" in p.as_posix().lower()):
            try:
                return p, p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                return None, ""
    return None, ""


def get_effective_stage_template(stage: str) -> dict:
    st = str(stage or "").strip().lower()
    st = {"specify": "spec"}.get(st, st)
    if st not in TEMPLATE_STAGES:
        st = "plan"
    custom_path = _speckit_dir() / "templates" / f"{st}_template.md"
    if custom_path.is_file():
        return {
            "stage": st,
            "content": custom_path.read_text(encoding="utf-8", errors="replace"),
            "is_custom": True,
            "source": f"Custom (config/overlay/speckit/templates/{st}_template.md)",
        }
    up_path, up_txt = _find_upstream_template(st)
    if up_path and up_txt.strip():
        rel = up_path.relative_to(_speckit_dir() / "upstream").as_posix()
        return {
            "stage": st,
            "content": up_txt,
            "is_custom": False,
            "source": f"Upstream (github/spec-kit: {rel})",
        }
    return {
        "stage": st,
        "content": DEFAULT_STAGE_TEMPLATES[st],
        "is_custom": False,
        "source": "Built-in Default",
    }


def get_stage_templates() -> dict:
    with _FLOW_LOCK:
        return {st: get_effective_stage_template(st) for st in TEMPLATE_STAGES}


def save_stage_template(stage: str, content: str) -> Tuple[Optional[dict], str]:
    st = str(stage or "").strip().lower()
    st = {"specify": "spec"}.get(st, st)
    if st not in TEMPLATE_STAGES:
        return None, f"Invalid template stage '{stage}' (expected spec, plan, or tasks)."
    txt = str(content or "")
    if not txt.strip():
        return None, "Template content cannot be empty."
    with _FLOW_LOCK:
        p = _templates_dir() / f"{st}_template.md"
        p.write_text(txt, encoding="utf-8")
        return get_effective_stage_template(st), ""


def reset_stage_template(stage: str) -> Tuple[Optional[dict], str]:
    st = str(stage or "").strip().lower()
    st = {"specify": "spec"}.get(st, st)
    if st not in TEMPLATE_STAGES:
        return None, f"Invalid template stage '{stage}' (expected spec, plan, or tasks)."
    with _FLOW_LOCK:
        p = _speckit_dir() / "templates" / f"{st}_template.md"
        if p.is_file():
            try:
                p.unlink()
            except Exception as exc:
                return None, f"Failed to reset template: {exc}"
        return get_effective_stage_template(st), ""


# ------------------------------------------------------------------------------
# AI Agent Tools (speckit_read_context / speckit_write_artifact / speckit_check_task)
# ------------------------------------------------------------------------------

def _load_active_template_hint(stage: str = "") -> str:
    """Return the active Spec-Kit template (Custom Overlay > Upstream > Built-in) for the requested or active stage."""
    st = str(stage or _ACTIVE_CONTEXT.get("stage") or "").strip().lower()
    key_map = {"specify": "spec", "spec": "spec", "plan": "plan", "replan": "plan", "tasks": "tasks"}
    target_key = key_map.get(st, "plan")
    tpl = get_effective_stage_template(target_key)
    excerpt = str(tpl.get("content") or "")[:2400]
    return (
        f"--- Active Design/Stage Template for `{target_key}.md` [{tpl.get('source')}] ---\n"
        f"(Follow these required sections & structure when authoring `{target_key}.md`)\n"
        f"{excerpt}"
    )


def _tool_speckit_read_context(args: dict) -> str:
    slug = str(args.get("slug") or _ACTIVE_CONTEXT.get("slug") or "").strip()
    const_txt = get_constitution()
    template_hint = _load_active_template_hint(str(args.get("stage") or ""))
    if not slug:
        feats, _, _ = list_features(status_filter="active")
        if feats:
            slug = feats[0]["slug"]
        else:
            extra = f"\n\n{template_hint}" if template_hint else ""
            return f"=== SPEC-KIT CONSTITUTION ===\n{const_txt[:2500]}{extra}\n\n(No active Spec-Kit feature workspace found yet.)"

    data, err = get_feature(slug)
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
        from .agent_tools import _get_aosp_build_info
        from .ai_path import resolve_aosp_source_dir_str
        aosp_info = _get_aosp_build_info() or {}
        aosp_root = str(aosp_info.get("aosp_root_dir") or "").strip()
        src_dir = resolve_aosp_source_dir_str(aosp_info)
        if aosp_root or src_dir:
            workspace_line = f"Workspace Paths: AOSP_ROOT_DIR=`{aosp_root or '-'}` | Active Source Dir=`{src_dir or '-'}`"
    except Exception:
        workspace_line = ""

    out = [
        f"=== SPEC-KIT FEATURE: {slug} ({meta.get('title')}) ===",
        f"Project: {meta.get('project') or '-'} | Target: {meta.get('aosp_version') or '-'} | RTC: {meta.get('rtc_id') or '-'} | Gerrit CL: {meta.get('gerrit_cl') or '-'}",
        f"Stage States: {json.dumps(meta.get('stage_states') or {})}",
        f"Outdated Flags: {json.dumps(meta.get('outdated') or {})}",
    ]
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
    slug = str(args.get("slug") or _ACTIVE_CONTEXT.get("slug") or "").strip()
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
            existing = get_constitution()
            new_text = (existing.rstrip() + "\n\n" + new_text.lstrip()) if existing.strip() else new_text
        saved = save_constitution(new_text)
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
        fdir, f_err = _safe_feature_dir(slug)
        if f_err or fdir is None:
            return f"[ERROR] {f_err}"
        art_path = fdir / f"{art}.md"
        existing = art_path.read_text(encoding="utf-8", errors="replace") if art_path.is_file() else ""
        new_text = (existing.rstrip() + "\n\n" + new_text.lstrip()) if existing.strip() else new_text
    data, err = save_feature_artifact(slug, art, content=new_text, stage_state="draft")
    if err or not data:
        return f"[ERROR] {err}"
    return (
        f"[SUCCESS] {'Appended to' if append else 'Saved'} Spec-Kit `{slug}/{art}.md` ({len(new_text)} chars total) to disk. "
        "User can review & approve in the Flow tab. "
        "Do NOT call `speckit_write_artifact` again for this stage unless appending another part — present a concise summary to the user now."
    )


def _tool_speckit_check_task(args: dict) -> str:
    slug = str(args.get("slug") or _ACTIVE_CONTEXT.get("slug") or "").strip()
    if not slug:
        return "[ERROR] Missing feature `slug`."
    try:
        idx = int(args.get("task_index", 0))
    except (TypeError, ValueError):
        return "[ERROR] `task_index` must be an integer (0-based)."
    done = bool(args.get("done", True))
    data, err = toggle_task_checkbox(slug, idx, done=done)
    if err or not data:
        return f"[ERROR] {err}"
    m = data["meta"]
    return f"[SUCCESS] Marked task #{idx} as {'DONE [x]' if done else 'TODO [ ]'} in `{slug}/tasks.md` ({m['tasks_done']}/{m['tasks_total']} done)."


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
    return jsonify({"ok": True, **_ACTIVE_CONTEXT})


@flow_bp.post("/api/flow/active-context")
def api_flow_active_context_post():
    data = request.get_json(silent=True) or {}
    if "slug" in data:
        _ACTIVE_CONTEXT["slug"] = str(data.get("slug") or "").strip()
    if "stage" in data:
        _ACTIVE_CONTEXT["stage"] = str(data.get("stage") or "specify").strip()
    return jsonify({"ok": True, **_ACTIVE_CONTEXT})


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
    feat, err = save_feature_artifact(
        slug,
        artifact=str(data.get("artifact") or ""),
        content=data.get("content"),
        stage_state=data.get("stage_state"),
        stage_name=data.get("stage_name"),
    )
    if err or not feat:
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
    from .ai_rtc import fetch_rtc_work_item_detail, fetch_rtc_work_item_comments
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
    res, err = export_feature_to_rst(slug, docs_dir=docs_dir)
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
