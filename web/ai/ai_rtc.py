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
# ai_rtc.py — IBM RTC (Rational Team Concert / EWM) OSLC REST API Integration
#   - Auth modes:
#       * jazz_form (default): Username + Password via Jazz j_security_check (with Basic fallback)
#       * basic             : HTTP Basic Auth (Username + Password)
#       * cookie            : Browser Session Cookie (SSO / LtpaToken2 / JSESSIONID)
#       * bearer            : Bearer / Personal Access Token
#   - Supports optional `verify_ssl: false` for internal corporate RTC CAs
#   - Config stored privately in: config/overlay/ai_agent/ai_rtc.json (git-ignored)
# ==============================================================================

import base64
import html
import http.cookiejar
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file

_RTC_LOCK = threading.Lock()

# Cache: base_url -> (fetched_at, {title_lower: uuid, uuid: uuid}) for Project Area resolution
_PA_CACHE_LOCK = threading.Lock()
_PA_UUID_CACHE: Dict[str, Tuple[float, Dict[str, str]]] = {}
_PA_CACHE_TTL = 600.0

VALID_RTC_AUTH_MODES = ("jazz_form", "basic", "cookie", "bearer")

_DEFAULT_RTC_CFG = {
    "enabled": False,
    "base_url": "",           # e.g. https://rtc.company.com/ccm
    "project_area": "",       # Optional Project Area UUID (e.g. _abc123...) or name
    "auth_mode": "jazz_form", # "jazz_form" | "basic" | "cookie" | "bearer"
    "username": "",
    "password": "",           # Password (for jazz_form/basic), Cookie string (for cookie), or Token (for bearer)
    "default_query": "oslc_cm:closed=false",
    "only_my_items": True,    # Filter work items owned by `username` (rtc_cm:ownedBy / dcterms:contributor)
    "allow_comment": False,   # Safety flag: default disabled (Read-Only). Must be enabled to post comments to RTC.
    "verify_ssl": True,
}


def _rtc_cfg_file() -> Path:
    return _ai_overlay_file("ai_rtc.json")


def get_ai_rtc_config() -> dict:
    """Load private IBM RTC config from config/overlay/ai_agent/ai_rtc.json."""
    with _RTC_LOCK:
        cfg = dict(_DEFAULT_RTC_CFG)
        p = _rtc_cfg_file()
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception:
                pass
        if cfg.get("auth_mode") not in VALID_RTC_AUTH_MODES:
            cfg["auth_mode"] = "jazz_form"
        return cfg


def get_ai_rtc_public_config() -> dict:
    """Return RTC config with secret password/cookie/token masked."""
    cfg = get_ai_rtc_config()
    secret = str(cfg.get("password") or "")
    masked = ("*" * min(len(secret), 8) + secret[-4:]) if len(secret) > 6 else ("****" if secret else "")
    return {
        "enabled": bool(cfg.get("enabled")),
        "base_url": str(cfg.get("base_url") or ""),
        "project_area": str(cfg.get("project_area") or ""),
        "auth_mode": str(cfg.get("auth_mode") or "jazz_form"),
        "username": str(cfg.get("username") or ""),
        "has_password": bool(secret),
        "password_masked": masked,
        "default_query": str(cfg.get("default_query") or _DEFAULT_RTC_CFG["default_query"]),
        "only_my_items": bool(cfg.get("only_my_items", True)),
        "allow_comment": bool(cfg.get("allow_comment", False)),
        "verify_ssl": bool(cfg.get("verify_ssl", True)),
    }


def _normalize_rtc_base_url(raw_url: str) -> str:
    """Normalize a pasted IBM RTC/ELM URL down to the application root (e.g. https://host/ccm)."""
    s = str(raw_url or "").strip()
    if not s:
        return ""
    parsed = urllib.parse.urlsplit(s)
    if not parsed.scheme or not parsed.netloc:
        return s.rstrip("/")
    path = parsed.path or ""
    for marker in ("/web/", "/oslc/", "/resource/", "/authenticated/", "/rpt/", "/service/"):
        idx = path.lower().find(marker)
        if idx >= 0:
            path = path[:idx]
            break
    path = path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def save_ai_rtc_config(updates: dict) -> dict:
    """Persist IBM RTC configuration into config/overlay/ai_agent/ai_rtc.json."""
    if not isinstance(updates, dict):
        return get_ai_rtc_config()
    with _RTC_LOCK:
        p = _rtc_cfg_file()
        cfg = dict(_DEFAULT_RTC_CFG)
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception:
                pass
        if "enabled" in updates:
            cfg["enabled"] = bool(updates["enabled"])
        if "base_url" in updates and updates["base_url"] is not None:
            cfg["base_url"] = _normalize_rtc_base_url(updates["base_url"])
        if "project_area" in updates and updates["project_area"] is not None:
            cfg["project_area"] = str(updates["project_area"]).strip()
        if "auth_mode" in updates and str(updates["auth_mode"]).strip() in VALID_RTC_AUTH_MODES:
            cfg["auth_mode"] = str(updates["auth_mode"]).strip()
        if "username" in updates and updates["username"] is not None:
            cfg["username"] = str(updates["username"]).strip()
        if "password" in updates and str(updates["password"] or "").strip():
            # Only overwrite saved secret when a non-empty value is supplied
            cfg["password"] = str(updates["password"]).strip()
        if "default_query" in updates and updates["default_query"] is not None:
            cfg["default_query"] = str(updates["default_query"]).strip() or _DEFAULT_RTC_CFG["default_query"]
        if "only_my_items" in updates and updates["only_my_items"] is not None:
            cfg["only_my_items"] = bool(updates["only_my_items"])
        if "allow_comment" in updates and updates["allow_comment"] is not None:
            cfg["allow_comment"] = bool(updates["allow_comment"])
        if "verify_ssl" in updates:
            cfg["verify_ssl"] = bool(updates["verify_ssl"])

        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(p))
        return cfg


def _resolve_rtc_creds(override: Optional[dict] = None) -> Tuple[Optional[dict], str]:
    cfg = get_ai_rtc_config()
    if isinstance(override, dict):
        for k in ("base_url", "project_area", "auth_mode", "username", "default_query"):
            if override.get(k):
                cfg[k] = str(override[k]).strip()
        if str(override.get("password") or "").strip():
            cfg["password"] = str(override["password"]).strip()
        if "verify_ssl" in override and override["verify_ssl"] is not None:
            cfg["verify_ssl"] = bool(override["verify_ssl"])
        if "only_my_items" in override and override["only_my_items"] is not None:
            cfg["only_my_items"] = bool(override["only_my_items"])
        if "allow_comment" in override and override["allow_comment"] is not None:
            cfg["allow_comment"] = bool(override["allow_comment"])
        if "enabled" in override:
            cfg["enabled"] = bool(override["enabled"])

    base_url = _normalize_rtc_base_url(cfg.get("base_url") or "")
    auth_mode = str(cfg.get("auth_mode") or "jazz_form").strip()
    username = str(cfg.get("username") or "").strip()
    password = str(cfg.get("password") or "").strip()

    if not base_url:
        return None, "IBM RTC Base URL is not configured (open AI Config → MCP & Knowledge → 🎫 IBM RTC)."
    if auth_mode in ("jazz_form", "basic"):
        if not username or not password:
            return None, "IBM RTC Username and Password are required for Username/Password auth."
    elif not password:
        return None, f"IBM RTC credential ({'Cookie' if auth_mode == 'cookie' else 'Token'}) is not configured."

    return {
        "base_url": base_url,
        "project_area": str(cfg.get("project_area") or "").strip(),
        "auth_mode": auth_mode,
        "username": username,
        "password": password,
        "default_query": str(cfg.get("default_query") or _DEFAULT_RTC_CFG["default_query"]),
        "only_my_items": bool(cfg.get("only_my_items", True)),
        "allow_comment": bool(cfg.get("allow_comment", False)),
        "verify_ssl": bool(cfg.get("verify_ssl", True)),
    }, ""


def _build_rtc_opener(creds: dict) -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    handlers = [urllib.request.HTTPCookieProcessor(cj)]
    if not creds.get("verify_ssl", False):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def _apply_auth_headers(headers: dict, creds: dict) -> None:
    mode = creds.get("auth_mode") or "jazz_form"
    if mode == "basic":
        raw = f"{creds['username']}:{creds['password']}".encode("utf-8")
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
    elif mode == "cookie":
        headers["Cookie"] = creds["password"]
    elif mode == "bearer":
        tok = creds["password"]
        headers["Authorization"] = tok if tok.lower().startswith("bearer ") else f"Bearer {tok}"


def _remaining_timeout(deadline: float, cap: float = 12.0) -> float:
    rem = deadline - time.monotonic()
    if rem <= 0.5:
        raise TimeoutError("IBM RTC connection timed out (exceeded 30s limit).")
    return min(cap, rem)


def _jazz_form_login(
    opener: urllib.request.OpenerDirector,
    creds: dict,
    timeout: int = 30,
    deadline: Optional[float] = None,
) -> Tuple[bool, str, bool]:
    """Perform IBM Jazz form-based login (authenticated/identity -> j_security_check).
    Returns (ok, error_message, use_basic_fallback).
    """
    dl = deadline if deadline is not None else (time.monotonic() + float(timeout))
    base = creds["base_url"].rstrip("/")
    id_url = f"{base}/authenticated/identity"
    www_auth = ""
    redirected_host = ""
    try:
        req = urllib.request.Request(id_url, headers={"Accept": "application/json", "OSLC-Core-Version": "2.0"})
        with opener.open(req, timeout=_remaining_timeout(dl, 10.0)) as resp:
            final_url = str(resp.geturl() or "")
            if final_url and urllib.parse.urlsplit(final_url).netloc != urllib.parse.urlsplit(base).netloc:
                redirected_host = urllib.parse.urlsplit(final_url).netloc
            auth_hdr = str(resp.headers.get("X-com-ibm-team-repository-web-auth-msg") or "")
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if auth_hdr != "authrequired" and "json" in ctype and not redirected_host:
                return True, "", False
    except urllib.error.HTTPError as exc:
        www_auth = str(exc.headers.get("WWW-Authenticate") or "") if exc.headers else ""
        if exc.code not in (401, 302):
            return False, f"RTC identity probe failed (HTTP {exc.code}): {exc.reason}", False
    except TimeoutError as exc:
        return False, str(exc), False
    except Exception as exc:
        return False, f"Cannot reach IBM RTC server ({base}): {exc}", False

    # Try Jazz Form Login endpoints (/authenticated/j_security_check, then /j_security_check)
    form_data = urllib.parse.urlencode({
        "j_username": creds["username"],
        "j_password": creds["password"],
    }).encode("utf-8")
    last_err = ""
    for login_path in ("/authenticated/j_security_check", "/j_security_check"):
        login_url = f"{base}{login_path}"
        try:
            login_req = urllib.request.Request(
                login_url,
                data=form_data,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "Referer": id_url,
                },
                method="POST",
            )
            with opener.open(login_req, timeout=_remaining_timeout(dl, 10.0)) as resp:
                auth_msg = str(resp.headers.get("X-com-ibm-team-repository-web-auth-msg") or "")
                if "authfailed" in auth_msg.lower():
                    last_err = "IBM RTC Form Auth failed (invalid username or password)."
                    continue
                return True, "", False
        except urllib.error.HTTPError as exc:
            if exc.headers and not www_auth:
                www_auth = str(exc.headers.get("WWW-Authenticate") or "")
            last_err = f"HTTP {exc.code}: {exc.reason}"
        except TimeoutError as exc:
            return False, str(exc), False
        except Exception as exc:
            last_err = str(exc)

    # Enterprise IBM ELM / JAS servers often disable j_security_check in favor of
    # HTTP Basic Auth (with NT creds or Jazz Application Password) or OIDC/SSO Cookie.
    # Try Basic Auth fallback automatically before failing.
    basic_headers = {
        "Accept": "application/json",
        "OSLC-Core-Version": "2.0",
        "Authorization": "Basic " + base64.b64encode(
            f"{creds['username']}:{creds['password']}".encode("utf-8")
        ).decode("ascii"),
    }
    try:
        probe_req = urllib.request.Request(f"{base}/oslc/workitems/catalog", headers=basic_headers)
        with opener.open(probe_req, timeout=_remaining_timeout(dl, 10.0)) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if resp.status == 200 and ("json" in ctype or "xml" in ctype or "rdf" in ctype):
                return True, "", True
    except urllib.error.HTTPError as exc:
        if exc.headers and not www_auth:
            www_auth = str(exc.headers.get("WWW-Authenticate") or "")
    except TimeoutError as exc:
        return False, str(exc), False
    except Exception:
        pass

    hint_parts = []
    if redirected_host:
        hint_parts.append(f"server redirected to SSO ({redirected_host})")
    if www_auth:
        hint_parts.append(f"WWW-Authenticate: {www_auth[:80]}")
    hint_extra = f" [{'; '.join(hint_parts)}]" if hint_parts else ""
    return (
        False,
        f"IBM RTC authentication failed ({last_err or 'HTTP 401'}){hint_extra}. "
        f"Với server dùng SSO/OIDC: hãy thử (1) dùng Application Password thay cho mật khẩu thường, "
        f"hoặc (2) đổi Auth Mode sang '🍪 Browser Session Cookie' và dán Cookie từ trình duyệt đang đăng nhập RTC.",
        False,
    )


def _extract_jazz_csrf(opener: urllib.request.OpenerDirector, creds: dict) -> str:
    for h in getattr(opener, "handlers", []):
        cj = getattr(h, "cookiejar", None)
        if cj is not None:
            for c in cj:
                if c.name == "JSESSIONID" and c.value:
                    return str(c.value)
    if (creds.get("auth_mode") or "") == "cookie":
        m = re.search(r"(?:^|;\s*)JSESSIONID=([^;\s]+)", str(creds.get("password") or ""))
        if m:
            return m.group(1)
    return ""


def _rtc_request_json(
    path_or_url: str,
    creds: dict,
    timeout: int = 30,
    method: str = "GET",
    payload: Optional[dict] = None,
) -> Tuple[bool, object, str]:
    deadline = time.monotonic() + float(timeout)
    opener = _build_rtc_opener(creds)
    mode = creds.get("auth_mode") or "jazz_form"
    use_basic_fallback = False
    if mode == "jazz_form":
        ok_login, login_err, use_basic_fallback = _jazz_form_login(opener, creds, timeout=timeout, deadline=deadline)
        if not ok_login:
            return False, {}, login_err

    url = path_or_url if path_or_url.startswith("http") else f"{creds['base_url'].rstrip('/')}{path_or_url}"
    headers = {
        "Accept": "application/json",
        "OSLC-Core-Version": "2.0",
    }
    if use_basic_fallback:
        _apply_auth_headers(headers, {**creds, "auth_mode": "basic"})
    else:
        _apply_auth_headers(headers, creds)

    body_bytes = None
    req_method = str(method or "GET").upper()
    if payload is not None:
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if req_method in ("POST", "PUT", "PATCH", "DELETE"):
        csrf = _extract_jazz_csrf(opener, creds)
        if csrf:
            headers["X-Jazz-CSRF-Prevent"] = csrf

    try:
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=req_method)
        with opener.open(req, timeout=_remaining_timeout(deadline, float(timeout))) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return True, {}, ""
            try:
                return True, json.loads(raw), ""
            except json.JSONDecodeError:
                return False, {}, f"RTC returned non-JSON response (check Base URL / SSO auth): {raw[:200]}"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:240]
        except Exception:
            pass
        if exc.code == 401:
            return False, {}, f"HTTP 401 Unauthorized — check IBM RTC credentials or session cookie ({detail})"
        return False, {}, f"HTTP {exc.code}: {detail or exc.reason}"
    except Exception as exc:
        return False, {}, str(exc)


def _strip_html(val: str) -> str:
    txt = re.sub(r"<br\s*/?>", "\n", str(val or ""), flags=re.IGNORECASE)
    txt = re.sub(r"</p\s*>", "\n", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _extract_oslc_label(val) -> str:
    if isinstance(val, dict):
        return str(
            val.get("dcterms:title")
            or val.get("dc:title")
            or val.get("foaf:name")
            or val.get("title")
            or val.get("rdf:resource")
            or ""
        ).strip()
    return str(val or "").strip()


def _normalize_work_item(raw: dict, base_url: str) -> dict:
    wid = str(raw.get("dcterms:identifier") or raw.get("dc:identifier") or raw.get("id") or "").strip()
    if not wid:
        about = str(raw.get("rdf:about") or raw.get("rdf:resource") or "")
        m = re.search(r"/workitems/(\d+)", about)
        if m:
            wid = m.group(1)
    title = _strip_html(raw.get("dcterms:title") or raw.get("dc:title") or raw.get("title") or "")
    desc = _strip_html(raw.get("dcterms:description") or raw.get("dc:description") or raw.get("description") or "")
    wi_type = _extract_oslc_label(raw.get("dcterms:type") or raw.get("dc:type") or raw.get("rtc_cm:type"))
    state = _extract_oslc_label(raw.get("oslc_cm:status") or raw.get("rtc_cm:state") or raw.get("status"))
    priority = _extract_oslc_label(raw.get("oslc_cmx:priority") or raw.get("rtc_cm:priority") or raw.get("priority"))
    owner = _extract_oslc_label(raw.get("dcterms:contributor") or raw.get("rtc_cm:ownedBy") or raw.get("owner"))
    updated = str(raw.get("dcterms:modified") or raw.get("dc:modified") or raw.get("modified") or "")[:19]
    url = str(raw.get("rdf:about") or "").strip()
    if not url and wid:
        url = f"{base_url.rstrip('/')}/web/projects#action=com.ibm.team.workitem.viewWorkItem&id={wid}"
    return {
        "id": wid,
        "title": title,
        "type": wi_type,
        "status": state,
        "priority": priority,
        "owner": owner,
        "updated": updated,
        "url": url,
        "description": desc[:1200],
    }


def _extract_project_area_name(raw: str) -> str:
    """Accept a Project Area name, UUID, or a pasted RTC web URL
    (e.g. .../ccm/web/projects/MyProject#action=...&id=12345) and return the
    project area name/UUID token."""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.search(r"/web/projects/([^/#?]+)", s)
    if m:
        return urllib.parse.unquote(m.group(1)).strip()
    # Strip fragment/query if someone pasted "MyProject#action=..."
    return s.split("#", 1)[0].split("?", 1)[0].strip()


def _resolve_project_area_uuid(proj: str, creds: dict) -> str:
    """Resolve a Project Area *name* (e.g. 'MyProject') into its internal UUID
    required by /oslc/contexts/{uuid}/workitems.json. UUIDs pass through unchanged.
    Uses the OSLC workitems catalog with a 10-minute cache."""
    token = _extract_project_area_name(proj)
    if not token:
        return ""
    base = creds["base_url"].rstrip("/")
    with _PA_CACHE_LOCK:
        cached = _PA_UUID_CACHE.get(base)
        if cached and (time.monotonic() - cached[0]) < _PA_CACHE_TTL:
            mapping = cached[1]
            return mapping.get(token.lower()) or mapping.get(token) or token
    ok, data, _err = _rtc_request_json("/oslc/workitems/catalog", creds, timeout=20)
    mapping: Dict[str, str] = {}
    if ok and isinstance(data, dict):
        sps = data.get("oslc:serviceProvider") or data.get("oslc_cm:serviceProvider") or []
        if isinstance(sps, dict):
            sps = [sps]
        for sp in sps:
            if not isinstance(sp, dict):
                continue
            title = str(sp.get("dc:title") or sp.get("dcterms:title") or sp.get("title") or "").strip()
            about = str(sp.get("rdf:about") or "")
            m = re.search(r"/oslc/contexts/([^/]+)/workitems", about)
            if not m:
                continue
            pa_uuid = m.group(1)
            if title:
                mapping[title.lower()] = pa_uuid
            mapping[pa_uuid] = pa_uuid
    if mapping:
        with _PA_CACHE_LOCK:
            _PA_UUID_CACHE[base] = (time.monotonic(), mapping)
    return mapping.get(token.lower()) or mapping.get(token) or token


def test_rtc_connection(override: Optional[dict] = None) -> Tuple[bool, dict, str]:
    """Verify IBM RTC connectivity & credentials via /oslc/workitems/catalog (30s hard cap)."""
    creds, err = _resolve_rtc_creds(override)
    if err or not creds:
        return False, {}, err
    ok, data, req_err = _rtc_request_json("/oslc/workitems/catalog", creds, timeout=30)
    if not ok:
        return False, {}, req_err
    providers = []
    if isinstance(data, dict):
        raw_sp = data.get("oslc:serviceProvider") or data.get("oslc_cm:serviceProvider") or []
        if isinstance(raw_sp, dict):
            raw_sp = [raw_sp]
        for sp in raw_sp[:20]:
            if isinstance(sp, dict):
                providers.append(str(sp.get("dcterms:title") or sp.get("dc:title") or sp.get("title") or ""))
    return True, {
        "base_url": creds["base_url"],
        "auth_mode": creds["auth_mode"],
        "project_areas_count": len(providers),
        "project_areas_sample": [p for p in providers if p][:6],
    }, ""


def fetch_rtc_work_items(
    query: str = "",
    limit: int = 20,
    project_area: str = "",
    override: Optional[dict] = None,
) -> Tuple[bool, List[Dict], str]:
    """Query IBM RTC Work Items via OSLC-CM JSON API."""
    creds, err = _resolve_rtc_creds(override)
    if err or not creds:
        return False, [], err

    lim = max(1, min(int(limit or 20), 50))
    q = str(query or creds.get("default_query") or "").strip()
    proj = str(project_area or creds.get("project_area") or "").strip()
    uid = str(creds.get("username") or "").strip()
    base = creds["base_url"].rstrip("/")
    user_uri = f"{base}/oslc/users/{urllib.parse.quote(uid)}" if uid else ""

    # Replace {user} / {user_uri} convenience placeholders with configured username
    if uid:
        if "{user_uri}" in q:
            q = q.replace("{user_uri}", f"<{user_uri}>")
        if "{user}" in q:
            q = q.replace("{user}", uid)

    only_mine = bool(creds.get("only_my_items", True))
    q_low = q.lower()
    has_owner_clause = ("ownedby" in q_low) or ("contributor" in q_low)

    candidate_queries: List[str] = []
    if only_mine and uid and not has_owner_clause:
        prefix = f"{q} and " if q else ""
        candidate_queries = [
            f"{prefix}rtc_cm:ownedBy=<{user_uri}>",
            f"{prefix}dcterms:contributor=<{user_uri}>",
            f'{prefix}rtc_cm:ownedBy="{user_uri}"',
        ]
    else:
        candidate_queries = [q]

    proj_uuid = _resolve_project_area_uuid(proj, creds) if proj else ""
    ok = False
    data: object = {}
    req_err = ""
    for cand_q in candidate_queries:
        params = [
            ("oslc.pageSize", str(lim)),
            ("oslc.properties", "dcterms:identifier,dcterms:title,dcterms:type,dcterms:modified,dcterms:description,oslc_cm:status,oslc_cmx:priority,rtc_cm:ownedBy,dcterms:contributor"),
        ]
        if cand_q:
            params.append(("oslc.where", cand_q))
        qs = urllib.parse.urlencode(params)
        if proj_uuid:
            path = f"/oslc/contexts/{urllib.parse.quote(proj_uuid)}/workitems.json?{qs}"
        else:
            path = f"/oslc/workitems.json?{qs}"

        ok, data, req_err = _rtc_request_json(path, creds, timeout=20)
        if ok:
            break
        # Retry next OSLC owner syntax only on HTTP 400 (bad query syntax), not auth/network errors
        if "400" not in str(req_err):
            break

    if not ok:
        return False, [], req_err

    raw_items = []
    if isinstance(data, dict):
        raw_items = (
            data.get("oslc:results")
            or data.get("oslc_cm:results")
            or data.get("rdfs:member")
            or []
        )
    elif isinstance(data, list):
        raw_items = data

    items = [_normalize_work_item(x, creds["base_url"]) for x in raw_items if isinstance(x, dict)]
    return True, items[:lim], ""


def _rtc_query_single_work_item(wid: str, creds: dict) -> Tuple[bool, dict, str]:
    """Fallback lookup for one work item via OSLC query (same endpoint Tab Tasks uses)."""
    proj = str(creds.get("project_area") or "").strip()
    proj_uuid = _resolve_project_area_uuid(proj, creds) if proj else ""
    params = [
        ("oslc.pageSize", "5"),
        ("oslc.where", f"dcterms:identifier={wid}"),
        ("oslc.properties", "dcterms:identifier,dcterms:title,dcterms:type,dcterms:modified,dcterms:description,oslc_cm:status,oslc_cmx:priority,rtc_cm:ownedBy,dcterms:contributor,rtc_cm:comments{*}"),
    ]
    qs = urllib.parse.urlencode(params)
    candidate_paths: List[str] = []
    if proj_uuid:
        candidate_paths.append(f"/oslc/contexts/{urllib.parse.quote(proj_uuid)}/workitems.json?{qs}")
    candidate_paths.append(f"/oslc/workitems.json?{qs}")

    last_err = ""
    for path in candidate_paths:
        ok, data, req_err = _rtc_request_json(path, creds, timeout=20)
        if not ok:
            last_err = req_err
            continue
        raw_items = []
        if isinstance(data, dict):
            raw_items = (
                data.get("oslc:results")
                or data.get("oslc_cm:results")
                or data.get("rdfs:member")
                or []
            )
        elif isinstance(data, list):
            raw_items = data
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            it_id = re.sub(r"[^0-9]", "", str(it.get("dcterms:identifier") or it.get("dc:identifier") or it.get("id") or ""))
            if it_id == wid or not it_id:
                return True, it, ""
    return False, {}, last_err or f"Work item {wid} not found via OSLC query."


def _rtc_relative_or_abs_path(url_or_path: str, base_url: str) -> str:
    s = str(url_or_path or "").strip()
    b = str(base_url or "").rstrip("/")
    if b and s.startswith(b):
        return s[len(b):]
    return s


def fetch_rtc_work_item_detail(work_item_id: str, override: Optional[dict] = None) -> Tuple[bool, dict, str]:
    """Fetch full detail for one IBM RTC Work Item by numeric ID (with OSLC & project-context fallbacks)."""
    creds, err = _resolve_rtc_creds(override)
    if err or not creds:
        return False, {}, err
    wid = re.sub(r"[^0-9]", "", str(work_item_id or "").strip())
    if not wid:
        return False, {}, "Invalid IBM RTC work item ID (expected numeric ID, e.g. '12345')."

    # 1. Try direct OSLC-CM resource endpoints (some RTC/EWM servers reject '.json' or require itemName)
    direct_paths = [
        f"/oslc/workitems/{wid}.json",
        f"/oslc/workitems/{wid}",
        f"/resource/itemName/com.ibm.team.workitem.WorkItem/{wid}",
    ]
    last_err = ""
    for path in direct_paths:
        ok, data, req_err = _rtc_request_json(path, creds, timeout=20)
        if ok and isinstance(data, dict):
            return True, _normalize_work_item(data, creds["base_url"]), ""
        last_err = req_err
        # Only try fallback URLs on 404/406/400 (do not retry auth/network failures)
        if not any(code in str(req_err) for code in ("404", "406", "400")):
            return False, {}, req_err

    # 2. Fallback: query via OSLC project-area endpoint (same path Tab Tasks -> RTC uses)
    ok_q, raw_q, q_err = _rtc_query_single_work_item(wid, creds)
    if ok_q and isinstance(raw_q, dict):
        # If the query returned an rdf:about link, try fetching full detail from it once
        about = str(raw_q.get("rdf:about") or "").strip()
        if about:
            rel_about = _rtc_relative_or_abs_path(about, creds["base_url"])
            if rel_about not in direct_paths:
                ok_a, data_a, _ = _rtc_request_json(rel_about, creds, timeout=20)
                if ok_a and isinstance(data_a, dict):
                    return True, _normalize_work_item(data_a, creds["base_url"]), ""
        return True, _normalize_work_item(raw_q, creds["base_url"]), ""

    return False, {}, last_err or q_err or "Unexpected response from IBM RTC."


def _normalize_rtc_comment(raw: dict) -> dict:
    about = str(raw.get("rdf:about") or raw.get("rdf:resource") or "").strip()
    cid = str(raw.get("dcterms:identifier") or raw.get("dc:identifier") or raw.get("id") or "").strip()
    if not cid and about:
        cid = about.rstrip("/").split("/")[-1]
    author = _extract_oslc_label(
        raw.get("dcterms:creator")
        or raw.get("dc:creator")
        or raw.get("rtc_cm:creator")
        or raw.get("creator")
    )
    if author.startswith("http"):
        author = urllib.parse.unquote(author.rstrip("/").split("/")[-1])
    created = str(raw.get("dcterms:created") or raw.get("dc:created") or raw.get("created") or "").strip()
    text = _strip_html(
        raw.get("dcterms:description")
        or raw.get("dc:description")
        or raw.get("description")
        or raw.get("text")
        or ""
    )
    return {
        "id": cid,
        "author": author,
        "created": created,
        "text": text[:4000],
        "url": about,
    }


def _extract_raw_comments_list(data: object) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("oslc_cm:results", "oslc:results", "rtc_cm:comments", "rdfs:member", "results", "comments"):
            val = data.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                return [val]
    return []


def fetch_rtc_work_item_comments(
    work_item_id: str,
    limit: int = 25,
    override: Optional[dict] = None,
) -> Tuple[bool, List[dict], str]:
    """Fetch comments of an IBM RTC work item (with OSLC & project-context fallbacks)."""
    creds, err = _resolve_rtc_creds(override)
    if err or not creds:
        return False, [], err
    wid = re.sub(r"[^0-9]", "", str(work_item_id or "").strip())
    if not wid:
        return False, [], "Invalid IBM RTC work item ID (expected numeric ID, e.g. '12345')."

    limit = max(1, min(int(limit or 25), 100))
    direct_paths = [
        f"/oslc/workitems/{wid}/rtc_cm:comments.json",
        f"/oslc/workitems/{wid}/rtc_cm:comments",
        f"/resource/itemName/com.ibm.team.workitem.WorkItem/{wid}/rtc_cm:comments",
    ]
    last_err = ""
    raw_items: list = []
    found_ok = False
    for path in direct_paths:
        ok, data, req_err = _rtc_request_json(path, creds, timeout=20)
        if ok:
            raw_items = _extract_raw_comments_list(data)
            found_ok = True
            break
        last_err = req_err
        if not any(code in str(req_err) for code in ("404", "406", "400")):
            return False, [], req_err

    # Fallback: locate the item via OSLC project-area query (same as Tab Tasks -> RTC)
    if not found_ok:
        ok_q, raw_q, _ = _rtc_query_single_work_item(wid, creds)
        if ok_q and isinstance(raw_q, dict):
            embedded = _extract_raw_comments_list(raw_q)
            if embedded:
                raw_items = embedded
                found_ok = True
            else:
                about = str(raw_q.get("rdf:about") or "").strip().rstrip("/")
                if about:
                    rel_c = _rtc_relative_or_abs_path(f"{about}/rtc_cm:comments", creds["base_url"])
                    ok_c, data_c, _ = _rtc_request_json(rel_c, creds, timeout=20)
                    if ok_c:
                        raw_items = _extract_raw_comments_list(data_c)
                        found_ok = True
                if not found_ok:
                    # Item exists via OSLC query, just has no comments endpoint / 0 comments
                    found_ok = True
                    raw_items = []

    if not found_ok:
        return False, [], last_err or f"Unable to fetch comments for RTC work item {wid}."

    comments = [_normalize_rtc_comment(it) for it in raw_items if isinstance(it, dict)]
    comments = [c for c in comments if c.get("text") or c.get("author")]
    return True, comments[-limit:], ""


def post_rtc_work_item_comment(
    work_item_id: str,
    comment_text: str,
    override: Optional[dict] = None,
) -> Tuple[bool, dict, str]:
    """Post a new comment onto an IBM RTC work item (guarded by `allow_comment` config flag)."""
    creds, err = _resolve_rtc_creds(override)
    if err or not creds:
        return False, {}, err
    if not creds.get("allow_comment"):
        return (
            False,
            {},
            "Posting comments to IBM RTC is disabled (Read-Only). "
            "Enable 'Allow Comment on RTC' in AI Config → MCP & Knowledge → 🎫 IBM RTC first.",
        )
    wid = re.sub(r"[^0-9]", "", str(work_item_id or "").strip())
    if not wid:
        return False, {}, "Invalid IBM RTC work item ID (expected numeric ID, e.g. '12345')."
    text = str(comment_text or "").strip()
    if not text:
        return False, {}, "Comment text cannot be empty."

    ok, data, req_err = _rtc_request_json(
        f"/oslc/workitems/{wid}/rtc_cm:comments",
        creds,
        timeout=20,
        method="POST",
        payload={"dcterms:description": text},
    )
    if not ok:
        return False, {}, req_err
    result = _normalize_rtc_comment(data) if isinstance(data, dict) and data else {
        "id": "",
        "author": creds.get("username") or "",
        "created": "",
        "text": text[:4000],
        "url": f"{creds['base_url'].rstrip('/')}/oslc/workitems/{wid}/rtc_cm:comments",
    }
    if not result.get("text"):
        result["text"] = text[:4000]
    return True, result, ""


# ------------------------------------------------------------------------------
# AI Agent Tool Executors
# ------------------------------------------------------------------------------

def _tool_rtc_list_work_items(args: dict) -> str:
    cfg = get_ai_rtc_config()
    if not cfg.get("enabled"):
        return "[ERROR] IBM RTC integration is disabled. Enable it in AI Config → MCP & Knowledge → 🎫 IBM RTC."
    query = str(args.get("query") or cfg.get("default_query") or "").strip()
    project_area = str(args.get("project_area") or "").strip()
    limit = int(args.get("limit") or 15)
    ok, items, err = fetch_rtc_work_items(query=query, limit=limit, project_area=project_area)
    if not ok:
        return f"[ERROR] IBM RTC query failed: {err}"
    if not items:
        return f"=== IBM RTC WORK ITEMS (query='{query}') ===\n(No matching work items found.)"
    lines = [f"=== IBM RTC WORK ITEMS ({len(items)} items, query='{query}') ==="]
    for it in items:
        lines.append(
            f"- [RTC #{it['id']}] ({it['type'] or 'WorkItem'} | {it['status'] or '-'} | {it['priority'] or '-'} | owner:{it['owner'] or '-'}) "
            f"{it['title']} — {it['url']}"
        )
    return "\n".join(lines)


def _tool_rtc_get_work_item(args: dict) -> str:
    cfg = get_ai_rtc_config()
    if not cfg.get("enabled"):
        return "[ERROR] IBM RTC integration is disabled. Enable it in AI Config → MCP & Knowledge → 🎫 IBM RTC."
    wid = str(args.get("work_item_id") or args.get("id") or "").strip()
    ok, it, err = fetch_rtc_work_item_detail(wid)
    if not ok:
        return f"[ERROR] IBM RTC get_work_item failed: {err}"
    out = [
        f"=== IBM RTC WORK ITEM #{it['id']} ===",
        f"Title: {it['title']}",
        f"Type: {it['type'] or '-'} | Status: {it['status'] or '-'} | Priority: {it['priority'] or '-'}",
        f"Owner: {it['owner'] or '-'} | Updated: {it['updated'] or '-'}",
        f"URL: {it['url']}",
        f"Description:\n{it['description'] or '(no description)'}",
    ]
    c_ok, comments, _ = fetch_rtc_work_item_comments(wid, limit=10)
    if c_ok and comments:
        out.append(f"\n--- Recent Comments ({len(comments)}) ---")
        for c in comments:
            out.append(f"[{c['created'] or '-'}] {c['author'] or 'unknown'}: {c['text']}")
    return "\n".join(out)


def _tool_rtc_get_comments(args: dict) -> str:
    cfg = get_ai_rtc_config()
    if not cfg.get("enabled"):
        return "[ERROR] IBM RTC integration is disabled. Enable it in AI Config → MCP & Knowledge → 🎫 IBM RTC."
    wid = str(args.get("work_item_id") or args.get("id") or "").strip()
    limit = int(args.get("limit") or 25)
    ok, comments, err = fetch_rtc_work_item_comments(wid, limit=limit)
    if not ok:
        return f"[ERROR] IBM RTC get_comments failed: {err}"
    if not comments:
        return f"=== IBM RTC COMMENTS (Work Item #{wid}) ===\n(No comments found.)"
    lines = [f"=== IBM RTC COMMENTS (Work Item #{wid}, {len(comments)} comments) ==="]
    for idx, c in enumerate(comments, 1):
        lines.append(f"{idx}. [{c['created'] or '-'}] {c['author'] or 'unknown'}:\n   {c['text']}")
    return "\n".join(lines)


def _tool_rtc_add_comment(args: dict) -> str:
    cfg = get_ai_rtc_config()
    if not cfg.get("enabled"):
        return "[ERROR] IBM RTC integration is disabled. Enable it in AI Config → MCP & Knowledge → 🎫 IBM RTC."
    if not cfg.get("allow_comment"):
        return (
            "[ERROR] Posting comments to IBM RTC is disabled (Read-Only). "
            "Ask the user to enable 'Allow Comment on RTC' in AI Config → MCP & Knowledge → 🎫 IBM RTC."
        )
    wid = str(args.get("work_item_id") or args.get("id") or "").strip()
    text = str(args.get("comment") or args.get("text") or "").strip()
    ok, res, err = post_rtc_work_item_comment(wid, text)
    if not ok:
        return f"[ERROR] IBM RTC add_comment failed: {err}"
    return f"[SUCCESS] Posted comment to IBM RTC Work Item #{wid} ({res.get('url') or 'ok'})."
