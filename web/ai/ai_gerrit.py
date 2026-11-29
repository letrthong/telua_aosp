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
import json
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file
from .ai_notify import _mask_secret

_GERRIT_LOCK = threading.Lock()

_DEFAULT_GERRIT_CFG = {
    "enabled": False,
    "base_url": "",
    "username": "",
    "http_password": "",
    "verify_ssl": True,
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


def fetch_gerrit_change_detail(change_id: str) -> Tuple[bool, dict, str]:
    """Fetch full details and inline review comments for one Gerrit CL."""
    creds, err = _resolve_gerrit_creds()
    if err:
        return False, {}, err
    cid = str(change_id or "").strip()
    if not cid:
        return False, {}, "Missing Gerrit change number or Change-Id."

    enc_id = urllib.parse.quote(cid, safe="")
    ok, detail, err = _gerrit_request(f"/a/changes/{enc_id}/detail?o=CURRENT_REVISION&o=CURRENT_FILES", creds)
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
                    "message": str(c.get("message") or "").strip()[:300],
                    "unresolved": bool(c.get("unresolved", False)),
                })

    revs = detail.get("revisions") or {}
    cur_rev = detail.get("current_revision") or ""
    files = list(((revs.get(cur_rev) or {}).get("files") or {}).keys())[:30]
    labels = detail.get("labels") or {}
    return True, {
        "number": detail.get("_number"),
        "project": detail.get("project"),
        "branch": detail.get("branch"),
        "subject": detail.get("subject"),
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
    limit = max(1, min(int(args.get("limit") or 15), 30))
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
    if d["files"]:
        lines.append("Changed files: " + ", ".join(d["files"][:20]))
    if d["comments"]:
        lines.append(f"Review comments ({len(d['comments'])}):")
        for c in d["comments"]:
            unres = " [UNRESOLVED]" if c["unresolved"] else ""
            lines.append(f"  - {c['file']}:{c['line']} ({c['author']}, {c['updated']}){unres}: {c['message']}")
    else:
        lines.append("Review comments: (none)")
    return "\n".join(lines)
