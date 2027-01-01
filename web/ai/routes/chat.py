"""AI chat, SSE streaming, session compact, headless agent, and inline-complete routes extracted from telua_web_ai.py."""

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


def _resolve_active_display_model(provider: str, model: str, active_name: str, active_model: str):
    """Resolve the effective (provider_label, model_id) matching _call_llm / api_ai_status."""
    try:
        _tw = _web_ai_facade()
        providers = _tw._read_providers_json()
        entry = _tw._active_provider_entry(providers, active_name) if providers else None
        model_entry = _tw._active_model_entry(entry or {}, active_model) if entry else None
        if entry and model_entry:
            return (
                str(entry.get("name") or active_name or provider),
                str(model_entry.get("id") or model_entry.get("name") or active_model or model),
            )
    except Exception:
        pass
    return (active_name or provider), (active_model or model)


def run_ai_agent_headless(
    user_msg: str,
    project: str = "",
    aosp_version: str = "",
    auto_confirm: bool = False,
) -> dict:
    """Run one headless AI Agent turn (used by scheduled triggers without Flask request context)."""
    _tw = _web_ai_facade()
    TOOL_EXECUTORS = _tw.TOOL_EXECUTORS
    _CHAT_CTX = _tw._CHAT_CTX
    _ai_settings = _tw._ai_settings
    _call_llm = _tw._call_llm
    _clean_filter_val = _tw._clean_filter_val
    _parse_tool_call_args = _tw._parse_tool_call_args
    _resolve_target_project_dir = _tw._resolve_target_project_dir
    _stage_pending_write = _tw._stage_pending_write
    canonical_tool_key = _tw.canonical_tool_key
    get_ai_guardrails = _tw.get_ai_guardrails
    record_ai_token_usage = _tw.record_ai_token_usage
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
    _tw = _web_ai_facade()
    MUTATING_TOOLS = _tw.MUTATING_TOOLS
    TOOL_EXECUTORS = _tw.TOOL_EXECUTORS
    _CHAT_CTX = _tw._CHAT_CTX
    _ai_settings = _tw._ai_settings
    _call_llm = _tw._call_llm
    _clean_filter_val = _tw._clean_filter_val
    _get_aosp_build_info = _tw._get_aosp_build_info
    _notify_telegram_async = _tw._notify_telegram_async
    _parse_tool_call_args = _tw._parse_tool_call_args
    _resolve_aosp_source_dir = _tw._resolve_aosp_source_dir
    _resolve_target_project_dir = _tw._resolve_target_project_dir
    _stage_pending_write = _tw._stage_pending_write
    canonical_tool_key = _tw.canonical_tool_key
    get_ai_agent_session = _tw.get_ai_agent_session
    get_ai_guardrails = _tw.get_ai_guardrails
    is_trivial_greeting = _tw.is_trivial_greeting
    record_ai_token_usage = _tw.record_ai_token_usage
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
            from ..telua_mcp_skill import resolve_project_docs_dir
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
            from ..agent_tools import invalidate_search_knowledge_cache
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
    _tw = _web_ai_facade()
    _CHAT_CTX = _tw._CHAT_CTX
    _clean_filter_val = _tw._clean_filter_val
    _get_aosp_build_info = _tw._get_aosp_build_info
    _resolve_aosp_source_dir = _tw._resolve_aosp_source_dir
    _resolve_target_project_dir = _tw._resolve_target_project_dir
    get_ai_agent_session = _tw.get_ai_agent_session
    is_trivial_greeting = _tw.is_trivial_greeting
    user_msg = str(data.get("message", "")).strip()
    history = data.get("history") or []
    chat_project = _clean_filter_val(data.get("project"))
    chat_version = _clean_filter_val(data.get("aosp_version"))

    active_docs_dir = str(data.get("docs_dir") or "").strip()
    if not active_docs_dir:
        try:
            from ..telua_mcp_skill import resolve_project_docs_dir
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
            from ..agent_tools import invalidate_search_knowledge_cache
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
    _tw = _web_ai_facade()
    MUTATING_TOOLS = _tw.MUTATING_TOOLS
    TOOL_EXECUTORS = _tw.TOOL_EXECUTORS
    _CHAT_CTX = _tw._CHAT_CTX
    _ai_settings = _tw._ai_settings
    _build_ai_chat_messages = _tw._build_ai_chat_messages
    _call_llm = _tw._call_llm
    _estimate_cost_usd = _tw._estimate_cost_usd
    _get_model_context_window = _tw._get_model_context_window
    _notify_telegram_async = _tw._notify_telegram_async
    _parse_tool_call_args = _tw._parse_tool_call_args
    _stage_pending_write = _tw._stage_pending_write
    canonical_tool_key = _tw.canonical_tool_key
    get_ai_agent_session = _tw.get_ai_agent_session
    get_ai_guardrails = _tw.get_ai_guardrails
    record_ai_token_usage = _tw.record_ai_token_usage
    user_msg, messages = _build_ai_chat_messages(data)
    provider, model, base_url, max_iter, _active_name, _active_model = _ai_settings()
    display_provider, display_model = _resolve_active_display_model(provider, model, _active_name, _active_model)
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
            try:
                _show_model_in_ui, _ = _web_ai_facade()._read_ai_header_display_flags()
            except Exception:
                _show_model_in_ui = True
            while not llm_done.wait(timeout=5.0):
                elapsed_s = int(time.monotonic() - call_t0)
                if elapsed_s >= max_think_s:
                    timed_out = True
                    break
                if elapsed_s >= 60:
                    if _show_model_in_ui:
                        hb_msg = (
                            f"⏳ Still thinking (step {step_idx}/{max_iter} · {elapsed_s}s/{max_think_s}s) — "
                            f"{display_model} ({display_provider}) processing {len(messages)} msgs (~{ctx_kb} KB{after_str}; "
                            f"deep reasoning or slow API)…"
                        )
                    else:
                        hb_msg = (
                            f"⏳ Still thinking (step {step_idx}/{max_iter} · {elapsed_s}s/{max_think_s}s) — "
                            f"processing {len(messages)} msgs (~{ctx_kb} KB{after_str}; deep reasoning or slow API)…"
                        )
                else:
                    if _show_model_in_ui:
                        hb_msg = (
                            f"Thinking (step {step_idx}/{max_iter} · {elapsed_s}s) — "
                            f"waiting for {display_model} ({len(messages)} msgs, ~{ctx_kb} KB{after_str})…"
                        )
                    else:
                        hb_msg = (
                            f"Thinking (step {step_idx}/{max_iter} · {elapsed_s}s) — "
                            f"processing {len(messages)} msgs (~{ctx_kb} KB{after_str})…"
                        )
                yield {
                    "type": "status",
                    "step": step_idx,
                    "max_iter": max_iter,
                    "elapsed_s": elapsed_s,
                    "message": hb_msg,
                }
            if timed_out:
                _who = f"while waiting for {display_model} ({display_provider}) " if _show_model_in_ui else ""
                stop_msg = (
                    f"⏱ Thinking stopped after {max_think_s}s (6 min limit) at step {step_idx}/{max_iter} "
                    f"{_who}with {len(messages)} msgs (~{ctx_kb} KB{after_str}). "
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
                    "model": display_model,
                    "provider": display_provider,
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

                                    from ..ai_executors import get_run_tel_pool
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
    _tw = _web_ai_facade()
    get_ai_agent_session = _tw.get_ai_agent_session
    summary = get_ai_agent_session().start_new_session()
    try:
        from ..agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception:
        pass
    return jsonify({"ok": True, "session": summary})


@ai_bp.post("/api/ai/compact")
def api_ai_compact():
    """Compact older turns of the current AI Agent session into a concise summary to free context window."""
    _tw = _web_ai_facade()
    _ai_settings = _tw._ai_settings
    _call_llm = _tw._call_llm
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
    _tw = _web_ai_facade()
    _iter_ai_chat_stream_events = _tw._iter_ai_chat_stream_events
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


@ai_bp.post("/api/ai/inline-complete")
def api_ai_inline_complete():
    """Fast single-turn AI inline code completion for Visual Code (Alt+\\)."""
    from ..llm_providers import complete_inline_code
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
    from ..llm_providers import suggest_symbol_renames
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

