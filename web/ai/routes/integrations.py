"""Notify, Email/Outlook, MS Teams/Calendar, Gerrit, RTC, Trello, and Confluence routes extracted from telua_web_ai.py."""

from datetime import datetime
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import Response, jsonify, request, send_file, stream_with_context

from ..telua_web_ai import ai_bp


def _web_ai_facade():
    """Late import of telua_web_ai so unittest mock.patch on telua_web_ai always applies."""
    from .. import telua_web_ai as tw
    return tw


@ai_bp.get("/api/ai/notify")
def api_ai_notify_get():
    """Get Telegram notification configuration (bot token masked)."""
    _tw = _web_ai_facade()
    _mask_secret = _tw._mask_secret
    get_ai_notify_config = _tw.get_ai_notify_config
    cfg = get_ai_notify_config()
    tok = str(cfg.get("bot_token") or "")
    return jsonify({
        "ok": True,
        "notify": {
            "enabled": bool(cfg.get("enabled", False)),
            "has_token": bool(tok),
            "bot_token_masked": _mask_secret(tok),
            "chat_id": str(cfg.get("chat_id") or ""),
            "safe_mode": bool(cfg.get("safe_mode", True)),
            "bot_listen_enabled": bool(cfg.get("bot_listen_enabled", False)),
            "notify_on_agent_error": bool(cfg.get("notify_on_agent_error", True)),
            "notify_on_tool_error": bool(cfg.get("notify_on_tool_error", True)),
            "notify_on_guardrail_stop": bool(cfg.get("notify_on_guardrail_stop", False)),
        },
    })


@ai_bp.post("/api/ai/notify")
def api_ai_notify_post():
    """Save Telegram notification configuration into config/overlay/ai_agent/ai_notify.json."""
    _tw = _web_ai_facade()
    _mask_secret = _tw._mask_secret
    save_ai_notify_config = _tw.save_ai_notify_config
    data = request.get_json(silent=True) or {}
    try:
        cfg = save_ai_notify_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save notify config: {exc}"}), 500
    tok = str(cfg.get("bot_token") or "")
    return jsonify({
        "ok": True,
        "notify": {
            "enabled": bool(cfg.get("enabled", False)),
            "has_token": bool(tok),
            "bot_token_masked": _mask_secret(tok),
            "chat_id": str(cfg.get("chat_id") or ""),
            "safe_mode": bool(cfg.get("safe_mode", True)),
            "bot_listen_enabled": bool(cfg.get("bot_listen_enabled", False)),
            "notify_on_agent_error": bool(cfg.get("notify_on_agent_error", True)),
            "notify_on_tool_error": bool(cfg.get("notify_on_tool_error", True)),
            "notify_on_guardrail_stop": bool(cfg.get("notify_on_guardrail_stop", False)),
        },
    })


@ai_bp.post("/api/ai/notify/test")
def api_ai_notify_test():
    """Send a test Telegram notification using submitted or saved Bot Token & Chat ID."""
    _tw = _web_ai_facade()
    _send_telegram_message = _tw._send_telegram_message
    data = request.get_json(silent=True) or {}
    bot_token = str(data.get("bot_token") or "").strip()
    chat_id = str(data.get("chat_id") or "").strip()
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    text = f"✅ [Telua AI Agent] Test Telegram notification successful!\n🕒 {ts}"
    ok, info = _send_telegram_message(text, bot_token=bot_token or None, chat_id=chat_id or None)
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.get("/api/ai/notify/messages")
def api_ai_notify_messages():
    """Read recent incoming Telegram messages from the authorized Chat ID."""
    _tw = _web_ai_facade()
    fetch_telegram_messages = _tw.fetch_telegram_messages
    limit = max(1, min(int(request.args.get("limit", 10) or 10), 30))
    ok, msgs, err, _ = fetch_telegram_messages(limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "messages": msgs, "count": len(msgs)})


@ai_bp.post("/api/ai/notify/get-chat-id")
def api_ai_notify_get_chat_id():
    """Call Telegram getUpdates using submitted or saved Bot Token to detect Chat ID(s) and return raw JSON."""
    _tw = _web_ai_facade()
    fetch_telegram_chat_ids = _tw.fetch_telegram_chat_ids
    data = request.get_json(silent=True) or {}
    bot_token = str(data.get("bot_token") or "").strip()
    ok, result, err = fetch_telegram_chat_ids(bot_token=bot_token or None)
    if not ok:
        return jsonify({"ok": False, "error": err, "raw": result.get("raw") if isinstance(result, dict) else None}), 400
    return jsonify({
        "ok": True,
        "chats": result.get("chats", []),
        "raw": result.get("raw", {}),
    })


@ai_bp.get("/api/ai/email")
def api_ai_email_get():
    """Get Email integration config (Gmail + Outlook, passwords masked)."""
    _tw = _web_ai_facade()
    get_ai_email_public_config = _tw.get_ai_email_public_config
    return jsonify({"ok": True, "email": get_ai_email_public_config()})


@ai_bp.post("/api/ai/email")
def api_ai_email_post():
    """Save Email integration config into config/overlay/ai_agent/ai_email.json."""
    _tw = _web_ai_facade()
    get_ai_email_public_config = _tw.get_ai_email_public_config
    save_ai_email_config = _tw.save_ai_email_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_email_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save email config: {exc}"}), 500
    return jsonify({"ok": True, "email": get_ai_email_public_config()})


@ai_bp.post("/api/ai/email/test")
def api_ai_email_test():
    """Test Gmail IMAP connection (and optionally send a test email to self)."""
    _tw = _web_ai_facade()
    get_ai_email_config = _tw.get_ai_email_config
    send_gmail_message = _tw.send_gmail_message
    test_gmail_connection = _tw.test_gmail_connection
    data = request.get_json(silent=True) or {}
    address = str(data.get("address") or "").strip() or None
    app_password = str(data.get("app_password") or "").strip() or None
    imap_host = str(data.get("imap_host") or "").strip() or None
    imap_port = data.get("imap_port") or None
    send_test = bool(data.get("send_test", False))

    ok, info = test_gmail_connection(
        address=address,
        app_password=app_password,
        imap_host=imap_host,
        imap_port=imap_port,
    )
    if not ok:
        return jsonify({"ok": False, "error": info}), 400

    if send_test:
        target_to = address or str(get_ai_email_config().get("gmail", {}).get("address") or "")
        ts = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        s_ok, s_info = send_gmail_message(
            to_addr=target_to,
            subject="✅ [Telua AI Agent] Gmail Test Email",
            body=f"Telua AI Agent Gmail SMTP test succeeded at {ts}.",
            address=address,
            app_password=app_password,
            bypass_allow_check=True,
        )
        if not s_ok:
            return jsonify({"ok": False, "error": f"IMAP OK, but SMTP failed: {s_info}"}), 400
        return jsonify({"ok": True, "message": f"{info} | {s_info}"})

    return jsonify({"ok": True, "message": info})


@ai_bp.get("/api/ai/email/inbox")
def api_ai_email_inbox():
    """Fetch recent Gmail inbox messages for preview in AI Config -> Email."""
    _tw = _web_ai_facade()
    fetch_gmail_messages = _tw.fetch_gmail_messages
    limit = max(1, min(int(request.args.get("limit", 10) or 10), 30))
    unread_only = str(request.args.get("unread_only", "")).lower() in ("1", "true", "yes")
    query = str(request.args.get("query") or "").strip()
    ok, msgs, err = fetch_gmail_messages(limit=limit, query=query, unread_only=unread_only)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "messages": msgs, "count": len(msgs)})


@ai_bp.post("/api/ai/email/outlook/test")
def api_ai_email_outlook_test():
    """Test Corporate Outlook connection (Graph API or Windows Outlook Desktop COM) and optionally create a test Draft."""
    _tw = _web_ai_facade()
    get_ai_email_config = _tw.get_ai_email_config
    send_outlook_message = _tw.send_outlook_message
    test_outlook_connection = _tw.test_outlook_connection
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode") or "").strip() or None
    access_token = str(data.get("access_token") or "").strip() or None
    address = str(data.get("address") or "").strip()
    create_draft = bool(data.get("create_draft", False))

    ok, info = test_outlook_connection(mode=mode, access_token=access_token)
    if not ok:
        return jsonify({"ok": False, "error": info}), 400

    if create_draft:
        target_to = address or str(get_ai_email_config().get("outlook", {}).get("address") or "")
        ts = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        d_ok, d_info = send_outlook_message(
            to_addr=target_to,
            subject="✅ [Telua AI Agent] Outlook Test Draft",
            body=f"Telua AI Agent Corporate Outlook test draft created at {ts}.",
            mode=mode,
            access_token=access_token,
            force_draft=True,
        )
        if not d_ok:
            return jsonify({"ok": False, "error": f"Connection OK, but Draft failed: {d_info}"}), 400
        return jsonify({"ok": True, "message": f"{info} | {d_info}"})

    return jsonify({"ok": True, "message": info})


@ai_bp.get("/api/ai/email/outlook/inbox")
def api_ai_email_outlook_inbox():
    """Fetch recent Corporate Outlook inbox messages for preview in AI Config -> Email -> Outlook."""
    _tw = _web_ai_facade()
    fetch_outlook_messages = _tw.fetch_outlook_messages
    limit = max(1, min(int(request.args.get("limit", 10) or 10), 30))
    unread_only = str(request.args.get("unread_only", "")).lower() in ("1", "true", "yes")
    query = str(request.args.get("query") or "").strip()
    ok, msgs, err = fetch_outlook_messages(limit=limit, query=query, unread_only=unread_only)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "messages": msgs, "count": len(msgs)})


@ai_bp.get("/api/ai/teams")
def api_ai_teams_get():
    """Get Microsoft Teams integration config (secrets masked)."""
    _tw = _web_ai_facade()
    get_ai_teams_public_config = _tw.get_ai_teams_public_config
    return jsonify({"ok": True, "teams": get_ai_teams_public_config()})


@ai_bp.post("/api/ai/teams")
def api_ai_teams_post():
    """Save Microsoft Teams integration config into config/overlay/ai_agent/ai_teams.json."""
    _tw = _web_ai_facade()
    get_ai_teams_public_config = _tw.get_ai_teams_public_config
    save_ai_teams_config = _tw.save_ai_teams_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_teams_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save MS Teams config: {exc}"}), 500
    return jsonify({"ok": True, "teams": get_ai_teams_public_config()})


@ai_bp.post("/api/ai/teams/test")
def api_ai_teams_test():
    """Test MS Teams Webhook push or Graph API connection."""
    _tw = _web_ai_facade()
    fetch_teams_chats = _tw.fetch_teams_chats
    send_teams_chat_message = _tw.send_teams_chat_message
    send_teams_webhook = _tw.send_teams_webhook
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode") or "webhook").strip().lower()
    webhook_url = str(data.get("webhook_url") or "").strip() or None
    access_token = str(data.get("access_token") or "").strip() or None
    chat_id = str(data.get("chat_id") or "").strip() or None
    ts = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    if mode == "webhook":
        ok, info = send_teams_webhook(
            text=f"✅ Telua AI Agent MS Teams Webhook test succeeded at {ts}.",
            title="Telua AI Agent — Test Notification",
            webhook_url=webhook_url,
        )
        if not ok:
            return jsonify({"ok": False, "error": info}), 400
        return jsonify({"ok": True, "message": info})

    if mode == "graph_send":
        ok, info = send_teams_chat_message(
            text=f"✅ [Telua AI Agent] MS Teams Graph test message at {ts}.",
            chat_id=chat_id,
            access_token=access_token,
            bypass_allow_check=True,
        )
        if not ok:
            return jsonify({"ok": False, "error": info}), 400
        return jsonify({"ok": True, "message": info})

    ok, chats, err = fetch_teams_chats(limit=5, access_token=access_token)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "message": f"Connected via Microsoft Graph API ({len(chats)} recent chat(s) found)"})


@ai_bp.get("/api/ai/teams/chats")
def api_ai_teams_chats():
    """List recent MS Teams chats via Microsoft Graph API so user can inspect & pick a Chat ID."""
    _tw = _web_ai_facade()
    fetch_teams_chats = _tw.fetch_teams_chats
    limit = max(1, min(int(request.args.get("limit", 12) or 12), 30))
    ok, chats, err = fetch_teams_chats(limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "chats": chats, "count": len(chats)})


@ai_bp.get("/api/ai/calendar/events")
def api_ai_calendar_events():
    """Fetch upcoming Teams/Outlook Calendar meetings for the Tasks tab widget."""
    _tw = _web_ai_facade()
    fetch_calendar_events = _tw.fetch_calendar_events
    days = max(1, min(int(request.args.get("days", 7) or 7), 30))
    ok, res, err = fetch_calendar_events(days=days)
    if not ok:
        return jsonify({
            "ok": False,
            "connected": bool(res.get("connected", True)),
            "source": res.get("source", "graph_api"),
            "error": err,
            "events": [],
        }), 400
    return jsonify({
        "ok": True,
        "connected": bool(res.get("connected", False)),
        "source": res.get("source", "none"),
        "events": res.get("events", []),
    })


@ai_bp.get("/api/ai/gerrit")
def api_ai_gerrit_get():
    """Get Gerrit HTTPS integration config (HTTP password masked)."""
    from ..ai_gerrit import get_ai_gerrit_public_config
    return jsonify({"ok": True, "gerrit": get_ai_gerrit_public_config()})


@ai_bp.post("/api/ai/gerrit")
def api_ai_gerrit_post():
    """Save Gerrit HTTPS integration config into config/overlay/ai_agent/ai_gerrit.json."""
    from ..ai_gerrit import save_ai_gerrit_config, get_ai_gerrit_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_gerrit_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save Gerrit config: {exc}"}), 500
    return jsonify({"ok": True, "gerrit": get_ai_gerrit_public_config()})


@ai_bp.post("/api/ai/gerrit/test")
def api_ai_gerrit_test():
    """Verify Gerrit HTTPS credentials via GET /a/accounts/self."""
    from ..ai_gerrit import test_gerrit_connection
    data = request.get_json(silent=True) or {}
    ok, info = test_gerrit_connection(
        base_url=str(data.get("base_url") or "").strip() or None,
        username=str(data.get("username") or "").strip() or None,
        http_password=str(data.get("http_password") or "").strip() or None,
        verify_ssl=data.get("verify_ssl") if "verify_ssl" in data else None,
    )
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.get("/api/ai/gerrit/changes")
def api_ai_gerrit_changes():
    """Query Gerrit CLs for preview in AI Config -> MCP & Knowledge -> Gerrit."""
    from ..ai_gerrit import fetch_gerrit_changes
    query = str(request.args.get("q") or "status:open owner:self").strip()
    limit = max(1, min(int(request.args.get("limit", 12) or 12), 30))
    ok, changes, err = fetch_gerrit_changes(query=query, limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "changes": changes, "count": len(changes)})


@ai_bp.get("/api/ai/rtc")
def api_ai_rtc_get():
    """Get IBM RTC (EWM) OSLC integration config (secret masked)."""
    from ..ai_rtc import get_ai_rtc_public_config
    return jsonify({"ok": True, "rtc": get_ai_rtc_public_config()})


@ai_bp.post("/api/ai/rtc")
def api_ai_rtc_post():
    """Save IBM RTC config into config/overlay/ai_agent/ai_rtc.json."""
    from ..ai_rtc import save_ai_rtc_config, get_ai_rtc_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_rtc_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save IBM RTC config: {exc}"}), 500
    return jsonify({"ok": True, "rtc": get_ai_rtc_public_config()})


@ai_bp.post("/api/ai/rtc/test")
def api_ai_rtc_test():
    """Verify IBM RTC connectivity & credentials via OSLC catalog."""
    from ..ai_rtc import test_rtc_connection
    data = request.get_json(silent=True) or {}
    ok, info, err = test_rtc_connection(override=data if data else None)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "info": info})


@ai_bp.post("/api/ai/rtc/preview")
def api_ai_rtc_preview():
    """Preview IBM RTC Work Items matching a query."""
    from ..ai_rtc import fetch_rtc_work_items
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()
    project_area = str(data.get("project_area") or "").strip()
    limit = max(1, min(int(data.get("limit") or 15), 30))
    ok, items, err = fetch_rtc_work_items(query=query, limit=limit, project_area=project_area, override=data)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "items": items, "count": len(items)})


@ai_bp.get("/api/ai/rtc/comments/<work_item_id>")
def api_ai_rtc_comments_get(work_item_id):
    """Fetch comments of an IBM RTC Work Item."""
    from ..ai_rtc import fetch_rtc_work_item_comments
    limit = max(1, min(int(request.args.get("limit") or 25), 100))
    ok, comments, err = fetch_rtc_work_item_comments(work_item_id, limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "comments": comments, "count": len(comments)})


@ai_bp.post("/api/ai/rtc/comments/<work_item_id>")
def api_ai_rtc_comments_post(work_item_id):
    """Post a comment to an IBM RTC Work Item (requires allow_comment=true in config)."""
    from ..ai_rtc import post_rtc_work_item_comment
    data = request.get_json(silent=True) or {}
    text = str(data.get("comment") or data.get("text") or "").strip()
    ok, res, err = post_rtc_work_item_comment(work_item_id, text)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "comment": res})


@ai_bp.get("/api/ai/trello")
def api_ai_trello_get():
    """Get Trello integration config (API Key & Token masked)."""
    from ..ai_trello import get_ai_trello_public_config
    return jsonify({"ok": True, "trello": get_ai_trello_public_config()})


@ai_bp.post("/api/ai/trello")
def api_ai_trello_post():
    """Save Trello config into config/overlay/ai_agent/ai_trello.json."""
    from ..ai_trello import save_ai_trello_config, get_ai_trello_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_trello_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save Trello config: {exc}"}), 500
    return jsonify({"ok": True, "trello": get_ai_trello_public_config()})


@ai_bp.post("/api/ai/trello/test")
def api_ai_trello_test():
    """Verify Trello credentials and return open boards."""
    from ..ai_trello import test_trello_connection
    data = request.get_json(silent=True) or {}
    ok, info, err = test_trello_connection(override=data if data else None)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "info": info})


@ai_bp.post("/api/ai/trello/preview")
def api_ai_trello_preview():
    """Preview open Trello cards from the configured Board or List."""
    from ..ai_trello import fetch_trello_cards
    data = request.get_json(silent=True) or {}
    board_id = str(data.get("board_id") or "").strip()
    list_id = str(data.get("list_id") or "").strip()
    limit = max(1, min(int(data.get("limit") or 20), 50))
    ok, cards, err = fetch_trello_cards(board_id=board_id, list_id=list_id, limit=limit, override=data)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "cards": cards, "count": len(cards)})


@ai_bp.get("/api/ai/confluence")
def api_ai_confluence_get():
    """Get Confluence integration config (PAT masked)."""
    from ..ai_confluence import get_ai_confluence_public_config
    return jsonify({"ok": True, "confluence": get_ai_confluence_public_config()})


@ai_bp.post("/api/ai/confluence")
def api_ai_confluence_post():
    """Save Confluence integration config into config/overlay/ai_agent/ai_confluence.json."""
    from ..ai_confluence import save_ai_confluence_config, get_ai_confluence_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_confluence_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save Confluence config: {exc}"}), 500
    return jsonify({"ok": True, "confluence": get_ai_confluence_public_config()})


@ai_bp.post("/api/ai/confluence/test")
def api_ai_confluence_test():
    """Verify Confluence PAT via GET /rest/api/currentuser."""
    from ..ai_confluence import test_confluence_connection
    data = request.get_json(silent=True) or {}
    ok, info = test_confluence_connection(
        base_url=str(data.get("base_url") or "").strip() or None,
        pat_token=str(data.get("pat_token") or "").strip() or None,
        verify_ssl=data.get("verify_ssl") if "verify_ssl" in data else None,
    )
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.get("/api/ai/confluence/search")
def api_ai_confluence_search():
    """Live CQL search preview in AI Config -> MCP & Knowledge -> Confluence."""
    from ..ai_confluence import search_confluence_pages
    query = str(request.args.get("q") or "").strip()
    limit = max(1, min(int(request.args.get("limit", 10) or 10), 25))
    if not query:
        return jsonify({"ok": False, "error": "Missing search query."}), 400
    ok, pages, err = search_confluence_pages(query=query, limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "pages": pages, "count": len(pages)})


@ai_bp.post("/api/ai/confluence/sync")
def api_ai_confluence_sync():
    """Mirror Confluence pages into local markdown cache (then re-index via MCP sync)."""
    from ..ai_confluence import sync_confluence_cache
    res = sync_confluence_cache()
    if not res.get("ok") and not res.get("fetched"):
        return jsonify({"ok": False, "error": res.get("error") or "Confluence sync failed."}), 400
    return jsonify(res)


@ai_bp.post("/api/ai/confluence/cache/clear")
def api_ai_confluence_cache_clear():
    """Clear local Confluence markdown cache files."""
    from ..ai_confluence import clear_confluence_cache
    return jsonify(clear_confluence_cache())

