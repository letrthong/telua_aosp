#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
#
# ai_agent_session.py — Thread-safe RAM + File Session Store for Telua AI Agent
#   - Deduplicates repeated read-only tool calls (list_files, grep_search,
#     read_file, search_knowledge, etc.) across turns in the same session (0 ms RAM hit)
#   - Delta-only context injection: avoids re-sending identical project/AOSP/Visual Code
#     metadata on every turn of the same session
#   - Trivial greeting detector: prevents unnecessary workspace searches on "hi"/"ok"
#   - Automatic invalidation of filesystem caches after mutating tools (write/edit/run_tel)
#   - Auto-saves to config/overlay/ai_agent/ai_agent_session.json and resets cleanly
#     whenever a new session starts
# ==============================================================================

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

# Note: "search_knowledge" is intentionally excluded here — agent_tools.py manages its own
# VectorDB-sync-aware cache + session-level reference-only dedup (avoids double-caching full bodies on disk).
READ_ONLY_CACHEABLE_TOOLS = frozenset({
    "list_files",
    "grep_search",
    "read_file",
    "list_telua_skills",
    "get_telua_skill",
    "get_aosp_project_info",
    "speckit_read_context",
    "vscode_get_active_file",
    "get_file_git_history",
    "get_commit_diff",
})

FS_DEPENDENT_TOOLS = frozenset({
    "list_files",
    "grep_search",
    "read_file",
    "vscode_get_active_file",
    "speckit_read_context",
    "get_file_git_history",
})

MUTATING_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "run_tel",
    "speckit_write_artifact",
    "speckit_check_task",
    "create_git_fix_branch",
})

_GREETING_RE = re.compile(
    r"^(?:"
    r"hi|hello|hey|yo|hola|alo|chao|chào|xin\s+chào|xin\s+chao|"
    r"good\s+(?:morning|afternoon|evening)|"
    r"ok|okay|oke|okie|thanks|thank\s+you|tks|ty|cảm\s+ơn|cam\s+on|"
    r"got\s+it|nice|great|cool|test|ping"
    r")[\s!?.,~]*$",
    re.IGNORECASE,
)

MAX_CACHE_ENTRIES = 80
MAX_CACHED_VALUE_CHARS = 12000


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def is_trivial_greeting(msg: str) -> bool:
    """Return True if the user message is a short greeting/acknowledgement needing no tools."""
    s = str(msg or "").strip()
    if not s or len(s) > 40:
        return False
    return bool(_GREETING_RE.match(s))


def canonical_tool_key(tool_name: str, args: Any) -> str:
    """Build a normalized cache key ignoring key ordering and surrounding whitespace."""
    norm_args: Dict[str, Any] = {}
    if isinstance(args, dict):
        for k in sorted(args.keys()):
            v = args[k]
            if isinstance(v, str):
                v = re.sub(r"\s+", " ", v.strip())
            norm_args[str(k)] = v
    return f"{str(tool_name or '').strip()}:{json.dumps(norm_args, sort_keys=True, ensure_ascii=False)}"


class AIAgentSessionStore:
    """In-memory + JSON-backed store for the active AI Agent session."""

    def __init__(self, file_path: Optional[Path] = None):
        self._lock = threading.RLock()
        self._file_path = file_path or (_repo_root() / "config" / "overlay" / "ai_agent" / "ai_agent_session.json")
        self._state: Dict[str, Any] = self._new_empty_state()
        self._load_from_disk()

    @staticmethod
    def _new_empty_state() -> Dict[str, Any]:
        return {
            "session_id": uuid.uuid4().hex[:12],
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "turn_count": 0,
            "last_context": {},
            "tool_cache": {},
        }

    def _load_from_disk(self) -> None:
        with self._lock:
            if not self._file_path.is_file():
                return
            try:
                raw = json.loads(self._file_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw, dict) and raw.get("session_id"):
                    self._state = {
                        "session_id": str(raw.get("session_id")),
                        "created_at": str(raw.get("created_at") or ""),
                        "updated_at": str(raw.get("updated_at") or ""),
                        "turn_count": int(raw.get("turn_count") or 0),
                        "last_context": raw.get("last_context") if isinstance(raw.get("last_context"), dict) else {},
                        "tool_cache": raw.get("tool_cache") if isinstance(raw.get("tool_cache"), dict) else {},
                    }
            except Exception:
                self._state = self._new_empty_state()

    def _persist(self) -> None:
        try:
            self._state["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._file_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._file_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._state, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._file_path)
        except Exception:
            pass

    @property
    def session_id(self) -> str:
        with self._lock:
            return str(self._state.get("session_id") or "")

    def start_new_session(self) -> Dict[str, Any]:
        """Clear RAM cache + write a fresh session state to disk."""
        with self._lock:
            self._state = self._new_empty_state()
            self._persist()
            return self.get_summary()

    def ensure_session_for_turn(self, history_len: int) -> None:
        """Auto-reset session when a brand-new conversation starts (empty history)."""
        with self._lock:
            if history_len == 0 and (self._state.get("turn_count", 0) > 0 or self._state.get("tool_cache")):
                self._state = self._new_empty_state()
            self._state["turn_count"] = int(self._state.get("turn_count") or 0) + 1
            self._persist()

    def build_delta_context(self, current_ctx: Dict[str, str]) -> Dict[str, str]:
        """Return ONLY context fields that have not been sent yet or changed since the last turn.

        Prevents resending identical Project/AOSP/Visual Code metadata on every turn of a session.
        """
        with self._lock:
            prev = self._state.get("last_context") or {}
            delta: Dict[str, str] = {}
            for k, v in (current_ctx or {}).items():
                val = str(v or "").strip()
                if not val:
                    continue
                if prev.get(k) != val:
                    delta[k] = val
            if delta:
                merged = dict(prev)
                merged.update(delta)
                self._state["last_context"] = merged
                self._persist()
            return delta

    def get_cached_tool_result(self, tool_name: str, args: Any) -> Optional[str]:
        """Return cached output for a read-only tool call in this session, or None on miss."""
        if tool_name not in READ_ONLY_CACHEABLE_TOOLS:
            return None
        key = canonical_tool_key(tool_name, args)
        with self._lock:
            entry = (self._state.get("tool_cache") or {}).get(key)
            if not isinstance(entry, dict):
                return None
            out = entry.get("output")
            if not isinstance(out, str):
                return None
            entry["hits"] = int(entry.get("hits") or 0) + 1
            entry["last_hit_ts"] = time.time()
            return out

    def put_tool_result(self, tool_name: str, args: Any, output: str) -> None:
        """Cache a successful read-only tool output in RAM and persist to session file."""
        if tool_name not in READ_ONLY_CACHEABLE_TOOLS:
            return
        text = str(output or "")
        if not text or text.startswith("[ERROR"):
            return
        if len(text) > MAX_CACHED_VALUE_CHARS:
            text = text[:MAX_CACHED_VALUE_CHARS] + "\n... [cached truncated]"
        key = canonical_tool_key(tool_name, args)
        with self._lock:
            cache = self._state.setdefault("tool_cache", {})
            cache[key] = {
                "tool": tool_name,
                "output": text,
                "ts": time.time(),
                "hits": 0,
            }
            if len(cache) > MAX_CACHE_ENTRIES:
                # Evict oldest entries first
                oldest = sorted(cache.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0.0))
                for old_k, _ in oldest[: len(cache) - MAX_CACHE_ENTRIES]:
                    cache.pop(old_k, None)
            self._persist()

    def invalidate_fs_cache(self) -> int:
        """Drop cached filesystem tool outputs after a write/edit/build so stale files are never served."""
        with self._lock:
            cache = self._state.get("tool_cache") or {}
            drop_keys = [
                k for k, v in cache.items()
                if isinstance(v, dict) and v.get("tool") in FS_DEPENDENT_TOOLS
            ]
            for k in drop_keys:
                cache.pop(k, None)
            if drop_keys:
                self._persist()
            return len(drop_keys)

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            cache = self._state.get("tool_cache") or {}
            return {
                "session_id": self._state.get("session_id", ""),
                "created_at": self._state.get("created_at", ""),
                "updated_at": self._state.get("updated_at", ""),
                "turn_count": int(self._state.get("turn_count") or 0),
                "cached_tool_entries": len(cache),
            }


_SESSION_SINGLETON: Optional[AIAgentSessionStore] = None
_SESSION_INIT_LOCK = threading.Lock()


def get_ai_agent_session() -> AIAgentSessionStore:
    global _SESSION_SINGLETON
    if _SESSION_SINGLETON is None:
        with _SESSION_INIT_LOCK:
            if _SESSION_SINGLETON is None:
                _SESSION_SINGLETON = AIAgentSessionStore()
    return _SESSION_SINGLETON
