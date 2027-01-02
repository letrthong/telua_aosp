#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# web/ai/telua_vectordb_mcp.py — Standalone MCP (Model Context Protocol)
# JSON-RPC 2.0 stdio server exposing Telua's sharded VectorDB & Knowledge Base
# to VS Code (GitHub Copilot Agent Mode), Cursor, Claude Code, and other MCP
# clients.
#
# Run directly from any working directory (zero extra dependencies required):
#   python /path/to/telua_aosp/web/ai/telua_vectordb_mcp.py
# ==============================================================================

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure `<repo>/web` is importable regardless of the caller's cwd (e.g. VS Code)
_THIS_FILE = Path(__file__).resolve()
_WEB_DIR = _THIS_FILE.parent.parent
_REPO_ROOT = _WEB_DIR.parent
if str(_WEB_DIR) not in sys.path:
    sys.path.insert(0, str(_WEB_DIR))

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "telua-vectordb-mcp"
SERVER_VERSION = "1.0.0"

from ai.ai_defaults import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PROJECT_ID,
    SOURCE_SYNC_ERROR,
    SOURCE_SYNC_IS_SYNC,
    SOURCE_SYNC_NOT_SYNCED,
    SOURCE_SYNC_READY,
)


def _is_read_only_mode() -> bool:
    return str(os.environ.get("TELUA_MCP_READ_ONLY") or "").strip().lower() in ("1", "true", "yes")


def _get_tool_definitions() -> List[Dict[str, Any]]:
    tools: List[Dict[str, Any]] = [
        {
            "name": "search_vectordb",
            "description": (
                "Search Telua's sharded local VectorDB (ChromaDB / Weaviate + BM25s hybrid search) "
                "across indexed AOSP/Java/C++ codebases, design docs, and engineering skills. "
                "Returns full matching chunks with rich metadata (source_id, project, aosp_version, shard, score, "
                "symbol/lines, rel_path, and real abs_path). "
                "Token & precision tips: use n_results=2-3 for quick reference (4-6 for deep analysis); "
                "ALWAYS filter aosp_version (e.g. 'a16', 'a12') when known; use search_mode='keyword' for exact "
                "class/method symbols and 'hybrid' for conceptual/semantic questions; filter source_id to narrow to one repo."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural-language question, class/method symbol, or error message to search for.",
                    },
                    "n_results": {
                        "type": "integer",
                        "description": "Number of chunks to return (default 4, max 25). Use 2-3 for quick lookup, 4-8 for rich context.",
                        "default": 4,
                    },
                    "project": {
                        "type": "string",
                        "description": "Optional project filter (e.g. 'aosp_aaos'). Omit to search across all projects.",
                    },
                    "aosp_version": {
                        "type": "string",
                        "description": "Strongly recommended: AOSP/version shard filter (e.g. 'a16', 'a12', 'a14', 'shared') to avoid mixing shards.",
                    },
                    "source_id": {
                        "type": "string",
                        "description": "Optional Knowledge Source ID filter (call list_knowledge_sources to discover exact IDs).",
                    },
                    "search_mode": {
                        "type": "string",
                        "enum": ["hybrid", "vector", "keyword"],
                        "description": "Search mode: 'hybrid' (default, Vector + BM25s RRF for semantic questions), 'keyword' (instant BM25s for exact symbols/identifiers), or 'vector' (semantic only).",
                        "default": "hybrid",
                    },
                    "max_chars_per_chunk": {
                        "type": "integer",
                        "description": "Optional max characters per returned chunk (default 0 = full untruncated chunk for maximum Copilot context).",
                        "default": 0,
                    },
                    "include_private": {
                        "type": "boolean",
                        "description": "Include private sources in results (default true for local IDE usage).",
                        "default": True,
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "vectordb_status",
            "description": (
                "Return Telua VectorDB status: which VectorDB sources & shards already have indexed code and are READY "
                "vs currently syncing (IS_SYNC) or NOT_SYNCED, plus active backend (ChromaDB/Weaviate), embedding model, "
                "storage directory, total document count, per-shard stats, and disk usage."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "list_knowledge_sources",
            "description": (
                "List configured Knowledge Sources in Telua with readiness flags (ready, has_indexed_code, sync_status: "
                "READY | IS_SYNC | NOT_SYNCED | ERROR), ID, name, project, AOSP version, shard key, enabled state, "
                "local path, indexed chunks, and DB size. Pass ready_only=true to see only VectorDB sources that "
                "already have indexed code and are READY to query."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "enabled_only": {
                        "type": "boolean",
                        "description": "If true, return only enabled sources (default false).",
                        "default": False,
                    },
                    "ready_only": {
                        "type": "boolean",
                        "description": "If true, return only enabled sources that already have indexed code and sync_status=READY (default false).",
                        "default": False,
                    },
                },
            },
        },
        {
            "name": "list_skills",
            "description": "List indexed engineering skills, coding rules, and reference examples.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {
                        "type": "string",
                        "description": "Optional source ID filter (e.g. 'telua_skill').",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional category filter (e.g. 'rules', 'examples', 'design').",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max items to return (default 100, max 500).",
                        "default": 100,
                    },
                },
            },
        },
        {
            "name": "get_skill",
            "description": "Retrieve the full text/code of a specific skill or rule file by rel_path or name.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "rel_path": {
                        "type": "string",
                        "description": "Relative path, skill filename, or scoped path.",
                    },
                },
                "required": ["rel_path"],
            },
        },
    ]
    if not _is_read_only_mode():
        tools.append({
            "name": "save_knowledge",
            "description": (
                "Persist a new technical note, architecture decision, or troubleshooting finding "
                "directly into Telua's local VectorDB so future searches can retrieve it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "Technical knowledge / note content to store.",
                    },
                    "topic": {
                        "type": "string",
                        "description": "Short topic/category label (e.g. 'audio_routing', 'vhal_property').",
                        "default": "general",
                    },
                    "project": {
                        "type": "string",
                        "description": "Target project shard (default 'aosp_aaos').",
                        "default": "aosp_aaos",
                    },
                    "aosp_version": {
                        "type": "string",
                        "description": "Optional AOSP version shard (e.g. 'a16').",
                        "default": "",
                    },
                    "source": {
                        "type": "string",
                        "description": "Origin tag (default 'vscode_mcp').",
                        "default": "vscode_mcp",
                    },
                },
                "required": ["content"],
            },
        })
    tools.append({
        "name": "query_code_graph",
        "description": (
            "Query Telua's pre-built per-shard SQLite Code Graph (definitions, callers, callees, "
            "inheritance, and AIDL/Stub implementations) for a class or method symbol in 1 fast call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "description": "Class, interface, AIDL, or method/function name (e.g. 'CarAudioService', 'onAudioFocusChange').",
                },
                "direction": {
                    "type": "string",
                    "enum": ["both", "callers", "callees"],
                    "description": "Traversal direction (default 'both').",
                    "default": "both",
                },
                "depth": {
                    "type": "integer",
                    "description": "Multi-hop depth 1..3 (default 2).",
                    "default": 2,
                },
                "project": {"type": "string", "description": "Optional project shard filter."},
                "aosp_version": {"type": "string", "description": "Optional AOSP version filter."},
                "file_hint": {"type": "string", "description": "Optional filename/path substring to prioritize."},
                "mermaid_kind": {
                    "type": "string",
                    "enum": ["", "class", "sequence", "flowchart", "all"],
                    "description": "Optional: append ground-truth Mermaid diagram(s) ('class', 'sequence', 'flowchart', or 'all') from Code Graph.",
                },
            },
            "required": ["symbol"],
        },
    })
    tools.extend([
        {
            "name": "read_file_chunk",
            "description": (
                "Read actual on-disk source code lines around a target `line` (default ±25 lines = ~50 lines) "
                "or explicit `start_line`..`end_line` (max 250 lines). Use right after `query_code_graph` or "
                "`search_vectordb` to inspect live code without reading entire files."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path or relative path inside a configured source/workspace."},
                    "line": {"type": "integer", "description": "Center line number to read around (marks line with `>>>`)."},
                    "context_lines": {"type": "integer", "description": "Lines before & after `line` (default 25, max 120).", "default": 25},
                    "start_line": {"type": "integer", "description": "Optional explicit start line (1-based)."},
                    "end_line": {"type": "integer", "description": "Optional explicit end line (1-based, max 250 lines)."},
                    "source_id": {"type": "string", "description": "Optional configured source_id hint when passing a relative path."},
                },
                "required": ["path"],
            },
        },
        {
            "name": "find_references",
            "description": (
                "Find all usages/references of a field, constant, class, or method (e.g. `mSWCType`, "
                "`SWC_SWITCH_TYPE_B`) across configured Knowledge Sources or a specific file/folder."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Exact identifier/symbol to search for."},
                    "path": {"type": "string", "description": "Optional file or subfolder path to narrow search."},
                    "source_id": {"type": "string", "description": "Optional configured source_id filter."},
                    "whole_word": {"type": "boolean", "description": "Match whole word boundaries (default true).", "default": True},
                    "ignore_case": {"type": "boolean", "description": "Case-insensitive search (default false).", "default": False},
                    "max_results": {"type": "integer", "description": "Maximum matches to return (default 40, max 100).", "default": 40},
                },
                "required": ["symbol"],
            },
        },
        {
            "name": "git_history",
            "description": (
                "Inspect `git log` commit history and/or `git blame` for a source file (optionally scoped to "
                "`start_line`..`end_line`) to trace when a method changed or debug regressions."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute or relative path to the file."},
                    "mode": {"type": "string", "enum": ["log", "blame", "both"], "description": "Git output mode (default 'log').", "default": "log"},
                    "max_commits": {"type": "integer", "description": "Max commits for log mode (default 10, max 30).", "default": 10},
                    "start_line": {"type": "integer", "description": "Optional start line for git blame."},
                    "end_line": {"type": "integer", "description": "Optional end line for git blame."},
                    "source_id": {"type": "string", "description": "Optional configured source_id hint."},
                },
                "required": ["path"],
            },
        },
        {
            "name": "list_symbols_in_file",
            "description": (
                "List classes, interfaces, AIDL declarations, methods/functions, and field type dependencies "
                "in a file with line numbers — fast token-saving outline before reading full code."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute or relative path to the source file."},
                    "source_id": {"type": "string", "description": "Optional configured source_id hint."},
                },
                "required": ["path"],
            },
        },
        {
            "name": "search_by_error",
            "description": (
                "Locate the source code producing a logcat or error message (e.g. `onVolumeAdjustment: no valid volume group`) "
                "and return matching file:line locations with surrounding code context (falls back to VectorDB if formatted)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "error_message": {"type": "string", "description": "Raw logcat line or error/log message string."},
                    "source_id": {"type": "string", "description": "Optional configured source_id filter."},
                    "path": {"type": "string", "description": "Optional subfolder/file scope."},
                    "context_lines": {"type": "integer", "description": "Context lines before & after each match (default 6).", "default": 6},
                },
                "required": ["error_message"],
            },
        },
        {
            "name": "list_tel_commands",
            "description": (
                "Discover available `tel` / `telua` CLI subcommands and live configured pipelines "
                "(my, run/multi, car, dump, system)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filter": {"type": "string", "description": "Optional category or keyword filter (e.g. 'dump', 'car', 'my', 'build')."},
                },
            },
        },
        {
            "name": "read_logcat",
            "description": (
                "Read filtered Android logcat lines from Tab Logcat's live ring-buffer (0ms) or fallback `adb logcat -d`. "
                "Collapses repeated spam and highlights crashes/ANRs."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tags": {"type": "string", "description": "Optional comma/space-separated tag filters."},
                    "level": {"type": "string", "description": "Minimum log level: V, D, I, W, E, or F."},
                    "grep": {"type": "string", "description": "Optional regex or substring filter."},
                    "max_lines": {"type": "integer", "description": "Max lines to return (default 150, max 400).", "default": 150},
                    "device": {"type": "string", "description": "Optional ADB device serial."},
                },
            },
        },
        {
            "name": "read_aosp_job_log",
            "description": "Read status, exit_code, error lines, and tail/grep log output of an AOSP background job.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Job ID (omit for latest job)."},
                    "tail": {"type": "integer", "description": "Tail line count (default 120, max 400).", "default": 120},
                    "grep": {"type": "string", "description": "Optional regex or substring filter."},
                },
            },
        },
    ])
    if not _is_read_only_mode():
        tools.extend([
            {
                "name": "trigger_aosp_job",
                "description": (
                    "Trigger a safe `tel` / `telua` AOSP command (`tel b`, `tel t`, ...) in the background "
                    "(streams live to the AOSP tab). Pass wait=true to wait for completion and return error/tail logs."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "AOSP CLI command starting with 'tel' or 'telua'."},
                        "wait": {"type": "boolean", "description": "Wait for completion (default false).", "default": False},
                        "timeout_s": {"type": "integer", "description": "Max seconds when wait=true (default 120).", "default": 120},
                        "callback_note": {"type": "string", "description": "Optional note for completion summary."},
                        "cwd": {"type": "string", "description": "Optional working directory."},
                    },
                    "required": ["command"],
                },
            },
            {
                "name": "control_logcat",
                "description": "Control Tab Logcat (status / start / stop / clear / set_filter / cancel_watch).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["status", "start", "stop", "clear", "set_filter", "cancel_watch"],
                        },
                        "device": {"type": "string"},
                        "buffer": {"type": "string"},
                        "tags": {"type": "string"},
                        "level": {"type": "string"},
                        "text": {"type": "string"},
                        "watch_id": {"type": "string"},
                    },
                    "required": ["action"],
                },
            },
        ])
    tools.extend([
        {
            "name": "speckit_list_features",
            "description": (
                "List Telua Flow (Spec-Kit) features with status, task progress, and exact on-disk folder paths "
                "(config/overlay/speckit/<slug>) so external AI agents can locate spec/plan/tasks files."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional search keyword."},
                    "status": {"type": "string", "description": "Filter: 'active' (default), 'all', 'pinned', 'outdated', 'done', 'archived'."},
                    "project": {"type": "string", "description": "Optional project filter."},
                },
            },
        },
        {
            "name": "speckit_read_context",
            "description": (
                "Read a Spec-Kit feature's constitution.md, spec.md, plan.md, tasks.md, exact on-disk artifact file paths, "
                "and active AOSP workspace paths (AOSP_ROOT_DIR / Active Source Dir) for implementation handoff."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Feature slug (omit to use active/latest feature)."},
                    "stage": {"type": "string", "description": "Optional stage hint ('spec', 'plan', 'tasks')."},
                },
            },
        },
    ])
    if not _is_read_only_mode():
        tools.extend([
            {
                "name": "speckit_write_artifact",
                "description": "Write or append Markdown content to a Spec-Kit feature artifact (spec, plan, tasks, verify, or constitution).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "slug": {"type": "string", "description": "Feature slug."},
                        "stage": {"type": "string", "enum": ["constitution", "spec", "plan", "tasks", "verify"]},
                        "content": {"type": "string", "description": "Markdown content to save."},
                        "append": {"type": "boolean", "description": "Append to existing file instead of replacing (default false)."},
                    },
                    "required": ["stage", "content"],
                },
            },
            {
                "name": "speckit_check_task",
                "description": "Mark a task checkbox [x]/[ ] in a Spec-Kit feature's tasks.md by 0-based index after implementation.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "slug": {"type": "string", "description": "Feature slug."},
                        "task_index": {"type": "integer", "description": "0-based checkbox index in tasks.md."},
                        "done": {"type": "boolean", "description": "True to check [x], False to uncheck [ ] (default true)."},
                    },
                    "required": ["task_index"],
                },
            },
        ])
    return tools


def _exec_query_code_graph(args: Dict[str, Any]) -> str:
    try:
        from ai.db.code_graph import query_code_graph
    except ImportError:
        from web.ai.db.code_graph import query_code_graph

    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("Missing required 'symbol' parameter.")
    direction = str(args.get("direction") or "both").strip().lower()
    try:
        depth = max(1, min(3, int(args.get("depth", 2) or 2)))
    except (TypeError, ValueError):
        depth = 2
    project = str(args.get("project") or "").strip().lower()
    aosp_version = str(args.get("aosp_version") or "").strip().lower()
    file_hint = str(args.get("file_hint") or "").strip()
    mermaid_kind = str(args.get("mermaid_kind") or "").strip().lower()

    res = query_code_graph(
        symbol,
        direction=direction,
        depth=depth,
        project=project,
        aosp_version=aosp_version,
        file_hint=file_hint,
    )
    if not res.get("ok"):
        raise ValueError(res.get("error") or "Code Graph query failed.")
    md = str(res.get("markdown") or "")
    if mermaid_kind in ("class", "sequence", "flowchart", "all"):
        try:
            from ai.db.code_graph_mermaid import render_code_graph_mermaid
        except ImportError:
            from web.ai.db.code_graph_mermaid import render_code_graph_mermaid
        mmd_sec = render_code_graph_mermaid(res, kind=mermaid_kind)
        if mmd_sec:
            md = f"{md.rstrip()}\n{mmd_sec}\n"
    return md


def _exec_search_vectordb(args: Dict[str, Any]) -> str:
    from ai.db import get_vector_db, get_vector_db_config

    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("Missing required 'query' parameter.")

    try:
        n_results = max(1, min(int(args.get("n_results", 4)), 25))
    except (TypeError, ValueError):
        n_results = 4
    try:
        max_chars = max(0, int(args.get("max_chars_per_chunk", 0) or 0))
    except (TypeError, ValueError):
        max_chars = 0

    project = str(args.get("project") or "").strip().lower()
    aosp_version = str(args.get("aosp_version") or "").strip().lower()
    source_id = str(args.get("source_id") or "").strip()
    search_mode = str(args.get("search_mode") or "hybrid").strip().lower()
    if search_mode not in ("hybrid", "vector", "keyword"):
        search_mode = "hybrid"
    include_private = bool(args.get("include_private", True))

    vdb = get_vector_db()
    ok, err = vdb.is_available()
    if not ok:
        raise RuntimeError(f"VectorDB unavailable: {err}")

    fetch_n = n_results if include_private else min(n_results * 3, 50)
    recs, queried_shards = vdb.query(
        query_text=query,
        n_results=fetch_n,
        project=project,
        aosp_version=aosp_version,
        source_id=source_id,
        collection_name=DEFAULT_COLLECTION_NAME,
        search_mode=search_mode,
    )
    get_warns = getattr(vdb, "get_last_query_warnings", None)
    q_warnings = list(get_warns()) if callable(get_warns) else []

    if not include_private:
        recs = [
            r for r in recs
            if not bool((r.get("meta") or {}).get("is_private"))
            and str((r.get("meta") or {}).get("visibility") or "public").lower() != "private"
        ][:n_results]
    else:
        recs = recs[:n_results]

    cfg = get_vector_db_config()
    embed_model = str((cfg.get("embedding") or {}).get("model") or DEFAULT_EMBEDDING_MODEL)
    shard_str = ", ".join(queried_shards) if queried_shards else "none"
    try:
        from ai.telua_mcp_skill import check_matching_sources_sync_status
        sync_info = check_matching_sources_sync_status(
            project=project, aosp_version=aosp_version, source_id=source_id
        )
    except Exception:
        sync_info = {"syncing": [], "not_synced": [], "ready": [], "error": []}
    syncing_names = [x["name"] for x in sync_info.get("syncing") or []]
    not_synced_names = [x["name"] for x in sync_info.get("not_synced") or []]
    ready_names = [x["name"] for x in sync_info.get("ready") or []]

    banners = []
    if q_warnings:
        warn_lines = "\n".join(f"- {w}" for w in q_warnings[:8])
        banners.append(
            "[WARNING: partial/incomplete VectorDB search — do NOT conclude code does not exist]\n"
            f"{warn_lines}"
        )
    if syncing_names:
        if not recs and not ready_names:
            banners.append(
                f"[STATUS: IS_SYNC — NOT READY YET] Source(s) {', '.join(syncing_names[:5])} are currently syncing/regenerating "
                "into VectorDB for the first time. VectorDB search is temporarily unavailable for these sources until status=READY."
            )
        else:
            banners.append(
                f"[STATUS: IS_SYNC] Source(s) {', '.join(syncing_names[:5])} are currently syncing/regenerating — "
                "results may be partial until status=READY."
            )
    elif not recs and not_synced_names and not ready_names:
        banners.append(
            f"[STATUS: NOT_SYNCED] Source(s) {', '.join(not_synced_names[:5])} have not been synced to VectorDB yet. "
            "Run 'Sync to ChromaDB' in Telua Web first."
        )
    warn_banner = ("\n\n".join(banners) + "\n\n") if banners else ""

    if not recs:
        return (
            f"{warn_banner}"
            f"No VectorDB matches for query: {query!r}\n"
            f"Backend: {vdb.backend_name} | Embedding: {embed_model} | Mode: {search_mode} | Shards: {shard_str}"
        )

    blocks = [
        f"{warn_banner}Found {len(recs)} match(es) | Backend: {vdb.backend_name} | Embedding: {embed_model} | Mode: {search_mode} | Shards: {shard_str}"
    ]
    for i, rec in enumerate(recs, 1):
        meta = rec.get("meta") or {}
        shard = rec.get("shard") or meta.get("shard") or ""
        src_id = meta.get("source_id") or ""
        src_name = meta.get("source_name") or src_id or meta.get("source") or "unknown"
        rel_path = meta.get("rel_path") or meta.get("file") or ""
        abs_path = meta.get("abs_path") or ""
        proj_m = meta.get("project") or ""
        ver_m = meta.get("aosp_version") or ""
        symbol_m = meta.get("symbol") or meta.get("method") or meta.get("class") or ""
        line_start = meta.get("start_line") or meta.get("line_start")
        line_end = meta.get("end_line") or meta.get("line_end")
        dist = rec.get("distance")
        score_str = f" | dist={dist:.4f}" if isinstance(dist, (int, float)) else ""
        header = f"[{i}] ({shard or 'default'}) {src_name}"
        if rel_path:
            header += f" — {rel_path}"
        if line_start:
            header += f":L{line_start}" + (f"-L{line_end}" if line_end else "")
        header += score_str
        lines = [header]
        meta_parts = []
        if src_id:
            meta_parts.append(f"source_id={src_id}")
        if proj_m:
            meta_parts.append(f"project={proj_m}")
        if ver_m:
            meta_parts.append(f"aosp_version={ver_m}")
        if symbol_m:
            meta_parts.append(f"symbol={symbol_m}")
        if meta_parts:
            lines.append("Meta: " + " | ".join(meta_parts))
        if abs_path:
            lines.append(f"Path: {abs_path}")
        text = str(rec.get("text") or "").strip()
        if max_chars > 0 and len(text) > max_chars:
            text = text[:max_chars] + f"\n... [truncated at {max_chars} chars]"
        lines.append(text)
        blocks.append("\n".join(lines))

    return "\n\n---\n\n".join(blocks)


def _collect_sources_readiness(
    enabled_only: bool = False,
    ready_only: bool = False,
) -> Dict[str, Any]:
    """Collect configured sources with explicit `ready` and `has_indexed_code` flags and summary."""
    from ai.telua_mcp_skill import (
        get_all_configured_sources,
        get_cached_skill_counts_by_source,
        get_vectordb_disk_usage,
        serialize_mcp_source,
    )

    by_src = get_cached_skill_counts_by_source()
    usage = get_vectordb_disk_usage(refresh=False, allow_scan=False)
    all_items: List[Dict[str, Any]] = []
    ready_sources: List[Dict[str, Any]] = []
    syncing_ids: List[str] = []
    not_synced_ids: List[str] = []
    error_ids: List[str] = []

    for s in get_all_configured_sources():
        ser = serialize_mcp_source(s, by_src, disk_usage=usage)
        is_enabled = bool(ser.get("enabled", True))
        sync_status = str(ser.get("sync_status") or SOURCE_SYNC_NOT_SYNCED)
        indexed_chunks = int(ser.get("indexed_chunks") or 0)
        has_indexed_code = bool(indexed_chunks > 0 or ser.get("vectordb_exists"))
        ready_parts = int(ser.get("ready_parts") or 0)
        total_parts = int(ser.get("shard_parts") or 1)
        is_queryable = bool(is_enabled and has_indexed_code and sync_status in (SOURCE_SYNC_READY, SOURCE_SYNC_IS_SYNC))
        is_ready = bool(is_enabled and sync_status == SOURCE_SYNC_READY and has_indexed_code)

        entry = {
            "id": ser.get("id"),
            "name": ser.get("name"),
            "project": ser.get("project"),
            "aosp_version": ser.get("aosp_version"),
            "shard_key": ser.get("shard_key"),
            "shard_parts": total_parts,
            "ready_parts": ready_parts,
            "enabled": is_enabled,
            "sync_status": sync_status,
            "ready": is_ready,
            "queryable": is_queryable,
            "has_indexed_code": has_indexed_code,
            "visibility": ser.get("visibility"),
            "resolved_path": ser.get("resolved_path"),
            "indexed_chunks": indexed_chunks,
            "vectordb_size": ser.get("vectordb_size_human"),
            "bm25_size": ser.get("bm25_size_human"),
        }
        if is_enabled:
            if is_ready or is_queryable:
                ready_sources.append({
                    "id": entry["id"],
                    "name": entry["name"],
                    "project": entry["project"],
                    "aosp_version": entry["aosp_version"],
                    "shard_key": entry["shard_key"],
                    "sync_status": sync_status,
                    "ready_parts": ready_parts,
                    "shard_parts": total_parts,
                    "indexed_chunks": indexed_chunks,
                    "vectordb_size": entry["vectordb_size"],
                })
            if sync_status == SOURCE_SYNC_IS_SYNC:
                syncing_ids.append(str(entry["id"] or ""))
            elif sync_status == SOURCE_SYNC_ERROR:
                error_ids.append(str(entry["id"] or ""))
            elif not is_ready:
                not_synced_ids.append(str(entry["id"] or ""))

        if enabled_only and not is_enabled:
            continue
        if ready_only and not is_queryable:
            continue
        all_items.append(entry)

    return {
        "items": all_items,
        "usage": usage,
        "summary": {
            "ready_count": len(ready_sources),
            "syncing_count": len(syncing_ids),
            "not_synced_count": len(not_synced_ids),
            "error_count": len(error_ids),
            "ready_sources": ready_sources,
            "syncing_source_ids": syncing_ids,
            "not_synced_source_ids": not_synced_ids,
            "error_source_ids": error_ids,
        },
    }


def _exec_vectordb_status() -> str:
    from ai.db import get_vector_db, get_vector_db_public_config

    pub_cfg = get_vector_db_public_config()
    vdb = get_vector_db()
    st = vdb.status(collection_name=DEFAULT_COLLECTION_NAME)
    readiness = _collect_sources_readiness(enabled_only=False, ready_only=False)
    summary = readiness["summary"]
    ready_shards = [
        {
            "key": sh.get("key"),
            "doc_count": int(sh.get("doc_count") or 0),
        }
        for sh in (st.get("shards") or [])
        if isinstance(sh, dict)
        and int(sh.get("doc_count") or 0) > 0
        and not bool(sh.get("corrupted"))
    ]
    payload = {
        "backend": pub_cfg.get("backend"),
        "embedding_model": (pub_cfg.get("embedding") or {}).get("model"),
        "ready_sources": summary["ready_sources"],
        "ready_shards": ready_shards,
        "syncing_source_ids": summary["syncing_source_ids"],
        "not_synced_source_ids": summary["not_synced_source_ids"],
        "readiness_summary": {
            "ready_count": summary["ready_count"],
            "syncing_count": summary["syncing_count"],
            "not_synced_count": summary["not_synced_count"],
            "error_count": summary["error_count"],
        },
        "chroma": pub_cfg.get("chroma"),
        "status": st,
        "disk_usage": readiness["usage"],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _exec_list_knowledge_sources(args: Dict[str, Any]) -> str:
    enabled_only = bool(args.get("enabled_only", False))
    ready_only = bool(args.get("ready_only", False))
    readiness = _collect_sources_readiness(enabled_only=enabled_only, ready_only=ready_only)
    items = readiness["items"]
    return json.dumps(
        {
            "count": len(items),
            "ready_only": ready_only,
            "summary": readiness["summary"],
            "sources": items,
        },
        indent=2,
        ensure_ascii=False,
    )


def _exec_list_skills(args: Dict[str, Any]) -> str:
    from ai.telua_mcp_skill import scan_skills

    src = str(args.get("source") or "").strip() or None
    cat = str(args.get("category") or "").strip().lower()
    try:
        limit = max(1, min(int(args.get("limit", 100)), 500))
    except (TypeError, ValueError):
        limit = 100
    skills = scan_skills(source_id=src, with_meta=False)
    if cat:
        skills = [s for s in skills if str(s.get("category") or "").lower() == cat]
    total = len(skills)
    return json.dumps(
        {"total": total, "returned": min(total, limit), "skills": skills[:limit]},
        indent=2,
        ensure_ascii=False,
    )


def _exec_get_skill(args: Dict[str, Any]) -> str:
    from ai.telua_mcp_skill import get_skill_content

    rel = str(args.get("rel_path") or "").strip()
    if not rel:
        raise ValueError("Missing required 'rel_path' parameter.")
    res = get_skill_content(rel)
    if not res:
        raise FileNotFoundError(f"Skill not found: {rel}")
    return str(res.get("content") or "")


def _exec_save_knowledge(args: Dict[str, Any]) -> str:
    if _is_read_only_mode():
        raise PermissionError("MCP server is running in read-only mode (TELUA_MCP_READ_ONLY=1).")
    from ai.db import get_vector_db

    content = str(args.get("content") or "").strip()
    if not content:
        raise ValueError("Missing required 'content' parameter.")
    topic = str(args.get("topic") or "general").strip()
    project = str(args.get("project") or DEFAULT_PROJECT_ID).strip().lower() or DEFAULT_PROJECT_ID
    aosp_version = str(args.get("aosp_version") or "").strip().lower()
    source = str(args.get("source") or "vscode_mcp").strip() or "vscode_mcp"

    vdb = get_vector_db()
    ok, err = vdb.is_available()
    if not ok:
        raise RuntimeError(f"VectorDB unavailable: {err}")

    doc_id = f"doc_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    meta = {
        "topic": topic,
        "source": source,
        "source_id": source,
        "project": project,
        "aosp_version": aosp_version,
        "type": "user_knowledge",
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    shard = vdb.add(
        doc_id=doc_id,
        document=content,
        metadata=meta,
        project=project,
        aosp_version=aosp_version,
        collection_name="telua_knowledge",
    )
    return f"Saved to Telua VectorDB ({vdb.backend_name}, shard={shard}, id={doc_id}, topic={topic})."


def handle_mcp_request(request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Process a single JSON-RPC 2.0 MCP message.

    Returns a response dict for requests (messages with an ``id``), or ``None``
    for JSON-RPC notifications (e.g. ``notifications/initialized``).
    """
    req_id = request.get("id")
    method = str(request.get("method") or "")
    params = request.get("params") or {}

    # JSON-RPC 2.0 notifications (no id, or notifications/*) MUST NOT return a response
    if req_id is None or method.startswith("notifications/"):
        return None

    if method == "initialize":
        client_proto = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto or MCP_PROTOCOL_VERSION,
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
                "capabilities": {
                    "tools": {"listChanged": False},
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": _get_tool_definitions()},
        }

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            if tool_name == "search_vectordb":
                text = _exec_search_vectordb(args)
            elif tool_name == "vectordb_status":
                text = _exec_vectordb_status()
            elif tool_name == "list_knowledge_sources":
                text = _exec_list_knowledge_sources(args)
            elif tool_name == "list_skills":
                text = _exec_list_skills(args)
            elif tool_name == "get_skill":
                text = _exec_get_skill(args)
            elif tool_name == "save_knowledge":
                text = _exec_save_knowledge(args)
            elif tool_name == "query_code_graph":
                text = _exec_query_code_graph(args)
            elif tool_name in ("read_file_chunk", "find_references", "git_history", "list_symbols_in_file", "search_by_error"):
                from . import mcp_code_tools as _mct
                _dispatch = {
                    "read_file_chunk": _mct.exec_read_file_chunk,
                    "find_references": _mct.exec_find_references,
                    "git_history": _mct.exec_git_history,
                    "list_symbols_in_file": _mct.exec_list_symbols_in_file,
                    "search_by_error": _mct.exec_search_by_error,
                }
                text = _dispatch[tool_name](args)
            elif tool_name in ("list_tel_commands", "read_aosp_job_log", "trigger_aosp_job"):
                if tool_name == "trigger_aosp_job" and _is_read_only_mode():
                    text = "[ERROR] trigger_aosp_job is disabled in read-only MCP mode."
                else:
                    try:
                        from .tools import aosp_jobs as _aj_tools
                    except ImportError:
                        from ai.tools import aosp_jobs as _aj_tools
                    _aj_dispatch = {
                        "list_tel_commands": _aj_tools._tool_list_tel_commands,
                        "read_aosp_job_log": _aj_tools._tool_read_aosp_job_log,
                        "trigger_aosp_job": _aj_tools._tool_trigger_aosp_job,
                    }
                    text = _aj_dispatch[tool_name](args)
            elif tool_name in ("read_logcat", "control_logcat"):
                if tool_name == "control_logcat" and _is_read_only_mode():
                    text = "[ERROR] control_logcat is disabled in read-only MCP mode."
                else:
                    try:
                        from .tools import logcat_tools as _lc_tools
                    except ImportError:
                        from ai.tools import logcat_tools as _lc_tools
                    _lc_dispatch = {
                        "read_logcat": _lc_tools._tool_read_logcat,
                        "control_logcat": _lc_tools._tool_control_logcat,
                    }
                    text = _lc_dispatch[tool_name](args)
            elif tool_name in ("speckit_list_features", "speckit_read_context", "speckit_write_artifact", "speckit_check_task"):
                if tool_name in ("speckit_write_artifact", "speckit_check_task") and _is_read_only_mode():
                    text = f"[ERROR] {tool_name} is disabled in read-only MCP mode."
                else:
                    try:
                        from .flow import tools as _sk_tools
                    except ImportError:
                        from ai.flow import tools as _sk_tools
                    _sk_dispatch = {
                        "speckit_list_features": _sk_tools._tool_speckit_list_features,
                        "speckit_read_context": _sk_tools._tool_speckit_read_context,
                        "speckit_write_artifact": _sk_tools._tool_speckit_write_artifact,
                        "speckit_check_task": _sk_tools._tool_speckit_check_task,
                    }
                    text = _sk_dispatch[tool_name](args)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": text}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"[ERROR] {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not supported: {method}"},
    }


def run_stdio_server() -> None:
    """Run the Telua VectorDB MCP server over stdin/stdout (newline-delimited JSON-RPC 2.0)."""
    # Keep stdout strictly reserved for JSON-RPC frames; log diagnostics to stderr only.
    sys.stderr.write(f"[{SERVER_NAME}] Ready (protocol {MCP_PROTOCOL_VERSION}, repo={_REPO_ROOT})\n")
    sys.stderr.flush()

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if not isinstance(req, dict):
            continue

        resp = handle_mcp_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_server()
