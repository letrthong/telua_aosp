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
    if any(k in mid for k in ("claude-sonnet-5", "claude-opus-5", "gemini-", "gpt-4.1", "gpt-5")):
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
    return jsonify({
        "ok": True,
        "provider": provider,
        "model": model,
        "context_window": ctx_window,
        "base_url": base_url,
        "max_iterations": max_iter,
        "has_api_key": has_key,
        "sdk_installed": sdk,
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


@ai_bp.post("/api/ai/config")
def api_ai_config():
    """Save the AI provider config from the Web UI settings dialog.

    Accepts the full provider registry JSON (same shape as VS Code Copilot
    custom endpoints) plus optional activeProvider/activeModel selection.
    The file is stored at config/ai_agent/ai_providers.json, or in the git-ignored
    config/overlay/ai_agent/ai_providers.json when it contains API keys.
    """
    data = request.get_json(silent=True) or {}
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

    # Optionally persist active selection into const_ai.config overlay
    active_provider = str(data.get("activeProvider", "")).strip()
    active_model = str(data.get("activeModel", "")).strip()
    if active_provider or active_model:
        cfg_path = _ai_overlay_file("const_ai.config")
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        if cfg_path.is_file():
            lines = [l for l in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines()
                     if not l.strip().startswith(("active_provider=", "active_model="))]
        if active_provider:
            lines.append(f"active_provider={active_provider}")
        if active_model:
            lines.append(f"active_model={active_model}")
        cfg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return jsonify({"ok": True, "saved": len(providers),
                    "path": str(_ai_providers_json_path() or "config/ai_agent/ai_providers.json")})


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


def run_ai_agent_headless(
    user_msg: str,
    project: str = "",
    aosp_version: str = "",
    auto_confirm: bool = False,
) -> dict:
    """Run one headless AI Agent turn (used by scheduled triggers without Flask request context)."""
    chat_project = _clean_filter_val(project)
    chat_version = _clean_filter_val(aosp_version)
    _CHAT_CTX.project = chat_project
    _CHAT_CTX.aosp_version = chat_version
    _CHAT_CTX.docs_dir = ""
    _CHAT_CTX.target_dir = _resolve_target_project_dir("")

    provider, model, base_url, max_iter, _active_name, _active_model = _ai_settings()
    guardrails = get_ai_guardrails()
    loop_breaker = bool(guardrails.get("loop_breaker_enabled", True))
    max_output = max(1000, min(int(guardrails.get("max_tool_output_chars", 6000)), 20000))
    seen_calls = {}
    loop_breaker_hits = 0
    malformed_json_hits = 0
    abort_stop_msg = ""
    messages = [{"role": "user", "content": str(user_msg or "").strip()}]
    turn_prompt_tokens = 0
    turn_completion_tokens = 0
    try:
        for _ in range(max_iter):
            resp = _call_llm(messages, provider, model, base_url)
            u = resp.get("usage") or {}
            turn_prompt_tokens += int(u.get("prompt_tokens") or 0)
            turn_completion_tokens += int(u.get("completion_tokens") or 0)
            if not resp["tool_calls"]:
                if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
                    record_ai_token_usage(
                        turn_prompt_tokens, turn_completion_tokens,
                        model=resp.get("model", model), provider=resp.get("provider", provider),
                    )
                return {"ok": True, "answer": resp["text"] or "(empty response)", "model": resp.get("model", model)}

            messages.append(resp["raw_assistant_message"])
            for tc in resp["tool_calls"]:
                tool_name = tc["name"]
                args, parse_err = _parse_tool_call_args(tc.get("arguments"), tool_name)
                if parse_err:
                    malformed_json_hits += 1
                    result = parse_err
                    if malformed_json_hits >= 2:
                        abort_stop_msg = (
                            f"⚠️ Stopped after `{tool_name}` produced malformed/truncated JSON arguments "
                            f"{malformed_json_hits} times (likely exceeded `max_tokens`). "
                            "Try splitting the content into smaller parts or increasing `max_tokens`."
                        )
                else:
                    call_key = canonical_tool_key(tool_name, args)
                    call_count = seen_calls.get(call_key, 0) + 1
                    seen_calls[call_key] = call_count
                    if loop_breaker and call_count >= 2:
                        loop_breaker_hits += 1
                        result = f"[LOOP BREAKER SHIELD: duplicate call to '{tool_name}'. Synthesize final response now.]"
                        if loop_breaker_hits >= 2:
                            abort_stop_msg = (
                                f"⚠️ Stopped after `{tool_name}` repeated the exact same blocked call "
                                f"{call_count} times without progress."
                            )
                    elif not auto_confirm and tool_name in ("write_file", "edit_file"):
                        result, _ = _stage_pending_write(tool_name, args)
                    else:
                        fn = TOOL_EXECUTORS.get(tool_name)
                        if fn:
                            try:
                                result = fn(args)
                            except Exception as exc:
                                result = f"[ERROR executing {tool_name}] {exc}"
                        else:
                            result = f"[ERROR] unknown tool: {tool_name}"
                if len(result) > max_output:
                    result = result[:max_output] + f"\n... [Truncated at {max_output} chars]"
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
            if abort_stop_msg:
                if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
                    record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
                return {"ok": True, "answer": abort_stop_msg, "model": model}

        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
        return {"ok": True, "answer": f"⏹ Stopped at guardrail limit ({max_iter} turns)."}
    except Exception as exc:
        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
        return {"ok": False, "error": str(exc)}
    finally:
        _CHAT_CTX.project = ""
        _CHAT_CTX.aosp_version = ""
        _CHAT_CTX.docs_dir = ""
        _CHAT_CTX.target_dir = ""
        _CHAT_CTX.session_id = ""
        _CHAT_CTX.vdb_session_state = None


@ai_bp.post("/api/ai/chat")
def api_ai_chat():
    """Run the agent loop for one user message. Returns the final answer plus a
    trace of every tool call so the Web UI can display what the agent did."""
    data = request.get_json(silent=True) or {}
    user_msg = str(data.get("message", "")).strip()
    history = data.get("history") or []
    chat_project = _clean_filter_val(data.get("project"))
    chat_version = _clean_filter_val(data.get("aosp_version"))
    if not user_msg:
        return jsonify({"ok": False, "error": "Missing 'message'."}), 400

    # Expose active project / AOSP version / Docs dir to tools during this turn.
    # Priority: Sphinx Docs tab's active dir (docs_dir from UI) -> Project's docs_path -> ./docs
    active_docs_dir = str(data.get("docs_dir") or "").strip()
    if not active_docs_dir:
        try:
            from .telua_mcp_skill import resolve_project_docs_dir
            dd = resolve_project_docs_dir(chat_project)
            if dd is not None:
                active_docs_dir = str(dd)
        except Exception:
            pass
    _CHAT_CTX.project = chat_project
    _CHAT_CTX.aosp_version = chat_version
    _CHAT_CTX.docs_dir = active_docs_dir
    # Resolve Target Path; if the given dir doesn't exist, fall back to the
    # AOSP tab's resolved source dir (auto-detects android/qssi like tel CLI).
    raw_target = str(data.get("target_path", "") or "").strip()
    resolved_target = _resolve_target_project_dir(raw_target)
    if raw_target and (not resolved_target or not Path(resolved_target).is_dir()):
        aosp_dir = _resolve_aosp_source_dir()
        if aosp_dir and Path(aosp_dir).is_dir():
            resolved_target = aosp_dir
    _CHAT_CTX.target_dir = resolved_target
    session = get_ai_agent_session()
    if len(history) == 0:
        try:
            from .agent_tools import invalidate_search_knowledge_cache
            invalidate_search_knowledge_cache()
        except Exception:
            pass
    session.ensure_session_for_turn(len(history))
    _CHAT_CTX.session_id = str(session.session_id or data.get("session_id") or "").strip()
    _CHAT_CTX.vdb_session_state = None

    provider, model, base_url, max_iter, _active_name, _active_model = _ai_settings()
    guardrails = get_ai_guardrails()
    loop_breaker = bool(guardrails.get("loop_breaker_enabled", True))
    max_output = max(1000, min(int(guardrails.get("max_tool_output_chars", 6000)), 20000))
    auto_confirm = bool(data.get("auto_confirm", False))
    seen_calls = {}
    loop_breaker_hits = 0
    malformed_json_hits = 0
    abort_stop_msg = ""
    pending_approvals = []

    messages = []
    for h in history[-10:]:
        role = h.get("role")
        content = str(h.get("content", ""))[:4000]
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    # Turn 2+ (non-empty history) and trivial greetings: send user_msg 100% verbatim (zero context injection)
    if len(history) > 0 or is_trivial_greeting(user_msg):
        messages.append({"role": "user", "content": user_msg})
    else:
        ctx_parts = [f"Current_DateTime={datetime.now().strftime('%Y-%m-%d %H:%M:%S (%A)')}"]
        if chat_project:
            ctx_parts.append(f"Project={chat_project}")
        if chat_version:
            ctx_parts.append(f"AOSP_Version={chat_version}")
        if active_docs_dir:
            ctx_parts.append(f"Active_Docs_Dir={active_docs_dir}")
        aosp_info = _get_aosp_build_info()
        if aosp_info and aosp_info.get("active_project"):
            ap = aosp_info["active_project"]
            mod = aosp_info.get("module_name") or ""
            prod = aosp_info.get("target_product") or ""
            var = aosp_info.get("target_variant") or ""
            lunch = f"{prod}-{var}" if prod and var else prod
            src_p = aosp_info.get("source_path") or ""
            dep_p = aosp_info.get("deploy_path") or ""
            details = ", ".join(x for x in [
                f"module={mod}" if mod else "",
                f"target={lunch}" if lunch else "",
                f"src={src_p}" if src_p else "",
                f"deploy={dep_p}" if dep_p else "",
            ] if x)
            ctx_parts.append(f"AOSP_Tab_Profile={ap}({details})" if details else f"AOSP_Tab_Profile={ap}")
        try:
            from telua_web_bi import get_bi_ai_context
            bi_ctx = get_bi_ai_context()
            if bi_ctx.get("enabled") and bi_ctx.get("source_name"):
                ctx_parts.append(
                    f"BI_Studio_AI_Analyze=ON({bi_ctx['source_name']}/{bi_ctx.get('active_sheet') or 'Sheet1'}, "
                    f"{bi_ctx.get('filtered_rows', 0)} rows, {len(bi_ctx.get('columns') or [])} cols)"
                )
        except Exception:
            pass
        try:
            from telua_web_code import get_code_ai_context
            code_ctx = get_code_ai_context()
            af = code_ctx.get("active_file")
            if isinstance(af, dict) and af.get("path"):
                sel_hint = f", selected={len(af.get('selected_text') or '')} chars" if af.get("selected_text") else ""
                ctx_parts.append(
                    f"Visual_Code_Active_File={af['path']} (lang={af.get('language')}, "
                    f"line={af.get('line', 1)}/{af.get('total_lines', 0)}, root={af.get('root')}{sel_hint}; "
                    f"call vscode_get_active_file to inspect buffer/selection)"
                )
        except Exception:
            pass
        effective_msg = f"[Active Context: {' | '.join(ctx_parts)}]\n{user_msg}" if ctx_parts else user_msg
        messages.append({"role": "user", "content": effective_msg})

    trace = []
    turn_prompt_tokens = 0
    turn_completion_tokens = 0
    try:
        for _ in range(max_iter):
            resp = _call_llm(messages, provider, model, base_url)
            u = resp.get("usage") or {}
            turn_prompt_tokens += int(u.get("prompt_tokens") or 0)
            turn_completion_tokens += int(u.get("completion_tokens") or 0)

            if not resp["tool_calls"]:
                if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
                    record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens,
                                          model=resp.get("model", model),
                                          provider=resp.get("provider", provider))
                return jsonify({
                    "ok": True,
                    "answer": resp["text"] or "(empty response)",
                    "trace": trace,
                    "pending_approvals": pending_approvals,
                    "model": resp.get("model", model),
                    "provider": resp.get("provider", provider),
                    "usage": {
                        "prompt_tokens": turn_prompt_tokens,
                        "completion_tokens": turn_completion_tokens,
                        "total_tokens": turn_prompt_tokens + turn_completion_tokens,
                    },
                })

            # Record assistant tool-call message and execute each tool.
            messages.append(resp["raw_assistant_message"])
            for tc in resp["tool_calls"]:
                tool_name = tc["name"]
                args, parse_err = _parse_tool_call_args(tc.get("arguments"), tool_name)

                # Loop Breaker Guardrail + Cross-turn Session Tool Cache
                session = get_ai_agent_session()
                if parse_err:
                    malformed_json_hits += 1
                    result = parse_err
                    if malformed_json_hits >= 2:
                        abort_stop_msg = (
                            f"⚠️ Stopped: `{tool_name}` failed {malformed_json_hits} times with malformed/truncated JSON arguments "
                            "(likely exceeded `max_tokens` while generating large content). "
                            "Ask the agent to write shorter sections or increase `max_tokens` in AI Config."
                        )
                else:
                    call_key = canonical_tool_key(tool_name, args)
                    call_count = seen_calls.get(call_key, 0) + 1
                    seen_calls[call_key] = call_count
                    if loop_breaker and call_count >= 2:
                        loop_breaker_hits += 1
                        result = (
                            f"[LOOP BREAKER SHIELD: You have executed '{tool_name}' with the exact same arguments "
                            f"{call_count} times in this turn. To protect token limits and prevent infinite loops, "
                            f"do not repeat this tool call. Please synthesize your final response now.]"
                        )
                        if loop_breaker_hits >= 2:
                            abort_stop_msg = (
                                f"⚠️ Stopped: AI Agent repeated the same blocked `{tool_name}` call without changing arguments. "
                                "Please retry with clearer instructions or split the task into smaller steps."
                            )
                    elif not auto_confirm and tool_name in ("write_file", "edit_file"):
                        try:
                            result, approval_item = _stage_pending_write(tool_name, args)
                            if approval_item is not None:
                                pending_approvals.append(approval_item)
                        except Exception as exc:
                            result = f"[ERROR staging {tool_name}] {exc}"
                    else:
                        cached_res = session.get_cached_tool_result(tool_name, args)
                        if cached_res is not None:
                            result = f"[SESSION CACHE HIT — already retrieved earlier in this session]\n{cached_res}"
                        else:
                            fn = TOOL_EXECUTORS.get(tool_name)
                            if fn:
                                try:
                                    result = fn(args)
                                    if tool_name in MUTATING_TOOLS:
                                        session.invalidate_fs_cache()
                                    else:
                                        session.put_tool_result(tool_name, args, result)
                                except Exception as exc:
                                    result = f"[ERROR executing {tool_name}] {exc}"
                            else:
                                result = f"[ERROR] unknown tool: {tool_name}"

                # Enforce output length limit
                if len(result) > max_output:
                    result = result[:max_output] + f"\n... [Truncated at {max_output} chars to protect token budget]"

                trace.append({
                    "tool": tc["name"],
                    "args": args,
                    "output": result[:2000],
                })
                if isinstance(result, str) and result.startswith("[ERROR"):
                    _notify_telegram_async(
                        f"Tool Error: {tool_name}",
                        f"Model: {model}\nTool: {tool_name}\nOutput: {result[:1200]}",
                        category="tool_error",
                    )
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": result,
                })
            if abort_stop_msg:
                if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
                    record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
                return jsonify({
                    "ok": True,
                    "answer": abort_stop_msg,
                    "trace": trace,
                    "pending_approvals": pending_approvals,
                    "model": model,
                    "provider": provider,
                    "usage": {
                        "prompt_tokens": turn_prompt_tokens,
                        "completion_tokens": turn_completion_tokens,
                        "total_tokens": turn_prompt_tokens + turn_completion_tokens,
                    },
                })

        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens,
                                  model=model, provider=provider)
        _notify_telegram_async(
            f"Guardrail Stop ({max_iter} turns)",
            f"Model: {model}\nUser prompt: {user_msg[:400]}",
            category="guardrail_stop",
        )
        return jsonify({
            "ok": True,
            "answer": f"⏹ Đã dừng sau {max_iter} bước agent (Guardrail Limit: Max {max_iter} iterations). "
                      "Agent đã thực hiện các bước ở trên để tránh đốt token.",
            "trace": trace,
            "pending_approvals": pending_approvals,
            "model": model,
            "provider": provider,
            "usage": {
                "prompt_tokens": turn_prompt_tokens,
                "completion_tokens": turn_completion_tokens,
                "total_tokens": turn_prompt_tokens + turn_completion_tokens,
            },
        })
    except RuntimeError as exc:
        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
        _notify_telegram_async(
            "Agent Runtime Error",
            f"Provider: {provider} | Model: {model}\nError: {exc}\nPrompt: {user_msg[:400]}",
            category="agent_error",
        )
        return jsonify({"ok": False, "error": str(exc), "trace": trace}), 400
    except Exception as exc:  # pragma: no cover
        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
        _notify_telegram_async(
            "Agent Unexpected Error",
            f"Provider: {provider} | Model: {model}\nError: {exc}\nPrompt: {user_msg[:400]}",
            category="agent_error",
        )
        return jsonify({"ok": False, "error": f"Agent error: {exc}", "trace": trace}), 500
    finally:
        _CHAT_CTX.project = ""
        _CHAT_CTX.aosp_version = ""
        _CHAT_CTX.docs_dir = ""
        _CHAT_CTX.target_dir = ""
        _CHAT_CTX.session_id = ""
        _CHAT_CTX.vdb_session_state = None


def _build_ai_chat_messages(data: dict):
    """Prepare active chat context and message list for one AI agent turn."""
    user_msg = str(data.get("message", "")).strip()
    history = data.get("history") or []
    chat_project = _clean_filter_val(data.get("project"))
    chat_version = _clean_filter_val(data.get("aosp_version"))

    active_docs_dir = str(data.get("docs_dir") or "").strip()
    if not active_docs_dir:
        try:
            from .telua_mcp_skill import resolve_project_docs_dir
            dd = resolve_project_docs_dir(chat_project)
            if dd is not None:
                active_docs_dir = str(dd)
        except Exception:
            pass
    _CHAT_CTX.project = chat_project
    _CHAT_CTX.aosp_version = chat_version
    _CHAT_CTX.docs_dir = active_docs_dir

    raw_target = str(data.get("target_path", "") or "").strip()
    resolved_target = _resolve_target_project_dir(raw_target)
    if raw_target and (not resolved_target or not Path(resolved_target).is_dir()):
        aosp_dir = _resolve_aosp_source_dir()
        if aosp_dir and Path(aosp_dir).is_dir():
            resolved_target = aosp_dir
    _CHAT_CTX.target_dir = resolved_target

    session = get_ai_agent_session()
    if len(history) == 0:
        try:
            from .agent_tools import invalidate_search_knowledge_cache
            invalidate_search_knowledge_cache()
        except Exception:
            pass
    session.ensure_session_for_turn(len(history))
    _CHAT_CTX.session_id = str(session.session_id or data.get("session_id") or "").strip()
    _CHAT_CTX.vdb_session_state = None

    messages = []
    for h in history[-10:]:
        role = h.get("role")
        content = str(h.get("content", ""))[:4000]
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})

    # Turn 2+ (non-empty history) and trivial greetings ("hi", "hello", "ok", "thanks"):
    # send user_msg 100% verbatim with ZERO context wrapper injected.
    if len(history) > 0 or is_trivial_greeting(user_msg):
        messages.append({"role": "user", "content": user_msg})
        return user_msg, messages

    ctx_dict: dict = {"Current_Date": datetime.now().strftime("%Y-%m-%d (%A)")}
    if chat_project:
        ctx_dict["Project"] = chat_project
    if chat_version:
        ctx_dict["AOSP_Version"] = chat_version
    if active_docs_dir:
        ctx_dict["Active_Docs_Dir"] = active_docs_dir
    aosp_info = _get_aosp_build_info()
    if aosp_info and aosp_info.get("active_project"):
        ap = aosp_info["active_project"]
        mod = aosp_info.get("module_name") or ""
        prod = aosp_info.get("target_product") or ""
        var = aosp_info.get("target_variant") or ""
        lunch = f"{prod}-{var}" if prod and var else prod
        src_p = aosp_info.get("source_path") or ""
        dep_p = aosp_info.get("deploy_path") or ""
        details = ", ".join(x for x in [
            f"module={mod}" if mod else "",
            f"target={lunch}" if lunch else "",
            f"src={src_p}" if src_p else "",
            f"deploy={dep_p}" if dep_p else "",
        ] if x)
        ctx_dict["AOSP_Tab_Profile"] = f"{ap}({details})" if details else ap
    try:
        from telua_web_bi import get_bi_ai_context
        bi_ctx = get_bi_ai_context()
        if bi_ctx.get("enabled") and bi_ctx.get("source_name"):
            ctx_dict["BI_Studio_AI_Analyze"] = (
                f"ON({bi_ctx['source_name']}/{bi_ctx.get('active_sheet') or 'Sheet1'}, "
                f"{bi_ctx.get('filtered_rows', 0)} rows, {len(bi_ctx.get('columns') or [])} cols)"
            )
    except Exception:
        pass
    try:
        from telua_web_code import get_code_ai_context
        code_ctx = get_code_ai_context()
        af = code_ctx.get("active_file")
        if isinstance(af, dict) and af.get("path"):
            sel_hint = f", selected={len(af.get('selected_text') or '')} chars" if af.get("selected_text") else ""
            ctx_dict["Visual_Code_Active_File"] = (
                f"{af['path']} (lang={af.get('language')}, "
                f"line={af.get('line', 1)}/{af.get('total_lines', 0)}, root={af.get('root')}{sel_hint}; "
                f"call vscode_get_active_file to inspect buffer/selection)"
            )
    except Exception:
        pass

    # Only send context keys that are new or changed since the previous turn in this session
    delta_ctx = session.build_delta_context(ctx_dict)
    ctx_parts = [f"{k}={v}" for k, v in delta_ctx.items()]
    effective_msg = f"[Active Context: {' | '.join(ctx_parts)}]\n{user_msg}" if ctx_parts else user_msg
    messages.append({"role": "user", "content": effective_msg})
    return user_msg, messages


def _iter_ai_chat_stream_events(data: dict):
    """Generator yielding live SSE event dicts during an AI Agent turn."""
    user_msg, messages = _build_ai_chat_messages(data)
    provider, model, base_url, max_iter, _active_name, _active_model = _ai_settings()
    guardrails = get_ai_guardrails()
    loop_breaker = bool(guardrails.get("loop_breaker_enabled", True))
    max_output = max(1000, min(int(guardrails.get("max_tool_output_chars", 6000)), 20000))
    auto_confirm = bool(data.get("auto_confirm", False))
    seen_calls = {}
    loop_breaker_hits = 0
    malformed_json_hits = 0
    abort_stop_msg = ""
    pending_approvals = []
    trace = []
    turn_prompt_tokens = 0
    turn_cached_tokens = 0
    turn_cache_write_tokens = 0
    turn_completion_tokens = 0
    last_prompt_tokens = 0
    empty_retries = 0

    try:
        for step_idx in range(1, max_iter + 1):
            last_tool = trace[-1].get("tool", "") if trace else ""
            after_str = f", after {last_tool}" if last_tool else ""
            ctx_kb = max(1, round(sum(len(str(m.get("content") or "")) for m in messages) / 1024.0))
            yield {
                "type": "status",
                "step": step_idx,
                "max_iter": max_iter,
                "message": f"Thinking (step {step_idx}/{max_iter})…",
            }
            # Run _call_llm on a worker thread so we can stream live heartbeat status every 5s
            # (shows elapsed time, model, context size, and what it's waiting on if >60s,
            # and prevents idle SSE proxy drops).
            llm_box: Dict[str, Any] = {}
            llm_done = threading.Event()
            call_t0 = time.monotonic()

            def _run_llm_call():
                try:
                    llm_box["resp"] = _call_llm(messages, provider, model, base_url)
                except Exception as exc:
                    llm_box["exc"] = exc
                finally:
                    llm_done.set()

            t_llm = threading.Thread(target=_run_llm_call, name="telua-llm-step", daemon=True)
            t_llm.start()
            max_think_s = 360  # Hard cap: auto-stop if a single LLM thinking step exceeds 360s (6 min)
            timed_out = False
            while not llm_done.wait(timeout=5.0):
                elapsed_s = int(time.monotonic() - call_t0)
                if elapsed_s >= max_think_s:
                    timed_out = True
                    break
                if elapsed_s >= 60:
                    hb_msg = (
                        f"⏳ Still thinking (step {step_idx}/{max_iter} · {elapsed_s}s/{max_think_s}s) — "
                        f"{model} ({provider}) processing {len(messages)} msgs (~{ctx_kb} KB{after_str}; "
                        f"deep reasoning or slow API)…"
                    )
                else:
                    hb_msg = (
                        f"Thinking (step {step_idx}/{max_iter} · {elapsed_s}s) — "
                        f"waiting for {model} ({len(messages)} msgs, ~{ctx_kb} KB{after_str})…"
                    )
                yield {
                    "type": "status",
                    "step": step_idx,
                    "max_iter": max_iter,
                    "elapsed_s": elapsed_s,
                    "message": hb_msg,
                }
            if timed_out:
                stop_msg = (
                    f"⏱ Thinking stopped after {max_think_s}s (6 min limit) at step {step_idx}/{max_iter} "
                    f"while waiting for {model} ({provider}) with {len(messages)} msgs (~{ctx_kb} KB{after_str}). "
                    "Please retry, narrow the task, or switch to a faster model."
                )
                yield {"type": "delta", "text": stop_msg}
                yield {
                    "type": "done",
                    "ok": False,
                    "timed_out": True,
                    "answer": stop_msg,
                    "trace": trace,
                    "pending_approvals": pending_approvals,
                    "model": model,
                    "provider": provider,
                }
                return
            if "exc" in llm_box:
                raise llm_box["exc"]
            resp = llm_box["resp"]
            call_elapsed = max(1, int(time.monotonic() - call_t0))

            u = resp.get("usage") or {}
            step_pt = int(u.get("prompt_tokens") or 0)
            step_ct = int(u.get("completion_tokens") or 0)
            if step_pt > 0:
                last_prompt_tokens = step_pt
            turn_prompt_tokens += step_pt
            turn_cached_tokens += int(u.get("cached_tokens") or 0)
            turn_cache_write_tokens += int(u.get("cache_write_tokens") or 0)
            turn_completion_tokens += step_ct

            if not resp["tool_calls"]:
                raw_text = (resp.get("text") or "").strip()
                if not raw_text and empty_retries < 1 and step_idx < max_iter:
                    empty_retries += 1
                    yield {
                        "type": "status",
                        "step": step_idx,
                        "max_iter": max_iter,
                        "message": f"⚠️ Empty response from {resp.get('model', model)} after {call_elapsed}s — retrying once to synthesize final answer…",
                    }
                    messages.append({
                        "role": "user",
                        "content": "Your previous response was empty. Please provide your concise final answer now based on the tool outputs above.",
                    })
                    continue

                if raw_text:
                    answer = resp["text"]
                else:
                    answer = (
                        f"(empty response from {resp.get('model', model)} [{resp.get('provider', provider)}] "
                        f"after {call_elapsed}s · prompt_tokens={step_pt}, completion_tokens={step_ct}. "
                        f"The model may have exhausted max_tokens during hidden reasoning or hit a gateway/safety filter — try retrying or switching model.)"
                    )
                if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
                    record_ai_token_usage(
                        turn_prompt_tokens,
                        turn_completion_tokens,
                        model=resp.get("model", model),
                        provider=resp.get("provider", provider),
                        cached_tokens=turn_cached_tokens,
                        cache_write_tokens=turn_cache_write_tokens,
                    )
                # Stream answer progressively in smooth chunks so UI renders incrementally
                chunk_size = 64
                for pos in range(0, len(answer), chunk_size):
                    yield {"type": "delta", "text": answer[pos:pos + chunk_size]}
                used_model = resp.get("model", model)
                turn_cost = _estimate_cost_usd(
                    turn_prompt_tokens,
                    turn_completion_tokens,
                    model=used_model,
                    cached_tokens=turn_cached_tokens,
                    cache_write_tokens=turn_cache_write_tokens,
                )
                cache_hit_pct = round(100.0 * turn_cached_tokens / turn_prompt_tokens) if turn_prompt_tokens > 0 else 0
                yield {
                    "type": "done",
                    "ok": True,
                    "answer": answer,
                    "trace": trace,
                    "pending_approvals": pending_approvals,
                    "model": used_model,
                    "provider": resp.get("provider", provider),
                    "usage": {
                        "prompt_tokens": turn_prompt_tokens,
                        "last_prompt_tokens": last_prompt_tokens,
                        "cached_tokens": turn_cached_tokens,
                        "cache_write_tokens": turn_cache_write_tokens,
                        "cache_hit_pct": cache_hit_pct,
                        "completion_tokens": turn_completion_tokens,
                        "total_tokens": turn_prompt_tokens + turn_completion_tokens,
                        "context_window": _get_model_context_window(used_model),
                        "cost_usd": turn_cost,
                    },
                }
                return

            # If LLM included intermediate reasoning text alongside tool calls, stream it
            if resp.get("text") and str(resp["text"]).strip():
                yield {"type": "thought", "text": str(resp["text"]).strip()}

            messages.append(resp["raw_assistant_message"])
            for tc in resp["tool_calls"]:
                tool_name = tc["name"]
                args, parse_err = _parse_tool_call_args(tc.get("arguments"), tool_name)

                yield {
                    "type": "tool_start",
                    "step": step_idx,
                    "max_iter": max_iter,
                    "tool": tool_name,
                    "args": args,
                }

                session = get_ai_agent_session()
                approval_item = None

                if parse_err:
                    malformed_json_hits += 1
                    result = parse_err
                    if malformed_json_hits >= 2:
                        abort_stop_msg = (
                            f"⚠️ Stopped: `{tool_name}` failed {malformed_json_hits} times with malformed/truncated JSON arguments "
                            "(likely exceeded `max_tokens` while generating large content). "
                            "Ask the agent to write shorter sections or increase `max_tokens` in AI Config."
                        )
                else:
                    call_key = canonical_tool_key(tool_name, args)
                    call_count = seen_calls.get(call_key, 0) + 1
                    seen_calls[call_key] = call_count

                    if loop_breaker and call_count >= 2:
                        loop_breaker_hits += 1
                        result = (
                            f"[LOOP BREAKER SHIELD: You have executed '{tool_name}' with the exact same arguments "
                            f"{call_count} times in this turn. To protect token limits and prevent infinite loops, "
                            f"do not repeat this tool call. Please synthesize your final response now.]"
                        )
                        if loop_breaker_hits >= 2:
                            abort_stop_msg = (
                                f"⚠️ Stopped: AI Agent repeated the same blocked `{tool_name}` call without changing arguments. "
                                "Please retry with clearer instructions or split the task into smaller steps."
                            )
                    elif not auto_confirm and tool_name in ("write_file", "edit_file"):
                        try:
                            result, approval_item = _stage_pending_write(tool_name, args)
                            if approval_item is not None:
                                pending_approvals.append(approval_item)
                        except Exception as exc:
                            result = f"[ERROR staging {tool_name}] {exc}"
                    else:
                        cached_res = session.get_cached_tool_result(tool_name, args)
                        if cached_res is not None:
                            result = f"[SESSION CACHE HIT — already retrieved earlier in this session]\n{cached_res}"
                        else:
                            fn = TOOL_EXECUTORS.get(tool_name)
                            if fn:
                                if tool_name == "run_tel":
                                    import queue as _q
                                    log_q: "_q.Queue[str]" = _q.Queue()
                                    ctx_snapshot = dict(getattr(_CHAT_CTX, "__dict__", {}))
                                    holder = {"result": ""}

                                    def _run_streaming_tool() -> None:
                                        try:
                                            for k, v in ctx_snapshot.items():
                                                setattr(_CHAT_CTX, k, v)
                                            _CHAT_CTX.tool_log_cb = lambda chunk: log_q.put(str(chunk))
                                            holder["result"] = fn(args)
                                        except Exception as exc:
                                            holder["result"] = f"[ERROR executing {tool_name}] {exc}"
                                        finally:
                                            _CHAT_CTX.tool_log_cb = None

                                    from .ai_executors import get_run_tel_pool
                                    fut_worker = get_run_tel_pool().submit(_run_streaming_tool)
                                    while not fut_worker.done() or not log_q.empty():
                                        batch_parts = []
                                        try:
                                            first = log_q.get(timeout=0.2)
                                            batch_parts.append(first)
                                            while len(batch_parts) < 40:
                                                try:
                                                    batch_parts.append(log_q.get_nowait())
                                                except _q.Empty:
                                                    break
                                        except _q.Empty:
                                            pass
                                        if batch_parts:
                                            yield {
                                                "type": "tool_log",
                                                "step": step_idx,
                                                "tool": tool_name,
                                                "chunk": "".join(batch_parts),
                                            }
                                    try:
                                        fut_worker.result(timeout=1.0)
                                    except Exception:
                                        pass
                                    result = holder["result"]
                                    session.invalidate_fs_cache()
                                else:
                                    try:
                                        result = fn(args)
                                        if tool_name in MUTATING_TOOLS:
                                            session.invalidate_fs_cache()
                                        else:
                                            session.put_tool_result(tool_name, args, result)
                                    except Exception as exc:
                                        result = f"[ERROR executing {tool_name}] {exc}"
                            else:
                                result = f"[ERROR] unknown tool: {tool_name}"

                if len(result) > max_output:
                    result = result[:max_output] + f"\n... [Truncated at {max_output} chars to protect token budget]"

                trace_entry = {
                    "tool": tool_name,
                    "args": args,
                    "output": result[:2000],
                }
                trace.append(trace_entry)
                yield {
                    "type": "tool_done",
                    "step": step_idx,
                    "tool": tool_name,
                    "args": args,
                    "output": result[:2000],
                    "approval": approval_item,
                }

                if isinstance(result, str) and result.startswith("[ERROR"):
                    _notify_telegram_async(
                        f"Tool Error: {tool_name}",
                        f"Model: {model}\nTool: {tool_name}\nOutput: {result[:1200]}",
                        category="tool_error",
                    )
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": result,
                })
            if abort_stop_msg:
                if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
                    record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
                yield {"type": "delta", "text": abort_stop_msg}
                yield {
                    "type": "done",
                    "ok": True,
                    "answer": abort_stop_msg,
                    "trace": trace,
                    "pending_approvals": pending_approvals,
                    "model": model,
                    "provider": provider,
                    "usage": {
                        "prompt_tokens": turn_prompt_tokens,
                        "completion_tokens": turn_completion_tokens,
                        "total_tokens": turn_prompt_tokens + turn_completion_tokens,
                    },
                }
                return

        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
        _notify_telegram_async(
            f"Guardrail Stop ({max_iter} turns)",
            f"Model: {model}\nUser prompt: {user_msg[:400]}",
            category="guardrail_stop",
        )
        stop_msg = (
            f"⏹ Đã dừng sau {max_iter} bước agent (Guardrail Limit: Max {max_iter} iterations). "
            "Agent đã thực hiện các bước ở trên để tránh đốt token."
        )
        yield {"type": "delta", "text": stop_msg}
        yield {
            "type": "done",
            "ok": True,
            "answer": stop_msg,
            "trace": trace,
            "pending_approvals": pending_approvals,
            "model": model,
            "provider": provider,
            "usage": {
                "prompt_tokens": turn_prompt_tokens,
                "completion_tokens": turn_completion_tokens,
                "total_tokens": turn_prompt_tokens + turn_completion_tokens,
            },
        }
    except RuntimeError as exc:
        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
        _notify_telegram_async(
            "Agent Runtime Error",
            f"Provider: {provider} | Model: {model}\nError: {exc}\nPrompt: {user_msg[:400]}",
            category="agent_error",
        )
        yield {"type": "error", "error": str(exc), "trace": trace}
    except Exception as exc:  # pragma: no cover
        if turn_prompt_tokens > 0 or turn_completion_tokens > 0:
            record_ai_token_usage(turn_prompt_tokens, turn_completion_tokens, model=model, provider=provider)
        _notify_telegram_async(
            "Agent Unexpected Error",
            f"Provider: {provider} | Model: {model}\nError: {exc}\nPrompt: {user_msg[:400]}",
            category="agent_error",
        )
        yield {"type": "error", "error": f"Agent error: {exc}", "trace": trace}
    finally:
        _CHAT_CTX.project = ""
        _CHAT_CTX.aosp_version = ""
        _CHAT_CTX.docs_dir = ""
        _CHAT_CTX.target_dir = ""
        _CHAT_CTX.session_id = ""
        _CHAT_CTX.vdb_session_state = None


@ai_bp.post("/api/ai/session/new")
def api_ai_session_new():
    """Start a fresh AI Agent session (clears RAM tool cache + VectorDB query cache + writes clean session file)."""
    summary = get_ai_agent_session().start_new_session()
    try:
        from .agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception:
        pass
    return jsonify({"ok": True, "session": summary})


@ai_bp.post("/api/ai/compact")
def api_ai_compact():
    """Compact older turns of the current AI Agent session into a concise summary to free context window."""
    data = request.get_json(silent=True) or {}
    history = data.get("history")
    if not isinstance(history, list) or len(history) < 3:
        return jsonify({
            "ok": True,
            "compacted": False,
            "message": "Session còn ngắn (< 3 lượt), chưa cần compact.",
            "history": history if isinstance(history, list) else [],
        })

    def _est_tokens(msgs: list) -> int:
        total_chars = sum(len(str(m.get("content") or "")) for m in msgs if isinstance(m, dict))
        return max(1, total_chars // 4)

    before_tokens = _est_tokens(history)
    keep_recent = 2
    older = history[:-keep_recent]
    recent = history[-keep_recent:]

    transcript_lines = []
    for m in older:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").upper()
        content = str(m.get("content") or "").strip()
        if len(content) > 2200:
            content = content[:2200] + "\n...[truncated]..."
        transcript_lines.append(f"[{role}]: {content}")
    transcript = "\n\n".join(transcript_lines)
    if len(transcript) > 28000:
        transcript = transcript[-28000:]

    summary_text = ""
    try:
        provider, model, base_url, _, _, _ = _ai_settings()
        compact_msgs = [
            {
                "role": "system",
                "content": (
                    "You are a technical session compactor for an AOSP/Android engineering assistant. "
                    "Summarize the earlier conversation turns concisely in Vietnamese/English so the assistant "
                    "retains all critical context: user goal, files/paths/classes discussed, decisions made, "
                    "errors fixed, and pending next steps. Keep it under 350 words using bullet points."
                ),
            },
            {"role": "user", "content": f"Compact this earlier session history:\n\n{transcript}"},
        ]
        resp = _call_llm(compact_msgs, provider, model, base_url)
        summary_text = str(resp.get("text") or "").strip()
    except Exception:
        summary_text = ""

    if not summary_text:
        # Fast deterministic fallback if LLM is offline/unavailable
        bullets = []
        for m in older[-8:]:
            role = "User" if m.get("role") == "user" else "AI"
            snippet = str(m.get("content") or "").strip().replace("\n", " ")[:200]
            if snippet:
                bullets.append(f"- **{role}**: {snippet}")
        summary_text = "Tóm tắt nhanh các lượt trao đổi trước:\n" + "\n".join(bullets)

    compacted_history = [
        {
            "role": "assistant",
            "content": f"[SESSION_COMPACT_SUMMARY]\n{summary_text}",
        },
        *recent,
    ]
    after_tokens = _est_tokens(compacted_history)
    return jsonify({
        "ok": True,
        "compacted": True,
        "summary": summary_text,
        "history": compacted_history,
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "saved_tokens": max(0, before_tokens - after_tokens),
    })


@ai_bp.post("/api/ai/chat/stream")
def api_ai_chat_stream():
    """Stream AI Agent steps, tool calls, and answer chunks over Server-Sent Events (SSE)."""
    data = request.get_json(silent=True) or {}
    user_msg = str(data.get("message", "")).strip()
    if not user_msg:
        return jsonify({"ok": False, "error": "Missing 'message'."}), 400

    def _sse_gen():
        for evt in _iter_ai_chat_stream_events(data):
            yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return Response(
        stream_with_context(_sse_gen()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@ai_bp.get("/api/ai/guardrails")
def api_ai_guardrails_get():
    """Get current token guardrails configuration."""
    return jsonify({"ok": True, "guardrails": get_ai_guardrails()})


@ai_bp.get("/api/ai/notify")
def api_ai_notify_get():
    """Get Telegram notification configuration (bot token masked)."""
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
    limit = max(1, min(int(request.args.get("limit", 10) or 10), 30))
    ok, msgs, err, _ = fetch_telegram_messages(limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "messages": msgs, "count": len(msgs)})


@ai_bp.post("/api/ai/notify/get-chat-id")
def api_ai_notify_get_chat_id():
    """Call Telegram getUpdates using submitted or saved Bot Token to detect Chat ID(s) and return raw JSON."""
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
    return jsonify({"ok": True, "email": get_ai_email_public_config()})


@ai_bp.post("/api/ai/email")
def api_ai_email_post():
    """Save Email integration config into config/overlay/ai_agent/ai_email.json."""
    data = request.get_json(silent=True) or {}
    try:
        save_ai_email_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save email config: {exc}"}), 500
    return jsonify({"ok": True, "email": get_ai_email_public_config()})


@ai_bp.post("/api/ai/email/test")
def api_ai_email_test():
    """Test Gmail IMAP connection (and optionally send a test email to self)."""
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
    return jsonify({"ok": True, "teams": get_ai_teams_public_config()})


@ai_bp.post("/api/ai/teams")
def api_ai_teams_post():
    """Save Microsoft Teams integration config into config/overlay/ai_agent/ai_teams.json."""
    data = request.get_json(silent=True) or {}
    try:
        save_ai_teams_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save MS Teams config: {exc}"}), 500
    return jsonify({"ok": True, "teams": get_ai_teams_public_config()})


@ai_bp.post("/api/ai/teams/test")
def api_ai_teams_test():
    """Test MS Teams Webhook push or Graph API connection."""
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
    limit = max(1, min(int(request.args.get("limit", 12) or 12), 30))
    ok, chats, err = fetch_teams_chats(limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "chats": chats, "count": len(chats)})


@ai_bp.get("/api/ai/calendar/events")
def api_ai_calendar_events():
    """Fetch upcoming Teams/Outlook Calendar meetings for the Tasks tab widget."""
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

@ai_bp.get("/api/ai/chroma/status")
def api_ai_chroma_status():
    """Return aggregated status across all sharded VectorDB databases."""
    try:
        from .db import get_vector_db
        vdb = get_vector_db()
        return jsonify(vdb.status(collection_name=CHROMA_COLLECTION_NAME))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


# ------------------------------------------------------------------------------
# Model Context Protocol (MCP) Skills & Knowledge Endpoints (Java_Android)
# ------------------------------------------------------------------------------

@ai_bp.get("/api/ai/mcp/config")
def api_ai_mcp_config_get():
    """Return MCP skill configuration and local status.

    Pass `?lite=1` during initial page bootstrap to skip recursive directory scanning
    (`scan_skills`), returning config/projects/versions/sources in <5ms even over HGFS.
    """
    from .telua_mcp_skill import (
        get_mcp_skill_config, scan_skills, get_all_configured_sources,
        serialize_mcp_source, get_vectordb_disk_usage, get_cached_skill_counts_by_source,
        DEFAULT_AOSP_VERSIONS, DEFAULT_PROJECTS, SKILL_VALID_EXTS, SKILL_CODE_EXTS, SKILL_IGNORE_DIRS,
    )
    cfg = get_mcp_skill_config()
    lite = str(request.args.get("lite") or "").strip().lower() in ("1", "true", "yes")
    skills = [] if lite else scan_skills(with_meta=False)  # cached listing; no file reads
    categories = sorted(set(s["category"] for s in skills)) if skills else []
    sources = get_all_configured_sources()
    if lite:
        by_src = get_cached_skill_counts_by_source()
        skills_count = sum(by_src.values()) or int(cfg.get("indexed_count") or 0)
    else:
        by_src = {}
        for s in skills:
            by_src[s["source_id"]] = by_src.get(s["source_id"], 0) + 1
        skills_count = len(skills)
    db_usage = get_vectordb_disk_usage(refresh=False, allow_scan=not lite)
    return jsonify({
        "ok": True,
        "config": cfg,
        "skills_count": skills_count,
        "categories": categories,
        "aosp_versions": cfg.get("aosp_versions") or [dict(v) for v in DEFAULT_AOSP_VERSIONS],
        "projects": cfg.get("projects") or [dict(p) for p in DEFAULT_PROJECTS],
        "supported_exts": sorted(SKILL_VALID_EXTS),
        "code_exts": sorted(SKILL_CODE_EXTS & SKILL_VALID_EXTS),
        "ignored_dirs": sorted(SKILL_IGNORE_DIRS),
        "db_usage": db_usage,
        "sources": [serialize_mcp_source(s, by_src, disk_usage=db_usage) for s in sources],
    })


@ai_bp.post("/api/ai/mcp/config")
def api_ai_mcp_config_post():
    """Save updated MCP skill configuration."""
    from .telua_mcp_skill import save_mcp_skill_config, invalidate_skill_scan_cache
    data = request.get_json(silent=True) or {}
    updated = save_mcp_skill_config(data)
    invalidate_skill_scan_cache()
    return jsonify({"ok": True, "config": updated})


@ai_bp.get("/api/ai/mcp/sources")
def api_ai_mcp_sources_list():
    """List all configured Knowledge Sources directly from backend storage."""
    from .telua_mcp_skill import (
        get_all_configured_sources, scan_skills, serialize_mcp_source,
        get_vectordb_disk_usage, get_cached_skill_counts_by_source,
    )
    lite = str(request.args.get("lite") or "").strip().lower() in ("1", "true", "yes")
    refresh_usage = str(request.args.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    if lite:
        by_src = get_cached_skill_counts_by_source()
    else:
        skills = scan_skills(with_meta=False)
        by_src = {}
        for s in skills:
            by_src[s["source_id"]] = by_src.get(s["source_id"], 0) + 1
    db_usage = get_vectordb_disk_usage(refresh=refresh_usage, allow_scan=(refresh_usage or not lite))
    sources = [serialize_mcp_source(s, by_src, disk_usage=db_usage) for s in get_all_configured_sources()]
    return jsonify({"ok": True, "sources": sources, "count": len(sources), "db_usage": db_usage})


@ai_bp.post("/api/ai/mcp/sources")
def api_ai_mcp_sources_add():
    """Add a single Configured Knowledge Source on the backend."""
    from .telua_mcp_skill import add_mcp_source
    data = request.get_json(silent=True) or {}
    created, sources, err = add_mcp_source(data)
    if err or not created:
        return jsonify({"ok": False, "error": err or "Failed to add source."}), 400
    return jsonify({"ok": True, "source": created, "sources": sources})


@ai_bp.route("/api/ai/mcp/sources/<source_id>", methods=["PUT", "PATCH"])
def api_ai_mcp_sources_update(source_id: str):
    """Edit / update a single Configured Knowledge Source by ID on the backend."""
    from .telua_mcp_skill import update_mcp_source
    data = request.get_json(silent=True) or {}
    updated, sources, err = update_mcp_source(source_id, data)
    if err or not updated:
        status = 404 if "not found" in str(err).lower() else 400
        return jsonify({"ok": False, "error": err or "Failed to update source."}), status
    return jsonify({"ok": True, "source": updated, "sources": sources})


@ai_bp.delete("/api/ai/mcp/sources/<source_id>")
def api_ai_mcp_sources_delete(source_id: str):
    """Delete a single Configured Knowledge Source by ID on the backend (and clean VectorDB chunks)."""
    from .telua_mcp_skill import delete_mcp_source
    removed, sources, err = delete_mcp_source(source_id)
    if err or not removed:
        status = 404 if "not found" in str(err).lower() else 400
        return jsonify({"ok": False, "error": err or "Failed to delete source."}), status
    return jsonify({"ok": True, "deleted": removed, "sources": sources})


@ai_bp.post("/api/ai/mcp/sources/prune-db")
def api_ai_mcp_sources_prune_db():
    """Delete renamed or unused VectorDB & BM25s shard folders that no longer match any configured source."""
    from .telua_mcp_skill import drain_sync_on_shutdown, prune_unused_vectordb_shards

    drain = drain_sync_on_shutdown(timeout_s=5.0)
    if drain.get("was_running") and not drain.get("drained"):
        return jsonify({"ok": False, "error": "A VectorDB sync is currently running. Cancel it first and retry."}), 409

    res = prune_unused_vectordb_shards()
    dropped = res.get("dropped_shards", [])
    purged = res.get("purged_hashes", 0)
    msg = (
        f"Removed {len(dropped)} unused shard(s) ({', '.join(dropped)}) and {purged} orphan hash entry(ies)."
        if dropped or purged
        else "All VectorDB & BM25s shards are already in sync with configured sources (nothing unused)."
    )
    return jsonify({"ok": True, "message": msg, **res})


@ai_bp.post("/api/ai/mcp/sources/<source_key>/reindex")
def api_ai_mcp_sources_reindex(source_key: str):
    """Purge & regenerate VectorDB shards for ONE configured Knowledge Source."""
    from .telua_mcp_skill import reindex_mcp_source
    res, code = reindex_mcp_source(source_key)
    return jsonify(res), code


@ai_bp.get("/api/ai/mcp/sources/<source_key>/folders")
def api_ai_mcp_sources_folders(source_key: str):
    """List balanced subfolders of a configured Knowledge Source for the GUI Folders drawer."""
    from .telua_mcp_skill import list_source_subfolders
    raw_t = request.args.get("target_mb")
    target_mb = int(raw_t) if (raw_t is not None and str(raw_t).lstrip("-").isdigit()) else None
    res, code = list_source_subfolders(source_key, target_mb=target_mb)
    return jsonify(res), code


@ai_bp.post("/api/ai/mcp/sources/scan-subfolders")
def api_ai_mcp_sources_scan_subfolders():
    """Scan a large local folder (e.g. 100-200 GB AOSP tree) into recommended subfolder candidates."""
    from .telua_mcp_skill import discover_aosp_subfolders, get_mcp_skill_config
    data = request.get_json(silent=True) or {}
    default_mb = int(get_mcp_skill_config().get("sync_auto_split_mb", 30) or 0)
    raw_mb = data.get("max_size_mb")
    eff_mb = default_mb if raw_mb is None else int(raw_mb)
    res, err = discover_aosp_subfolders(
        root_path=str(data.get("root_path") or ""),
        base_project=str(data.get("project") or "aosp_aaos"),
        base_version=str(data.get("aosp_version") or ""),
        max_size_mb=eff_mb,
        max_depth=int(data.get("max_depth") or 3),
    )
    if err or not res:
        return jsonify({"ok": False, "error": err or "Failed to scan subfolders."}), 400
    return jsonify({"ok": True, **res})


@ai_bp.post("/api/ai/mcp/sources/bulk-add")
def api_ai_mcp_sources_bulk_add():
    """Add multiple subfolder Knowledge Sources at once (skipping duplicates) on the backend."""
    from .telua_mcp_skill import add_mcp_source, get_all_configured_sources, serialize_mcp_source, get_vectordb_disk_usage
    data = request.get_json(silent=True) or {}
    items = data.get("sources")
    if not isinstance(items, list) or not items:
        return jsonify({"ok": False, "error": "Provide a non-empty 'sources' list."}), 400

    added = []
    skipped = []
    for item in items:
        if not isinstance(item, dict):
            continue
        created, _all, err = add_mcp_source(item)
        if created and not err:
            added.append(created)
        else:
            skipped.append({"name": item.get("name") or item.get("local_path"), "reason": err or "skipped"})

    db_usage = get_vectordb_disk_usage(refresh=False, allow_scan=not lite)
    sources = [serialize_mcp_source(s, disk_usage=db_usage) for s in get_all_configured_sources()]
    return jsonify({
        "ok": True,
        "added_count": len(added),
        "skipped_count": len(skipped),
        "added": added,
        "skipped": skipped,
        "sources": sources,
        "db_usage": db_usage,
    })


@ai_bp.get("/api/ai/mcp/github-token")
def api_ai_mcp_github_token_get():
    """Get GitHub PAT status (masked) for private repository cloning/pulling."""
    from .telua_mcp_skill import get_github_token_public_status
    return jsonify({"ok": True, "github": get_github_token_public_status()})


@ai_bp.post("/api/ai/mcp/github-token")
def api_ai_mcp_github_token_post():
    """Save or clear GitHub PAT in git-ignored config/overlay/github_token.json."""
    from .telua_mcp_skill import save_github_token
    data = request.get_json(silent=True) or {}
    clear = bool(data.get("clear", False))
    token = str(data.get("token") or "").strip()
    try:
        st = save_github_token(token=token, clear=clear)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save GitHub token: {exc}"}), 500
    return jsonify({"ok": True, "github": st})


@ai_bp.post("/api/ai/mcp/github-token/test")
def api_ai_mcp_github_token_test():
    """Verify GitHub PAT against https://api.github.com/user."""
    from .telua_mcp_skill import test_github_token
    data = request.get_json(silent=True) or {}
    token = str(data.get("token") or "").strip() or None
    ok, info = test_github_token(token=token)
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.post("/api/ai/mcp/source/git-sync")
def api_ai_mcp_source_git_sync():
    """Clone or pull a Knowledge source Git repo (supports Public & Private GitHub repos)."""
    from .telua_mcp_skill import sync_git_source, get_all_configured_sources
    data = request.get_json(silent=True) or {}
    ok, msg, meta = sync_git_source(
        source_id=str(data.get("source_id") or "").strip(),
        repo_url=str(data.get("repo_url") or "").strip(),
        local_path=str(data.get("local_path") or "").strip(),
        branch=str(data.get("branch") or "").strip(),
    )
    if not ok:
        return jsonify({"ok": False, "error": msg, "meta": meta}), 400
    return jsonify({"ok": True, "message": msg, "meta": meta, "sources": get_all_configured_sources()})


@ai_bp.get("/api/ai/gerrit")
def api_ai_gerrit_get():
    """Get Gerrit HTTPS integration config (HTTP password masked)."""
    from .ai_gerrit import get_ai_gerrit_public_config
    return jsonify({"ok": True, "gerrit": get_ai_gerrit_public_config()})


@ai_bp.post("/api/ai/gerrit")
def api_ai_gerrit_post():
    """Save Gerrit HTTPS integration config into config/overlay/ai_agent/ai_gerrit.json."""
    from .ai_gerrit import save_ai_gerrit_config, get_ai_gerrit_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_gerrit_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save Gerrit config: {exc}"}), 500
    return jsonify({"ok": True, "gerrit": get_ai_gerrit_public_config()})


@ai_bp.post("/api/ai/gerrit/test")
def api_ai_gerrit_test():
    """Verify Gerrit HTTPS credentials via GET /a/accounts/self."""
    from .ai_gerrit import test_gerrit_connection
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
    from .ai_gerrit import fetch_gerrit_changes
    query = str(request.args.get("q") or "status:open owner:self").strip()
    limit = max(1, min(int(request.args.get("limit", 12) or 12), 30))
    ok, changes, err = fetch_gerrit_changes(query=query, limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "changes": changes, "count": len(changes)})


@ai_bp.get("/api/ai/rtc")
def api_ai_rtc_get():
    """Get IBM RTC (EWM) OSLC integration config (secret masked)."""
    from .ai_rtc import get_ai_rtc_public_config
    return jsonify({"ok": True, "rtc": get_ai_rtc_public_config()})


@ai_bp.post("/api/ai/rtc")
def api_ai_rtc_post():
    """Save IBM RTC config into config/overlay/ai_agent/ai_rtc.json."""
    from .ai_rtc import save_ai_rtc_config, get_ai_rtc_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_rtc_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save IBM RTC config: {exc}"}), 500
    return jsonify({"ok": True, "rtc": get_ai_rtc_public_config()})


@ai_bp.post("/api/ai/rtc/test")
def api_ai_rtc_test():
    """Verify IBM RTC connectivity & credentials via OSLC catalog."""
    from .ai_rtc import test_rtc_connection
    data = request.get_json(silent=True) or {}
    ok, info, err = test_rtc_connection(override=data if data else None)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "info": info})


@ai_bp.post("/api/ai/rtc/preview")
def api_ai_rtc_preview():
    """Preview IBM RTC Work Items matching a query."""
    from .ai_rtc import fetch_rtc_work_items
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
    from .ai_rtc import fetch_rtc_work_item_comments
    limit = max(1, min(int(request.args.get("limit") or 25), 100))
    ok, comments, err = fetch_rtc_work_item_comments(work_item_id, limit=limit)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "comments": comments, "count": len(comments)})


@ai_bp.post("/api/ai/rtc/comments/<work_item_id>")
def api_ai_rtc_comments_post(work_item_id):
    """Post a comment to an IBM RTC Work Item (requires allow_comment=true in config)."""
    from .ai_rtc import post_rtc_work_item_comment
    data = request.get_json(silent=True) or {}
    text = str(data.get("comment") or data.get("text") or "").strip()
    ok, res, err = post_rtc_work_item_comment(work_item_id, text)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "comment": res})


@ai_bp.post("/api/ai/inline-complete")
def api_ai_inline_complete():
    """Fast single-turn AI inline code completion for Visual Code (Alt+\\)."""
    from .llm_providers import complete_inline_code
    data = request.get_json(silent=True) or {}
    path = str(data.get("path") or "").strip()
    lang = str(data.get("lang") or "").strip()
    prefix = str(data.get("prefix") or "")
    suffix = str(data.get("suffix") or "")
    if not prefix.strip() and not suffix.strip():
        return jsonify({"ok": False, "error": "Empty editor context."}), 400
    ok, info, err = complete_inline_code(path=path, lang=lang, prefix=prefix, suffix=suffix, timeout=20)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, **info})


@ai_bp.post("/api/ai/rename-suggest")
def api_ai_rename_suggest():
    """Suggest clean, idiomatic rename candidates for a class/method/member symbol."""
    import re
    from .llm_providers import suggest_symbol_renames
    data = request.get_json(silent=True) or {}
    symbol = str(data.get("symbol") or "").strip()
    if not symbol or not re.match(r"^[A-Za-z_]\w*$", symbol):
        return jsonify({"ok": False, "error": "Invalid symbol."}), 400
    path = str(data.get("path") or "").strip()
    lang = str(data.get("lang") or "").strip()
    snippet = str(data.get("snippet") or "")
    ok, info, err = suggest_symbol_renames(path=path, lang=lang, symbol=symbol, snippet=snippet, timeout=15)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, **info})


@ai_bp.get("/api/ai/trello")
def api_ai_trello_get():
    """Get Trello integration config (API Key & Token masked)."""
    from .ai_trello import get_ai_trello_public_config
    return jsonify({"ok": True, "trello": get_ai_trello_public_config()})


@ai_bp.post("/api/ai/trello")
def api_ai_trello_post():
    """Save Trello config into config/overlay/ai_agent/ai_trello.json."""
    from .ai_trello import save_ai_trello_config, get_ai_trello_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_trello_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save Trello config: {exc}"}), 500
    return jsonify({"ok": True, "trello": get_ai_trello_public_config()})


@ai_bp.post("/api/ai/trello/test")
def api_ai_trello_test():
    """Verify Trello credentials and return open boards."""
    from .ai_trello import test_trello_connection
    data = request.get_json(silent=True) or {}
    ok, info, err = test_trello_connection(override=data if data else None)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "info": info})


@ai_bp.post("/api/ai/trello/preview")
def api_ai_trello_preview():
    """Preview open Trello cards from the configured Board or List."""
    from .ai_trello import fetch_trello_cards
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
    from .ai_confluence import get_ai_confluence_public_config
    return jsonify({"ok": True, "confluence": get_ai_confluence_public_config()})


@ai_bp.post("/api/ai/confluence")
def api_ai_confluence_post():
    """Save Confluence integration config into config/overlay/ai_agent/ai_confluence.json."""
    from .ai_confluence import save_ai_confluence_config, get_ai_confluence_public_config
    data = request.get_json(silent=True) or {}
    try:
        save_ai_confluence_config(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save Confluence config: {exc}"}), 500
    return jsonify({"ok": True, "confluence": get_ai_confluence_public_config()})


@ai_bp.post("/api/ai/confluence/test")
def api_ai_confluence_test():
    """Verify Confluence PAT via GET /rest/api/currentuser."""
    from .ai_confluence import test_confluence_connection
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
    from .ai_confluence import search_confluence_pages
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
    from .ai_confluence import sync_confluence_cache
    res = sync_confluence_cache()
    if not res.get("ok") and not res.get("fetched"):
        return jsonify({"ok": False, "error": res.get("error") or "Confluence sync failed."}), 400
    return jsonify(res)


@ai_bp.post("/api/ai/confluence/cache/clear")
def api_ai_confluence_cache_clear():
    """Clear local Confluence markdown cache files."""
    from .ai_confluence import clear_confluence_cache
    return jsonify(clear_confluence_cache())


@ai_bp.get("/api/ai/vectordb")
def api_ai_vectordb_get():
    """Get active VectorDB backend config (chroma default, weaviate optional)."""
    from .db import get_vector_db_public_config
    return jsonify({"ok": True, "vectordb": get_vector_db_public_config()})


@ai_bp.post("/api/ai/vectordb/test")
def api_ai_vectordb_test():
    """Verify connection to ChromaDB or Weaviate without switching backend."""
    from .db import test_vector_db_connection
    data = request.get_json(silent=True) or {}
    backend = str(data.get("backend") or "weaviate").strip().lower()
    url = str(data.get("url") or "").strip() or None
    api_key = str(data.get("api_key") or "").strip() or None
    storage_dir = data.get("storage_dir") if "storage_dir" in data else None
    ok, info = test_vector_db_connection(
        backend=backend,
        url=url,
        api_key=api_key,
        storage_dir=storage_dir,
    )
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.post("/api/ai/vectordb")
def api_ai_vectordb_post():
    """Save and switch active VectorDB backend (enforces Weaviate connection check before switching)."""
    from .db import save_vector_db_config
    data = request.get_json(silent=True) or {}
    ok, pub_cfg, msg = save_vector_db_config(data, verify_weaviate=True)
    if not ok:
        return jsonify({"ok": False, "error": msg, "vectordb": pub_cfg}), 400
    return jsonify({"ok": True, "message": msg, "vectordb": pub_cfg})


@ai_bp.post("/api/ai/vectordb/embedding/test")
def api_ai_vectordb_embedding_test():
    """Test active or candidate embedding model (all-MiniLM-L6-v2, bge-m3, or gemini-embedding-2)."""
    from .db import get_vector_db_config
    from .db.embeddings import test_embedding_model
    data = request.get_json(silent=True) or {}
    saved_emb = get_vector_db_config().get("embedding") or {}
    g_key = str(data.get("gemini_api_key") or "").strip() or str(saved_emb.get("gemini_api_key") or "").strip()
    ok, info = test_embedding_model(
        model=str(data.get("model") or "all-MiniLM-L6-v2").strip(),
        bge_runtime=str(data.get("bge_runtime") or "local_onnx").strip(),
        ollama_url=str(data.get("ollama_url") or "http://localhost:11434").strip(),
        gemini_api_key=g_key,
        gemini_model_id=str(data.get("gemini_model_id") or saved_emb.get("gemini_model_id") or "gemini-embedding-2").strip(),
        gemini_dims=int(data.get("gemini_dims") or saved_emb.get("gemini_dims") or 1536),
    )
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.post("/api/ai/vectordb/embedding")
def api_ai_vectordb_embedding_post():
    """Save embedding model config; wipes existing VectorDB shards when switching models (requires confirm_wipe)."""
    from .db import save_embedding_model_config
    data = request.get_json(silent=True) or {}
    confirm_wipe = bool(data.get("confirm_wipe", False))
    ok, pub_cfg, msg, needs_confirm = save_embedding_model_config(data, confirm_wipe=confirm_wipe)
    if not ok:
        status = 409 if needs_confirm else 400
        return jsonify({"ok": False, "error": msg, "needs_confirm": needs_confirm, "vectordb": pub_cfg}), status
    return jsonify({"ok": True, "message": msg, "vectordb": pub_cfg})


@ai_bp.post("/api/ai/vectordb/wipe")
def api_ai_vectordb_wipe():
    """Permanently delete all local VectorDB shards, BM25 sidecars, and incremental sync hash caches.

    Requires explicit `confirm: true`. Gracefully drains any running sync before wiping.
    """
    from .db import wipe_vector_db_data
    from .telua_mcp_skill import drain_sync_on_shutdown, invalidate_skill_scan_cache, get_vectordb_disk_usage

    data = request.get_json(silent=True) or {}
    if not bool(data.get("confirm", False)):
        return jsonify({"ok": False, "error": "Explicit confirmation ('confirm': true) is required to delete all VectorDB data."}), 400

    drain = drain_sync_on_shutdown(timeout_s=5.0)
    if drain.get("was_running") and not drain.get("drained"):
        return jsonify({"ok": False, "error": "A VectorDB sync is still running and could not be stopped in time. Cancel it first and retry."}), 409

    res = wipe_vector_db_data()
    invalidate_skill_scan_cache()
    try:
        get_vectordb_disk_usage(refresh=True)
    except Exception:
        pass
    n_shards = res.get("deleted_shards", 0)
    n_hashes = res.get("deleted_hashes", 0)
    return jsonify({
        "ok": True,
        "deleted_shards": n_shards,
        "deleted_hashes": n_hashes,
        "message": f"Deleted {n_shards} VectorDB shard(s) and {n_hashes} hash cache file(s). Run Sync to re-index.",
    })


@ai_bp.post("/api/ai/mcp/config/import")
def api_ai_mcp_config_import():
    """Import knowledge sources from an uploaded JSON file (export format).

    Accepts multipart 'file' upload or a JSON body. The JSON may be:
      - {"sources": [...]} (export format), or
      - a bare list of source objects.
    Imported entries are merged by id (existing sources with the same id are
    updated, new ones appended); nothing is deleted.
    """
    from .telua_mcp_skill import (
        save_mcp_skill_config,
        invalidate_skill_scan_cache,
        get_all_configured_sources,
    )

    if "file" in request.files:
        raw = request.files["file"].read()
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            return jsonify({"ok": False, "error": f"Invalid JSON file: {exc}"}), 400
    else:
        data = request.get_json(silent=True)
    if isinstance(data, list):
        data = {"sources": data}
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list) or not data["sources"]:
        return jsonify({"ok": False, "error": "JSON must contain a non-empty 'sources' list."}), 400

    def _clean(s, i):
        is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
        local_path = str(s.get("local_path", "")).strip()
        return {
            "id": str(s.get("id", "")).strip() or f"imported_{i + 1}",
            "name": str(s.get("name", "")).strip() or f"Imported source {i + 1}",
            "local_path": local_path,
            "repo_url": str(s.get("repo_url", "")).strip(),
            "project": str(s.get("project", "")).strip() or "aosp_aaos",
            "aosp_version": str(s.get("aosp_version", "")).strip(),
            "api_level": int(s["api_level"]) if s.get("api_level") else None,
            "branch": str(s.get("branch", "")).strip(),
            "enabled": bool(s.get("enabled", True)),
            "visibility": "private" if is_priv else "public",
            "is_private": is_priv,
        }

    incoming = {}
    order = []
    for i, s in enumerate(data["sources"]):
        if not isinstance(s, dict):
            continue
        entry = _clean(s, i)
        if not entry["local_path"]:
            continue
        key = entry["id"].lower()
        if key not in incoming:
            order.append(key)
        incoming[key] = entry
    if not incoming:
        return jsonify({"ok": False, "error": "No valid sources (with 'local_path') found in the uploaded file."}), 400

    # Merge with existing sources: imported overrides same-id, others appended.
    merged = {}
    merged_order = []
    for s in get_all_configured_sources():
        key = str(s.get("id", "")).strip().lower()
        if not key or key in merged:
            continue
        merged[key] = _clean(s, len(merged_order))
        merged_order.append(key)
    for key in order:
        if key in merged:
            merged_order.remove(key)
        merged[key] = incoming[key]
        merged_order.append(key)

    updated = save_mcp_skill_config({"sources": [merged[k] for k in merged_order]})
    invalidate_skill_scan_cache()
    return jsonify({
        "ok": True,
        "imported": len(incoming),
        "total": len(merged_order),
        "config": updated,
    })


@ai_bp.post("/api/ai/mcp/sync")
def api_ai_mcp_sync():
    """Start a background sync of all enabled sources into ChromaDB (ai_agent/data).

    Returns immediately (202); poll GET /api/ai/mcp/sync/status for progress.
    Body (optional): {"incremental": true}
    """
    from .telua_mcp_skill import start_sync_job
    data = request.get_json(silent=True) or {}
    res = start_sync_job(incremental=bool(data.get("incremental", True)), trigger="web")
    return jsonify(res), (202 if res.get("started") else 200)


@ai_bp.get("/api/ai/mcp/sync/status")
def api_ai_mcp_sync_status():
    """Live progress snapshot of the running / last ChromaDB sync job."""
    from .telua_mcp_skill import get_sync_progress
    return jsonify({"ok": True, "progress": get_sync_progress()})


@ai_bp.post("/api/ai/mcp/sync/cancel")
def api_ai_mcp_sync_cancel():
    """Request cancellation of the running ChromaDB sync job."""
    from .telua_mcp_skill import cancel_sync_job
    return jsonify(cancel_sync_job())


# ------------------------------------------------------------------------------
# Knowledge Bundle (ZIP) export / import
#
# One .zip containing up to 3 files:
#   knowledge_sources.json  — MCP knowledge sources (public + private)
#   ai_providers.json       — AI provider/model config (API keys included)
#   mcp_state.json          — last sync / indexed count runtime state
# ------------------------------------------------------------------------------

@ai_bp.get("/api/ai/mcp/bundle/export")
def api_ai_mcp_bundle_export():
    """Download a single .zip bundling knowledge sources + AI provider config + MCP state."""
    from .telua_mcp_skill import get_all_configured_sources, get_mcp_skill_state

    def _clean_src(s):
        is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
        return {
            "id": s.get("id", ""),
            "name": s.get("name", ""),
            "local_path": s.get("local_path", ""),
            "repo_url": s.get("repo_url", ""),
            "project": s.get("project", "aosp_aaos"),
            "aosp_version": s.get("aosp_version", ""),
            "api_level": s.get("api_level"),
            "branch": s.get("branch", ""),
            "enabled": bool(s.get("enabled", True)),
            "visibility": "private" if is_priv else "public",
        }

    sources = [_clean_src(s) for s in get_all_configured_sources()]
    providers = _read_providers_json()
    state = get_mcp_skill_state()

    manifest = {
        "bundle": "telua_knowledge_bundle",
        "version": 1,
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "files": ["knowledge_sources.json", "ai_providers.json", "mcp_state.json"],
        "counts": {"sources": len(sources), "providers": len(providers)},
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        zf.writestr("knowledge_sources.json", json.dumps({"sources": sources}, indent=2, ensure_ascii=False))
        zf.writestr("ai_providers.json", json.dumps(providers, indent=2, ensure_ascii=False))
        zf.writestr("mcp_state.json", json.dumps(state, indent=2, ensure_ascii=False))
    buf.seek(0)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"telua_knowledge_bundle_{stamp}.zip",
    )


@ai_bp.post("/api/ai/mcp/bundle/import")
def api_ai_mcp_bundle_import():
    """Upload a knowledge bundle .zip (or a single JSON) and merge its contents.

    - knowledge_sources.json -> merged into MCP sources by id (nothing deleted)
    - ai_providers.json      -> merged by provider name (existing apiKey kept when omitted)
    - mcp_state.json         -> last_sync / indexed_count restored
    """
    from .telua_mcp_skill import (
        save_mcp_skill_config,
        save_mcp_skill_state,
        invalidate_skill_scan_cache,
        get_all_configured_sources,
    )

    if "file" not in request.files:
        return jsonify({"ok": False, "error": "No file uploaded."}), 400
    f = request.files["file"]
    fname = (f.filename or "").lower()
    raw = f.read()

    BUNDLE_ID = "telua_knowledge_bundle"
    SUPPORTED_VERSIONS = (1,)
    REQUIRED_BUNDLE_FILES = ("knowledge_sources.json", "ai_providers.json", "mcp_state.json")
    ALLOWED_BUNDLE_FILES = ("manifest.json",) + REQUIRED_BUNDLE_FILES

    parts = {}  # name -> parsed JSON
    if fname.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                entries = {}
                unexpected = []
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    norm = info.filename.replace("\\", "/")
                    if norm.startswith("__MACOSX/") or os.path.basename(norm).startswith("."):
                        continue
                    if ".." in norm.split("/"):
                        return jsonify({"ok": False, "error": f"Invalid ZIP entry path: {info.filename}"}), 400
                    base = os.path.basename(norm).lower()
                    if base not in ALLOWED_BUNDLE_FILES:
                        unexpected.append(info.filename)
                        continue
                    entries[base] = info.filename

                if unexpected:
                    sample = ", ".join(unexpected[:5])
                    return jsonify({
                        "ok": False,
                        "error": f"Invalid bundle ZIP: contains unexpected file(s) ({sample}). Please upload a ZIP exported by Telua Export ZIP.",
                    }), 400

                if "manifest.json" not in entries:
                    return jsonify({
                        "ok": False,
                        "error": "Invalid bundle ZIP: missing 'manifest.json'. Only ZIP files created by Telua Export ZIP are accepted.",
                    }), 400

                for base, orig_name in entries.items():
                    try:
                        parts[base] = json.loads(zf.read(orig_name).decode("utf-8"))
                    except (UnicodeDecodeError, ValueError) as exc:
                        return jsonify({
                            "ok": False,
                            "error": f"Corrupt JSON inside ZIP ('{orig_name}'): {exc}",
                        }), 400
        except zipfile.BadZipFile:
            return jsonify({"ok": False, "error": "Invalid ZIP file (corrupt or not a ZIP archive)."}), 400

        # Validate manifest.json strictly against Export ZIP format
        manifest = parts.get("manifest.json")
        if not isinstance(manifest, dict):
            return jsonify({"ok": False, "error": "Invalid 'manifest.json': expected a JSON object."}), 400
        if manifest.get("bundle") != BUNDLE_ID:
            return jsonify({
                "ok": False,
                "error": f"Invalid bundle type '{manifest.get('bundle')}'. Expected '{BUNDLE_ID}'.",
            }), 400
        if manifest.get("version") not in SUPPORTED_VERSIONS:
            return jsonify({
                "ok": False,
                "error": f"Unsupported bundle version '{manifest.get('version')}' (supported: {SUPPORTED_VERSIONS}).",
            }), 400

        manifest_files = manifest.get("files")
        if not isinstance(manifest_files, list) or not all(isinstance(x, str) for x in manifest_files):
            return jsonify({"ok": False, "error": "Invalid 'manifest.json': 'files' must be a list of filenames."}), 400
        missing_files = [rf for rf in REQUIRED_BUNDLE_FILES if rf not in parts]
        if missing_files:
            return jsonify({
                "ok": False,
                "error": f"Incomplete bundle ZIP: missing required file(s): {', '.join(missing_files)}.",
            }), 400
        for mf in manifest_files:
            if mf.lower() not in parts:
                return jsonify({
                    "ok": False,
                    "error": f"Bundle ZIP mismatch: manifest lists '{mf}' but it is missing from the archive.",
                }), 400

        # Strict schema validation for each bundle JSON file
        src_obj = parts.get("knowledge_sources.json")
        if not isinstance(src_obj, dict) or not isinstance(src_obj.get("sources"), list):
            return jsonify({
                "ok": False,
                "error": "Invalid 'knowledge_sources.json': expected {\"sources\": [...]}.",
            }), 400
        for idx, s in enumerate(src_obj["sources"]):
            if not isinstance(s, dict):
                return jsonify({
                    "ok": False,
                    "error": f"Invalid 'knowledge_sources.json': sources[{idx}] must be an object.",
                }), 400

        prov_obj = parts.get("ai_providers.json")
        if not isinstance(prov_obj, list):
            return jsonify({
                "ok": False,
                "error": "Invalid 'ai_providers.json': expected a JSON array of providers.",
            }), 400
        for idx, p in enumerate(prov_obj):
            if not isinstance(p, dict) or not str(p.get("name") or "").strip():
                return jsonify({
                    "ok": False,
                    "error": f"Invalid 'ai_providers.json': entry [{idx}] must be an object with a non-empty 'name'.",
                }), 400

        st_obj = parts.get("mcp_state.json")
        if not isinstance(st_obj, dict):
            return jsonify({
                "ok": False,
                "error": "Invalid 'mcp_state.json': expected a JSON object.",
            }), 400

        # Verify manifest counts match actual payload
        counts = manifest.get("counts")
        if isinstance(counts, dict):
            if "sources" in counts and int(counts["sources"]) != len(src_obj["sources"]):
                return jsonify({
                    "ok": False,
                    "error": f"Bundle integrity error: manifest says {counts['sources']} sources, found {len(src_obj['sources'])}.",
                }), 400
            if "providers" in counts and int(counts["providers"]) != len(prov_obj):
                return jsonify({
                    "ok": False,
                    "error": f"Bundle integrity error: manifest says {counts['providers']} providers, found {len(prov_obj)}.",
                }), 400

    elif fname.endswith(".json"):
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            return jsonify({"ok": False, "error": f"Invalid JSON file: {exc}"}), 400
        if isinstance(data, dict) and isinstance(data.get("sources"), list) and all(isinstance(s, dict) for s in data["sources"]):
            parts["knowledge_sources.json"] = data
        elif (
            isinstance(data, list)
            and data
            and all(
                isinstance(p, dict)
                and str(p.get("name") or "").strip()
                and any(k in p for k in ("models", "vendor", "apiType", "apiKey"))
                for p in data
            )
        ):
            parts["ai_providers.json"] = data
        else:
            return jsonify({
                "ok": False,
                "error": "Unrecognized JSON format. Expected knowledge_sources.json ({\"sources\": [...]}) or ai_providers.json ([{\"name\": ..., \"models\": [...]}]).",
            }), 400
    else:
        return jsonify({"ok": False, "error": "Expected a .zip bundle or .json file."}), 400

    if not parts:
        return jsonify({"ok": False, "error": "No usable JSON files found in the bundle."}), 400

    summary = {"imported_sources": 0, "imported_providers": 0, "state_restored": False}

    def _clean_src(s, i):
        is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
        local_path = str(s.get("local_path", "")).strip()
        return {
            "id": str(s.get("id", "")).strip() or f"imported_{i + 1}",
            "name": str(s.get("name", "")).strip() or f"Imported source {i + 1}",
            "local_path": local_path,
            "repo_url": str(s.get("repo_url", "")).strip(),
            "project": str(s.get("project", "")).strip() or "aosp_aaos",
            "aosp_version": str(s.get("aosp_version", "")).strip(),
            "api_level": int(s["api_level"]) if s.get("api_level") else None,
            "branch": str(s.get("branch", "")).strip(),
            "enabled": bool(s.get("enabled", True)),
            "visibility": "private" if is_priv else "public",
            "is_private": is_priv,
        }

    # 1. Knowledge sources (merge by id, nothing deleted)
    src_data = parts.get("knowledge_sources.json")
    if isinstance(src_data, dict) and isinstance(src_data.get("sources"), list):
        incoming = {}
        order = []
        for i, s in enumerate(src_data["sources"]):
            if not isinstance(s, dict):
                continue
            entry = _clean_src(s, i)
            if not entry["local_path"]:
                continue
            key = entry["id"].lower()
            if key not in incoming:
                order.append(key)
            incoming[key] = entry
        if incoming:
            merged = {}
            merged_order = []
            for s in get_all_configured_sources():
                key = str(s.get("id", "")).strip().lower()
                if not key or key in merged:
                    continue
                merged[key] = _clean_src(s, len(merged_order))
                merged_order.append(key)
            for key in order:
                if key in merged:
                    merged_order.remove(key)
                merged[key] = incoming[key]
                merged_order.append(key)
            save_mcp_skill_config({"sources": [merged[k] for k in merged_order]})
            summary["imported_sources"] = len(incoming)

    # 2. AI providers (merge by name; keep stored apiKey when omitted)
    prov_data = parts.get("ai_providers.json")
    if isinstance(prov_data, list) and prov_data:
        existing = {p.get("name"): dict(p) for p in _read_providers_json() if isinstance(p, dict) and p.get("name")}
        merged_provs = []
        seen = set()
        for p in prov_data:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            name = p["name"]
            prev = existing.get(name) or {}
            if not p.get("apiKey") and prev.get("apiKey"):
                p["apiKey"] = prev["apiKey"]
            merged_provs.append(p)
            seen.add(name)
        for name, p in existing.items():
            if name not in seen:
                merged_provs.append(p)
        if merged_provs:
            try:
                _write_providers_json(merged_provs)
                summary["imported_providers"] = len(merged_provs)
            except Exception as exc:
                summary["providers_error"] = str(exc)

    # 3. MCP runtime state (last_sync / indexed_count)
    st_data = parts.get("mcp_state.json")
    if isinstance(st_data, dict) and ("last_sync" in st_data or "indexed_count" in st_data):
        try:
            save_mcp_skill_state({
                "last_sync": str(st_data.get("last_sync", "")),
                "indexed_count": int(st_data.get("indexed_count") or 0),
            })
            summary["state_restored"] = True
        except Exception:
            pass

    invalidate_skill_scan_cache()
    summary["ok"] = True
    return jsonify(summary)


@ai_bp.get("/api/ai/mcp/skills")
def api_ai_mcp_skills():
    """List scanned skills (capped by ?limit=, default 500; 'count' is the full total)."""
    from .telua_mcp_skill import scan_skills
    try:
        limit = max(0, min(int(request.args.get("limit", 500)), 20000))
    except (TypeError, ValueError):
        limit = 500
    total = len(scan_skills(with_meta=False))
    skills = scan_skills(limit=limit)
    return jsonify({"ok": True, "skills": skills, "count": total, "truncated": total > len(skills)})


@ai_bp.get("/api/ai/mcp/skill")
def api_ai_mcp_skill():
    """Get raw content of one skill file."""
    path = request.args.get("path") or request.args.get("name") or ""
    if not path:
        return jsonify({"ok": False, "error": "Missing 'path' or 'name'."}), 400
    from .telua_mcp_skill import get_skill_content
    res = get_skill_content(path)
    if not res:
        return jsonify({"ok": False, "error": f"Skill not found: {path}"}), 404
    return jsonify({"ok": True, "skill": res})



@ai_bp.post("/api/ai/chroma/train")
def api_ai_chroma_train():
    """Add a new document/snippet to the ChromaDB training knowledge collection."""
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or data.get("content") or "").strip()
    topic = str(data.get("topic") or "user_trained").strip()
    source = str(data.get("source") or "web_ui").strip()
    if not text:
        return jsonify({"ok": False, "error": "Missing 'text' content to train."}), 400
    res = _tool_save_training_knowledge({"content": text, "topic": topic, "source": source})
    if res.startswith("[ERROR"):
        return jsonify({"ok": False, "error": res}), 500
    return jsonify({"ok": True, "result": res})


@ai_bp.post("/api/ai/chroma/query")
def api_ai_chroma_query():
    """Query sharded VectorDB databases (supports optional project, aosp_version, source_id filters)."""
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()
    n_results = max(1, min(int(data.get("n_results", 4)), 25))
    if not query:
        return jsonify({"ok": False, "error": "Missing 'query'."}), 400
    try:
        from .db import get_vector_db
        from .agent_tools import _filter_rag_records
        vdb = get_vector_db()
        allow_private = bool(get_ai_guardrails().get("allow_private_in_rag", False))
        fetch_n = n_results if allow_private else min(n_results * 3, 50)
        project = _clean_filter_val(data.get("project"))
        source_id = _clean_filter_val(data.get("source_id"))
        versions = _parse_version_list(data.get("aosp_versions"))
        get_warns = getattr(vdb, "get_last_query_warnings", None)
        if len(versions) >= 2:
            by_version = {}
            all_records = []
            queried = []
            all_warnings = []
            for ver in versions[:6]:
                raw_recs, q = vdb.query(
                    query_text=query,
                    n_results=fetch_n,
                    project=project,
                    aosp_version=ver,
                    source_id=source_id,
                    collection_name=CHROMA_COLLECTION_NAME,
                )
                if callable(get_warns):
                    all_warnings.extend(get_warns())
                recs = _filter_rag_records(raw_recs, allow_private, n_results)
                by_version[ver] = recs
                all_records.extend(recs)
                queried.extend(q)
            return jsonify({
                "ok": True,
                "backend": vdb.backend_name,
                "records": all_records,
                "by_version": by_version,
                "count": len(all_records),
                "allow_private_in_rag": allow_private,
                "shards_queried": list(dict.fromkeys(queried)),
                "warnings": list(dict.fromkeys(all_warnings)),
                "filter": {"project": project, "aosp_versions": versions, "source_id": source_id},
            })

        aosp_version = (versions[0] if len(versions) == 1 else "") or _clean_filter_val(data.get("aosp_version"))
        where = _build_chroma_where(project=project, aosp_version=aosp_version, source_id=source_id)
        raw_records, queried = vdb.query(
            query_text=query,
            n_results=fetch_n,
            project=project,
            aosp_version=aosp_version,
            source_id=source_id,
            collection_name=CHROMA_COLLECTION_NAME,
        )
        q_warnings = list(get_warns()) if callable(get_warns) else []
        records = _filter_rag_records(raw_records, allow_private, n_results)
        return jsonify({
            "ok": True,
            "backend": vdb.backend_name,
            "records": records,
            "count": len(records),
            "allow_private_in_rag": allow_private,
            "shards_queried": queried,
            "warnings": q_warnings,
            "filter": where,
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@ai_bp.post("/api/ai/approvals/<approval_id>/approve")
def api_ai_approval_approve(approval_id: str):
    """Execute a staged write_file / edit_file change after user confirmation."""
    with _PENDING_WRITES_LOCK:
        item = _PENDING_WRITES.pop(approval_id, None)
    if not item:
        return jsonify({"ok": False, "error": "Pending approval not found or already handled."}), 404
    tool_name = item["tool"]
    fn = _tool_write_file if tool_name == "write_file" else _tool_edit_file
    # Restore chat context (Active_Docs_Dir / target_dir) captured when the write was staged
    prev_docs = getattr(_CHAT_CTX, "docs_dir", "")
    prev_target = getattr(_CHAT_CTX, "target_dir", "")
    _CHAT_CTX.docs_dir = str(item.get("docs_dir") or "").strip()
    _CHAT_CTX.target_dir = str(item.get("target_dir") or "").strip()
    try:
        result = fn(item["args"])
    finally:
        _CHAT_CTX.docs_dir = prev_docs
        _CHAT_CTX.target_dir = prev_target
    if result.startswith("[ERROR"):
        # Re-insert pending item so user can retry instead of hitting "not found"
        with _PENDING_WRITES_LOCK:
            _PENDING_WRITES[approval_id] = item
        return jsonify({"ok": False, "error": result, "path": item["path"]}), 400
    return jsonify({"ok": True, "result": result, "path": item["path"], "tool": tool_name})


@ai_bp.post("/api/ai/approvals/<approval_id>/reject")
def api_ai_approval_reject(approval_id: str):
    """Discard a staged write_file / edit_file change without modifying disk."""
    with _PENDING_WRITES_LOCK:
        item = _PENDING_WRITES.pop(approval_id, None)
    if not item:
        return jsonify({"ok": False, "error": "Pending approval not found or already handled."}), 404
    return jsonify({"ok": True, "rejected": True, "path": item["path"], "tool": item["tool"]})


# ------------------------------------------------------------------------------
# Remote MCP (Model Context Protocol — Streamable HTTP JSON-RPC 2.0) Endpoint
# Connects remote VS Code / Cursor / Claude Code clients over IP:
#   http://<SERVER_IP>:<PORT>/mcp
# ------------------------------------------------------------------------------

def _mcp_cors_headers(resp, session_id: str = ""):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, Mcp-Session-Id, Accept"
    resp.headers["Access-Control-Expose-Headers"] = "Mcp-Session-Id"
    if session_id:
        resp.headers["Mcp-Session-Id"] = session_id
    return resp


def _mcp_check_bearer_auth():
    expected = str(os.environ.get("TELUA_MCP_TOKEN") or "").strip()
    if not expected:
        return True
    auth_hdr = str(request.headers.get("Authorization") or "").strip()
    if auth_hdr.startswith("Bearer ") and auth_hdr[7:].strip() == expected:
        return True
    return False


@ai_bp.route("/mcp", methods=["GET", "POST", "DELETE", "OPTIONS"])
def api_mcp_http_endpoint():
    """MCP Streamable HTTP endpoint exposing Telua VectorDB & Knowledge tools over IP."""
    import uuid
    from .telua_vectordb_mcp import (
        MCP_PROTOCOL_VERSION,
        SERVER_NAME,
        SERVER_VERSION,
        _get_tool_definitions,
        handle_mcp_request,
    )

    if request.method == "OPTIONS":
        return _mcp_cors_headers(Response("", status=204))

    if not _mcp_check_bearer_auth():
        resp = jsonify({
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32001, "message": "Unauthorized: invalid or missing Bearer token."},
        })
        resp.status_code = 401
        return _mcp_cors_headers(resp)

    if request.method == "DELETE":
        return _mcp_cors_headers(Response("", status=204))

    if request.method == "GET":
        accept = str(request.headers.get("Accept") or "").lower()
        # Stateless HTTP MCP server does not open unsolicited SSE streams on GET
        if "text/event-stream" in accept and "application/json" not in accept:
            return _mcp_cors_headers(Response("", status=405))
        resp = jsonify({
            "ok": True,
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "transport": "streamable-http",
            "endpoint": "/mcp",
            "tools": [t["name"] for t in _get_tool_definitions()],
        })
        return _mcp_cors_headers(resp)

    # POST /mcp — JSON-RPC 2.0 request or batch
    raw_body = request.get_data(as_text=True) or ""
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        resp = jsonify({
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": f"Parse error: {exc}"},
        })
        resp.status_code = 400
        return _mcp_cors_headers(resp)

    session_id = str(request.headers.get("Mcp-Session-Id") or "").strip()

    if isinstance(payload, list):
        if not payload:
            resp = jsonify({
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: empty batch."},
            })
            resp.status_code = 400
            return _mcp_cors_headers(resp)
        results = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            if item.get("method") == "initialize" and not session_id:
                session_id = uuid.uuid4().hex
            r = handle_mcp_request(item)
            if r is not None:
                results.append(r)
        if not results:
            return _mcp_cors_headers(Response("", status=202), session_id=session_id)
        resp = Response(json.dumps(results, ensure_ascii=False), status=200, mimetype="application/json")
        return _mcp_cors_headers(resp, session_id=session_id)

    if not isinstance(payload, dict):
        resp = jsonify({
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON object or batch array."},
        })
        resp.status_code = 400
        return _mcp_cors_headers(resp)

    if payload.get("method") == "initialize" and not session_id:
        session_id = uuid.uuid4().hex

    out = handle_mcp_request(payload)
    if out is None:
        return _mcp_cors_headers(Response("", status=202), session_id=session_id)

    resp = Response(json.dumps(out, ensure_ascii=False), status=200, mimetype="application/json")
    return _mcp_cors_headers(resp, session_id=session_id)





