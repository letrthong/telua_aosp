#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# ai_email.py — Email Integration for Telua AI Agent
#   - Step 1: Gmail (IMAP read/search + SMTP send via Google App Password)
#   - Step 2: Corporate Outlook (Graph API / Desktop COM — schema reserved)
#
# Config stored privately in: config/overlay/ai_agent/ai_email.json (git-ignored)
# Uses Python stdlib only (imaplib, smtplib, email, ssl) — zero extra pip deps.
# ==============================================================================

import email
import email.header
import email.utils
import imaplib
import json
import re
import smtplib
import ssl
import threading
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file
from .ai_notify import _mask_secret, _sanitize_for_safe_mode

_EMAIL_LOCK = threading.Lock()

_DEFAULT_EMAIL_CFG = {
    "active_provider": "gmail",  # "gmail" | "outlook"
    "gmail": {
        "enabled": False,
        "address": "",
        "app_password": "",
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "default_folder": "INBOX",
        "safe_mode": True,
        "allow_send": False,
    },
    "outlook": {
        "enabled": False,
        "mode": "desktop_com",  # "desktop_com" | "graph_api"
        "address": "",
        "tenant_id": "",
        "client_id": "",
        "safe_mode": True,
        "allow_send": False,
    },
}


def _email_cfg_file() -> Path:
    return _ai_overlay_file("ai_email.json")


def _deep_merge_default(raw: dict) -> dict:
    cfg = {
        "active_provider": str((raw or {}).get("active_provider") or "gmail").strip().lower(),
        "gmail": dict(_DEFAULT_EMAIL_CFG["gmail"]),
        "outlook": dict(_DEFAULT_EMAIL_CFG["outlook"]),
    }
    if cfg["active_provider"] not in ("gmail", "outlook"):
        cfg["active_provider"] = "gmail"
    if isinstance((raw or {}).get("gmail"), dict):
        cfg["gmail"].update(raw["gmail"])
    if isinstance((raw or {}).get("outlook"), dict):
        cfg["outlook"].update(raw["outlook"])
    return cfg


def get_ai_email_config() -> dict:
    """Load private email config from config/overlay/ai_agent/ai_email.json."""
    with _EMAIL_LOCK:
        p = _email_cfg_file()
        raw = {}
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    raw = loaded
            except (OSError, ValueError):
                pass
        return _deep_merge_default(raw)


def get_ai_email_public_config() -> dict:
    """Return email config safe for UI display (passwords/secrets masked)."""
    cfg = get_ai_email_config()
    g = cfg["gmail"]
    g_pw = str(g.get("app_password") or "")
    o = cfg["outlook"]
    return {
        "active_provider": cfg["active_provider"],
        "gmail": {
            "enabled": bool(g.get("enabled", False)),
            "address": str(g.get("address") or ""),
            "has_password": bool(g_pw),
            "app_password_masked": _mask_secret(g_pw),
            "imap_host": str(g.get("imap_host") or "imap.gmail.com"),
            "imap_port": int(g.get("imap_port") or 993),
            "smtp_host": str(g.get("smtp_host") or "smtp.gmail.com"),
            "smtp_port": int(g.get("smtp_port") or 587),
            "default_folder": str(g.get("default_folder") or "INBOX"),
            "safe_mode": bool(g.get("safe_mode", True)),
            "allow_send": bool(g.get("allow_send", False)),
        },
        "outlook": {
            "enabled": bool(o.get("enabled", False)),
            "mode": str(o.get("mode") or "desktop_com"),
            "address": str(o.get("address") or ""),
            "safe_mode": bool(o.get("safe_mode", True)),
            "allow_send": bool(o.get("allow_send", False)),
            "status": "planned_step2",
        },
    }


def save_ai_email_config(updates: dict) -> dict:
    """Persist email configuration into config/overlay/ai_agent/ai_email.json."""
    if not isinstance(updates, dict):
        return get_ai_email_config()
    with _EMAIL_LOCK:
        p = _email_cfg_file()
        raw = {}
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    raw = loaded
            except (OSError, ValueError):
                pass
        cfg = _deep_merge_default(raw)

        if "active_provider" in updates and str(updates["active_provider"]).strip().lower() in ("gmail", "outlook"):
            cfg["active_provider"] = str(updates["active_provider"]).strip().lower()

        g_in = updates.get("gmail") if isinstance(updates.get("gmail"), dict) else {}
        if g_in:
            g = cfg["gmail"]
            if "enabled" in g_in:
                g["enabled"] = bool(g_in["enabled"])
            if "address" in g_in:
                g["address"] = str(g_in["address"] or "").strip()
            if g_in.get("clear_password"):
                g["app_password"] = ""
            elif "app_password" in g_in and str(g_in["app_password"] or "").strip():
                # Google shows 16-char App Passwords with spaces (e.g. "abcd efgh ijkl mnop")
                g["app_password"] = re.sub(r"\s+", "", str(g_in["app_password"]).strip())
            if "imap_host" in g_in and str(g_in["imap_host"] or "").strip():
                g["imap_host"] = str(g_in["imap_host"]).strip()
            if "imap_port" in g_in and g_in["imap_port"]:
                try:
                    g["imap_port"] = max(1, min(int(g_in["imap_port"]), 65535))
                except (TypeError, ValueError):
                    pass
            if "smtp_host" in g_in and str(g_in["smtp_host"] or "").strip():
                g["smtp_host"] = str(g_in["smtp_host"]).strip()
            if "smtp_port" in g_in and g_in["smtp_port"]:
                try:
                    g["smtp_port"] = max(1, min(int(g_in["smtp_port"]), 65535))
                except (TypeError, ValueError):
                    pass
            if "default_folder" in g_in and str(g_in["default_folder"] or "").strip():
                g["default_folder"] = str(g_in["default_folder"]).strip()
            if "safe_mode" in g_in:
                g["safe_mode"] = bool(g_in["safe_mode"])
            if "allow_send" in g_in:
                g["allow_send"] = bool(g_in["allow_send"])

        o_in = updates.get("outlook") if isinstance(updates.get("outlook"), dict) else {}
        if o_in:
            o = cfg["outlook"]
            for key in ("enabled", "safe_mode", "allow_send"):
                if key in o_in:
                    o[key] = bool(o_in[key])
            for key in ("mode", "address", "tenant_id", "client_id"):
                if key in o_in:
                    o[key] = str(o_in[key] or "").strip()

        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return cfg


def _decode_mime_header(raw_val: Optional[str]) -> str:
    if not raw_val:
        return ""
    parts = []
    for chunk, enc in email.header.decode_header(raw_val):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _extract_body_snippet(msg: email.message.Message, max_chars: int = 500) -> str:
    """Extract clean plain-text body snippet (fallback: strip HTML tags)."""
    plain_text = ""
    html_text = ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain" and not plain_text:
                plain_text = decoded
            elif ctype == "text/html" and not html_text:
                html_text = decoded
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_text = decoded
            else:
                plain_text = decoded

    text = plain_text
    if not text and html_text:
        text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html_text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _resolve_gmail_creds(
    address: Optional[str] = None,
    app_password: Optional[str] = None,
    imap_host: Optional[str] = None,
    imap_port: Optional[int] = None,
    smtp_host: Optional[str] = None,
    smtp_port: Optional[int] = None,
) -> Tuple[dict, str]:
    cfg = get_ai_email_config()["gmail"]
    addr = (address or "").strip() or str(cfg.get("address") or "").strip()
    pw = re.sub(r"\s+", "", (app_password or "").strip()) or str(cfg.get("app_password") or "").strip()
    if not addr:
        return {}, "Missing Gmail address."
    if not pw:
        return {}, "Missing Gmail App Password (create one at Google Account -> Security -> App passwords)."
    return {
        "address": addr,
        "app_password": pw,
        "imap_host": (imap_host or "").strip() or str(cfg.get("imap_host") or "imap.gmail.com"),
        "imap_port": int(imap_port or cfg.get("imap_port") or 993),
        "smtp_host": (smtp_host or "").strip() or str(cfg.get("smtp_host") or "smtp.gmail.com"),
        "smtp_port": int(smtp_port or cfg.get("smtp_port") or 587),
        "default_folder": str(cfg.get("default_folder") or "INBOX"),
        "safe_mode": bool(cfg.get("safe_mode", True)),
        "allow_send": bool(cfg.get("allow_send", False)),
    }, ""


def test_gmail_connection(
    address: Optional[str] = None,
    app_password: Optional[str] = None,
    imap_host: Optional[str] = None,
    imap_port: Optional[int] = None,
) -> Tuple[bool, str]:
    """Verify Gmail IMAP login using submitted or saved credentials."""
    creds, err = _resolve_gmail_creds(address, app_password, imap_host, imap_port)
    if err:
        return False, err
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(creds["imap_host"], creds["imap_port"], timeout=12)
        conn.login(creds["address"], creds["app_password"])
        status, data = conn.select(creds["default_folder"], readonly=True)
        if status != "OK":
            return False, f"Logged in, but failed to select folder '{creds['default_folder']}'."
        total = int(data[0].decode("utf-8", errors="ignore")) if data and data[0] else 0
        return True, f"Connected to {creds['address']} ({creds['default_folder']}: {total} emails)"
    except imaplib.IMAP4.error as exc:
        return False, f"IMAP auth failed: {exc} (make sure 2FA is ON and you used a 16-char Google App Password)"
    except Exception as exc:
        return False, f"Connection error: {exc}"
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def fetch_gmail_messages(
    limit: int = 10,
    folder: str = "",
    query: str = "",
    unread_only: bool = False,
    address: Optional[str] = None,
    app_password: Optional[str] = None,
) -> Tuple[bool, List[Dict], str]:
    """Fetch recent emails from Gmail via IMAP4_SSL."""
    creds, err = _resolve_gmail_creds(address, app_password)
    if err:
        return False, [], err

    limit = max(1, min(int(limit or 10), 30))
    target_folder = (folder or "").strip() or creds["default_folder"] or "INBOX"
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(creds["imap_host"], creds["imap_port"], timeout=15)
        conn.login(creds["address"], creds["app_password"])
        status, _ = conn.select(target_folder, readonly=True)
        if status != "OK":
            return False, [], f"Cannot open folder '{target_folder}'."

        criteria = []
        if unread_only:
            criteria.append("UNSEEN")
        q = (query or "").strip()
        if q:
            # Gmail supports X-GM-RAW for rich Gmail search syntax; fall back to IMAP TEXT
            safe_q = q.replace('"', "")
            if "gmail.com" in creds["imap_host"].lower():
                criteria.extend(["X-GM-RAW", f'"{safe_q}"'])
            else:
                criteria.extend(["TEXT", f'"{safe_q}"'])
        if not criteria:
            criteria = ["ALL"]

        status, data = conn.search(None, *criteria)
        if status != "OK":
            return False, [], "IMAP search failed."

        msg_ids = (data[0] or b"").split()
        if not msg_ids:
            return True, [], ""

        # Take newest `limit` messages (highest sequence numbers first)
        selected = list(reversed(msg_ids[-limit:]))
        results = []
        for mid in selected:
            st, msg_data = conn.fetch(mid, "(RFC822)")
            if st != "OK" or not msg_data:
                continue
            raw_bytes = None
            for item in msg_data:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                    raw_bytes = item[1]
                    break
            if not raw_bytes:
                continue
            parsed = email.message_from_bytes(raw_bytes)
            date_raw = parsed.get("Date") or ""
            date_str = date_raw
            try:
                dt = email.utils.parsedate_to_datetime(date_raw)
                if dt is not None:
                    date_str = dt.astimezone().strftime("%d/%m %H:%M:%S")
            except Exception:
                pass

            results.append({
                "id": mid.decode("ascii", errors="ignore"),
                "from": _decode_mime_header(parsed.get("From")),
                "subject": _decode_mime_header(parsed.get("Subject")) or "(No subject)",
                "date": date_str,
                "snippet": _extract_body_snippet(parsed, max_chars=450),
            })
        return True, results, ""
    except imaplib.IMAP4.error as exc:
        return False, [], f"IMAP error: {exc}"
    except Exception as exc:
        return False, [], str(exc)
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def send_gmail_message(
    to_addr: str,
    subject: str,
    body: str,
    address: Optional[str] = None,
    app_password: Optional[str] = None,
    bypass_allow_check: bool = False,
) -> Tuple[bool, str]:
    """Send an email via Gmail SMTP (STARTTLS 587 or SSL 465)."""
    creds, err = _resolve_gmail_creds(address, app_password)
    if err:
        return False, err
    if not bypass_allow_check and not creds["allow_send"]:
        return False, "Sending email is disabled in AI Config -> Email (enable 'Allow AI to send emails' first)."

    to_clean = (to_addr or "").strip()
    if not to_clean or "@" not in to_clean:
        return False, "Invalid recipient email address."

    subj = (subject or "").strip() or "[Telua AI Agent] Notification"
    content = (body or "").strip()
    if creds["safe_mode"]:
        content = f"{_sanitize_for_safe_mode(content)}\n\n(🛡 Safe Mode: code/paths redacted)"

    msg = EmailMessage()
    msg["From"] = creds["address"]
    msg["To"] = to_clean
    msg["Subject"] = subj
    msg.set_content(content)

    try:
        ctx = ssl.create_default_context()
        if creds["smtp_port"] == 465:
            with smtplib.SMTP_SSL(creds["smtp_host"], creds["smtp_port"], context=ctx, timeout=15) as server:
                server.login(creds["address"], creds["app_password"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(creds["smtp_host"], creds["smtp_port"], timeout=15) as server:
                server.ehlo()
                server.starttls(context=ctx)
                server.ehlo()
                server.login(creds["address"], creds["app_password"])
                server.send_message(msg)
        return True, f"Sent email to {to_clean}"
    except smtplib.SMTPAuthenticationError as exc:
        return False, f"SMTP auth failed: {exc}"
    except Exception as exc:
        return False, f"SMTP send failed: {exc}"


# ==============================================================================
# AI Agent Tools (read_emails / send_email)
# ==============================================================================

def _tool_read_emails(args: dict) -> str:
    """Read or search recent emails from the configured Gmail (or Outlook in Step 2)."""
    cfg = get_ai_email_config()
    provider = str(args.get("provider") or cfg.get("active_provider") or "gmail").strip().lower()
    if provider == "outlook":
        return "[ERROR] Corporate Outlook integration is scheduled for Step 2 (not configured yet). Use provider='gmail' for now."

    g = cfg.get("gmail") or {}
    if not g.get("enabled"):
        return "[ERROR] Gmail integration is disabled. Enable and configure it in AI Config -> Email."

    limit = max(1, min(int(args.get("limit") or 10), 25))
    unread_only = bool(args.get("unread_only", False))
    query = str(args.get("query") or "").strip()
    folder = str(args.get("folder") or "").strip()

    ok, msgs, err = fetch_gmail_messages(limit=limit, folder=folder, query=query, unread_only=unread_only)
    if not ok:
        return f"[ERROR] Failed to read Gmail: {err}"
    if not msgs:
        return "(No matching emails found.)"

    lines = [f"Found {len(msgs)} email(s) from Gmail ({g.get('address')}):"]
    for i, m in enumerate(msgs, 1):
        lines.append(
            f"{i}. [{m['date']}] From: {m['from']}\n"
            f"   Subject: {m['subject']}\n"
            f"   Snippet: {m['snippet']}"
        )
    return "\n".join(lines)


def _tool_send_email(args: dict) -> str:
    """Send an email using the configured Gmail (or Outlook in Step 2)."""
    cfg = get_ai_email_config()
    provider = str(args.get("provider") or cfg.get("active_provider") or "gmail").strip().lower()
    if provider == "outlook":
        return "[ERROR] Corporate Outlook integration is scheduled for Step 2 (not configured yet)."

    g = cfg.get("gmail") or {}
    if not g.get("enabled"):
        return "[ERROR] Gmail integration is disabled. Enable it in AI Config -> Email."

    to_addr = str(args.get("to") or "").strip() or str(g.get("address") or "").strip()
    subject = str(args.get("subject") or "").strip()
    body = str(args.get("body") or "").strip()
    if not body:
        return "[ERROR] 'body' must not be empty."

    ok, info = send_gmail_message(to_addr=to_addr, subject=subject, body=body)
    return f"[SUCCESS] {info}" if ok else f"[ERROR] {info}"
