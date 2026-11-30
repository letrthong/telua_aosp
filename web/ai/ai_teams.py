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
# ai_teams.py — Microsoft Teams Integration for Telua AI Agent
#   - Mode 1: Incoming Webhook / Power Automate Workflow URL (1-way channel push)
#   - Mode 2: Microsoft Graph API (2-way read chats/messages & send replies;
#             can reuse the Microsoft Graph token saved in AI Config -> Email -> Outlook)
#
# Config stored privately in: config/overlay/ai_agent/ai_teams.json (git-ignored)
# Uses Python stdlib only (urllib.request, json) — zero extra pip dependencies.
# ==============================================================================

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file
from .ai_notify import _mask_secret, _sanitize_for_safe_mode

_TEAMS_LOCK = threading.Lock()

_DEFAULT_TEAMS_CFG = {
    "enabled": False,
    "connection_mode": "webhook",  # "webhook" | "graph_api" | "both"
    "webhook_url": "",
    "access_token": "",
    "reuse_outlook_token": True,
    "default_chat_id": "",
    "safe_mode": True,
    "allow_send": False,
}


def _infer_teams_connection_mode(cfg: dict) -> str:
    mode = str(cfg.get("connection_mode") or "").strip().lower()
    if mode in ("webhook", "graph_api", "both"):
        return mode
    has_wh = bool(str(cfg.get("webhook_url") or "").strip())
    has_graph = bool(str(cfg.get("access_token") or "").strip() or str(cfg.get("default_chat_id") or "").strip())
    if has_wh and has_graph:
        return "both"
    if has_graph and not has_wh:
        return "graph_api"
    return "webhook"


def _teams_cfg_file() -> Path:
    return _ai_overlay_file("ai_teams.json")


def get_ai_teams_config() -> dict:
    """Load private MS Teams config from config/overlay/ai_agent/ai_teams.json."""
    with _TEAMS_LOCK:
        p = _teams_cfg_file()
        cfg = dict(_DEFAULT_TEAMS_CFG)
        raw_loaded = None
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    raw_loaded = loaded
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass
        if not (isinstance(raw_loaded, dict) and raw_loaded.get("connection_mode")):
            cfg["connection_mode"] = _infer_teams_connection_mode(raw_loaded or {})
        else:
            cfg["connection_mode"] = _infer_teams_connection_mode(cfg)
        return cfg


def get_ai_teams_public_config() -> dict:
    """Return MS Teams config safe for UI display (secrets masked)."""
    cfg = get_ai_teams_config()
    wh = str(cfg.get("webhook_url") or "")
    tok = str(cfg.get("access_token") or "")
    reuse = bool(cfg.get("reuse_outlook_token", True))
    outlook_tok = ""
    if reuse and not tok:
        try:
            from .ai_email import get_ai_email_config
            outlook_tok = str((get_ai_email_config().get("outlook") or {}).get("access_token") or "").strip()
        except Exception:
            outlook_tok = ""
    eff_tok = tok or outlook_tok
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "connection_mode": _infer_teams_connection_mode(cfg),
        "has_webhook": bool(wh),
        "webhook_masked": _mask_secret(wh, keep=6) if wh else "",
        "has_token": bool(eff_tok),
        "token_synced_from_outlook": bool(not tok and outlook_tok),
        "access_token_masked": _mask_secret(eff_tok) if eff_tok else "",
        "reuse_outlook_token": reuse,
        "default_chat_id": str(cfg.get("default_chat_id") or ""),
        "safe_mode": bool(cfg.get("safe_mode", True)),
        "allow_send": bool(cfg.get("allow_send", False)),
    }


def save_ai_teams_config(updates: dict, *, _sync_outlook: bool = True) -> dict:
    """Persist MS Teams configuration into config/overlay/ai_agent/ai_teams.json."""
    if not isinstance(updates, dict):
        return get_ai_teams_config()
    synced_token: Optional[str] = None
    should_sync_outlook = False
    with _TEAMS_LOCK:
        p = _teams_cfg_file()
        cfg = dict(_DEFAULT_TEAMS_CFG)
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass

        for key in ("enabled", "reuse_outlook_token", "safe_mode", "allow_send"):
            if key in updates:
                cfg[key] = bool(updates[key])
        if "connection_mode" in updates:
            cm = str(updates["connection_mode"] or "").strip().lower()
            if cm in ("webhook", "graph_api", "both"):
                cfg["connection_mode"] = cm
        if "default_chat_id" in updates:
            cfg["default_chat_id"] = str(updates["default_chat_id"] or "").strip()

        if updates.get("clear_webhook"):
            cfg["webhook_url"] = ""
        elif "webhook_url" in updates and str(updates["webhook_url"] or "").strip():
            cfg["webhook_url"] = str(updates["webhook_url"]).strip()

        if updates.get("clear_token"):
            cfg["access_token"] = ""
        elif "access_token" in updates and str(updates["access_token"] or "").strip():
            tok = str(updates["access_token"]).strip()
            if tok.lower().startswith("bearer "):
                tok = tok[7:].strip()
            cfg["access_token"] = tok
            synced_token = tok
            should_sync_outlook = bool(_sync_outlook and cfg.get("reuse_outlook_token", True))

        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 2-way Microsoft Graph token sync: Teams -> Outlook (outside _TEAMS_LOCK to avoid lock ordering issues)
    if should_sync_outlook and synced_token:
        try:
            from .ai_email import save_ai_email_config
            save_ai_email_config({"outlook": {"access_token": synced_token}}, _sync_teams=False)
        except Exception:
            pass
    return cfg


def _resolve_teams_token(access_token: Optional[str] = None) -> str:
    tok = (access_token or "").strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    if tok:
        return tok
    cfg = get_ai_teams_config()
    tok = str(cfg.get("access_token") or "").strip()
    if tok:
        return tok
    if cfg.get("reuse_outlook_token", True):
        try:
            from .ai_email import get_ai_email_config
            tok = str((get_ai_email_config().get("outlook") or {}).get("access_token") or "").strip()
        except Exception:
            tok = ""
    return tok


def _teams_graph_request(method: str, path: str, token: str, payload: Optional[dict] = None) -> Tuple[bool, dict, str]:
    url = path if path.startswith("http") else f"https://graph.microsoft.com/v1.0{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    body_bytes = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return True, (json.loads(raw) if raw else {}), ""
    except urllib.error.HTTPError as exc:
        err_detail = exc.reason
        try:
            raw = exc.read().decode("utf-8", errors="replace")[:500]
            j = json.loads(raw)
            if isinstance(j, dict) and isinstance(j.get("error"), dict):
                err_detail = j["error"].get("message") or raw
            elif raw:
                err_detail = raw
        except Exception:
            pass
        if exc.code == 401:
            return False, {}, f"HTTP 401 Unauthorized: token expired or invalid ({err_detail})"
        if exc.code == 403:
            return False, {}, f"HTTP 403 Forbidden: grant Chat.Read / ChatMessage.Send in Graph Explorer ({err_detail})"
        return False, {}, f"HTTP {exc.code}: {err_detail}"
    except Exception as exc:
        return False, {}, str(exc)


def _strip_html(raw_html: str) -> str:
    txt = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html or "")
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def send_teams_webhook(
    text: str,
    title: str = "Telua AI Agent",
    webhook_url: Optional[str] = None,
) -> Tuple[bool, str]:
    """Send a notification card to a Microsoft Teams channel via Incoming Webhook or Workflow URL."""
    cfg = get_ai_teams_config()
    url = (webhook_url or "").strip() or str(cfg.get("webhook_url") or "").strip()
    if not url:
        return False, "Missing Microsoft Teams Webhook URL."
    if not url.startswith("https://"):
        return False, "Teams Webhook URL must start with https://"

    content = (text or "").strip()
    if not content:
        return False, "Message text must not be empty."
    if cfg.get("safe_mode", True):
        content = f"{_sanitize_for_safe_mode(content)}\n\n(🛡 Safe Mode: code/paths redacted)"

    # Adaptive Card payload works with both Power Automate Workflows & Teams Incoming Webhooks
    payload = {
        "type": "message",
        "text": f"**{title}**\n\n{content}",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard",
                    "version": "1.4",
                    "body": [
                        {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium"},
                        {"type": "TextBlock", "text": content, "wrap": True},
                    ],
                },
            }
        ],
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = getattr(resp, "status", 200)
            if 200 <= code < 300:
                return True, f"Sent message to MS Teams webhook (HTTP {code})"
            return False, f"Teams webhook returned HTTP {code}"
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return False, f"Teams webhook HTTP {exc.code}: {err_body or exc.reason}"
    except Exception as exc:
        return False, f"Teams webhook error: {exc}"


def fetch_teams_chats(limit: int = 12, access_token: Optional[str] = None) -> Tuple[bool, List[Dict], str]:
    """List recent MS Teams chats via Microsoft Graph API (/me/chats)."""
    tok = _resolve_teams_token(access_token)
    if not tok:
        return False, [], "Missing Microsoft Graph Access Token (paste token in MS Teams or Outlook tab)."

    limit = max(1, min(int(limit or 12), 30))
    path = f"/me/chats?$top={limit}&$expand=lastMessagePreview"
    ok, data, err = _teams_graph_request("GET", path, tok)
    if not ok:
        return False, [], err

    chats = []
    for c in (data.get("value") or []):
        cid = str(c.get("id") or "")
        topic = str(c.get("topic") or "").strip()
        ctype = str(c.get("chatType") or "")
        prev = c.get("lastMessagePreview") or {}
        body_prev = _strip_html(((prev.get("body") or {}).get("content") or ""))[:1000]
        sender = (((prev.get("from") or {}).get("user") or {}).get("displayName") or "")
        raw_dt = str(prev.get("createdDateTime") or c.get("lastUpdatedDateTime") or "")
        date_str = raw_dt
        try:
            dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
            date_str = dt.astimezone().strftime("%d/%m %H:%M:%S")
        except Exception:
            pass
        chats.append({
            "chat_id": cid,
            "topic": topic or (sender if ctype == "oneOnOne" and sender else f"({ctype or 'chat'})"),
            "chat_type": ctype,
            "last_sender": sender,
            "last_date": date_str,
            "last_text": body_prev,
        })
    return True, chats, ""


def fetch_teams_messages(
    chat_id: Optional[str] = None,
    limit: int = 10,
    access_token: Optional[str] = None,
) -> Tuple[bool, List[Dict], str]:
    """Fetch recent messages from a specific MS Teams chat (or list recent chats if chat_id omitted)."""
    tok = _resolve_teams_token(access_token)
    if not tok:
        return False, [], "Missing Microsoft Graph Access Token."

    cfg = get_ai_teams_config()
    cid = (chat_id or "").strip() or str(cfg.get("default_chat_id") or "").strip()
    limit = max(1, min(int(limit or 10), 30))

    if not cid:
        ok, chats, err = fetch_teams_chats(limit=limit, access_token=tok)
        if not ok:
            return False, [], err
        return True, [
            {
                "chat_id": c["chat_id"],
                "from": c["last_sender"] or c["topic"],
                "topic": c["topic"],
                "date": c["last_date"],
                "text": c["last_text"],
            }
            for c in chats
        ], ""

    enc_cid = urllib.parse.quote(cid, safe="")
    ok, data, err = _teams_graph_request("GET", f"/me/chats/{enc_cid}/messages?$top={limit}", tok)
    if not ok:
        return False, [], err

    msgs = []
    for m in (data.get("value") or []):
        text = _strip_html(((m.get("body") or {}).get("content") or ""))
        if not text:
            continue
        sender = (((m.get("from") or {}).get("user") or {}).get("displayName") or "system")
        raw_dt = str(m.get("createdDateTime") or "")
        date_str = raw_dt
        try:
            dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
            date_str = dt.astimezone().strftime("%d/%m %H:%M:%S")
        except Exception:
            pass
        msgs.append({
            "chat_id": cid,
            "from": sender,
            "date": date_str,
            "text": text[:4000],
        })
    return True, msgs, ""


def send_teams_chat_message(
    text: str,
    chat_id: Optional[str] = None,
    access_token: Optional[str] = None,
    bypass_allow_check: bool = False,
) -> Tuple[bool, str]:
    """Send a message to an MS Teams chat via Microsoft Graph API."""
    cfg = get_ai_teams_config()
    if not bypass_allow_check and not cfg.get("allow_send", False):
        return False, "Sending Teams Graph messages is disabled (enable 'Allow AI to send Teams messages' in AI Config -> Notify -> MS Teams)."
    tok = _resolve_teams_token(access_token)
    if not tok:
        return False, "Missing Microsoft Graph Access Token."
    cid = (chat_id or "").strip() or str(cfg.get("default_chat_id") or "").strip()
    if not cid:
        return False, "Missing Teams Chat ID (click '📥 Preview Chats' to pick a Chat ID)."

    content = (text or "").strip()
    if not content:
        return False, "Message text must not be empty."
    if cfg.get("safe_mode", True):
        content = f"{_sanitize_for_safe_mode(content)}\n(🛡 Safe Mode: code/paths redacted)"

    enc_cid = urllib.parse.quote(cid, safe="")
    ok, _data, err = _teams_graph_request(
        "POST",
        f"/me/chats/{enc_cid}/messages",
        tok,
        payload={"body": {"contentType": "text", "content": content}},
    )
    if not ok:
        return False, err
    return True, f"Sent message to MS Teams chat {cid[:24]}..."


# ==============================================================================
# AI Agent Tools (read_teams_messages / send_teams_message)
# ==============================================================================

def _tool_read_teams_messages(args: dict) -> str:
    """Read recent MS Teams chats or messages from a specific chat via Microsoft Graph API."""
    cfg = get_ai_teams_config()
    if not cfg.get("enabled"):
        return "[ERROR] MS Teams integration is disabled. Enable and configure it in AI Config -> Notify -> MS Teams."
    chat_id = str(args.get("chat_id") or "").strip() or None
    limit = max(1, min(int(args.get("limit") or 10), 50))
    ok, msgs, err = fetch_teams_messages(chat_id=chat_id, limit=limit)
    if not ok:
        return f"[ERROR] Failed to read MS Teams: {err}"
    if not msgs:
        return "(No recent MS Teams messages found.)"
    lines = [f"Found {len(msgs)} MS Teams item(s):"]
    for i, m in enumerate(msgs, 1):
        topic = f" [{m['topic']}]" if m.get("topic") else ""
        lines.append(f"{i}. [{m['date']}]{topic} {m['from']}: {m['text']}")
    return "\n".join(lines)


def _tool_send_teams_message(args: dict) -> str:
    """Send a message to Microsoft Teams (prefers Webhook URL if configured, else Graph API chat)."""
    cfg = get_ai_teams_config()
    if not cfg.get("enabled"):
        return "[ERROR] MS Teams integration is disabled. Enable and configure it in AI Config -> Notify -> MS Teams."
    text = str(args.get("message") or args.get("text") or "").strip()
    title = str(args.get("title") or "Telua AI Agent").strip()
    chat_id = str(args.get("chat_id") or "").strip() or None
    if not text:
        return "[ERROR] 'message' must not be empty."

    # If a specific chat_id is passed, send via Graph API; else prefer Webhook if configured
    if chat_id:
        ok, info = send_teams_chat_message(text=text, chat_id=chat_id)
    elif cfg.get("webhook_url"):
        if not cfg.get("allow_send", False):
            return "[ERROR] Sending Teams messages is disabled (enable 'Allow AI to send Teams messages' in AI Config -> Notify -> MS Teams)."
        ok, info = send_teams_webhook(text=text, title=title)
    else:
        ok, info = send_teams_chat_message(text=text)
    return f"[SUCCESS] {info}" if ok else f"[ERROR] {info}"


# ==============================================================================
# Upcoming Meetings / Calendar (Microsoft Graph API + Windows Outlook Desktop COM)
# ==============================================================================

def fetch_calendar_events(
    days: int = 7,
    access_token: Optional[str] = None,
) -> Tuple[bool, dict, str]:
    """Fetch upcoming calendar meetings from Microsoft Graph API or Windows Outlook Desktop COM.

    Returns: (ok, {"connected": bool, "source": "graph_api"|"desktop_com"|"none", "events": [...]}, error_msg)
    """
    from datetime import timedelta, timezone

    days = max(1, min(int(days or 7), 30))
    now_local = datetime.now().astimezone()
    start_dt = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_dt = start_dt + timedelta(days=days)
    today_ymd = now_local.strftime("%Y-%m-%d")

    tok = _resolve_teams_token(access_token)
    if tok:
        start_iso = start_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = end_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {
            "startDateTime": start_iso,
            "endDateTime": end_iso,
            "$top": "30",
            "$orderby": "start/dateTime asc",
            "$select": "id,subject,start,end,organizer,location,isOnlineMeeting,onlineMeeting,isAllDay",
        }
        path = f"/me/calendarView?{urllib.parse.urlencode(params)}"
        ok, data, err = _teams_graph_request("GET", path, tok)
        if not ok:
            return False, {"connected": True, "source": "graph_api", "events": []}, err

        events = []
        for ev in (data.get("value") or []):
            s_raw = str(((ev.get("start") or {}).get("dateTime") or ""))
            e_raw = str(((ev.get("end") or {}).get("dateTime") or ""))
            s_fmt, e_fmt, ev_ymd = s_raw, e_raw, ""
            try:
                # Graph returns UTC dateTime without 'Z' unless Prefer header is set
                s_clean = s_raw.split(".")[0]
                if not s_clean.endswith("Z") and "+" not in s_clean:
                    s_clean += "+00:00"
                sdt = datetime.fromisoformat(s_clean.replace("Z", "+00:00")).astimezone()
                s_fmt = sdt.strftime("%d/%m %H:%M")
                ev_ymd = sdt.strftime("%Y-%m-%d")
            except Exception:
                pass
            try:
                e_clean = e_raw.split(".")[0]
                if not e_clean.endswith("Z") and "+" not in e_clean:
                    e_clean += "+00:00"
                edt = datetime.fromisoformat(e_clean.replace("Z", "+00:00")).astimezone()
                e_fmt = edt.strftime("%H:%M")
            except Exception:
                pass
            org = (((ev.get("organizer") or {}).get("emailAddress") or {}).get("name") or "")
            loc = str(((ev.get("location") or {}).get("displayName") or "")).strip()
            join_url = str(((ev.get("onlineMeeting") or {}).get("joinUrl") or "")).strip()
            events.append({
                "id": str(ev.get("id") or ""),
                "subject": str(ev.get("subject") or "(No title)"),
                "start": s_fmt,
                "end": e_fmt,
                "date_ymd": ev_ymd,
                "is_today": ev_ymd == today_ymd,
                "is_all_day": bool(ev.get("isAllDay", False)),
                "organizer": org,
                "location": loc,
                "is_online": bool(ev.get("isOnlineMeeting") or join_url),
                "join_url": join_url,
            })
        return True, {"connected": True, "source": "graph_api", "events": events}, ""

    # Fallback: Windows Outlook Desktop COM if configured in Email -> Outlook
    try:
        from .ai_email import get_ai_email_config, _run_outlook_powershell
        o = (get_ai_email_config().get("outlook") or {})
        if o.get("enabled") and o.get("mode") == "desktop_com":
            ps = f"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ol = New-Object -ComObject Outlook.Application
$ns = $ol.GetNamespace('MAPI')
$cal = $ns.GetDefaultFolder(9)
$items = $cal.Items
$items.IncludeRecurrences = $true
$items.Sort('[Start]')
$start = (Get-Date).Date
$end = $start.AddDays({days})
$filter = "[Start] >= '" + $start.ToString('g') + "' AND [Start] <= '" + $end.ToString('g') + "'"
$restricted = $items.Restrict($filter)
$out = @()
foreach ($it in $restricted) {{
    if ($out.Count -ge 25) {{ break }}
    try {{
        $s = $it.Start
        $e = $it.End
        $out += [PSCustomObject]@{{
            id = [string]$it.EntryID
            subject = if ($it.Subject) {{ [string]$it.Subject }} else {{ '(No title)' }}
            start = $s.ToString('dd/MM HH:mm')
            end = $e.ToString('HH:mm')
            date_ymd = $s.ToString('yyyy-MM-dd')
            is_today = ($s.ToString('yyyy-MM-dd') -eq '{today_ymd}')
            is_all_day = [bool]$it.AllDayEvent
            organizer = [string]$it.Organizer
            location = [string]$it.Location
            is_online = ([string]$it.Location -match 'Teams|http')
            join_url = ''
        }}
    }} catch {{ continue }}
}}
if ($out.Count -eq 0) {{ Write-Output '[]' }} else {{ $out | ConvertTo-Json -Compress -Depth 3 }}
"""
            ok, out, err = _run_outlook_powershell(ps, timeout=20)
            if not ok:
                return False, {"connected": True, "source": "desktop_com", "events": []}, err
            parsed = json.loads(out) if out else []
            if isinstance(parsed, dict):
                parsed = [parsed]
            return True, {"connected": True, "source": "desktop_com", "events": parsed}, ""
    except Exception:
        pass

    return True, {"connected": False, "source": "none", "events": []}, ""


def _tool_read_calendar_events(args: dict) -> str:
    """Read upcoming Teams/Outlook Calendar meetings (Today or next N days)."""
    days = max(1, min(int(args.get("days") or 7), 30))
    ok, res, err = fetch_calendar_events(days=days)
    if not ok:
        return f"[ERROR] Failed to read calendar: {err}"
    if not res.get("connected"):
        return "[ERROR] Calendar not connected. Configure Microsoft Graph Token (with Calendars.Read) in AI Config -> Notify -> MS Teams or Email -> Outlook."
    events = res.get("events") or []
    if not events:
        return f"(No meetings scheduled in the next {days} day(s).)"
    lines = [f"Found {len(events)} upcoming meeting(s) (next {days} day(s), via {res.get('source')}):"]
    for i, ev in enumerate(events, 1):
        tag = " [TODAY]" if ev.get("is_today") else ""
        org = f" | Org: {ev['organizer']}" if ev.get("organizer") else ""
        loc = f" | Loc: {ev['location']}" if ev.get("location") else ""
        lines.append(f"{i}. {ev['start']}–{ev['end']}{tag}: {ev['subject']}{org}{loc}")
    return "\n".join(lines)
