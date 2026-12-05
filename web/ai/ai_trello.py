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
# ai_trello.py — Trello REST API Integration for Telua AI Agent & Tasks Sync
#   - Authenticates via Trello API Key + API Token (https://trello.com/power-ups/admin)
#   - Supports listing boards/lists/cards, creating cards (when allow_write=True),
#     and syncing cards into Telua Tasks (deduplicated by trello_id)
#   - Config stored privately in: config/overlay/ai_agent/ai_trello.json (git-ignored)
# ==============================================================================

import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file

_TRELLO_LOCK = threading.Lock()
_TRELLO_API_BASE = "https://api.trello.com/1"

_DEFAULT_TRELLO_CFG = {
    "enabled": False,
    "api_key": "",
    "api_token": "",
    "board_id": "",       # Default Trello Board ID or shortLink
    "list_id": "",        # Optional specific List ID (for filtering or creating cards)
    "allow_write": False, # Default read-only; enable to allow AI Agent to create cards
}


def _trello_cfg_file() -> Path:
    return _ai_overlay_file("ai_trello.json")


def _mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    return ("*" * min(len(s), 8) + s[-4:]) if len(s) > 6 else "****"


def get_ai_trello_config() -> dict:
    """Load private Trello config from config/overlay/ai_agent/ai_trello.json."""
    with _TRELLO_LOCK:
        cfg = dict(_DEFAULT_TRELLO_CFG)
        p = _trello_cfg_file()
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception:
                pass
        return cfg


def get_ai_trello_public_config() -> dict:
    """Return Trello config with API Key & Token masked."""
    cfg = get_ai_trello_config()
    key = str(cfg.get("api_key") or "")
    tok = str(cfg.get("api_token") or "")
    return {
        "enabled": bool(cfg.get("enabled")),
        "has_api_key": bool(key),
        "api_key_masked": _mask_secret(key),
        "has_api_token": bool(tok),
        "api_token_masked": _mask_secret(tok),
        "board_id": str(cfg.get("board_id") or ""),
        "list_id": str(cfg.get("list_id") or ""),
        "allow_write": bool(cfg.get("allow_write", False)),
    }


def save_ai_trello_config(updates: dict) -> dict:
    """Persist Trello config into config/overlay/ai_agent/ai_trello.json."""
    if not isinstance(updates, dict):
        return get_ai_trello_config()
    with _TRELLO_LOCK:
        p = _trello_cfg_file()
        cfg = dict(_DEFAULT_TRELLO_CFG)
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception:
                pass
        if "enabled" in updates:
            cfg["enabled"] = bool(updates["enabled"])
        if "api_key" in updates and str(updates["api_key"] or "").strip():
            cfg["api_key"] = str(updates["api_key"]).strip()
        if "api_token" in updates and str(updates["api_token"] or "").strip():
            cfg["api_token"] = str(updates["api_token"]).strip()
        if "board_id" in updates and updates["board_id"] is not None:
            cfg["board_id"] = str(updates["board_id"]).strip()
        if "list_id" in updates and updates["list_id"] is not None:
            cfg["list_id"] = str(updates["list_id"]).strip()
        if "allow_write" in updates:
            cfg["allow_write"] = bool(updates["allow_write"])

        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(p))
        return cfg


def _resolve_trello_creds(override: Optional[dict] = None) -> Tuple[Optional[dict], str]:
    cfg = get_ai_trello_config()
    if isinstance(override, dict):
        if str(override.get("api_key") or "").strip():
            cfg["api_key"] = str(override["api_key"]).strip()
        if str(override.get("api_token") or "").strip():
            cfg["api_token"] = str(override["api_token"]).strip()
        for k in ("board_id", "list_id"):
            if override.get(k) is not None and str(override.get(k)).strip():
                cfg[k] = str(override[k]).strip()
        if "allow_write" in override:
            cfg["allow_write"] = bool(override["allow_write"])

    key = str(cfg.get("api_key") or "").strip()
    tok = str(cfg.get("api_token") or "").strip()
    if not key or not tok:
        return None, "Trello API Key and API Token are required (open AI Config → MCP & Knowledge → 📌 Trello)."
    return {
        "api_key": key,
        "api_token": tok,
        "board_id": str(cfg.get("board_id") or "").strip(),
        "list_id": str(cfg.get("list_id") or "").strip(),
        "allow_write": bool(cfg.get("allow_write", False)),
    }, ""


def _trello_request(
    path: str,
    creds: dict,
    params: Optional[dict] = None,
    method: str = "GET",
    timeout: int = 15,
) -> Tuple[bool, object, str]:
    q = dict(params or {})
    q["key"] = creds["api_key"]
    q["token"] = creds["api_token"]
    qs = urllib.parse.urlencode(q)
    url = f"{_TRELLO_API_BASE}{path}?{qs}"
    try:
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json"},
            method=method.upper(),
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return True, json.loads(raw) if raw else {}, ""
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        if exc.code == 401:
            return False, {}, f"HTTP 401 Unauthorized — invalid Trello API Key or Token ({detail})"
        return False, {}, f"HTTP {exc.code}: {detail or exc.reason}"
    except Exception as exc:
        return False, {}, str(exc)


def test_trello_connection(override: Optional[dict] = None) -> Tuple[bool, dict, str]:
    """Verify Trello credentials and return member profile + open boards."""
    creds, err = _resolve_trello_creds(override)
    if err or not creds:
        return False, {}, err
    ok, me, err1 = _trello_request("/members/me", creds, params={"fields": "username,fullName"})
    if not ok or not isinstance(me, dict):
        return False, {}, err1 or "Failed to fetch Trello profile."
    ok_b, boards_raw, _ = _trello_request(
        "/members/me/boards",
        creds,
        params={"filter": "open", "fields": "id,name,shortLink,shortUrl"},
    )
    boards = []
    if ok_b and isinstance(boards_raw, list):
        for b in boards_raw[:25]:
            if isinstance(b, dict):
                boards.append({
                    "id": str(b.get("id") or ""),
                    "shortLink": str(b.get("shortLink") or ""),
                    "name": str(b.get("name") or ""),
                    "url": str(b.get("shortUrl") or ""),
                })
    return True, {
        "username": str(me.get("username") or ""),
        "fullName": str(me.get("fullName") or ""),
        "boards": boards,
    }, ""


def fetch_trello_cards(
    board_id: str = "",
    list_id: str = "",
    limit: int = 25,
    override: Optional[dict] = None,
) -> Tuple[bool, List[Dict], str]:
    """Fetch open cards from a Trello Board or specific List."""
    creds, err = _resolve_trello_creds(override)
    if err or not creds:
        return False, [], err

    lim = max(1, min(int(limit or 25), 60))
    bid = str(board_id or creds.get("board_id") or "").strip()
    lid = str(list_id or creds.get("list_id") or "").strip()

    list_names: Dict[str, str] = {}
    if lid:
        ok, cards_raw, c_err = _trello_request(
            f"/lists/{urllib.parse.quote(lid)}/cards",
            creds,
            params={"fields": "id,name,desc,due,idList,labels,shortUrl,closed,dateLastActivity"},
        )
        if not ok:
            return False, [], c_err
    else:
        if not bid:
            return False, [], "Trello Board ID (or List ID) is not configured. Click 'Test & List Boards' to pick a Board."
        # Fetch list names on this board so each card shows its column (Todo / Doing / Done)
        ok_l, lists_raw, _ = _trello_request(
            f"/boards/{urllib.parse.quote(bid)}/lists",
            creds,
            params={"filter": "open", "fields": "id,name"},
        )
        if ok_l and isinstance(lists_raw, list):
            for lst in lists_raw:
                if isinstance(lst, dict) and lst.get("id"):
                    list_names[str(lst["id"])] = str(lst.get("name") or "")
        ok, cards_raw, c_err = _trello_request(
            f"/boards/{urllib.parse.quote(bid)}/cards/open",
            creds,
            params={"fields": "id,name,desc,due,idList,labels,shortUrl,closed,dateLastActivity"},
        )
        if not ok:
            return False, [], c_err

    if not isinstance(cards_raw, list):
        return False, [], "Unexpected Trello API response."

    cards = []
    for c in cards_raw[:lim]:
        if not isinstance(c, dict):
            continue
        cid_list = str(c.get("idList") or "")
        labels = [str(lb.get("name") or lb.get("color") or "") for lb in (c.get("labels") or []) if isinstance(lb, dict)]
        due_raw = str(c.get("due") or "").strip()
        cards.append({
            "id": str(c.get("id") or ""),
            "title": str(c.get("name") or ""),
            "desc": str(c.get("desc") or "")[:1200],
            "list_id": cid_list,
            "list_name": list_names.get(cid_list, ""),
            "due": due_raw[:10] if len(due_raw) >= 10 else "",
            "labels": [x for x in labels if x],
            "url": str(c.get("shortUrl") or ""),
            "updated": str(c.get("dateLastActivity") or "")[:19],
        })
    return True, cards, ""


def create_trello_card(
    name: str,
    desc: str = "",
    list_id: str = "",
    due: str = "",
    override: Optional[dict] = None,
) -> Tuple[bool, dict, str]:
    """Create a new card in a Trello List (requires allow_write=True)."""
    creds, err = _resolve_trello_creds(override)
    if err or not creds:
        return False, {}, err
    if not creds.get("allow_write"):
        return False, {}, "Trello is in Read-Only mode. Enable 'Allow AI to create Trello cards' in AI Config → MCP → 📌 Trello."
    title = str(name or "").strip()
    if not title:
        return False, {}, "Missing card 'name'."
    lid = str(list_id or creds.get("list_id") or "").strip()
    if not lid:
        return False, {}, "Missing Trello 'list_id' (configure Default List ID in Trello settings or pass list_id)."

    params = {"idList": lid, "name": title[:240]}
    if desc:
        params["desc"] = str(desc)[:4000]
    if due:
        params["due"] = str(due).strip()[:25]

    ok, card, c_err = _trello_request("/cards", creds, params=params, method="POST")
    if not ok or not isinstance(card, dict):
        return False, {}, c_err or "Failed to create Trello card."
    return True, {
        "id": str(card.get("id") or ""),
        "title": str(card.get("name") or title),
        "url": str(card.get("shortUrl") or ""),
        "list_id": lid,
    }, ""


# ------------------------------------------------------------------------------
# AI Agent Tool Executors
# ------------------------------------------------------------------------------

def _tool_trello_list_cards(args: dict) -> str:
    cfg = get_ai_trello_config()
    if not cfg.get("enabled"):
        return "[ERROR] Trello integration is disabled. Enable it in AI Config → MCP & Knowledge → 📌 Trello."
    board_id = str(args.get("board_id") or "").strip()
    list_id = str(args.get("list_id") or "").strip()
    limit = int(args.get("limit") or 20)
    ok, cards, err = fetch_trello_cards(board_id=board_id, list_id=list_id, limit=limit)
    if not ok:
        return f"[ERROR] Trello list cards failed: {err}"
    if not cards:
        return "=== TRELLO CARDS ===\n(No open cards found.)"
    lines = [f"=== TRELLO CARDS ({len(cards)} cards) ==="]
    for c in cards:
        col = f" [{c['list_name']}]" if c.get("list_name") else ""
        due = f" due:{c['due']}" if c.get("due") else ""
        lbls = f" labels:{','.join(c['labels'])}" if c.get("labels") else ""
        lines.append(f"- [{c['id'][:8]}]{col}{due}{lbls} {c['title']} — {c['url']}")
    return "\n".join(lines)


def _tool_trello_create_card(args: dict) -> str:
    cfg = get_ai_trello_config()
    if not cfg.get("enabled"):
        return "[ERROR] Trello integration is disabled. Enable it in AI Config → MCP & Knowledge → 📌 Trello."
    ok, card, err = create_trello_card(
        name=str(args.get("name") or args.get("title") or "").strip(),
        desc=str(args.get("desc") or args.get("description") or "").strip(),
        list_id=str(args.get("list_id") or "").strip(),
        due=str(args.get("due") or "").strip(),
    )
    if not ok:
        return f"[ERROR] {err}"
    return f"[SUCCESS] Created Trello card '{card['title']}' (id={card['id']}) — {card['url']}"
