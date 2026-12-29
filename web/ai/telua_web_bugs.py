#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# web/ai/telua_web_bugs.py — Standardized 5-Stage Bug-Fix & Integration Triage
#
# Workspace layout (git-ignored personal/runtime overlay):
#   config/overlay/bugs/
#     <bug-slug>/
#       meta.json          : Bug metadata, severity, stage states, reject note, docs link
#       evidence.md        : Stage 01 — Symptoms, Repro Steps, Logcat / Stacktrace / Dumpsys
#       triage.md          : Stage 02 — Cross-Team Trace (Logcat -> VectorDB -> Mermaid Sequence)
#       root_cause.md      : Stage 03 — Root Cause (5 Whys, file:line, Candidate Fix Options A/B)
#       fix.md             : Stage 04 — Ordered Fix + Mandatory Regression Unit Test Checklist
#       verify.md          : Stage 05 — Build/Test + Manual E2E Proof + Post-Mortem Lesson
# ==============================================================================

import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, jsonify, request

bugs_bp = Blueprint("bugs_bp", __name__)

VALID_BUG_STAGES = ("evidence", "triage", "root_cause", "fix", "verify")
VALID_SEVERITIES = ("P0", "P1", "P2", "P3")

STAGE_FILE_MAP = {
    "evidence": "evidence.md",
    "triage": "triage.md",
    "root_cause": "root_cause.md",
    "fix": "fix.md",
    "verify": "verify.md",
}

DEFAULT_BUG_TEMPLATES: Dict[str, str] = {
    "evidence": (
        "# Bug Evidence: <Bug Title>\n\n"
        "## 1. Metadata\n"
        "- **Bug / RTC / Jira ID:** `<id>`\n"
        "- **Severity:** `<P0 / P1 / P2 / P3>`\n"
        "- **Affected Teams / Modules:** `<Team A, Team B, HAL/Framework>`\n"
        "- **Environment / Branch / Device:** `<branch / build / target>`\n\n"
        "## 2. Symptoms & Impact\n"
        "- What failed? Frequency (Always / Intermittent / Race condition)?\n\n"
        "## 3. Reproduction Steps\n"
        "1. Step 1\n"
        "2. Step 2\n"
        "- **Expected Result:** ...\n"
        "- **Actual Result:** ...\n\n"
        "## 4. Logcat / Stacktrace / Dumpsys Evidence\n"
        "```text\n"
        "# Paste relevant adb logcat / stacktrace / avc: denied / dumpsys snippet here\n"
        "```\n"
    ),
    "triage": (
        "# Integration Triage & Trace: <Bug Title>\n\n"
        "## 1. Event Timeline (from Logcat & Dumpsys)\n"
        "- `HH:MM:SS.mmm` — Sender / Trigger event\n"
        "- `HH:MM:SS.mmm` — IPC / Binder / HAL boundary\n"
        "- `HH:MM:SS.mmm` — Failure / Exception / Timeout point\n\n"
        "## 2. Cross-Team Failure Sequence (Mermaid)\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant Sender as \"Team A (Caller)\"\n"
        "    participant IPC as \"AIDL / Binder / HAL\"\n"
        "    participant Receiver as \"Team B (Service)\"\n"
        "    Sender->>IPC: sendRequest(payload)\n"
        "    IPC->>Receiver: onRequest(payload)\n"
        "    Note over Receiver: Failure point (null / timeout / lock / permission)\n"
        "    Receiver-->>Sender: Error / No ACK\n"
        "```\n\n"
        "## 3. Traced Source Files & Recent Commits\n"
        "- `path/to/CallerFile.java` (`methodName`): caller behavior\n"
        "- `path/to/ReceiverFile.java` (`methodName`): receiver behavior\n"
        "- Recent git history / CLs checked: _(list commits or none found)_\n"
    ),
    "root_cause": (
        "# Root Cause & Fix Plan: <Bug Title>\n\n"
        "## 1. Confirmed Root Cause\n"
        "- **Exact Location:** `path/to/File.java` (`ClassName.methodName:line`)\n"
        "- **Owner Module / Team:** `<module>`\n"
        "- **5 Whys / Mechanism:** concise technical explanation of why the failure occurs.\n\n"
        "## 2. Candidate Fix Options (Alternatives & Trade-offs)\n"
        "| Option | Fix Summary | Pros | Cons / Blast Radius | Risk |\n"
        "|---|---|---|---|---|\n"
        "| **Option A (Recommended)** | _Minimal safe fix_ | _Low regression risk_ | _Trade-off_ | _Low_ |\n"
        "| **Option B** | _Broader refactor_ | _Cleaner long-term_ | _Touches more callers_ | _Med_ |\n\n"
        "### Chosen Fix & Rationale\n"
        "- **Selected Option:** Option A\n"
        "- **Cross-Team / Backward Compatibility Impact:** verify AIDL/caller compatibility.\n\n"
        "## 3. Regression Test & Delivery Verification Plan\n"
        "- **Automated Regression Test:** exact test class & assertion reproducing this bug.\n"
        "- **Manual E2E Proof:** exact trigger + correlated TX/RX `logcat` tags + `dumpsys`/ACK check.\n"
    ),
    "fix": (
        "# Fix & Regression Test Checklist: <Bug Title>\n\n"
        "## Phase 1 — Code Fix & Observability\n"
        "- [ ] **B1**: Apply root-cause fix in `path/to/TargetFile` (preserve backward compatibility)\n"
        "- [ ] **B2**: Add structured TX/RX log or `dumpsys` state guard if missing\n\n"
        "## Phase 2 — Mandatory Regression Unit Test\n"
        "- [ ] **B3**: Add regression unit test in `path/to/TargetFileTest` that fails before fix and passes after fix\n"
        "- [ ] **B4**: Run `tel b` and `tel t` with zero regressions\n"
    ),
    "verify": (
        "# Verification & Post-Mortem: <Bug Title>\n\n"
        "## 1. Automated Build & Test Results\n"
        "- `tel b`: PASS / FAIL\n"
        "- `tel t`: PASS / FAIL (regression test verified)\n\n"
        "## 2. Manual E2E Verification Proof (Device / Host)\n"
        "- **Repro Steps Re-tested:** PASS (bug no longer reproduces)\n"
        "- **TX/RX Logcat & Dumpsys Evidence:**\n"
        "```text\n"
        "# Paste verified TX/RX logcat or dumpsys confirmation here\n"
        "```\n\n"
        "## 3. Post-Mortem Lesson (for Team Knowledge Base / VectorDB)\n"
        "- **Symptom Pattern:** ...\n"
        "- **Root Cause Pattern:** ...\n"
        "- **Prevention Rule:** ...\n"
    ),
}


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _bugs_dir() -> Path:
    d = _repo_root() / "config" / "overlay" / "bugs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slugify(text: str) -> str:
    from .ai_utils import slugify
    return slugify(text, sep="-", fallback_prefix="bug", max_len=64)


def _bug_dir(slug: str) -> Path:
    clean = re.sub(r"[^a-zA-Z0-9_\-]", "", str(slug or "").strip())
    if not clean or clean in (".", ".."):
        raise ValueError("Invalid bug slug")
    return _bugs_dir() / clean


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _default_stages() -> Dict[str, str]:
    return {st: "idle" for st in VALID_BUG_STAGES}


def _read_bug_meta(bdir: Path) -> Optional[dict]:
    mf = bdir / "meta.json"
    if not mf.is_file():
        return None
    try:
        data = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(data, dict):
            return None
        stages = _default_stages()
        if isinstance(data.get("stages"), dict):
            for k in VALID_BUG_STAGES:
                if k in data["stages"]:
                    stages[k] = str(data["stages"][k] or "idle")
        data["stages"] = stages
        data.setdefault("slug", bdir.name)
        data.setdefault("title", bdir.name)
        data.setdefault("bug_id", "")
        data.setdefault("severity", "P2")
        data.setdefault("project", "")
        data.setdefault("aosp_version", "")
        data.setdefault("affected_teams", "")
        data.setdefault("current_stage", "evidence")
        data.setdefault("reject_note", "")
        data.setdefault("docs_path", "")
        data.setdefault("pinned", False)
        data.setdefault("archived", False)
        return data
    except Exception:
        return None


def _write_bug_meta(bdir: Path, meta: dict) -> None:
    bdir.mkdir(parents=True, exist_ok=True)
    meta["updated_at"] = _now_str()
    tmp = bdir / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(bdir / "meta.json")


def _count_fix_tasks(fix_md: str) -> Tuple[int, int]:
    total = 0
    done = 0
    for ln in str(fix_md or "").splitlines():
        m = re.match(r"^\s*[-*]\s+\[([ xX])\]\s+", ln)
        if m:
            total += 1
            if m.group(1).lower() == "x":
                done += 1
    return done, total


def _extract_referenced_files(*texts: str) -> List[str]:
    seen = set()
    out: List[str] = []
    pat = re.compile(r"`([A-Za-z0-9_./\\-]+\.(?:java|kt|aidl|cpp|cc|c|h|hpp|py|js|ts|xml|bp|mk|sh|rst|md|json|yaml|yml))`")
    for txt in texts:
        for m in pat.finditer(str(txt or "")):
            fp = m.group(1).replace("\\", "/")
            if fp not in seen:
                seen.add(fp)
                out.append(fp)
    return out[:30]
























_LOG_LEVEL_RANK = {"V": 0, "D": 1, "I": 2, "W": 3, "E": 4, "F": 5, "A": 5}
_LOGCAT_THREADTIME_RE = re.compile(
    r"^\s*(?:\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+)?"
    r"(?:\d+\s+\d+\s+)?"
    r"([VDIWEFA])(?:/|\s+)([^\s:(]+)(?:\(\s*\d+\))?\s*:?\s*(.*)$"
)
_ERROR_HINT_RE = re.compile(
    r"\b(?:exception|fatal|crash|anr|deadobject|timeout|timed out|avc:\s*denied|failed|failure|nullpointer|segfault|sigsegv|errno)\b",
    re.IGNORECASE,
)






# ==============================================================================
# AI Agent Tools (bug_read_context / bug_write_artifact)
# ==============================================================================





# ==============================================================================
# Flask Blueprint Routes (/api/bugs/...)
# ==============================================================================






















# Facade re-exports & route registration from web/ai/bugs/
from .bugs.logcat_diff import (  # noqa: E402, F401
    pull_adb_logcat_snippet,
    _normalize_log_signature,
    analyze_logcat_diff,
)
from .bugs.dumpsys_compare import (  # noqa: E402, F401
    validate_dumpsys_target,
    validate_step_cmd,
    capture_adb_dumpsys,
    run_adb_step_cmd,
    extract_dumpsys_section,
    normalize_dumpsys_line,
    detect_counter_deltas,
    diff_dumpsys,
    run_3step_dumpsys_compare,
    load_dumpsys_presets,
)
from .bugs.workflow import (  # noqa: E402, F401
    read_bug,
    list_bugs,
    create_bug,
    update_bug_artifact,
    reject_bug_stage,
    reopen_bug_final_stage,
    toggle_bug_fix_task,
    delete_bug,
    _resolve_docs_dir_for_bug,
    export_bug_to_docs,
    _tool_bug_read_context,
    _tool_bug_write_artifact,
)
from .bugs.routes import (  # noqa: E402, F401
    api_bugs_list,
    api_bugs_create,
    api_bugs_get,
    api_bugs_delete,
    api_bugs_save_artifact,
    api_bugs_reject_stage,
    api_bugs_reopen,
    api_bugs_toggle_task,
    api_bugs_export_docs,
    api_bugs_pull_logcat,
    api_bugs_compare_logcat,
    api_bugs_dumpsys_presets,
    api_bugs_dumpsys_capture,
    api_bugs_dumpsys_run_step,
    api_bugs_compare_dumpsys,
)
