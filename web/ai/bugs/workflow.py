"""5-stage Bug-Fix triage CRUD, Sphinx docs export & AI agent tools extracted from telua_web_bugs.py."""

from datetime import datetime
import json
import re
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_DONE_STATES = ("approved", "done")


def _bugs_facade():
    """Late import of telua_web_bugs so unittest mock.patch on telua_web_bugs always applies."""
    from .. import telua_web_bugs as bm
    return bm


def read_bug(slug: str) -> Optional[dict]:
    _bm = _bugs_facade()
    STAGE_FILE_MAP = _bm.STAGE_FILE_MAP
    _bug_dir = _bm._bug_dir
    _count_fix_tasks = _bm._count_fix_tasks
    _extract_referenced_files = _bm._extract_referenced_files
    _read_bug_meta = _bm._read_bug_meta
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
    _bm = _bugs_facade()
    _bugs_dir = _bm._bugs_dir
    _count_fix_tasks = _bm._count_fix_tasks
    _read_bug_meta = _bm._read_bug_meta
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
    out.sort(key=lambda m: (1 if m.get("pinned") else 0, str(m.get("updated_at") or "")), reverse=True)
    return out


def create_bug(payload: dict) -> Tuple[Optional[dict], str]:
    _bm = _bugs_facade()
    STAGE_FILE_MAP = _bm.STAGE_FILE_MAP
    VALID_SEVERITIES = _bm.VALID_SEVERITIES
    _bugs_dir = _bm._bugs_dir
    _now_str = _bm._now_str
    _slugify = _bm._slugify
    _write_bug_meta = _bm._write_bug_meta
    read_bug = _bm.read_bug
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
    _bm = _bugs_facade()
    STAGE_FILE_MAP = _bm.STAGE_FILE_MAP
    VALID_BUG_STAGES = _bm.VALID_BUG_STAGES
    _bug_dir = _bm._bug_dir
    _read_bug_meta = _bm._read_bug_meta
    _write_bug_meta = _bm._write_bug_meta
    read_bug = _bm.read_bug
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

    # Backend stage gating (mirrors UI): approved stages are read-only, and approval must follow stage order.
    cur_state = str(meta["stages"].get(st) or "idle").lower()
    sv_req = str(stage_state or "").strip().lower()
    if content is not None and cur_state in _DONE_STATES:
        return None, (
            f"Stage '{st}' is approved (read-only). Reject back from the next stage "
            f"(or re-open Step 05) before editing."
        )
    if sv_req in _DONE_STATES:
        idx_req = VALID_BUG_STAGES.index(st)
        pending = [p for p in VALID_BUG_STAGES[:idx_req] if str(meta["stages"].get(p) or "").lower() not in _DONE_STATES]
        if pending:
            return None, f"Cannot approve '{st}' before previous stage(s) are approved: {', '.join(pending)}."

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
    _bm = _bugs_facade()
    VALID_BUG_STAGES = _bm.VALID_BUG_STAGES
    _bug_dir = _bm._bug_dir
    _read_bug_meta = _bm._read_bug_meta
    _write_bug_meta = _bm._write_bug_meta
    read_bug = _bm.read_bug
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
    _bm = _bugs_facade()
    _bug_dir = _bm._bug_dir
    _read_bug_meta = _bm._read_bug_meta
    _write_bug_meta = _bm._write_bug_meta
    read_bug = _bm.read_bug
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
    _bm = _bugs_facade()
    _bug_dir = _bm._bug_dir
    _read_bug_meta = _bm._read_bug_meta
    _write_bug_meta = _bm._write_bug_meta
    read_bug = _bm.read_bug
    try:
        bdir = _bug_dir(slug)
    except ValueError as exc:
        return None, str(exc)
    fp = bdir / "fix.md"
    if not fp.is_file():
        return None, "fix.md not found."
    cur_meta = _read_bug_meta(bdir)
    if cur_meta and str(cur_meta.get("stages", {}).get("fix") or "").lower() in _DONE_STATES:
        return None, "Stage 'fix' is approved (read-only). Reject back from the next stage before toggling tasks."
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
    _bm = _bugs_facade()
    _bug_dir = _bm._bug_dir
    try:
        bdir = _bug_dir(slug)
    except ValueError as exc:
        return False, str(exc)
    if not bdir.is_dir():
        return False, f"Bug workspace '{slug}' not found."
    shutil.rmtree(bdir, ignore_errors=True)
    return True, ""


def _resolve_docs_dir_for_bug(meta: dict) -> Tuple[Optional[Path], str]:
    _bm = _bugs_facade()
    _repo_root = _bm._repo_root
    try:
        from ..telua_web_flow import _resolve_docs_dir_for_project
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
    _bm = _bugs_facade()
    _bug_dir = _bm._bug_dir
    _now_str = _bm._now_str
    _resolve_docs_dir_for_bug = _bm._resolve_docs_dir_for_bug
    _write_bug_meta = _bm._write_bug_meta
    read_bug = _bm.read_bug
    bug = read_bug(slug)
    if not bug:
        return None, f"Bug workspace '{slug}' not found."
    meta = bug["meta"]
    arts = bug["artifacts"]

    docs_dir, err = _resolve_docs_dir_for_bug(meta)
    if err or not docs_dir:
        return None, err or "Docs directory not found."

    try:
        from ..telua_web_flow import _markdown_to_rst_body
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
        from ..agent_tools import _validate_rst_mermaid_blocks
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
        from ..agent_tools import _auto_register_rst_in_toctree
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


def _tool_bug_read_context(args: dict) -> str:
    _bm = _bugs_facade()
    DEFAULT_BUG_TEMPLATES = _bm.DEFAULT_BUG_TEMPLATES
    STAGE_FILE_MAP = _bm.STAGE_FILE_MAP
    VALID_BUG_STAGES = _bm.VALID_BUG_STAGES
    list_bugs = _bm.list_bugs
    read_bug = _bm.read_bug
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
    _bm = _bugs_facade()
    STAGE_FILE_MAP = _bm.STAGE_FILE_MAP
    VALID_BUG_STAGES = _bm.VALID_BUG_STAGES
    update_bug_artifact = _bm.update_bug_artifact
    slug = str(args.get("slug") or "").strip()
    stage = str(args.get("stage") or "").strip().lower()
    content = args.get("content")
    if not slug or stage not in VALID_BUG_STAGES or content is None:
        return f"[ERROR] Required args: slug, stage ({'/'.join(VALID_BUG_STAGES)}), content."
    bug, err = update_bug_artifact(slug, stage, content=str(content))
    if err or not bug:
        return f"[ERROR] {err or 'Failed to save bug artifact.'}"
    return f"[SUCCESS] Saved {STAGE_FILE_MAP[stage]} for bug '{slug}' ({len(str(content))} chars)."

