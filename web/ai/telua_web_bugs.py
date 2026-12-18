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
    s = re.sub(r"[^a-zA-Z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    if not s:
        s = f"bug-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    return s[:64].strip("-") or "bug"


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


def read_bug(slug: str) -> Optional[dict]:
    try:
        bdir = _bug_dir(slug)
    except ValueError:
        return None
    meta = _read_bug_meta(bdir)
    if not meta:
        return None
    artifacts: Dict[str, str] = {}
    for st, fname in STAGE_FILE_MAP.items():
        fp = bdir / fname
        artifacts[st] = fp.read_text(encoding="utf-8", errors="replace") if fp.is_file() else ""
    done_t, total_t = _count_fix_tasks(artifacts.get("fix", ""))
    meta["tasks_done"] = done_t
    meta["tasks_total"] = total_t
    return {
        "meta": meta,
        "artifacts": artifacts,
        "referenced_files": _extract_referenced_files(*artifacts.values()),
    }


def list_bugs(query: str = "", severity: str = "", include_archived: bool = False) -> List[dict]:
    root = _bugs_dir()
    q = str(query or "").strip().lower()
    sev_f = str(severity or "").strip().upper()
    out: List[dict] = []
    for p in sorted(root.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
        if not p.is_dir():
            continue
        meta = _read_bug_meta(p)
        if not meta:
            continue
        if not include_archived and meta.get("archived"):
            continue
        if sev_f and str(meta.get("severity", "")).upper() != sev_f:
            continue
        fix_fp = p / "fix.md"
        fix_txt = fix_fp.read_text(encoding="utf-8", errors="replace") if fix_fp.is_file() else ""
        done_t, total_t = _count_fix_tasks(fix_txt)
        meta["tasks_done"] = done_t
        meta["tasks_total"] = total_t
        if q:
            hay = " ".join([
                str(meta.get("slug", "")),
                str(meta.get("title", "")),
                str(meta.get("bug_id", "")),
                str(meta.get("project", "")),
                str(meta.get("affected_teams", "")),
            ]).lower()
            if q not in hay:
                continue
        out.append(meta)
    out.sort(key=lambda m: (not bool(m.get("pinned")), m.get("updated_at", "")), reverse=False)
    out.sort(key=lambda m: (1 if m.get("pinned") else 0, str(m.get("updated_at") or "")), reverse=True)
    return out


def create_bug(payload: dict) -> Tuple[Optional[dict], str]:
    if not isinstance(payload, dict):
        return None, "Invalid JSON payload."
    title = str(payload.get("title") or "").strip()
    bug_id = str(payload.get("bug_id") or "").strip()
    if not title and bug_id:
        title = f"Bug {bug_id}"
    if not title:
        return None, "Please enter a Bug Title or Bug/RTC ID."

    severity = str(payload.get("severity") or "P2").strip().upper()
    if severity not in VALID_SEVERITIES:
        severity = "P2"
    project = str(payload.get("project") or "").strip()
    aosp_version = str(payload.get("aosp_version") or "").strip()
    affected_teams = str(payload.get("affected_teams") or "").strip()
    symptoms = str(payload.get("symptoms") or "").strip()
    logcat_raw = str(payload.get("logcat") or "").strip()

    base_slug = _slugify(f"{bug_id}-{title}" if bug_id else title)
    slug = base_slug
    idx = 2
    while (_bugs_dir() / slug).exists():
        slug = f"{base_slug[:58]}-{idx}"
        idx += 1

    bdir = _bugs_dir() / slug
    bdir.mkdir(parents=True, exist_ok=True)
    now = _now_str()
    meta = {
        "slug": slug,
        "title": title,
        "bug_id": bug_id,
        "severity": severity,
        "project": project,
        "aosp_version": aosp_version,
        "affected_teams": affected_teams,
        "created_at": now,
        "updated_at": now,
        "current_stage": "evidence",
        "stages": {
            "evidence": "active",
            "triage": "idle",
            "root_cause": "idle",
            "fix": "idle",
            "verify": "idle",
        },
        "reject_note": "",
        "docs_path": "",
        "pinned": False,
        "archived": False,
    }
    _write_bug_meta(bdir, meta)

    ev_lines = [
        f"# Bug Evidence: {title}",
        "",
        "## 1. Metadata",
        f"- **Bug / RTC / Jira ID:** `{bug_id or 'N/A'}`",
        f"- **Severity:** `{severity}`",
        f"- **Project / Version:** `{project or 'default'}`" + (f" / `{aosp_version}`" if aosp_version else ""),
        f"- **Affected Teams / Modules:** `{affected_teams or 'TBD'}`",
        f"- **Created:** `{now}`",
        "",
        "## 2. Symptoms & Impact",
        symptoms or "- _(Describe the failure symptom, impact, and frequency)_",
        "",
        "## 3. Reproduction Steps",
        "1. _(Step 1)_",
        "2. _(Step 2)_",
        "- **Expected Result:** ...",
        "- **Actual Result:** ...",
        "",
        "## 4. Logcat / Stacktrace / Dumpsys Evidence",
        "```text",
        logcat_raw or "# Paste adb logcat / stacktrace / avc: denied / dumpsys here (or click Pull Logcat)",
        "```",
        "",
    ]
    (bdir / "evidence.md").write_text("\n".join(ev_lines), encoding="utf-8")
    for st in ("triage", "root_cause", "fix", "verify"):
        (bdir / STAGE_FILE_MAP[st]).write_text("", encoding="utf-8")

    return read_bug(slug), ""


def update_bug_artifact(
    slug: str,
    stage: str,
    content: Optional[str] = None,
    stage_state: Optional[str] = None,
) -> Tuple[Optional[dict], str]:
    st = str(stage or "").strip().lower()
    if st not in VALID_BUG_STAGES:
        return None, f"Invalid bug stage '{stage}'. Must be one of: {', '.join(VALID_BUG_STAGES)}"
    try:
        bdir = _bug_dir(slug)
    except ValueError as exc:
        return None, str(exc)
    meta = _read_bug_meta(bdir)
    if not meta:
        return None, f"Bug workspace '{slug}' not found."

    if content is not None:
        (bdir / STAGE_FILE_MAP[st]).write_text(str(content), encoding="utf-8")

    if stage_state:
        sv = str(stage_state).strip().lower()
        if sv in ("idle", "active", "draft", "approved", "done", "failed"):
            meta["stages"][st] = sv
            if sv in ("approved", "done"):
                meta["reject_note"] = ""
                idx = VALID_BUG_STAGES.index(st)
                if idx + 1 < len(VALID_BUG_STAGES):
                    nxt = VALID_BUG_STAGES[idx + 1]
                    if meta["stages"].get(nxt) in (None, "", "idle"):
                        meta["stages"][nxt] = "active"
                    meta["current_stage"] = nxt
                else:
                    meta["current_stage"] = st
    else:
        if meta["stages"].get(st) in (None, "", "idle"):
            meta["stages"][st] = "active"

    _write_bug_meta(bdir, meta)
    return read_bug(slug), ""


def reject_bug_stage(slug: str, stage: str, reason: str = "") -> Tuple[Optional[dict], str]:
    st = str(stage or "").strip().lower()
    if st not in VALID_BUG_STAGES:
        return None, f"Invalid bug stage '{stage}'."
    idx = VALID_BUG_STAGES.index(st)
    if idx == 0:
        return None, "Cannot reject backward from Step 01 (Evidence)."
    try:
        bdir = _bug_dir(slug)
    except ValueError as exc:
        return None, str(exc)
    meta = _read_bug_meta(bdir)
    if not meta:
        return None, f"Bug workspace '{slug}' not found."

    prev_st = VALID_BUG_STAGES[idx - 1]
    meta["stages"][prev_st] = "active"
    for later in VALID_BUG_STAGES[idx:]:
        meta["stages"][later] = "idle"
    meta["current_stage"] = prev_st
    clean_reason = str(reason or "").strip()
    meta["reject_note"] = (
        f"Rejected from {st} -> {prev_st}: {clean_reason}"
        if clean_reason
        else f"Rejected from {st} -> {prev_st} for revision."
    )
    _write_bug_meta(bdir, meta)
    return read_bug(slug), ""


def reopen_bug_final_stage(slug: str) -> Tuple[Optional[dict], str]:
    try:
        bdir = _bug_dir(slug)
    except ValueError as exc:
        return None, str(exc)
    meta = _read_bug_meta(bdir)
    if not meta:
        return None, f"Bug workspace '{slug}' not found."
    meta["stages"]["verify"] = "active"
    meta["current_stage"] = "verify"
    _write_bug_meta(bdir, meta)
    return read_bug(slug), ""


def toggle_bug_fix_task(slug: str, task_index: int, done: Optional[bool] = None) -> Tuple[Optional[dict], str]:
    try:
        bdir = _bug_dir(slug)
    except ValueError as exc:
        return None, str(exc)
    fp = bdir / "fix.md"
    if not fp.is_file():
        return None, "fix.md not found."
    lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
    cur = 0
    changed = False
    for i, ln in enumerate(lines):
        m = re.match(r"^(\s*[-*]\s+\[)([ xX])(\]\s+.*)$", ln)
        if m:
            if cur == int(task_index):
                is_done = m.group(2).lower() == "x"
                new_done = (not is_done) if done is None else bool(done)
                lines[i] = f"{m.group(1)}{'x' if new_done else ' '}{m.group(3)}"
                changed = True
                break
            cur += 1
    if not changed:
        return None, f"Task index {task_index} not found in fix.md."
    fp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    meta = _read_bug_meta(bdir)
    if meta:
        _write_bug_meta(bdir, meta)
    return read_bug(slug), ""


def delete_bug(slug: str) -> Tuple[bool, str]:
    try:
        bdir = _bug_dir(slug)
    except ValueError as exc:
        return False, str(exc)
    if not bdir.is_dir():
        return False, f"Bug workspace '{slug}' not found."
    shutil.rmtree(bdir, ignore_errors=True)
    return True, ""


def _resolve_docs_dir_for_bug(meta: dict) -> Tuple[Optional[Path], str]:
    try:
        from .telua_web_flow import _resolve_docs_dir_for_project
        return _resolve_docs_dir_for_project(str(meta.get("project") or ""))
    except Exception:
        pass
    try:
        import telua_web_docs
        d = telua_web_docs.detect_docs_project_dir(_repo_root())
        if d:
            p = Path(d)
            if p.is_dir():
                return p, ""
    except Exception:
        pass
    fallback = _repo_root() / "docs"
    if fallback.is_dir():
        return fallback, ""
    return None, "Could not locate Sphinx docs directory. Configure docs_path in Projects or create docs/."


def export_bug_to_docs(slug: str) -> Tuple[Optional[dict], str]:
    """Deterministically compile Bug-Fix artifacts into Sphinx .rst under <docs_dir>/bugs/<YY-MM>/bug_<slug>.rst
    and register it in bugs/index.rst + root index.rst toctree.
    """
    bug = read_bug(slug)
    if not bug:
        return None, f"Bug workspace '{slug}' not found."
    meta = bug["meta"]
    arts = bug["artifacts"]

    docs_dir, err = _resolve_docs_dir_for_bug(meta)
    if err or not docs_dir:
        return None, err or "Docs directory not found."

    try:
        from .telua_web_flow import _markdown_to_rst_body
    except ImportError:
        from telua_web_flow import _markdown_to_rst_body

    title = f"Bug Report: {meta.get('title') or slug}"
    underline = "=" * max(len(title), 12)
    rst_lines = [
        title,
        underline,
        "",
        f":Bug ID: ``{meta.get('bug_id') or 'N/A'}``",
        f":Severity: ``{meta.get('severity') or 'P2'}``",
        f":Project: ``{meta.get('project') or 'default'}``",
        f":Affected Teams: ``{meta.get('affected_teams') or 'N/A'}``",
        f":Updated: ``{_now_str()}``",
        "",
    ]

    sections = [
        ("1. Evidence & Reproduction", "evidence"),
        ("2. Integration Triage & Trace", "triage"),
        ("3. Root Cause & Fix Plan", "root_cause"),
        ("4. Fix & Regression Test Checklist", "fix"),
        ("5. Verification & Post-Mortem", "verify"),
    ]
    for sec_title, key in sections:
        body = (arts.get(key) or "").strip()
        if not body:
            continue
        rst_lines.append(sec_title)
        rst_lines.append("-" * len(sec_title))
        rst_lines.append("")
        rst_lines.append(_markdown_to_rst_body(body).rstrip())
        rst_lines.append("")

    rst_content = "\n".join(rst_lines).rstrip() + "\n"

    # Validate Mermaid syntax before saving (reuse strict Mermaid 10.9.8 validator)
    try:
        from .agent_tools import _validate_rst_mermaid_blocks
        mmd_err = _validate_rst_mermaid_blocks(rst_content)
        if mmd_err:
            return None, mmd_err
    except Exception:
        pass

    ym = datetime.now().strftime("%y-%m")
    bugs_docs_root = docs_dir / "bugs"
    target_dir = bugs_docs_root / ym
    target_dir.mkdir(parents=True, exist_ok=True)
    target_file = target_dir / f"bug_{slug}.rst"
    target_file.write_text(rst_content, encoding="utf-8")

    # Ensure bugs/index.rst exists and register <ym>/bug_<slug> in its toctree
    bugs_index = bugs_docs_root / "index.rst"
    if not bugs_index.is_file():
        bugs_index.write_text(
            "Bug Reports & Post-Mortems\n"
            "==========================\n\n"
            ".. toctree::\n"
            "   :maxdepth: 2\n"
            "   :caption: Bug Reports\n\n",
            encoding="utf-8",
        )
    try:
        from .agent_tools import _auto_register_rst_in_toctree
        _auto_register_rst_in_toctree(target_file)
        _auto_register_rst_in_toctree(bugs_index)
    except Exception:
        pass

    rel_doc = target_file.relative_to(docs_dir).as_posix()
    bdir = _bug_dir(slug)
    meta["docs_path"] = str(target_file)
    meta["docs_rel_path"] = rel_doc
    _write_bug_meta(bdir, meta)

    return {
        "ok": True,
        "path": str(target_file),
        "rel_path": rel_doc,
        "docs_dir": str(docs_dir),
    }, ""


def pull_adb_logcat_snippet(lines_limit: int = 120) -> Tuple[str, str]:
    """Best-effort capture of recent Android logcat Error/Warning/Fatal lines via adb."""
    try:
        res = subprocess.run(
            ["adb", "logcat", "-d", "-v", "time", "-t", str(max(20, min(500, int(lines_limit))))],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
        if res.returncode != 0:
            err_msg = (res.stderr or res.stdout or "adb logcat failed").strip()
            return "", err_msg[:300]
        return (res.stdout or "").strip(), ""
    except FileNotFoundError:
        return "", "adb binary not found in PATH."
    except subprocess.TimeoutExpired:
        return "", "adb logcat timed out after 10s."
    except Exception as exc:
        return "", str(exc)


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


def _normalize_log_signature(tag: str, msg: str) -> str:
    s = str(msg or "").strip()
    # Strip volatile tokens: hex addresses, object hashes, UUIDs, timestamps, raw numbers
    s = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", s)
    s = re.sub(r"@[0-9a-fA-F]{4,}", "@<OBJ>", s)
    s = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "<UUID>", s)
    s = re.sub(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "<TIME>", s)
    s = re.sub(r"\b\d+\b", "<N>", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 160:
        s = s[:160] + "…"
    return f"{tag}: {s}" if tag else s


def analyze_logcat_diff(
    ok_text: str,
    fail_text: str,
    tags: str = "",
    keywords: str = "",
    min_level: str = "I",
    max_items: int = 30,
) -> dict:
    """In-memory Differential Logcat Analysis (OK vs FAIL) with tag/keyword/level filtering.

    Produces a compact Markdown summary (~1-4 KB) of:
      1) New errors/warnings appearing ONLY in FAIL
      2) Expected events present in OK but MISSING in FAIL (break-point clues)
      3) Other new events appearing ONLY in FAIL
    """
    tag_list = [t.strip().lower() for t in re.split(r"[,;\s]+", str(tags or "")) if t.strip()]
    kw_list = [k.strip().lower() for k in re.split(r"[,;]+", str(keywords or "")) if k.strip()]
    min_lv = str(min_level or "I").strip().upper()[:1]
    min_rank = _LOG_LEVEL_RANK.get(min_lv, 2)
    cap = max(5, min(80, int(max_items or 30)))

    def _parse(text: str):
        total = 0
        kept = 0
        ordered_sigs: List[str] = []
        sig_info: Dict[str, dict] = {}
        for raw_ln in str(text or "").splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            total += 1
            m = _LOGCAT_THREADTIME_RE.match(ln)
            if m:
                lv, tag, msg = m.group(1), m.group(2).strip(), m.group(3).strip()
            else:
                lv, tag, msg = "I", "", ln

            is_err = (lv in ("E", "F", "A")) or bool(_ERROR_HINT_RE.search(ln))
            rank = _LOG_LEVEL_RANK.get(lv, 2)
            if rank < min_rank and not is_err:
                continue
            if tag_list:
                t_low = tag.lower()
                if not any(t in t_low for t in tag_list):
                    continue
            if kw_list:
                ln_low = ln.lower()
                if not any(k in ln_low for k in kw_list):
                    continue

            kept += 1
            sig = _normalize_log_signature(tag, msg)
            if sig not in sig_info:
                ordered_sigs.append(sig)
                sig_info[sig] = {"count": 1, "level": lv, "is_err": is_err, "sample": ln[:220]}
            else:
                sig_info[sig]["count"] += 1
                if is_err:
                    sig_info[sig]["is_err"] = True
        return total, kept, ordered_sigs, sig_info

    ok_total, ok_kept, ok_order, ok_map = _parse(ok_text)
    fail_total, fail_kept, fail_order, fail_map = _parse(fail_text)

    only_fail_errors = []
    only_fail_other = []
    for sig in fail_order:
        if sig in ok_map:
            continue
        info = fail_map[sig]
        entry = {"sig": sig, "count": info["count"], "level": info["level"], "sample": info["sample"]}
        if info["is_err"] or info["level"] in ("W", "E", "F", "A"):
            only_fail_errors.append(entry)
        else:
            only_fail_other.append(entry)

    missing_in_fail = []
    for sig in ok_order:
        if sig in fail_map:
            continue
        info = ok_map[sig]
        missing_in_fail.append({"sig": sig, "count": info["count"], "level": info["level"], "sample": info["sample"]})

    filter_desc = f"min_level={min_lv}"
    if tag_list:
        filter_desc += f", tags={','.join(tag_list)}"
    if kw_list:
        filter_desc += f", keywords={','.join(kw_list)}"

    md = [
        "### ⚖️ Differential Logcat Summary (OK vs FAIL)",
        f"- **Filter:** `{filter_desc}`",
        f"- **Lines scanned:** OK `{ok_kept}/{ok_total}` kept · FAIL `{fail_kept}/{fail_total}` kept",
        f"- **Findings:** `{len(only_fail_errors)}` error/warn-only in FAIL · `{len(missing_in_fail)}` expected events missing in FAIL",
        "",
        "#### 🔴 1. New Errors / Warnings (Only in FAIL)",
    ]
    if only_fail_errors:
        for e in only_fail_errors[:cap]:
            md.append(f"- `[{e['level']}]` (×{e['count']}) `{e['sample']}`")
    else:
        md.append("- _(None detected under current filter)_")

    md.append("")
    md.append("#### 🟡 2. Missing Events (Present in OK, Disappeared in FAIL)")
    if missing_in_fail:
        for e in missing_in_fail[:cap]:
            md.append(f"- `[{e['level']}]` (×{e['count']}) `{e['sample']}`")
    else:
        md.append("- _(None detected under current filter)_")

    if only_fail_other:
        md.append("")
        md.append("#### 🔵 3. Other New Events (Only in FAIL)")
        for e in only_fail_other[: max(5, cap // 2)]:
            md.append(f"- `[{e['level']}]` (×{e['count']}) `{e['sample']}`")

    return {
        "ok_lines_total": ok_total,
        "ok_lines_kept": ok_kept,
        "fail_lines_total": fail_total,
        "fail_lines_kept": fail_kept,
        "new_error_count": len(only_fail_errors),
        "missing_event_count": len(missing_in_fail),
        "only_fail_errors": only_fail_errors[:cap],
        "missing_in_fail": missing_in_fail[:cap],
        "markdown": "\n".join(md) + "\n",
    }


# ==============================================================================
# AI Agent Tools (bug_read_context / bug_write_artifact)
# ==============================================================================

def _tool_bug_read_context(args: dict) -> str:
    slug = str(args.get("slug") or "").strip()
    stage = str(args.get("stage") or "").strip().lower()
    if not slug:
        bugs = list_bugs()
        if not bugs:
            return "[INFO] No Bug workspaces exist yet. Create one in the 🐛 Bugs tab first."
        lines = ["Available Bug Workspaces:"]
        for b in bugs[:15]:
            lines.append(f"- slug=`{b['slug']}` | [{b.get('severity','P2')}] {b.get('title')} (stage={b.get('current_stage')})")
        return "\n".join(lines)

    bug = read_bug(slug)
    if not bug:
        return f"[ERROR] Bug workspace '{slug}' not found."
    meta = bug["meta"]
    arts = bug["artifacts"]
    out = [
        f"# Active Bug Context: {meta['title']} (slug={meta['slug']})",
        f"- Bug ID: {meta.get('bug_id') or 'N/A'} | Severity: {meta.get('severity')} | Project: {meta.get('project') or 'default'} | Version: {meta.get('aosp_version') or 'auto'}",
        f"- Affected Teams: {meta.get('affected_teams') or 'N/A'} | Current Stage: {meta.get('current_stage')}",
        f"- Stage States: {json.dumps(meta.get('stages', {}))}",
    ]
    if meta.get("reject_note"):
        out.append(f"- ⚠️ REJECT NOTE (must address): {meta['reject_note']}")
    for st in VALID_BUG_STAGES:
        txt = (arts.get(st) or "").strip()
        if txt:
            out.append(f"\n--- {STAGE_FILE_MAP[st]} ({st}) ---\n{txt[:12000]}")
    if stage in DEFAULT_BUG_TEMPLATES:
        out.append(f"\n--- Active Bug Template for stage='{stage}' ---\n{DEFAULT_BUG_TEMPLATES[stage]}")
    return "\n".join(out)


def _tool_bug_write_artifact(args: dict) -> str:
    slug = str(args.get("slug") or "").strip()
    stage = str(args.get("stage") or "").strip().lower()
    content = args.get("content")
    if not slug or stage not in VALID_BUG_STAGES or content is None:
        return f"[ERROR] Required args: slug, stage ({'/'.join(VALID_BUG_STAGES)}), content."
    bug, err = update_bug_artifact(slug, stage, content=str(content))
    if err or not bug:
        return f"[ERROR] {err or 'Failed to save bug artifact.'}"
    return f"[SUCCESS] Saved {STAGE_FILE_MAP[stage]} for bug '{slug}' ({len(str(content))} chars)."


# ==============================================================================
# Flask Blueprint Routes (/api/bugs/...)
# ==============================================================================

@bugs_bp.get("/api/bugs")
def api_bugs_list():
    q = request.args.get("q", "")
    sev = request.args.get("severity", "")
    inc_arch = str(request.args.get("include_archived", "")).lower() in ("1", "true", "yes")
    items = list_bugs(query=q, severity=sev, include_archived=inc_arch)
    return jsonify({"ok": True, "bugs": items, "count": len(items), "templates": DEFAULT_BUG_TEMPLATES})


@bugs_bp.post("/api/bugs")
def api_bugs_create():
    data = request.get_json(silent=True) or {}
    bug, err = create_bug(data)
    if err or not bug:
        return jsonify({"ok": False, "error": err or "Failed to create bug."}), 400
    return jsonify({"ok": True, "bug": bug, "bugs": list_bugs()})


@bugs_bp.get("/api/bugs/<slug>")
def api_bugs_get(slug: str):
    bug = read_bug(slug)
    if not bug:
        return jsonify({"ok": False, "error": f"Bug '{slug}' not found."}), 404
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.delete("/api/bugs/<slug>")
def api_bugs_delete(slug: str):
    ok, err = delete_bug(slug)
    if not ok:
        return jsonify({"ok": False, "error": err}), 404
    return jsonify({"ok": True, "bugs": list_bugs()})


@bugs_bp.post("/api/bugs/<slug>/artifact")
def api_bugs_save_artifact(slug: str):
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
    data = request.get_json(silent=True) or {}
    bug, err = reject_bug_stage(slug, str(data.get("stage") or ""), str(data.get("reason") or ""))
    if err or not bug:
        return jsonify({"ok": False, "error": err or "Failed to reject stage."}), 400
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.post("/api/bugs/<slug>/reopen")
def api_bugs_reopen(slug: str):
    bug, err = reopen_bug_final_stage(slug)
    if err or not bug:
        return jsonify({"ok": False, "error": err or "Failed to re-open bug."}), 400
    return jsonify({"ok": True, "bug": bug})


@bugs_bp.post("/api/bugs/<slug>/toggle-task")
def api_bugs_toggle_task(slug: str):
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
    res, err = export_bug_to_docs(slug)
    if err or not res:
        return jsonify({"ok": False, "error": err or "Failed to export bug to Docs."}), 400
    return jsonify({"ok": True, **res, "bug": read_bug(slug)})


@bugs_bp.post("/api/bugs/<slug>/pull-logcat")
def api_bugs_pull_logcat(slug: str):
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
