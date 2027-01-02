"""Spec-Kit storage, config, constitution, upstream sync, and feature CRUD."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_FLOW_LOCK = threading.Lock()
_SYNC_LOCK = threading.Lock()
_ACTIVE_CONTEXT: Dict[str, str] = {"slug": "", "stage": "specify"}


def _atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text via temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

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
    return Path(__file__).resolve().parent.parent.parent.parent


def _speckit_dir() -> Path:
    d = _repo_root() / "config" / "overlay" / "speckit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now_iso() -> str:
    from ..ai_utils import now_iso
    return now_iso(utc=True)


def _sha1_short(text: str) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8", errors="replace")).hexdigest()[:12]


def _slugify(raw: str) -> str:
    from ..ai_utils import slugify
    return slugify(raw, sep="_", fallback_prefix="feature", max_len=64)


def _safe_feature_dir(slug: str) -> Tuple[Optional[Path], str]:
    raw = str(slug or "").strip()
    if not raw or not re.fullmatch(r"[a-zA-Z0-9_-]+", raw) or raw in ("upstream", "templates"):
        return None, "Invalid feature slug."
    base = _speckit_dir().resolve()
    target = (base / raw).resolve()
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
        _atomic_write_text(p, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        upstream_dir = _speckit_dir() / "upstream"
        cfg["upstream_cloned"] = (upstream_dir / ".git").exists() or upstream_dir.is_dir()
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
    r"\n*---\n\*Last updated:\s*\d{2}:\d{2}\s+\d{2}/\d{2}/\d{4}\*\s*"
)


def _stamp_artifact_footer(content: str) -> str:
    """Append or refresh a single `*Last updated: HH:MM dd/mm/yyyy*` footer at the end of a Flow artifact."""
    txt = str(content or "")
    if not txt.strip():
        return txt
    body = _ARTIFACT_FOOTER_RE.sub("\n", txt).rstrip()
    ts = datetime.now().strftime("%H:%M %d/%m/%Y")
    return f"{body}\n\n---\n*Last updated: {ts}*\n"


def save_constitution(content: str) -> str:
    with _FLOW_LOCK:
        p = _speckit_dir() / "constitution.md"
        txt = _stamp_artifact_footer(str(content or ""))
        _atomic_write_text(p, txt)
        return txt


def sync_upstream_speckit() -> Tuple[bool, dict, str]:
    """Shallow-clone or fast-forward pull github/spec-kit into config/overlay/speckit/upstream/."""
    cfg = get_flow_config()
    url = str(cfg.get("upstream_url") or _DEFAULT_FLOW_CFG["upstream_url"]).strip()
    if not url.startswith(("https://", "http://", "git@")):
        return False, {}, "Invalid upstream_url (expected https:// or git@ URL)."

    if not _SYNC_LOCK.acquire(blocking=False):
        return False, {}, "Upstream Spec-Kit sync is already in progress."

    upstream = _speckit_dir() / "upstream"
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        if (upstream / ".git").exists():
            proc = subprocess.run(
                ["git", "-C", str(upstream), "pull", "--ff-only", "--depth", "1"],
                capture_output=True,
                text=True,
                timeout=45,
                env=git_env,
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
                env=git_env,
            )
            action = "clone"
    except FileNotFoundError:
        return False, {}, "git binary not found in PATH."
    except subprocess.TimeoutExpired:
        return False, {}, "Timed out syncing upstream Spec-Kit repository (check network/proxy)."
    except Exception as exc:
        return False, {}, str(exc)
    finally:
        _SYNC_LOCK.release()

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "git command failed").strip()[:400]
        return False, {}, f"Spec-Kit upstream {action} failed: {err}"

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
        from ..telua_web_tasks import update_task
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
    artifact_mtimes: Dict[str, float] = {}
    for art in VALID_ARTIFACTS:
        p = fdir / f"{art}.md"
        if p.is_file():
            artifacts[art] = p.read_text(encoding="utf-8", errors="replace")
            try:
                artifact_mtimes[art] = float(p.stat().st_mtime)
            except OSError:
                artifact_mtimes[art] = 0.0
        else:
            artifacts[art] = ""
            artifact_mtimes[art] = 0.0

    spec_hash = _sha1_short(artifacts["spec"])
    plan_spec_hash = str(meta.get("plan_spec_hash") or "")
    tasks_spec_hash = str(meta.get("tasks_spec_hash") or "")

    outdated = {
        "plan": bool(artifacts["plan"].strip() and plan_spec_hash and plan_spec_hash != spec_hash),
        "tasks": bool(artifacts["tasks"].strip() and tasks_spec_hash and tasks_spec_hash != spec_hash),
    }

    done_cnt = len(re.findall(r"^\s*[-*]\s+\[[xX]\]", artifacts["tasks"], flags=re.MULTILINE))
    todo_cnt = len(re.findall(r"^\s*[-*]\s+\[ \]", artifacts["tasks"], flags=re.MULTILINE))
    total_cnt = done_cnt + todo_cnt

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
    meta["artifact_mtimes"] = artifact_mtimes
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

    if source_type == "rtc" and rtc_id:
        try:
            from ..ai_rtc import fetch_rtc_work_item_detail, fetch_rtc_work_item_comments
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

    elif source_type == "gerrit" and gerrit_cl:
        try:
            from ..ai_gerrit import fetch_gerrit_change_detail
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

    elif source_type == "task" and task_id:
        try:
            from ..telua_web_tasks import list_tasks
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
    expected_mtime: Optional[float] = None,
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
            art_path = fdir / f"{art}.md"
            if expected_mtime is not None and art_path.is_file():
                try:
                    cur_mtime = float(art_path.stat().st_mtime)
                    if abs(cur_mtime - float(expected_mtime)) > 1e-3:
                        return None, f"CONFLICT: `{slug}/{art}.md` was modified on disk (e.g. by AI Agent). Reload or Force Save."
                except (OSError, TypeError, ValueError):
                    pass
            stamped = _stamp_artifact_footer(str(content))
            _atomic_write_text(art_path, stamped)

        spec_text = (fdir / "spec.md").read_text(encoding="utf-8", errors="replace") if (fdir / "spec.md").is_file() else ""
        spec_hash = _sha1_short(spec_text)

        if art == "plan" and content is not None and str(content).strip():
            meta["plan_spec_hash"] = spec_hash
        if art == "tasks" and content is not None and str(content).strip():
            meta["tasks_spec_hash"] = spec_hash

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
        _atomic_write_text(meta_file, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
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
        states[prev_stage] = "draft"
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
