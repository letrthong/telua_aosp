#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-12: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-12: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# ai_msgraph_auth.py — Shared Microsoft Graph JWT inspection & OAuth2 Device Code
# Auto-Refresh helper for Corporate Outlook (ai_email.py) & MS Teams (ai_teams.py).
#
# Config stored privately in: config/overlay/ai_agent/ai_msgraph_oauth.json (git-ignored)
# Uses Python stdlib only (urllib.request, urllib.parse, base64, json, time).
# ==============================================================================

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file
from .ai_notify import _mask_secret

_OAUTH_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()
_FLOWS_LOCK = threading.Lock()

# Pending OAuth2 Device Code flows keyed by flow_id (in-memory only)
_PENDING_FLOWS: Dict[str, dict] = {}
# Pending OAuth2 Authorization Code + PKCE flows keyed by state (in-memory only)
_PENDING_PKCE_FLOWS: Dict[str, dict] = {}
PKCE_STATE_PREFIX = "msgraph_pkce_"

DEFAULT_GRAPH_SCOPES = (
    "offline_access User.Read Mail.Read Mail.ReadWrite "
    "Chat.Read ChatMessage.Send Calendars.Read"
)

_DEFAULT_OAUTH_CFG = {
    "tenant_id": "organizations",
    "client_id": "",
    "scopes": DEFAULT_GRAPH_SCOPES,
    "refresh_token": "",
    "access_token": "",
    "expires_at": 0,
    "account_email": "",
    "updated_at": "",
}


def _oauth_cfg_file() -> Path:
    return _ai_overlay_file("ai_msgraph_oauth.json")


def inspect_graph_token(token: str) -> dict:
    """Decode JWT payload (without verification) to inspect expiry & account claims.

    Never returns the raw token. Safe for UI display.
    """
    tok = str(token or "").strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    info = {
        "has_token": bool(tok),
        "is_jwt": False,
        "expires_at": None,
        "expires_at_iso": "",
        "remaining_minutes": None,
        "is_expired": False,
        "is_expiring_soon": False,
        "account": "",
    }
    if not tok:
        return info

    parts = tok.split(".")
    if len(parts) < 2:
        return info

    try:
        payload_b64 = parts[1]
        pad = "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload_b64 + pad).decode("utf-8", errors="replace"))
        if not isinstance(claims, dict):
            return info
        info["is_jwt"] = True
        exp = claims.get("exp")
        if isinstance(exp, (int, float)) and exp > 0:
            exp_int = int(exp)
            now = int(time.time())
            diff_sec = exp_int - now
            rem_min = int(diff_sec // 60)
            info["expires_at"] = exp_int
            info["expires_at_iso"] = datetime.fromtimestamp(exp_int).strftime("%Y-%m-%d %H:%M")
            info["remaining_minutes"] = rem_min
            info["is_expired"] = diff_sec <= 0
            info["is_expiring_soon"] = 0 < diff_sec <= 600  # <= 10 min
        acct = (
            claims.get("upn")
            or claims.get("preferred_username")
            or claims.get("unique_name")
            or claims.get("email")
            or ""
        )
        if acct:
            info["account"] = str(acct)
    except Exception:
        pass
    return info


def get_msgraph_oauth_config() -> dict:
    """Load private Microsoft Graph OAuth2 config from overlay."""
    with _OAUTH_LOCK:
        p = _oauth_cfg_file()
        cfg = dict(_DEFAULT_OAUTH_CFG)
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass
        if not str(cfg.get("tenant_id") or "").strip():
            cfg["tenant_id"] = "organizations"
        if not str(cfg.get("scopes") or "").strip():
            cfg["scopes"] = DEFAULT_GRAPH_SCOPES
        return cfg


def save_msgraph_oauth_config(updates: dict) -> dict:
    """Persist Microsoft Graph OAuth2 settings/tokens into overlay."""
    if not isinstance(updates, dict):
        return get_msgraph_oauth_config()
    with _OAUTH_LOCK:
        p = _oauth_cfg_file()
        cfg = dict(_DEFAULT_OAUTH_CFG)
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass

        for key in ("tenant_id", "client_id", "scopes", "account_email", "updated_at"):
            if key in updates:
                cfg[key] = str(updates[key] or "").strip()
        if not cfg.get("tenant_id"):
            cfg["tenant_id"] = "organizations"
        if not cfg.get("scopes"):
            cfg["scopes"] = DEFAULT_GRAPH_SCOPES

        if updates.get("clear_tokens"):
            cfg["refresh_token"] = ""
            cfg["access_token"] = ""
            cfg["expires_at"] = 0
            cfg["account_email"] = ""
        else:
            if "refresh_token" in updates and str(updates["refresh_token"] or "").strip():
                cfg["refresh_token"] = str(updates["refresh_token"]).strip()
            if "access_token" in updates and str(updates["access_token"] or "").strip():
                cfg["access_token"] = str(updates["access_token"]).strip()
            if "expires_at" in updates:
                try:
                    cfg["expires_at"] = int(updates["expires_at"] or 0)
                except (TypeError, ValueError):
                    pass

        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return cfg


def get_msgraph_oauth_public_config() -> dict:
    """Return OAuth2 status safe for UI display (secrets masked)."""
    cfg = get_msgraph_oauth_config()
    rt = str(cfg.get("refresh_token") or "").strip()
    at = str(cfg.get("access_token") or "").strip()
    tok_info = inspect_graph_token(at) if at else inspect_graph_token("")
    return {
        "tenant_id": str(cfg.get("tenant_id") or "organizations"),
        "client_id": str(cfg.get("client_id") or ""),
        "scopes": str(cfg.get("scopes") or DEFAULT_GRAPH_SCOPES),
        "has_refresh_token": bool(rt),
        "refresh_token_masked": _mask_secret(rt) if rt else "",
        "has_access_token": bool(at),
        "account_email": str(cfg.get("account_email") or tok_info.get("account") or ""),
        "updated_at": str(cfg.get("updated_at") or ""),
        "token_info": tok_info,
    }


def _sync_token_to_outlook_and_teams(access_token: str, account_email: str = "") -> None:
    """Sync a freshly obtained OAuth2 Graph access token to both Outlook and MS Teams configs."""
    tok = str(access_token or "").strip()
    if not tok:
        return
    try:
        from .ai_email import get_ai_email_config, save_ai_email_config
        outlook_updates: dict = {"access_token": tok}
        cur_addr = str((get_ai_email_config().get("outlook") or {}).get("address") or "").strip()
        if account_email and not cur_addr:
            outlook_updates["address"] = account_email
        save_ai_email_config({"outlook": outlook_updates}, _sync_teams=False)
    except Exception:
        pass
    try:
        from .ai_teams import save_ai_teams_config
        save_ai_teams_config({"access_token": tok}, _sync_outlook=False)
    except Exception:
        pass


def _post_form(url: str, data: dict, timeout: int = 15) -> Tuple[int, dict, str]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return resp.status, (json.loads(raw) if raw else {}), ""
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            j = json.loads(raw) if raw else {}
            if isinstance(j, dict):
                return exc.code, j, str(j.get("error_description") or j.get("error") or exc.reason)
        except Exception:
            pass
        return exc.code, {}, f"HTTP {exc.code}: {raw or exc.reason}"
    except Exception as exc:
        return 0, {}, str(exc)


def start_device_code_flow(
    tenant_id: Optional[str] = None,
    client_id: Optional[str] = None,
    scopes: Optional[str] = None,
) -> Tuple[bool, dict, str]:
    """Start Microsoft Entra ID OAuth2 Device Code Flow."""
    cfg = get_msgraph_oauth_config()
    tid = (tenant_id or "").strip() or str(cfg.get("tenant_id") or "organizations").strip()
    cid = (client_id or "").strip() or str(cfg.get("client_id") or "").strip()
    scp = (scopes or "").strip() or str(cfg.get("scopes") or DEFAULT_GRAPH_SCOPES).strip()

    if not cid:
        return (
            False,
            {},
            "Missing Azure AD Client ID (Application ID). Enter a Public Client ID first.",
        )

    # Persist tenant_id / client_id / scopes so user doesn't have to re-enter them
    save_msgraph_oauth_config({"tenant_id": tid, "client_id": cid, "scopes": scp})

    url = f"https://login.microsoftonline.com/{urllib.parse.quote(tid)}/oauth2/v2.0/devicecode"
    status, body, err = _post_form(url, {"client_id": cid, "scope": scp})
    if status != 200 or not body.get("device_code"):
        return False, {}, err or f"Failed to start Device Code flow (HTTP {status})"

    flow_id = uuid.uuid4().hex[:16]
    expires_in = int(body.get("expires_in") or 900)
    interval = max(2, int(body.get("interval") or 5))
    now = int(time.time())

    with _FLOWS_LOCK:
        # Clean up expired flows
        expired_ids = [k for k, v in _PENDING_FLOWS.items() if v.get("expires_at", 0) < now]
        for k in expired_ids:
            _PENDING_FLOWS.pop(k, None)
        _PENDING_FLOWS[flow_id] = {
            "tenant_id": tid,
            "client_id": cid,
            "scopes": scp,
            "device_code": body["device_code"],
            "user_code": body.get("user_code", ""),
            "verification_uri": body.get("verification_uri") or "https://microsoft.com/devicelogin",
            "interval": interval,
            "expires_at": now + expires_in,
        }

    return True, {
        "flow_id": flow_id,
        "user_code": body.get("user_code", ""),
        "verification_uri": body.get("verification_uri") or "https://microsoft.com/devicelogin",
        "message": body.get("message", ""),
        "expires_in": expires_in,
        "interval": interval,
    }, ""


def poll_device_code_flow(flow_id: str) -> Tuple[str, dict, str]:
    """Poll Microsoft token endpoint for an in-progress Device Code flow.

    Returns (status, info_dict, error_message) where status is "pending" | "ok" | "error".
    """
    fid = str(flow_id or "").strip()
    with _FLOWS_LOCK:
        flow = _PENDING_FLOWS.get(fid)
    if not flow:
        return "error", {}, "Device login session not found or expired. Please start again."

    if int(time.time()) >= int(flow.get("expires_at") or 0):
        with _FLOWS_LOCK:
            _PENDING_FLOWS.pop(fid, None)
        return "error", {}, "Device login code expired. Please click Sign in again."

    tid = flow["tenant_id"]
    cid = flow["client_id"]
    url = f"https://login.microsoftonline.com/{urllib.parse.quote(tid)}/oauth2/v2.0/token"
    status, body, err = _post_form(
        url,
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": cid,
            "device_code": flow["device_code"],
        },
    )

    if status == 200 and body.get("access_token"):
        access_token = str(body["access_token"]).strip()
        refresh_token = str(body.get("refresh_token") or "").strip()
        expires_in = int(body.get("expires_in") or 3600)
        tok_info = inspect_graph_token(access_token)
        expires_at = tok_info.get("expires_at") or (int(time.time()) + expires_in)
        account_email = tok_info.get("account") or ""

        save_msgraph_oauth_config({
            "tenant_id": tid,
            "client_id": cid,
            "scopes": flow.get("scopes") or DEFAULT_GRAPH_SCOPES,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at,
            "account_email": account_email,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        _sync_token_to_outlook_and_teams(access_token, account_email=account_email)
        with _FLOWS_LOCK:
            _PENDING_FLOWS.pop(fid, None)
        return "ok", {
            "account_email": account_email,
            "has_refresh_token": bool(refresh_token),
            "expires_at": expires_at,
            "token_info": tok_info,
        }, ""

    err_code = str(body.get("error") or "").strip().lower()
    if err_code in ("authorization_pending", "slow_down"):
        return "pending", {"error_code": err_code}, ""

    # Terminal error (expired_token, access_denied, bad_verification_code, etc.)
    with _FLOWS_LOCK:
        _PENDING_FLOWS.pop(fid, None)
    return "error", {"error_code": err_code}, err or f"Device login failed ({err_code or status})"


def _normalize_pkce_redirect_uri(redirect_uri: Optional[str]) -> str:
    """Normalize redirect URI for Entra ID public clients (http://localhost or http://localhost:<port>)."""
    raw = str(redirect_uri or "").strip()
    if not raw:
        return "http://localhost"
    try:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme in ("http", "https") and parsed.hostname in ("localhost", "127.0.0.1"):
            port_part = f":{parsed.port}" if parsed.port else ""
            # Entra ID matches http://localhost on any port when path is empty
            return f"http://localhost{port_part}"
    except Exception:
        pass
    return "http://localhost"


def start_pkce_flow(
    tenant_id: Optional[str] = None,
    client_id: Optional[str] = None,
    scopes: Optional[str] = None,
    redirect_uri: Optional[str] = None,
) -> Tuple[bool, dict, str]:
    """Start Microsoft Entra ID OAuth2 Authorization Code + PKCE browser login flow."""
    cfg = get_msgraph_oauth_config()
    tid = (tenant_id or "").strip() or str(cfg.get("tenant_id") or "organizations").strip()
    cid = (client_id or "").strip() or str(cfg.get("client_id") or "").strip()
    scp = (scopes or "").strip() or str(cfg.get("scopes") or DEFAULT_GRAPH_SCOPES).strip()

    if not cid:
        return (
            False,
            {},
            "Missing Azure AD Client ID (Application ID). Click '⚡ MS Graph CLI' or enter a Public Client ID first.",
        )

    redir = _normalize_pkce_redirect_uri(redirect_uri)
    save_msgraph_oauth_config({"tenant_id": tid, "client_id": cid, "scopes": scp})

    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    state = f"{PKCE_STATE_PREFIX}{secrets.token_hex(12)}"
    now = int(time.time())

    with _FLOWS_LOCK:
        expired_ids = [k for k, v in _PENDING_PKCE_FLOWS.items() if v.get("expires_at", 0) < now]
        for k in expired_ids:
            _PENDING_PKCE_FLOWS.pop(k, None)
        _PENDING_PKCE_FLOWS[state] = {
            "tenant_id": tid,
            "client_id": cid,
            "scopes": scp,
            "redirect_uri": redir,
            "code_verifier": code_verifier,
            "expires_at": now + 900,
        }

    params = urllib.parse.urlencode({
        "client_id": cid,
        "response_type": "code",
        "redirect_uri": redir,
        "response_mode": "query",
        "scope": scp,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    })
    auth_url = f"https://login.microsoftonline.com/{urllib.parse.quote(tid)}/oauth2/v2.0/authorize?{params}"
    return True, {
        "state": state,
        "auth_url": auth_url,
        "redirect_uri": redir,
        "expires_in": 900,
    }, ""


def complete_pkce_flow(
    state: str = "",
    code: str = "",
    redirect_url: str = "",
    error: str = "",
    error_description: str = "",
) -> Tuple[bool, dict, str]:
    """Complete OAuth2 PKCE flow from callback params or a pasted redirect URL."""
    st = str(state or "").strip()
    auth_code = str(code or "").strip()
    err_code = str(error or "").strip()
    err_desc = str(error_description or "").strip()

    if redirect_url and str(redirect_url).strip():
        raw_url = str(redirect_url).strip()
        try:
            parsed = urllib.parse.urlparse(raw_url)
            qs = urllib.parse.parse_qs(parsed.query)
            if not auth_code and qs.get("code"):
                auth_code = str(qs["code"][0]).strip()
            if not st and qs.get("state"):
                st = str(qs["state"][0]).strip()
            if not err_code and qs.get("error"):
                err_code = str(qs["error"][0]).strip()
            if not err_desc and qs.get("error_description"):
                err_desc = str(qs["error_description"][0]).strip()
        except Exception:
            pass

    if err_code:
        if st:
            with _FLOWS_LOCK:
                _PENDING_PKCE_FLOWS.pop(st, None)
        return False, {}, err_desc or f"Microsoft sign-in error: {err_code}"

    if not auth_code:
        return False, {}, "Missing authorization 'code' in redirect URL. Copy the full URL starting with http://localhost/?code=..."

    with _FLOWS_LOCK:
        flow = _PENDING_PKCE_FLOWS.get(st) if st else None
        if not flow and len(_PENDING_PKCE_FLOWS) == 1:
            # Fallback if user pasted only ?code=... without state
            st, flow = next(iter(_PENDING_PKCE_FLOWS.items()))

    if not flow:
        return False, {}, "PKCE login session not found or expired. Click '🌐 Sign in Browser (PKCE)' again."

    if int(time.time()) >= int(flow.get("expires_at") or 0):
        with _FLOWS_LOCK:
            _PENDING_PKCE_FLOWS.pop(st, None)
        return False, {}, "PKCE login session expired. Please click '🌐 Sign in Browser (PKCE)' again."

    tid = flow["tenant_id"]
    cid = flow["client_id"]
    url = f"https://login.microsoftonline.com/{urllib.parse.quote(tid)}/oauth2/v2.0/token"
    status, body, err = _post_form(
        url,
        {
            "grant_type": "authorization_code",
            "client_id": cid,
            "code": auth_code,
            "redirect_uri": flow["redirect_uri"],
            "code_verifier": flow["code_verifier"],
            "scope": flow.get("scopes") or DEFAULT_GRAPH_SCOPES,
        },
    )

    if status != 200 or not body.get("access_token"):
        return False, {}, err or f"Token exchange failed (HTTP {status})"

    access_token = str(body["access_token"]).strip()
    refresh_token = str(body.get("refresh_token") or "").strip()
    expires_in = int(body.get("expires_in") or 3600)
    tok_info = inspect_graph_token(access_token)
    expires_at = tok_info.get("expires_at") or (int(time.time()) + expires_in)
    account_email = tok_info.get("account") or ""

    save_msgraph_oauth_config({
        "tenant_id": tid,
        "client_id": cid,
        "scopes": flow.get("scopes") or DEFAULT_GRAPH_SCOPES,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "account_email": account_email,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })
    _sync_token_to_outlook_and_teams(access_token, account_email=account_email)
    with _FLOWS_LOCK:
        _PENDING_PKCE_FLOWS.pop(st, None)

    return True, {
        "account_email": account_email,
        "has_refresh_token": bool(refresh_token),
        "expires_at": expires_at,
        "token_info": tok_info,
    }, ""


def refresh_graph_access_token(force: bool = False) -> Tuple[bool, str, str]:
    """Refresh Microsoft Graph access_token using the saved OAuth2 refresh_token.

    Returns (ok, access_token, error_message).
    """
    with _REFRESH_LOCK:
        cfg = get_msgraph_oauth_config()
        rt = str(cfg.get("refresh_token") or "").strip()
        cid = str(cfg.get("client_id") or "").strip()
        tid = str(cfg.get("tenant_id") or "organizations").strip()
        scp = str(cfg.get("scopes") or DEFAULT_GRAPH_SCOPES).strip()

        if not rt or not cid:
            return False, "", "OAuth2 Auto-Refresh is not configured (missing Client ID or Refresh Token)."

        cur_at = str(cfg.get("access_token") or "").strip()
        if not force and cur_at:
            info = inspect_graph_token(cur_at)
            rem = info.get("remaining_minutes")
            if not info.get("is_expired") and (rem is None or rem > 5):
                return True, cur_at, ""

        url = f"https://login.microsoftonline.com/{urllib.parse.quote(tid)}/oauth2/v2.0/token"
        status, body, err = _post_form(
            url,
            {
                "grant_type": "refresh_token",
                "client_id": cid,
                "refresh_token": rt,
                "scope": scp,
            },
        )
        if status != 200 or not body.get("access_token"):
            return False, "", err or f"Token refresh failed (HTTP {status})"

        new_at = str(body["access_token"]).strip()
        new_rt = str(body.get("refresh_token") or rt).strip()
        expires_in = int(body.get("expires_in") or 3600)
        tok_info = inspect_graph_token(new_at)
        expires_at = tok_info.get("expires_at") or (int(time.time()) + expires_in)
        account_email = tok_info.get("account") or str(cfg.get("account_email") or "")

        save_msgraph_oauth_config({
            "access_token": new_at,
            "refresh_token": new_rt,
            "expires_at": expires_at,
            "account_email": account_email,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        _sync_token_to_outlook_and_teams(new_at, account_email=account_email)
        return True, new_at, ""


def resolve_valid_graph_token(
    explicit_token: Optional[str] = None,
    saved_token: str = "",
    fallback_token: str = "",
) -> str:
    """Resolve a usable Microsoft Graph Bearer token, auto-refreshing via OAuth2 if needed."""
    tok = (explicit_token or "").strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    if tok:
        return tok

    candidate = (saved_token or "").strip() or (fallback_token or "").strip()
    if candidate.lower().startswith("bearer "):
        candidate = candidate[7:].strip()

    if candidate:
        info = inspect_graph_token(candidate)
        rem = info.get("remaining_minutes")
        # Still valid with > 5 min margin -> use directly
        if not info.get("is_expired") and (rem is None or rem > 5):
            return candidate

    # Missing, expired, or expiring soon -> try OAuth2 refresh_token automatically
    ok, fresh_tok, _ = refresh_graph_access_token(force=False)
    if ok and fresh_tok:
        return fresh_tok

    # Fall back to whatever saved token exists so the caller gets a clear 401 expiry error
    return candidate
