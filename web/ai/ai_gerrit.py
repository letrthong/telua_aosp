#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# ai_gerrit.py — Gerrit Code Review & HTTPS Git Integration for Telua AI Agent
#   - Authenticates via HTTPS Basic Auth (Gerrit Username + HTTP Password)
#   - Supports Gerrit REST API (/a/accounts/self, /a/changes/, /detail, /comments)
#   - Provides HTTPS auth headers for MCP Knowledge `git clone` / `git pull`
#   - Optional `verify_ssl: false` for internal corporate Gerrit CAs
#
# Config stored privately in: config/overlay/ai_agent/ai_gerrit.json (git-ignored)
# Uses Python stdlib only (urllib.request, ssl, base64, json) — zero extra deps.
# ==============================================================================

import base64
import hashlib
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file
from .ai_notify import _mask_secret

_GERRIT_LOCK = threading.Lock()

_DEFAULT_GERRIT_CFG = {
    "enabled": False,
    "base_url": "",
    "username": "",
    "http_password": "",
    "verify_ssl": True,
    "allow_review_docs": True,
}


def _gerrit_cfg_file() -> Path:
    return _ai_overlay_file("ai_gerrit.json")


def get_ai_gerrit_config() -> dict:
    """Load private Gerrit HTTPS config from config/overlay/ai_agent/ai_gerrit.json."""
    with _GERRIT_LOCK:
        p = _gerrit_cfg_file()
        cfg = dict(_DEFAULT_GERRIT_CFG)
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass
        return cfg


def get_ai_gerrit_public_config() -> dict:
    """Return Gerrit config safe for UI display (HTTP password masked)."""
    cfg = get_ai_gerrit_config()
    pw = str(cfg.get("http_password") or "")
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "base_url": str(cfg.get("base_url") or ""),
        "username": str(cfg.get("username") or ""),
        "has_password": bool(pw),
        "http_password_masked": _mask_secret(pw),
        "verify_ssl": bool(cfg.get("verify_ssl", True)),
        "allow_review_docs": bool(cfg.get("allow_review_docs", True)),
    }


def save_ai_gerrit_config(updates: dict) -> dict:
    """Persist Gerrit HTTPS configuration into config/overlay/ai_agent/ai_gerrit.json."""
    if not isinstance(updates, dict):
        return get_ai_gerrit_config()
    with _GERRIT_LOCK:
        p = _gerrit_cfg_file()
        cfg = dict(_DEFAULT_GERRIT_CFG)
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass

        if "enabled" in updates:
            cfg["enabled"] = bool(updates["enabled"])
        if "verify_ssl" in updates:
            cfg["verify_ssl"] = bool(updates["verify_ssl"])
        if "allow_review_docs" in updates:
            cfg["allow_review_docs"] = bool(updates["allow_review_docs"])
        if "base_url" in updates:
            cfg["base_url"] = str(updates["base_url"] or "").strip().rstrip("/")
        if "username" in updates:
            cfg["username"] = str(updates["username"] or "").strip()
        if updates.get("clear_password"):
            cfg["http_password"] = ""
        elif "http_password" in updates and str(updates["http_password"] or "").strip():
            cfg["http_password"] = str(updates["http_password"]).strip()

        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return cfg


def _resolve_gerrit_creds(
    base_url: Optional[str] = None,
    username: Optional[str] = None,
    http_password: Optional[str] = None,
    verify_ssl: Optional[bool] = None,
) -> Tuple[dict, str]:
    cfg = get_ai_gerrit_config()
    url = (base_url or "").strip().rstrip("/") or str(cfg.get("base_url") or "").strip().rstrip("/")
    user = (username or "").strip() or str(cfg.get("username") or "").strip()
    pw = (http_password or "").strip() or str(cfg.get("http_password") or "").strip()
    vssl = bool(cfg.get("verify_ssl", True)) if verify_ssl is None else bool(verify_ssl)
    if not url:
        return {}, "Missing Gerrit Server URL (e.g. https://gerrit.company.com)."
    if not url.startswith(("https://", "http://")):
        return {}, "Gerrit Server URL must start with https:// (or http://)."
    if not user:
        return {}, "Missing Gerrit Username."
    if not pw:
        return {}, "Missing Gerrit HTTP Password (generate in Gerrit -> Settings -> HTTP Credentials)."
    return {
        "base_url": url,
        "username": user,
        "http_password": pw,
        "verify_ssl": vssl,
    }, ""


def get_gerrit_git_auth_args(repo_url: str) -> Tuple[List[str], str]:
    """If `repo_url` matches the configured Gerrit host, return (git_extra_args, secret_to_redact)."""
    cfg = get_ai_gerrit_config()
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    user = str(cfg.get("username") or "").strip()
    pw = str(cfg.get("http_password") or "").strip()
    if not (base and user and pw and repo_url.lower().startswith(("https://", "http://"))):
        return [], ""

    try:
        repo_host = (urllib.parse.urlparse(repo_url).hostname or "").lower()
        gerrit_host = (urllib.parse.urlparse(base).hostname or "").lower()
    except Exception:
        return [], ""

    if not repo_host or repo_host != gerrit_host:
        return [], ""

    b64 = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    args = ["-c", f"http.extraHeader=Authorization: Basic {b64}"]
    if not cfg.get("verify_ssl", True):
        args.extend(["-c", "http.sslVerify=false"])
    return args, pw


def _gerrit_request(
    path: str,
    creds: dict,
    method: str = "GET",
    payload: Optional[dict] = None,
) -> Tuple[bool, object, str]:
    """Call Gerrit REST API (/a/...) with HTTPS Basic Auth and strip Gerrit's XSSI prefix `)]}'`."""
    base = creds["base_url"].rstrip("/")
    rel = path if path.startswith("/") else f"/{path}"
    if not rel.startswith("/a/"):
        rel = f"/a{rel}"
    url = f"{base}{rel}"

    b64 = base64.b64encode(f"{creds['username']}:{creds['http_password']}".encode("utf-8")).decode("ascii")
    headers = {
        "Authorization": f"Basic {b64}",
        "Accept": "application/json",
        "User-Agent": "Telua-AI-Agent",
    }
    body_bytes = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=UTF-8"
        body_bytes = json.dumps(payload).encode("utf-8")

    ctx = ssl.create_default_context()
    if not creds.get("verify_ssl", True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace").lstrip()
            # Gerrit prepends ")]}'\n" to every JSON response for XSSI protection
            if raw.startswith(")]}'"):
                raw = raw[4:].lstrip()
            return True, (json.loads(raw) if raw else {}), ""
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False, {}, "HTTP 401 Unauthorized: check Gerrit Username & HTTP Password."
        if exc.code == 403:
            return False, {}, f"HTTP 403 Forbidden: {exc.reason}"
        return False, {}, f"Gerrit HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        hint = " (Hint: if using an internal corporate CA, uncheck 'Verify SSL'.)" if "CERTIFICATE_VERIFY_FAILED" in str(exc) else ""
        return False, {}, f"{exc}{hint}"


def _gerrit_request_raw(path: str, creds: dict) -> Tuple[bool, str, str]:
    """Call Gerrit REST API (/a/...) and return raw text (used for base64 /content endpoints)."""
    base = creds["base_url"].rstrip("/")
    rel = path if path.startswith("/") else f"/{path}"
    if not rel.startswith("/a/"):
        rel = f"/a{rel}"
    url = f"{base}{rel}"

    b64 = base64.b64encode(f"{creds['username']}:{creds['http_password']}".encode("utf-8")).decode("ascii")
    headers = {
        "Authorization": f"Basic {b64}",
        "Accept": "text/plain",
        "User-Agent": "Telua-AI-Agent",
    }
    ctx = ssl.create_default_context()
    if not creds.get("verify_ssl", True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, raw, ""
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False, "", "HTTP 401 Unauthorized: check Gerrit Username & HTTP Password."
        if exc.code == 404:
            return False, "", "HTTP 404 Not Found: file or revision does not exist on Gerrit."
        return False, "", f"Gerrit HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        hint = " (Hint: if using an internal corporate CA, uncheck 'Verify SSL'.)" if "CERTIFICATE_VERIFY_FAILED" in str(exc) else ""
        return False, "", f"{exc}{hint}"


def test_gerrit_connection(
    base_url: Optional[str] = None,
    username: Optional[str] = None,
    http_password: Optional[str] = None,
    verify_ssl: Optional[bool] = None,
) -> Tuple[bool, str]:
    """Verify Gerrit HTTPS credentials via GET /a/accounts/self."""
    creds, err = _resolve_gerrit_creds(base_url, username, http_password, verify_ssl)
    if err:
        return False, err
    ok, data, err = _gerrit_request("/a/accounts/self", creds)
    if not ok:
        return False, err
    if not isinstance(data, dict):
        return False, "Unexpected response from Gerrit /a/accounts/self."
    name = data.get("name") or data.get("username") or creds["username"]
    mail = data.get("email") or ""
    label = f"{name} <{mail}>" if mail else name
    return True, f"Authenticated on Gerrit as {label}"


def _fmt_gerrit_ts(raw_ts: str) -> str:
    s = str(raw_ts or "").split(".")[0].strip()
    if not s:
        return ""
    try:
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%d/%m %H:%M:%S")
    except Exception:
        return s[:16]


def _extract_label_score(labels: dict, name: str) -> str:
    lbl = (labels or {}).get(name) or {}
    if lbl.get("rejected"):
        return "-2"
    if lbl.get("approved"):
        return "+2"
    if lbl.get("disliked"):
        return "-1"
    if lbl.get("recommended"):
        return "+1"
    val = lbl.get("value")
    if isinstance(val, int) and val != 0:
        return f"+{val}" if val > 0 else str(val)
    return ""


def fetch_gerrit_changes(
    query: str = "status:open owner:self",
    limit: int = 15,
) -> Tuple[bool, List[Dict], str]:
    """Query Gerrit CLs via GET /a/changes/."""
    creds, err = _resolve_gerrit_creds()
    if err:
        return False, [], err

    limit = max(1, min(int(limit or 15), 40))
    q = (query or "").strip() or "status:open owner:self"
    qs = urllib.parse.urlencode([
        ("q", q),
        ("n", str(limit)),
        ("o", "LABELS"),
        ("o", "DETAILED_ACCOUNTS"),
    ])
    ok, data, err = _gerrit_request(f"/a/changes/?{qs}", creds)
    if not ok:
        return False, [], err
    if not isinstance(data, list):
        return False, [], "Unexpected response format from Gerrit /a/changes/."

    base = creds["base_url"].rstrip("/")
    results = []
    for ch in data:
        if not isinstance(ch, dict):
            continue
        num = ch.get("_number")
        labels = ch.get("labels") or {}
        owner = (ch.get("owner") or {}).get("name") or (ch.get("owner") or {}).get("username") or ""
        results.append({
            "number": num,
            "id": str(ch.get("id") or ""),
            "project": str(ch.get("project") or ""),
            "branch": str(ch.get("branch") or ""),
            "subject": str(ch.get("subject") or ""),
            "status": str(ch.get("status") or ""),
            "owner": owner,
            "updated": _fmt_gerrit_ts(ch.get("updated") or ""),
            "cr": _extract_label_score(labels, "Code-Review"),
            "verified": _extract_label_score(labels, "Verified"),
            "insertions": int(ch.get("insertions") or 0),
            "deletions": int(ch.get("deletions") or 0),
            "url": f"{base}/c/{ch.get('project', '')}/+/{num}" if num else base,
        })
    return True, results, ""


def extract_rtc_ids(text: str) -> List[str]:
    """Extract unique numeric IBM RTC Work Item IDs from Gerrit subject/commit messages (e.g. RTC-12345, RTC #12345, WI-12345)."""
    s = str(text or "")
    if not s:
        return []
    found: List[str] = []
    seen = set()
    patterns = (
        r"\b(?:RTC|WI|WorkItem)\s*[-#:]?\s*(\d{4,10})\b",
        r"/workitems/(\d{4,10})\b",
        r"viewWorkItem&(?:amp;)?id=(\d{4,10})\b",
    )
    for pat in patterns:
        for m in re.finditer(pat, s, flags=re.IGNORECASE):
            wid = m.group(1)
            if wid not in seen:
                seen.add(wid)
                found.append(wid)
    return found


def fetch_gerrit_change_detail(change_id: str) -> Tuple[bool, dict, str]:
    """Fetch full details, commit message, linked RTC IDs, and inline review comments for one Gerrit CL."""
    creds, err = _resolve_gerrit_creds()
    if err:
        return False, {}, err
    cid = str(change_id or "").strip()
    if not cid:
        return False, {}, "Missing Gerrit change number or Change-Id."

    enc_id = urllib.parse.quote(cid, safe="")
    ok, detail, err = _gerrit_request(
        f"/a/changes/{enc_id}/detail?o=CURRENT_REVISION&o=CURRENT_FILES&o=CURRENT_COMMIT",
        creds,
    )
    if not ok or not isinstance(detail, dict):
        return False, {}, err or "Failed to load Gerrit change detail."

    ok_c, comments_raw, _ = _gerrit_request(f"/a/changes/{enc_id}/comments", creds)
    comments = []
    if ok_c and isinstance(comments_raw, dict):
        for fpath, clist in comments_raw.items():
            for c in (clist or [])[-8:]:
                if not isinstance(c, dict):
                    continue
                author = (c.get("author") or {}).get("name") or "reviewer"
                comments.append({
                    "file": fpath,
                    "line": c.get("line") or 0,
                    "author": author,
                    "updated": _fmt_gerrit_ts(c.get("updated") or ""),
                    "message": str(c.get("message") or "").strip()[:2000],
                    "unresolved": bool(c.get("unresolved", False)),
                })

    revs = detail.get("revisions") or {}
    cur_rev = detail.get("current_revision") or ""
    cur_rev_obj = revs.get(cur_rev) or {}
    files = list((cur_rev_obj.get("files") or {}).keys())[:100]
    commit_msg = str(((cur_rev_obj.get("commit") or {}).get("message")) or "").strip()
    subject = str(detail.get("subject") or "")
    rtc_ids = extract_rtc_ids(f"{subject}\n{commit_msg}")
    labels = detail.get("labels") or {}
    return True, {
        "number": detail.get("_number"),
        "project": detail.get("project"),
        "branch": detail.get("branch"),
        "subject": subject,
        "commit_message": commit_msg[:3000],
        "rtc_ids": rtc_ids,
        "status": detail.get("status"),
        "owner": (detail.get("owner") or {}).get("name") or "",
        "updated": _fmt_gerrit_ts(detail.get("updated") or ""),
        "cr": _extract_label_score(labels, "Code-Review"),
        "verified": _extract_label_score(labels, "Verified"),
        "files": files,
        "comments": comments[-25:],
    }, ""


# ==============================================================================
# AI Agent Tools (gerrit_list_changes / gerrit_get_change_detail)
# ==============================================================================

def _tool_gerrit_list_changes(args: dict) -> str:
    """List or search Gerrit CLs via HTTPS REST API."""
    cfg = get_ai_gerrit_config()
    if not cfg.get("enabled"):
        return "[ERROR] Gerrit integration is disabled. Enable and configure it in AI Config -> MCP & Knowledge -> Gerrit HTTPS."
    query = str(args.get("query") or "status:open owner:self").strip()
    limit = max(1, min(int(args.get("limit") or 15), 50))
    ok, items, err = fetch_gerrit_changes(query=query, limit=limit)
    if not ok:
        return f"[ERROR] Gerrit query failed: {err}"
    if not items:
        return f"(No Gerrit changes found for query: {query})"
    lines = [f"Found {len(items)} Gerrit CL(s) for `{query}`:"]
    for ch in items:
        scores = " ".join(x for x in [f"CR:{ch['cr']}" if ch["cr"] else "", f"V:{ch['verified']}" if ch["verified"] else ""] if x)
        score_str = f" [{scores}]" if scores else ""
        lines.append(
            f"- #{ch['number']} ({ch['project']} @ {ch['branch']}){score_str} "
            f"[{ch['updated']}] +{ch['insertions']}/-{ch['deletions']}: {ch['subject']}"
        )
    return "\n".join(lines)


def _tool_gerrit_get_change_detail(args: dict) -> str:
    """Get review comments, files, and labels for a specific Gerrit CL."""
    cfg = get_ai_gerrit_config()
    if not cfg.get("enabled"):
        return "[ERROR] Gerrit integration is disabled. Enable and configure it in AI Config -> MCP & Knowledge -> Gerrit HTTPS."
    cid = str(args.get("change_id") or args.get("number") or "").strip()
    ok, d, err = fetch_gerrit_change_detail(cid)
    if not ok:
        return f"[ERROR] Failed to get Gerrit CL detail: {err}"
    lines = [
        f"Gerrit CL #{d['number']} — {d['subject']}",
        f"Project: {d['project']} | Branch: {d['branch']} | Status: {d['status']} | Owner: {d['owner']} | Updated: {d['updated']}",
        f"Labels: Code-Review={d['cr'] or '0'}, Verified={d['verified'] or '0'}",
    ]
    if d.get("rtc_ids"):
        ids_fmt = ", ".join(f"RTC-{rid}" for rid in d["rtc_ids"])
        lines.append(
            f"Linked IBM RTC Work Item(s): {ids_fmt} "
            f"(Call rtc_get_work_item(work_item_id=\"{d['rtc_ids'][0]}\") to read requirements & verify implementation!)"
        )
    if d.get("commit_message"):
        lines.append("Commit Message:\n" + d["commit_message"][:1500])
    if d["files"]:
        lines.append("Changed files: " + ", ".join(d["files"]))
    if d["comments"]:
        lines.append(f"Review comments ({len(d['comments'])}):")
        for c in d["comments"]:
            unres = " [UNRESOLVED]" if c["unresolved"] else ""
            lines.append(f"  - {c['file']}:{c['line']} ({c['author']}, {c['updated']}){unres}: {c['message']}")
    else:
        lines.append("Review comments: (none)")
    return "\n".join(lines)


def _format_gerrit_diff_hunks(diff_obj: dict, max_lines: int = 0) -> str:
    """Convert Gerrit structured diff JSON (`content`: [{ab|a|b|skip}]) into readable unified diff.

    When `max_lines <= 0` (default for disk caching), formats the full diff without truncation.
    """
    chunks = diff_obj.get("content") if isinstance(diff_obj, dict) else None
    if not isinstance(chunks, list):
        return "(no diff hunks returned)"
    cap = int(max_lines or 0)
    out: List[str] = []
    old_ln = 1
    new_ln = 1
    for ch in chunks:
        if not isinstance(ch, dict):
            continue
        if "skip" in ch:
            sk = int(ch.get("skip") or 0)
            old_ln += sk
            new_ln += sk
            out.append(f"@@ ... skipped {sk} unchanged line(s) (now L{new_ln}) @@")
        elif "ab" in ch:
            for line in (ch.get("ab") or []):
                out.append(f" {new_ln:>4} |  {line}")
                old_ln += 1
                new_ln += 1
                if cap > 0 and len(out) >= cap:
                    out.append(f"... (diff truncated at {cap} lines; pass start_line={len(out) + 1} or use gerrit_get_file_content)")
                    return "\n".join(out)
        else:
            for line in (ch.get("a") or []):
                out.append(f"-{old_ln:>4} | -{line}")
                old_ln += 1
                if cap > 0 and len(out) >= cap:
                    out.append(f"... (diff truncated at {cap} lines; pass start_line={len(out) + 1})")
                    return "\n".join(out)
            for line in (ch.get("b") or []):
                out.append(f"+{new_ln:>4} | +{line}")
                new_ln += 1
                if cap > 0 and len(out) >= cap:
                    out.append(f"... (diff truncated at {cap} lines; pass start_line={len(out) + 1})")
                    return "\n".join(out)
    return "\n".join(out) if out else "(empty diff)"


_GERRIT_CACHE_TTL_DETAIL_S = 300.0   # 5 min for CL detail/comments
_GERRIT_CACHE_TTL_CONTENT_S = 900.0  # 15 min for diff & full file contents


def _gerrit_cache_dir() -> Path:
    d = Path(__file__).resolve().parent.parent.parent / "ai_agent" / "data" / "gerrit_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _gerrit_cache_ext(kind: str) -> str:
    k = str(kind or "").lower()
    if k == "diff":
        return ".diff"
    if k == "file":
        return ".txt"
    return ".json"


def _gerrit_cache_key(kind: str, *parts: Any) -> str:
    raw = "|".join(str(p or "") for p in parts)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    safe_kind = re.sub(r"[^a-z0-9_]", "_", str(kind).lower())
    return f"{safe_kind}_{digest}{_gerrit_cache_ext(kind)}"


def _gerrit_cache_get(kind: str, ttl_s: float, *parts: Any) -> Optional[Any]:
    try:
        fp = _gerrit_cache_dir() / _gerrit_cache_key(kind, *parts)
        if not fp.is_file():
            return None
        if (time.time() - fp.stat().st_mtime) > ttl_s:
            return None
        raw = fp.read_text(encoding="utf-8", errors="replace")
        if fp.suffix in (".diff", ".txt"):
            return raw
        data = json.loads(raw)
        return data.get("payload") if isinstance(data, dict) else None
    except Exception:
        return None


def _gerrit_cache_set(kind: str, payload: Any, *parts: Any) -> None:
    try:
        fp = _gerrit_cache_dir() / _gerrit_cache_key(kind, *parts)
        tmp = fp.with_suffix(fp.suffix + ".tmp")
        if fp.suffix in (".diff", ".txt") and isinstance(payload, str):
            # Store diffs and source files as plain multi-line text (never 1-line escaped JSON)
            # so both paginated tool calls and direct grep/read_file work cleanly line-by-line.
            tmp.write_text(payload, encoding="utf-8")
        else:
            tmp.write_text(
                json.dumps({"ts": time.time(), "kind": kind, "payload": payload}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        os.replace(tmp, fp)
    except Exception:
        pass


def clear_gerrit_cache() -> int:
    """Delete all cached Gerrit CL diffs/files under ai_agent/data/gerrit_cache/."""
    removed = 0
    try:
        d = _gerrit_cache_dir()
        for pattern in ("*.json", "*.diff", "*.txt"):
            for f in d.glob(pattern):
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
    except Exception:
        pass
    return removed


def fetch_gerrit_change_diff(
    change_id: str,
    file_path: str = "",
    context_lines: int = 8,
    use_cache: bool = True,
    start_line: int = 1,
    max_lines: int = 400,
) -> Tuple[bool, str, str]:
    """Fetch unified diff for one file (or top changed files) of a Gerrit CL over HTTPS.

    Full untruncated diff is cached as plain multi-line `.diff` under `ai_agent/data/gerrit_cache/`
    and sliced cleanly by `(start_line, max_lines)` so large CLs can be paginated without loss.
    """
    creds, err = _resolve_gerrit_creds()
    if err:
        return False, "", err
    cid = str(change_id or "").strip()
    if not cid:
        return False, "", "Missing Gerrit change_id or number."
    enc_cid = urllib.parse.quote(cid, safe="")
    ctx_n = max(0, min(int(context_lines or 8), 30))

    fp = str(file_path or "").strip()
    full_txt: Optional[str] = None
    if use_cache:
        cached = _gerrit_cache_get("diff", _GERRIT_CACHE_TTL_CONTENT_S, creds.get("base_url", ""), cid, fp, ctx_n)
        if isinstance(cached, str) and cached:
            full_txt = cached

    if full_txt is None:
        target_files: List[str] = [fp] if fp else []
        if not target_files:
            ok_d, detail, err_d = fetch_gerrit_change_detail(cid)
            if not ok_d:
                return False, "", err_d
            target_files = [f for f in (detail.get("files") or []) if f != "/COMMIT_MSG"][:20]
            if not target_files:
                return True, f"CL #{cid}: no modified files found.", ""

        sections: List[str] = []
        for fpath in target_files:
            enc_fp = urllib.parse.quote(fpath, safe="")
            ok, data, rerr = _gerrit_request(
                f"/changes/{enc_cid}/revisions/current/files/{enc_fp}/diff?context={ctx_n}",
                creds,
            )
            if not ok or not isinstance(data, dict):
                sections.append(f"=== {fpath} ===\n[ERROR] {rerr or 'Failed to fetch diff'}")
                continue
            ch_type = data.get("change_type") or "MODIFIED"
            # Format full diff for cache (no mid-file truncation); slicing happens below
            body = _format_gerrit_diff_hunks(data, max_lines=0)
            sections.append(f"=== {fpath} ({ch_type}) ===\n{body}")
        full_txt = "\n\n".join(sections)
        if use_cache and full_txt:
            _gerrit_cache_set("diff", full_txt, creds.get("base_url", ""), cid, fp, ctx_n)

    # Paginate cleanly from the cached full multi-line diff
    all_lines = full_txt.splitlines()
    total_lines = len(all_lines)
    s_ln = max(1, int(start_line or 1))
    win = max(50, min(int(max_lines or 400), 800))
    if s_ln > total_lines:
        return True, f"(start_line={s_ln} exceeds total diff lines={total_lines})", ""
    e_ln = min(total_lines, s_ln + win - 1)
    sliced = "\n".join(all_lines[s_ln - 1 : e_ln])
    if s_ln > 1 or e_ln < total_lines:
        fp_arg = f', file_path="{fp}"' if fp else ""
        more_hint = (
            f' Call gerrit_get_change_diff(change_id="{cid}"{fp_arg}, start_line={e_ln + 1}) for next page'
            + ("" if fp else ' or pass file_path="<file>" to inspect a specific file directly.')
        ) if e_ln < total_lines else ""
        sliced += f"\n\n[Diff lines {s_ln}-{e_ln} of {total_lines} (cached).{more_hint}]"
    return True, sliced, ""


def fetch_gerrit_file_content(
    file_path: str,
    change_id: str = "",
    project: str = "",
    branch: str = "",
    parent: bool = False,
    start_line: int = 1,
    end_line: int = 200,
    use_cache: bool = True,
) -> Tuple[bool, dict, str]:
    """Fetch full file content directly from Gerrit (CL patchset or project/branch) — cached under ai_agent/data/gerrit_cache/ so multi-slice reads hit disk cache."""
    creds, err = _resolve_gerrit_creds()
    if err:
        return False, {}, err
    fp = str(file_path or "").strip()
    if not fp:
        return False, {}, "Missing file_path."
    enc_fp = urllib.parse.quote(fp, safe="")

    cid = str(change_id or "").strip()
    proj = str(project or "").strip()
    br = str(branch or "").strip()
    if cid:
        enc_cid = urllib.parse.quote(cid, safe="")
        suffix = "?parent=1" if parent else ""
        endpoint = f"/changes/{enc_cid}/revisions/current/files/{enc_fp}/content{suffix}"
        source_label = f"CL #{cid} ({'parent/before' if parent else 'current patchset'})"
    elif proj and br:
        enc_proj = urllib.parse.quote(proj, safe="")
        enc_br = urllib.parse.quote(br, safe="")
        endpoint = f"/projects/{enc_proj}/branches/{enc_br}/files/{enc_fp}/content"
        source_label = f"{proj} @ {br}"
    else:
        return False, {}, "Provide either change_id OR (project + branch)."

    decoded: Optional[str] = None
    if use_cache:
        cached = _gerrit_cache_get("file", _GERRIT_CACHE_TTL_CONTENT_S, creds.get("base_url", ""), endpoint)
        if isinstance(cached, str):
            decoded = cached
            source_label += " · cached"

    if decoded is None:
        ok, raw_b64, rerr = _gerrit_request_raw(endpoint, creds)
        if not ok:
            return False, {}, rerr
        try:
            decoded = base64.b64decode(raw_b64.strip()).decode("utf-8", errors="replace")
        except Exception as exc:
            return False, {}, f"Failed to decode Gerrit base64 content: {exc}"
        if use_cache:
            _gerrit_cache_set("file", decoded, creds.get("base_url", ""), endpoint)

    all_lines = decoded.splitlines()
    total = len(all_lines)
    s_ln = max(1, int(start_line or 1))
    e_ln = max(s_ln, min(int(end_line or (s_ln + 199)), s_ln + 249, total or 1))
    sliced = all_lines[s_ln - 1 : e_ln]
    numbered = "\n".join(f"{s_ln + i:>4} | {line}" for i, line in enumerate(sliced))
    return True, {
        "file_path": fp,
        "source": source_label,
        "start_line": s_ln,
        "end_line": min(e_ln, total),
        "total_lines": total,
        "content": numbered,
    }, ""


def _tool_gerrit_get_change_diff(args: dict) -> str:
    """Fetch unified diff for a Gerrit CL (one file or top changed files) with clean pagination."""
    cfg = get_ai_gerrit_config()
    if not cfg.get("enabled"):
        return "[ERROR] Gerrit integration is disabled. Enable and configure it in AI Config -> MCP & Knowledge -> Gerrit."
    cid = str(args.get("change_id") or args.get("number") or "").strip()
    fp = str(args.get("file_path") or "").strip()
    ctx = int(args.get("context_lines") or 8)
    s_ln = int(args.get("start_line") or 1)
    m_ln = int(args.get("max_lines") or 400)
    ok, diff_txt, err = fetch_gerrit_change_diff(
        cid, file_path=fp, context_lines=ctx, start_line=s_ln, max_lines=m_ln
    )
    if not ok:
        return f"[ERROR] Failed to fetch Gerrit diff: {err}"
    return diff_txt


def _tool_gerrit_get_file_content(args: dict) -> str:
    """Read full file content directly from Gerrit (CL patchset or project/branch) without local checkout."""
    cfg = get_ai_gerrit_config()
    if not cfg.get("enabled"):
        return "[ERROR] Gerrit integration is disabled. Enable and configure it in AI Config -> MCP & Knowledge -> Gerrit."
    ok, res, err = fetch_gerrit_file_content(
        file_path=str(args.get("file_path") or "").strip(),
        change_id=str(args.get("change_id") or args.get("number") or "").strip(),
        project=str(args.get("project") or "").strip(),
        branch=str(args.get("branch") or "").strip(),
        parent=bool(args.get("parent", False)),
        start_line=int(args.get("start_line") or 1),
        end_line=int(args.get("end_line") or 200),
    )
    if not ok:
        return f"[ERROR] Failed to fetch Gerrit file content: {err}"
    return (
        f"File: {res['file_path']} [{res['source']}] "
        f"(lines {res['start_line']}-{res['end_line']} of {res['total_lines']})\n"
        f"{res['content']}"
    )
