#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
#
# telua_web_ai.py — Flask Blueprint & Agent loop for Telua Web UI ('tel ai')
#
# Modular architecture:
#   - web/ai/llm_providers.py      : Provider registry, guardrails & LLM adapters
#   - web/ai/agent_tools.py        : Tool executors, schemas & staged write approvals
#   - web/ai/ai_notify.py          : Telegram notification config & async alerts
#   - web/ai/telua_web_tasks.py    : Task Manager (active.json + YYYY/YYYY-MM.json)
#   - web/ai/telua_web_schedule.py : Scheduled background AI triggers
# ==============================================================================

import io
import json
import os
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from flask import Blueprint, Response, g, jsonify, request, send_file, stream_with_context
from werkzeug.exceptions import HTTPException
from .ai_log import get_logger as _get_ai_logger

from .ai_agent_session import (
    MUTATING_TOOLS,
    canonical_tool_key,
    get_ai_agent_session,
    is_trivial_greeting,
)
from .ai_config_paths import (
    candidates as _ai_cfg_candidates,
    overlay_file as _ai_overlay_file,
    shared_file as _ai_shared_file,
)
from .ai_notify import (  # noqa: F401
    _DEFAULT_NOTIFY_CFG,
    _NOTIFY_LOCK,
    _mask_secret,
    _notify_cfg_file,
    _notify_telegram_async,
    _send_telegram_message,
    _tool_read_telegram_messages,
    _tool_send_telegram_notify,
    ensure_telegram_poller_started,
    fetch_telegram_chat_ids,
    fetch_telegram_messages,
    get_ai_notify_config,
    save_ai_notify_config,
)
from .ai_email import (  # noqa: F401
    fetch_gmail_messages,
    fetch_outlook_messages,
    get_ai_email_config,
    get_ai_email_public_config,
    save_ai_email_config,
    send_gmail_message,
    send_outlook_message,
    test_gmail_connection,
    test_outlook_connection,
)
from .ai_teams import (  # noqa: F401
    fetch_calendar_events,
    fetch_teams_chats,
    fetch_teams_messages,
    get_ai_teams_config,
    get_ai_teams_public_config,
    save_ai_teams_config,
    send_teams_chat_message,
    send_teams_webhook,
)
from .llm_providers import (  # noqa: F401
    AI_CONFIG_FILE_CANDIDATES,
    test_provider_connection,
    AI_GUARDRAILS_CANDIDATES,
    AI_PROVIDERS_JSON_CANDIDATES,
    AI_PROVIDERS_TEMPLATE_CANDIDATES,
    DEFAULT_GUARDRAILS,
    DEFAULT_MAX_ITERATIONS,
    DEFAULT_MAX_TOOL_OUTPUT,
    DEFAULT_MODEL,
    DEFAULT_PROVIDER,
    SYSTEM_PROMPT,
    _active_model_entry,
    _active_provider_entry,
    _ai_guardrails_path,
    _ai_providers_json_path,
    _ai_settings,
    _call_anthropic,
    _call_anthropic_http,
    _call_chat_completions,
    _call_llm,
    _call_openai,
    _read_ai_config,
    _read_providers_json,
    _read_template_json,
    _repo_root,
    _resolve_api_key,
    _write_providers_json,
    get_ai_guardrails,
    save_ai_guardrails,
)
from .agent_tools import (  # noqa: F401
    BLOCKED_CMD_PATTERNS,
    CHROMA_COLLECTION_NAME,
    CHROMA_DATA_DIR,
    TOOL_EXECUTORS,
    TOOL_SCHEMAS,
    _CHAT_CTX,
    _PENDING_WRITES,
    _PENDING_WRITES_LOCK,
    _build_chroma_where,
    _build_write_preview,
    _clean_filter_val,
    _cmd_is_blocked,
    _format_knowledge_hit,
    _get_aosp_build_info,
    _get_chroma_client,
    _get_chroma_collection,
    _parse_version_list,
    _resolve_aosp_source_dir,
    _resolve_grep_target,
    _resolve_target_project_dir,
    _resolve_workspace_or_docs_path,
    _stage_pending_write,
    _tool_add_task_comment,
    _tool_create_git_fix_branch,
    _tool_create_github_issue,
    _tool_create_task,
    _tool_edit_file,
    _tool_get_aosp_project_info,
    _tool_get_commit_diff,
    _tool_get_file_git_history,
    _tool_get_telua_skill,
    _tool_grep_search,
    _tool_list_files,
    _tool_list_tasks,
    _tool_list_telua_skills,
    _tool_read_file,
    _tool_run_tel,
    _tool_save_training_knowledge,
    _tool_search_knowledge,
    _tool_update_task,
    _tool_write_file,
)

ai_bp = Blueprint("ai", __name__)
_ai_api_log = _get_ai_logger("web_ai")
_AI_SLOW_API_MS = 2000.0


@ai_bp.before_request
def _ai_bp_before_request():
    g._ai_req_t0 = time.monotonic()


@ai_bp.after_request
def _ai_bp_after_request(response):
    t0 = getattr(g, "_ai_req_t0", None)
    if t0 is not None:
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        path = request.full_path.rstrip("?")
        if response.status_code >= 500:
            _ai_api_log.error("[API %d] %s %s (%.0fms)", response.status_code, request.method, path, elapsed_ms)
        elif elapsed_ms >= _AI_SLOW_API_MS and "/chat" not in request.path and "/stream" not in request.path:
            _ai_api_log.warning("[Slow API] %s %s -> %d (%.2fs)", request.method, path, response.status_code, elapsed_ms / 1000.0)
    return response


@ai_bp.errorhandler(Exception)
def _ai_bp_handle_exception(exc):
    if isinstance(exc, HTTPException):
        return exc
    path = request.full_path.rstrip("?")
    _ai_api_log.exception("[API 500] %s %s: %s", request.method, path, exc)
    return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500


AI_TOKEN_USAGE_PATH = "config/overlay/ai_agent/ai_token_usage.json"


def _ai_token_usage_file() -> Path:
    return _repo_root() / AI_TOKEN_USAGE_PATH


def get_ai_token_usage() -> dict:
    """Read token usage history across months."""
    p = _ai_token_usage_file()
    now_m = datetime.now().strftime("%Y-%m")
    default_state = {
        "months": {
            now_m: {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "requests": 0,
                "by_model": {},
            }
        },
        "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if not p.is_file():
        return default_state
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default_state
        if "months" not in data or not isinstance(data["months"], dict):
            data["months"] = {}
        if now_m not in data["months"]:
            data["months"][now_m] = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "requests": 0,
                "by_model": {},
            }
        return data
    except Exception:
        return default_state


def record_ai_token_usage(
    prompt_tokens: int,
    completion_tokens: int,
    model: str = "",
    provider: str = "",
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> dict:
    """Record token consumption (including prompt cache hits) for the current month."""
    if prompt_tokens <= 0 and completion_tokens <= 0:
        return get_ai_token_usage()

    state = get_ai_token_usage()
    months = state.setdefault("months", {})
    now_m = datetime.now().strftime("%Y-%m")

    cur = months.setdefault(now_m, {
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "cache_write_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "requests": 0,
        "by_model": {},
    })

    cur["prompt_tokens"] = int(cur.get("prompt_tokens", 0)) + int(prompt_tokens)
    cur["cached_tokens"] = int(cur.get("cached_tokens", 0)) + int(cached_tokens or 0)
    cur["cache_write_tokens"] = int(cur.get("cache_write_tokens", 0)) + int(cache_write_tokens or 0)
    cur["completion_tokens"] = int(cur.get("completion_tokens", 0)) + int(completion_tokens)
    cur["total_tokens"] = int(cur.get("total_tokens", 0)) + int(prompt_tokens + completion_tokens)
    cur["requests"] = int(cur.get("requests", 0)) + 1

    if model:
        by_model = cur.setdefault("by_model", {})
        m_entry = by_model.setdefault(model, {
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "cache_write_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
        })
        m_entry["prompt_tokens"] = int(m_entry.get("prompt_tokens", 0)) + int(prompt_tokens)
        m_entry["cached_tokens"] = int(m_entry.get("cached_tokens", 0)) + int(cached_tokens or 0)
        m_entry["cache_write_tokens"] = int(m_entry.get("cache_write_tokens", 0)) + int(cache_write_tokens or 0)
        m_entry["completion_tokens"] = int(m_entry.get("completion_tokens", 0)) + int(completion_tokens)
        m_entry["total_tokens"] = int(m_entry.get("total_tokens", 0)) + int(prompt_tokens + completion_tokens)
        m_entry["requests"] = int(m_entry.get("requests", 0)) + 1

    # Retention: keep up to 6 months (current month + past 5 months; safely covers user's 2-3 months requirement)
    sorted_months = sorted(months.keys(), reverse=True)
    if len(sorted_months) > 6:
        for old_m in sorted_months[6:]:
            months.pop(old_m, None)

    state["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    p = _ai_token_usage_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass

    return state


# Routes
# ------------------------------------------------------------------------------

_MODEL_PRICING_PER_1M = (
    # (substring_match, input_usd_per_1m, output_usd_per_1m)
    ("claude-opus-5", 15.0, 75.0),
    ("claude-sonnet-5", 3.0, 15.0),
    ("claude-fable-5", 8.0, 40.0),
    ("claude-3", 3.0, 15.0),
    ("claude-haiku", 0.80, 4.0),
    ("flash-lite", 0.10, 0.40),
    ("gemini-3.8-flash", 0.30, 2.50),
    ("gemini-2.5-flash", 0.30, 2.50),
    ("gemini-3.1-pro", 1.25, 10.0),
    ("gemini-4", 1.25, 10.0),
    ("gemini-", 0.30, 2.50),
    ("deepseek-reasoner", 0.55, 2.19),
    ("deepseek-r1", 0.55, 2.19),
    ("deepseek-chat", 0.27, 1.10),
    ("deepseek-", 0.27, 1.10),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.0),
    ("gpt-4.1", 2.00, 8.0),
    ("gpt-5", 2.50, 10.0),
    ("ollama", 0.0, 0.0),
    (":7b", 0.0, 0.0),
    (":70b", 0.0, 0.0),
    ("qwen/", 0.0, 0.0),
    ("meta/", 0.0, 0.0),
    ("nvidia/", 0.0, 0.0),
    ("moonshotai/", 0.0, 0.0),
)


def _get_model_pricing(model_id: str, model_entry=None) -> tuple:
    """Return (input_usd_per_1m, output_usd_per_1m) for a model."""
    if isinstance(model_entry, dict):
        in_p = model_entry.get("inputPricePer1M")
        out_p = model_entry.get("outputPricePer1M")
        if in_p is not None and out_p is not None:
            try:
                return float(in_p), float(out_p)
            except (TypeError, ValueError):
                pass
    mid = str(model_id or "").strip().lower()
    for substr, in_p, out_p in _MODEL_PRICING_PER_1M:
        if substr in mid:
            return in_p, out_p
    return 1.0, 3.0


def _estimate_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    model: str = "",
    model_entry=None,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    in_p, out_p = _get_model_pricing(model, model_entry)
    pt = max(0, int(prompt_tokens or 0))
    ct = max(0, int(completion_tokens or 0))
    c_read = min(pt, max(0, int(cached_tokens or 0)))
    c_write = min(max(0, pt - c_read), max(0, int(cache_write_tokens or 0)))
    uncached_in = max(0, pt - c_read - c_write)
    mid = str(model or "").strip().lower()
    # Anthropic / Gemini / DeepSeek charge ~10% on cached input reads; OpenAI charges ~50%
    cache_read_mult = 0.50 if any(k in mid for k in ("gpt-", "o1", "o3", "o4")) else 0.10
    cache_write_mult = 1.25 if "claude" in mid else 1.0
    cost = (
        uncached_in * in_p
        + c_read * in_p * cache_read_mult
        + c_write * in_p * cache_write_mult
        + ct * out_p
    ) / 1_000_000.0
    return round(cost, 6)


def _estimate_month_cost_usd(m_data: dict) -> float:
    by_model = m_data.get("by_model") or {}
    if isinstance(by_model, dict) and by_model:
        total = 0.0
        for m_name, m_stats in by_model.items():
            if not isinstance(m_stats, dict):
                continue
            total += _estimate_cost_usd(
                int(m_stats.get("prompt_tokens") or 0),
                int(m_stats.get("completion_tokens") or 0),
                model=str(m_name),
                cached_tokens=int(m_stats.get("cached_tokens") or 0),
                cache_write_tokens=int(m_stats.get("cache_write_tokens") or 0),
            )
        return round(total, 6)
    return _estimate_cost_usd(
        int(m_data.get("prompt_tokens") or 0),
        int(m_data.get("completion_tokens") or 0),
        model="",
        cached_tokens=int(m_data.get("cached_tokens") or 0),
        cache_write_tokens=int(m_data.get("cache_write_tokens") or 0),
    )


def _get_model_context_window(model_id: str, model_entry=None) -> int:
    """Resolve context window size (in tokens) for a model from config or model-family defaults."""
    if isinstance(model_entry, dict):
        raw = model_entry.get("contextWindow") or model_entry.get("context_window")
        if raw:
            try:
                val = int(raw)
                if val >= 4096:
                    return val
            except (TypeError, ValueError):
                pass
    mid = str(model_id or "").strip().lower()
    if any(k in mid for k in ("claude-sonnet-5", "claude-opus-5", "claude-fable-5", "gemini-", "gpt-4.1", "gpt-5")):
        return 1_000_000
    if "claude-" in mid:
        return 200_000
    if any(k in mid for k in ("deepseek", "gpt-4o", "o1", "o3", "o4", "qwen3", "llama-3.3", "kimi")):
        return 128_000
    return 128_000


@ai_bp.get("/api/ai/status")
def api_ai_status():
    provider, model, base_url, max_iter, active_name, active_model = _ai_settings()
    providers = _read_providers_json()
    entry = _active_provider_entry(providers, active_name)
    model_entry = _active_model_entry(entry or {}, active_model)
    if entry and model_entry:
        provider = entry.get("name", provider)
        model = model_entry.get("id") or model_entry.get("name") or model
        has_key = bool(entry.get("apiKey"))
        sdk = "builtin"  # chat-completions uses urllib, no SDK needed
    else:
        has_key = bool(_resolve_api_key(provider))
        try:
            import importlib
            sdk = "ok" if importlib.import_module(
                "anthropic" if provider == "anthropic" else "openai") else "missing"
        except ImportError:
            sdk = "missing"
    ctx_window = _get_model_context_window(model, model_entry)
    show_model_badge, show_token_badge = _read_ai_header_display_flags()
    return jsonify({
        "ok": True,
        "provider": provider,
        "model": model,
        "context_window": ctx_window,
        "base_url": base_url,
        "max_iterations": max_iter,
        "has_api_key": has_key,
        "sdk_installed": sdk,
        "show_model_badge": show_model_badge,
        "show_token_badge": show_token_badge,
        "tools": [t["function"]["name"] for t in TOOL_SCHEMAS],
        "providers": [{
            "name": p.get("name", ""),
            "apiType": p.get("apiType", ""),
            "has_key": bool(p.get("apiKey")),
            "models": [{
                "id": m.get("id", ""),
                "name": m.get("name", ""),
                "url": m.get("url", ""),
                "toolCalling": bool(m.get("toolCalling")),
                "contextWindow": _get_model_context_window(m.get("id", ""), m),
            } for m in (p.get("models") or [])],
        } for p in providers],
        "active_provider": (entry or {}).get("name", ""),
        "active_model": (model_entry or {}).get("id", ""),
    })


def _sanitize_providers_for_client(providers: list) -> list:
    """Return provider entries with plaintext apiKey masked (BUG-002 fix).

    Preserves `${input:...}` environment placeholders; replaces real secrets with
    a masked hint so GET /api/ai/config never leaks plaintext API keys over HTTP.
    """
    import re
    sanitized = []
    for p in (providers or []):
        if not isinstance(p, dict):
            continue
        item = dict(p)
        raw_key = str(item.get("apiKey") or "").strip()
        is_env_ref = bool(re.match(r"^\$\{input:[^}]+\}$", raw_key))
        item["has_key"] = bool(raw_key)
        if raw_key and not is_env_ref:
            masked = _mask_secret(raw_key)
            item["apiKey"] = masked
            item["key_hint"] = masked
        else:
            item["key_hint"] = raw_key
        sanitized.append(item)
    return sanitized


@ai_bp.get("/api/ai/config")
def api_ai_config_get():
    """Return provider registry JSON with API keys masked (BUG-002 fix)."""
    return jsonify({"ok": True, "providers": _sanitize_providers_for_client(_read_providers_json())})


@ai_bp.get("/api/ai/template")
def api_ai_template():
    """Return standard provider templates loaded from configuration file."""
    tpl = _read_template_json()
    return jsonify({"ok": True, "template": tpl, "count": len(tpl)})


def _parse_bool_flag(raw: Any, default: bool = True) -> bool:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("0", "false", "no", "off"):
        return False
    if s in ("1", "true", "yes", "on"):
        return True
    return default


def _read_ai_header_display_flags() -> tuple:
    """Return (show_model_badge, show_token_badge) from const_ai.config (default True, True)."""
    cfg = _read_ai_config()
    return (
        _parse_bool_flag(cfg.get("show_model_badge"), True),
        _parse_bool_flag(cfg.get("show_token_badge"), True),
    )


def _persist_active_model(
    active_provider: str,
    active_model: str,
    show_model_badge: Any = None,
    show_token_badge: Any = None,
) -> None:
    """Persist active_provider, active_model, and/or header display flags into const_ai.config."""
    has_display = show_model_badge is not None or show_token_badge is not None
    if not (active_provider or active_model or has_display):
        return
    cfg_path = _ai_overlay_file("const_ai.config")
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    drop_prefixes = []
    if active_provider:
        drop_prefixes.append("active_provider=")
    if active_model:
        drop_prefixes.append("active_model=")
    if show_model_badge is not None:
        drop_prefixes.append("show_model_badge=")
    if show_token_badge is not None:
        drop_prefixes.append("show_token_badge=")
    lines = []
    if cfg_path.is_file():
        lines = [
            l for l in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if not any(l.strip().startswith(pref) for pref in drop_prefixes)
        ]
    if active_provider:
        lines.append(f"active_provider={active_provider}")
    if active_model:
        lines.append(f"active_model={active_model}")
    if show_model_badge is not None:
        lines.append(f"show_model_badge={'1' if _parse_bool_flag(show_model_badge, True) else '0'}")
    if show_token_badge is not None:
        lines.append(f"show_token_badge={'1' if _parse_bool_flag(show_token_badge, True) else '0'}")
    cfg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@ai_bp.post("/api/ai/config")
def api_ai_config():
    """Save the AI provider config from the Web UI settings dialog.

    Accepts either:
    - Full provider registry JSON (`providers` list) plus optional activeProvider/activeModel/display flags, OR
    - Lightweight selection/display update (`activeProvider`, `activeModel`, `showModelBadge`, `showTokenBadge`
      without `providers`) without touching `ai_providers.json` or stored API keys.
    """
    data = request.get_json(silent=True) or {}
    active_provider = str(data.get("activeProvider", "")).strip()
    active_model = str(data.get("activeModel", "")).strip()
    show_model_badge = data.get("showModelBadge") if "showModelBadge" in data else None
    show_token_badge = data.get("showTokenBadge") if "showTokenBadge" in data else None

    # Lightweight model / header-display save: persist const_ai.config without touching ai_providers.json
    if "providers" not in data or data.get("providers") is None:
        if not (active_provider or active_model or show_model_badge is not None or show_token_badge is not None):
            return jsonify({"ok": False, "error": "Missing 'providers' list or settings to update."}), 400
        try:
            _persist_active_model(
                active_provider,
                active_model,
                show_model_badge=show_model_badge,
                show_token_badge=show_token_badge,
            )
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Failed to save AI settings: {exc}"}), 500
        cur_show_model, cur_show_token = _read_ai_header_display_flags()
        return jsonify({
            "ok": True,
            "model_only": True,
            "activeProvider": active_provider,
            "activeModel": active_model,
            "show_model_badge": cur_show_model,
            "show_token_badge": cur_show_token,
        })

    providers = data.get("providers")
    if not isinstance(providers, list):
        return jsonify({"ok": False, "error": "Missing 'providers' list."}), 400
    # Basic sanity validation
    for p in providers:
        if not isinstance(p, dict) or not p.get("name"):
            return jsonify({"ok": False, "error": "Each provider needs a 'name'."}), 400
        for m in p.get("models") or []:
            if not isinstance(m, dict) or not (m.get("id") or m.get("name")):
                return jsonify({"ok": False,
                                "error": f"Provider '{p.get('name')}' has a model without 'id'."}), 400

    # Preserve stored apiKey when the submitted JSON omits it or submits the masked
    # placeholder returned by GET /api/ai/config (BUG-002 safe round-trip).
    existing = {p.get("name"): p for p in _read_providers_json() if isinstance(p, dict)}
    for p in providers:
        p.pop("has_key", None)
        p.pop("key_hint", None)
        prev = existing.get(p.get("name")) or {}
        prev_key = str(prev.get("apiKey") or "").strip()
        sub_key = str(p.get("apiKey") or "").strip()
        is_masked_echo = bool(
            prev_key
            and (
                not sub_key
                or sub_key == _mask_secret(prev_key)
                or sub_key.startswith("****")
            )
        )
        if is_masked_echo:
            p["apiKey"] = prev_key
    try:
        _write_providers_json(providers)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save config: {exc}"}), 500

    _persist_active_model(
        active_provider,
        active_model,
        show_model_badge=show_model_badge,
        show_token_badge=show_token_badge,
    )

    return jsonify({"ok": True, "saved": len(providers),
                    "path": str(_ai_providers_json_path() or "config/ai_agent/ai_providers.json")})


@ai_bp.post("/api/ai/config/test")
def api_ai_config_test():
    """Test connectivity & authentication for a selected provider + model.

    Accepts `{provider, model, apiKey?}`. If `apiKey` is provided (unsaved key in the
    input box), it is tested in memory without modifying `ai_providers.json`.
    """
    data = request.get_json(silent=True) or {}
    provider = str(data.get("provider") or "").strip()
    model = str(data.get("model") or "").strip()
    api_key = str(data.get("apiKey") or data.get("api_key") or "").strip()
    if not provider:
        return jsonify({"ok": False, "error": "Missing 'provider'."}), 400
    res = test_provider_connection(provider, model, api_key_override=api_key)
    return jsonify(res)


@ai_bp.post("/api/ai/key")
def api_ai_key():
    """Set (or clear with empty string) the API key of one provider by name."""
    data = request.get_json(silent=True) or {}
    name = str(data.get("provider", "")).strip()
    key = str(data.get("apiKey", ""))
    if not name:
        return jsonify({"ok": False, "error": "Missing 'provider'."}), 400
    providers = _read_providers_json()
    entry = _active_provider_entry(providers, name)
    if not entry:
        return jsonify({"ok": False, "error": f"Provider '{name}' not found."}), 404
    entry["apiKey"] = key  # empty string clears the key
    try:
        _write_providers_json(providers)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save key: {exc}"}), 500
    return jsonify({
        "ok": True,
        "provider": name,
        "has_key": bool(key),
        "key_hint": _mask_secret(key) if key else "",
    })


def _parse_tool_call_args(raw_arguments: Any, tool_name: str):
    """Parse tool-call JSON arguments without silently swallowing truncation into `{}`.

    Returns ``(args_dict, error_message_or_none)``.
    """
    if isinstance(raw_arguments, dict):
        return raw_arguments, None
    raw_str = "" if raw_arguments is None else str(raw_arguments)
    if not raw_str.strip():
        return {}, None
    try:
        parsed = json.loads(raw_str)
    except json.JSONDecodeError as exc:
        raw_len = len(raw_str)
        trunc_hint = (
            " Your tool call was likely truncated by the `max_tokens` output limit while generating large content."
            if raw_len >= 400
            else ""
        )
        return {}, (
            f"[ERROR: MALFORMED/TRUNCATED JSON ARGUMENTS for `{tool_name}` ({raw_len} chars, {exc.msg})."
            f"{trunc_hint} Do NOT repeat the exact same huge call — keep `content` more concise, "
            "or split into 2 smaller calls using `append: true` (for `speckit_write_artifact`) / `edit_file`, "
            "then retry ONCE with valid JSON.]"
        )
    if not isinstance(parsed, dict):
        return {}, f"[ERROR] Tool `{tool_name}` arguments must be a JSON object, got {type(parsed).__name__}."
    return parsed, None
















@ai_bp.get("/api/ai/guardrails")
def api_ai_guardrails_get():
    """Get current token guardrails configuration."""
    return jsonify({"ok": True, "guardrails": get_ai_guardrails()})


































@ai_bp.post("/api/ai/guardrails")
def api_ai_guardrails_post():
    """Update token guardrails configuration."""
    data = request.get_json(silent=True) or {}
    updated = save_ai_guardrails(data)
    return jsonify({"ok": True, "guardrails": updated})


@ai_bp.get("/api/ai/token_usage")
def api_ai_token_usage():
    """Return token usage statistics for the current month and past months."""
    state = get_ai_token_usage()
    now_m = datetime.now().strftime("%Y-%m")
    months = state.get("months", {})
    cur = months.get(now_m, {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "requests": 0,
        "by_model": {},
    })

    cur_out = dict(cur)
    cur_out["cost_usd"] = _estimate_month_cost_usd(cur)

    history = []
    for m in sorted(months.keys(), reverse=True):
        m_data = months[m]
        history.append({
            "month": m,
            "prompt_tokens": m_data.get("prompt_tokens", 0),
            "completion_tokens": m_data.get("completion_tokens", 0),
            "total_tokens": m_data.get("total_tokens", 0),
            "requests": m_data.get("requests", 0),
            "cost_usd": _estimate_month_cost_usd(m_data),
            "by_model": m_data.get("by_model", {}),
        })

    return jsonify({
        "ok": True,
        "current_month": now_m,
        "current": cur_out,
        "history": history,
        "months": months,
        "last_updated": state.get("last_updated", ""),
    })


# ------------------------------------------------------------------------------
# ChromaDB Persistent Training & Knowledge Endpoints (ai_agent/data)
# ------------------------------------------------------------------------------



# ------------------------------------------------------------------------------
# Model Context Protocol (MCP) Skills & Knowledge Endpoints (Java_Android)
# ------------------------------------------------------------------------------























































































# Register extracted MCP / Bundle / Chroma / Approval / HTTP-MCP routes on ai_bp
from .routes.mcp_ops import (  # noqa: E402, F401
    api_ai_mcp_config_import,
    api_ai_mcp_sync,
    api_ai_mcp_sync_status,
    api_ai_mcp_sync_cancel,
    api_ai_mcp_bundle_export,
    api_ai_mcp_bundle_import,
    api_ai_mcp_skills,
    api_ai_mcp_skill,
    api_ai_chroma_train,
    api_ai_chroma_query,
    api_ai_approval_approve,
    api_ai_approval_reject,
    _mcp_cors_headers,
    _mcp_check_bearer_auth,
    api_mcp_http_endpoint,
)

# Register extracted Chat / Integrations / MCP-Sources routes on ai_bp
from .routes.chat import (  # noqa: E402, F401
    run_ai_agent_headless,
    api_ai_chat,
    _build_ai_chat_messages,
    _iter_ai_chat_stream_events,
    api_ai_session_new,
    api_ai_compact,
    api_ai_chat_stream,
    api_ai_inline_complete,
    api_ai_rename_suggest,
)
from .routes.integrations import (  # noqa: E402, F401
    api_ai_notify_get,
    api_ai_notify_post,
    api_ai_notify_test,
    api_ai_notify_messages,
    api_ai_notify_get_chat_id,
    api_ai_email_get,
    api_ai_email_post,
    api_ai_email_test,
    api_ai_email_inbox,
    api_ai_email_outlook_test,
    api_ai_email_outlook_inbox,
    api_ai_teams_get,
    api_ai_teams_post,
    api_ai_teams_test,
    api_ai_teams_chats,
    api_ai_calendar_events,
    api_ai_gerrit_get,
    api_ai_gerrit_post,
    api_ai_gerrit_test,
    api_ai_gerrit_changes,
    api_ai_rtc_get,
    api_ai_rtc_post,
    api_ai_rtc_test,
    api_ai_rtc_preview,
    api_ai_rtc_comments_get,
    api_ai_rtc_comments_post,
    api_ai_trello_get,
    api_ai_trello_post,
    api_ai_trello_test,
    api_ai_trello_preview,
    api_ai_confluence_get,
    api_ai_confluence_post,
    api_ai_confluence_test,
    api_ai_confluence_search,
    api_ai_confluence_sync,
    api_ai_confluence_cache_clear,
)
from .routes.mcp_sources import (  # noqa: E402, F401
    api_ai_chroma_status,
    api_ai_mcp_config_get,
    api_ai_mcp_config_post,
    api_ai_mcp_sources_list,
    api_ai_mcp_sources_add,
    api_ai_mcp_sources_update,
    api_ai_mcp_sources_delete,
    api_ai_mcp_sources_prune_db,
    api_ai_mcp_sources_reindex,
    api_ai_mcp_sources_folders,
    api_ai_mcp_sources_scan_subfolders,
    api_ai_mcp_sources_bulk_add,
    api_ai_mcp_github_token_get,
    api_ai_mcp_github_token_post,
    api_ai_mcp_github_token_test,
    api_ai_mcp_source_git_sync,
    api_ai_vectordb_get,
    api_ai_vectordb_test,
    api_ai_vectordb_post,
    api_ai_vectordb_embedding_test,
    api_ai_vectordb_embedding_post,
    api_ai_vectordb_reranker_post,
    api_ai_vectordb_reranker_test,
    api_ai_vectordb_wipe,
)
