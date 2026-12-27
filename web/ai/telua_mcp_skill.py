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
# telua_mcp_skill.py — Model Context Protocol (MCP) Server & Knowledge Ingestor
# for Multi-Repository Skills:
# 1. telua_skill (Java_Android: rules, architecture templates, examples, AAOS)
#    https://github.com/letrthong/telua_skill/tree/main/Java_Android
# 2. claude-code-java (Java Agent Skills: concurrency, JPA, Spring, security, etc.)
#    https://github.com/decebals/claude-code-java.git
#
# Persistent Vector DB: ai_agent/data (ChromaDB)
# ==============================================================================

import hashlib
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def _repo_root() -> Path:
    # web/ai/telua_mcp_skill.py -> web/ai -> web -> repo_root
    return Path(__file__).resolve().parent.parent.parent


DEFAULT_SKILL_LOCAL_PATH = "repos/telua_skill/Java_Android"
DEFAULT_SKILL_REPO_URL = "https://github.com/letrthong/telua_skill/tree/main/Java_Android"

DEFAULT_SOURCES = [
    {
        "id": "telua_skill",
        "name": "Telua Java/Android & AAOS",
        "repo_url": "https://github.com/letrthong/telua_skill/tree/main/Java_Android",
        "local_path": "repos/telua_skill/Java_Android",
        "project": "code_skill",
        "enabled": True,
        "visibility": "public",
    },
    {
        "id": "claude_code_java",
        "name": "Claude Code Java Agent Skills",
        "repo_url": "https://github.com/decebals/claude-code-java.git",
        "local_path": "repos/claude-code-java",
        "project": "code_skill",
        "enabled": True,
        "visibility": "public",
    },
]
_DEFAULT_PROJECT_BY_SOURCE_ID = {s["id"]: s["project"] for s in DEFAULT_SOURCES if s.get("id") and s.get("project")}

DEFAULT_AOSP_VERSIONS = [
    {"id": "auto", "name": "⚡ Auto-detect (A12-A16+)", "is_auto": True},
    {"id": "a16", "name": "Android 16 (Baklava)"},
    {"id": "a15", "name": "Android 15 (VanillaIceCream)"},
    {"id": "a14", "name": "Android 14 (UpsideDownCake)"},
    {"id": "a13", "name": "Android 13 (Tiramisu)"},
    {"id": "a12", "name": "Android 12 (SnowCone)"},
    {"id": "v1", "name": "Version 1 (v1)"},
    {"id": "v2", "name": "Version 2 (v2)"},
    {"id": "v3", "name": "Version 3 (v3)"},
    {"id": "v4", "name": "Version 4 (v4)"},
    {"id": "v5", "name": "Version 5 (v5)"},
]

DEFAULT_PROJECTS = [
    {"id": "code_skill", "name": "Code Skills (Java / Android / Best Practices)", "enabled": True, "docs_path": ""},
    {"id": "aosp_aaos", "name": "AOSP AAOS (Android Automotive)", "enabled": True, "docs_path": ""},
    {"id": "work_experience", "name": "Work Experience (Lessons Learned / Debugging / Playbook)", "enabled": True, "docs_path": ""},
]

try:
    from .ai_config_paths import candidates as _ai_cfg_candidates, overlay_file as _ai_overlay_file, \
        shared_file as _ai_shared_file
    from .ai_defaults import (
        DEFAULT_BGE_RUNTIME,
        DEFAULT_COLLECTION_NAME,
        DEFAULT_EMBEDDING_MODEL,
        DEFAULT_PROJECT_ID,
        DEFAULT_STARTUP_DELAY_HOURS,
        DEFAULT_SYNC_AUTO_SPLIT_MB,
        DEFAULT_SYNC_INTERVAL_HOURS,
        DEFAULT_SYNC_MAX_FILE_KB,
        DEFAULT_SYNC_MAX_RAM_GB,
        SOURCE_SYNC_ERROR,
        SOURCE_SYNC_IS_SYNC,
        SOURCE_SYNC_NOT_SYNCED,
        SOURCE_SYNC_READY,
    )
except ImportError:  # executed as a script: python web/ai/telua_mcp_skill.py --mcp
    from ai_config_paths import candidates as _ai_cfg_candidates, overlay_file as _ai_overlay_file, \
        shared_file as _ai_shared_file
    from ai_defaults import (
        DEFAULT_BGE_RUNTIME,
        DEFAULT_COLLECTION_NAME,
        DEFAULT_EMBEDDING_MODEL,
        DEFAULT_PROJECT_ID,
        DEFAULT_STARTUP_DELAY_HOURS,
        DEFAULT_SYNC_AUTO_SPLIT_MB,
        DEFAULT_SYNC_INTERVAL_HOURS,
        DEFAULT_SYNC_MAX_FILE_KB,
        DEFAULT_SYNC_MAX_RAM_GB,
        SOURCE_SYNC_ERROR,
        SOURCE_SYNC_IS_SYNC,
        SOURCE_SYNC_NOT_SYNCED,
        SOURCE_SYNC_READY,
    )

try:
    from .ai_log import get_logger as _get_ai_logger
except ImportError:
    from ai_log import get_logger as _get_ai_logger

_log = _get_ai_logger("telua_mcp_skill")

# Shared config: config/ai_agent/ ; personal/runtime: config/overlay/ai_agent/ (git-ignored)
CONFIG_FILE_CANDIDATES = _ai_cfg_candidates("mcp_skills_config.json")
STATE_FILE_PATH = "config/overlay/ai_agent/mcp_skills_state.json"
PRIVATE_SOURCES_FILE_PATH = "config/overlay/ai_agent/mcp_skills_private.json"


def get_private_sources() -> List[dict]:
    """Read private skill sources from git-ignored overlay file (auto-backfilling missing UUIDs)."""
    p = _repo_root() / PRIVATE_SOURCES_FILE_PATH
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("sources"), list):
                import uuid as _uuid
                res = []
                backfilled = False
                for s in data["sources"]:
                    if isinstance(s, dict):
                        item = dict(s)
                        if not str(item.get("uuid") or "").strip():
                            item["uuid"] = str(_uuid.uuid4())
                            backfilled = True
                        item["visibility"] = "private"
                        item["is_private"] = True
                        res.append(item)
                if backfilled:
                    try:
                        p.write_text(json.dumps({"sources": res}, indent=2, ensure_ascii=False), encoding="utf-8")
                    except OSError as _exc:
                        _log.debug("get_private_sources ignored error: %s", _exc, exc_info=True)
                return res
        except Exception as _exc:
            _log.debug("get_private_sources ignored error: %s", _exc, exc_info=True)
    return []


def save_private_sources(sources: List[dict]) -> None:
    """Save private skill sources to git-ignored overlay file (ensuring every entry has a UUID)."""
    import uuid as _uuid
    p = _repo_root() / PRIVATE_SOURCES_FILE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    cleaned = []
    for s in sources:
        if isinstance(s, dict):
            item = dict(s)
            item["uuid"] = str(item.get("uuid") or "").strip() or str(_uuid.uuid4())
            item["visibility"] = "private"
            item["is_private"] = True
            cleaned.append(item)
    p.write_text(json.dumps({"sources": cleaned}, indent=2, ensure_ascii=False), encoding="utf-8")


def _config_path() -> Path:
    root = _repo_root()
    for cand in CONFIG_FILE_CANDIDATES:
        p = root / cand
        if p.is_file():
            return p
    return _ai_shared_file("mcp_skills_config.json")


def detect_aosp_version_from_path(dir_path: Optional[Path]) -> dict:
    """
    Detect AOSP version, API level, and branch from an AOSP tree or repository path.
    Looks for build/make/core/version_defaults.mk, git tags, or directory naming heuristics.
    """
    res = {
        "project": "aosp_aaos",
        "aosp_version": "",
        "api_level": None,
        "branch": "",
    }
    if not dir_path:
        return res

    # 1. Search for version_defaults.mk in ancestors or self if directory exists
    if dir_path.is_dir():
        curr = dir_path.resolve()
        for _ in range(6):
            ver_file = curr / "build" / "make" / "core" / "version_defaults.mk"
            if not ver_file.is_file():
                ver_file = curr / "build" / "core" / "version_defaults.mk"
            if ver_file.is_file():
                try:
                    txt = ver_file.read_text(encoding="utf-8", errors="ignore")
                    m_ver = re.search(r"PLATFORM_VERSION\s*(?::=|=)\s*([0-9\.]+)", txt)
                    m_sdk = re.search(r"PLATFORM_SDK_VERSION\s*(?::=|=)\s*([0-9]+)", txt)
                    if m_ver:
                        v_str = m_ver.group(1).split(".")[0]
                        res["aosp_version"] = f"a{v_str}"
                    if m_sdk:
                        res["api_level"] = int(m_sdk.group(1))
                    break
                except Exception as _exc:
                    _log.debug("detect_aosp_version_from_path ignored error: %s", _exc, exc_info=True)
            if curr.parent == curr:
                break
            curr = curr.parent

        # Check git branch or tag if git repo
        git_dir = dir_path / ".git"
        if git_dir.exists():
            try:
                head_f = git_dir / "HEAD" if git_dir.is_dir() else None
                if head_f and head_f.is_file():
                    head_content = head_f.read_text(encoding="utf-8").strip()
                    if "refs/heads/" in head_content:
                        res["branch"] = head_content.split("refs/heads/")[-1].strip()
            except Exception as _exc:
                _log.debug("detect_aosp_version_from_path ignored error: %s", _exc, exc_info=True)

    # 2. Check path string heuristics if not detected (e.g. 'aosp_a16', 'android-14', 'a12')
    if not res["aosp_version"]:
        full_str = str(dir_path).lower().replace("\\", "/")
        m_a = re.search(r"(?:android[-_]?|aosp[-_]?|a)(\d{2})\b", full_str)
        if m_a:
            v_num = int(m_a.group(1))
            res["aosp_version"] = f"a{v_num}"
            api_map = {11: 30, 12: 31, 13: 33, 14: 34, 15: 35, 16: 36}
            res["api_level"] = api_map.get(v_num)

    return res


_STATE_FILE_LOCK = threading.Lock()
_STATE_MEM_CACHE: dict = {"key": None, "data": None}
SNAPSHOTS_FILE_PATH = "config/overlay/ai_agent/mcp_skills_snapshots.json"


def get_mcp_skill_state() -> dict:
    """Read dynamic runtime state (last_sync, indexed_count) from overlay (thread-safe + mtime-cached)."""
    with _STATE_FILE_LOCK:
        p = _repo_root() / STATE_FILE_PATH
        if p.is_file():
            try:
                st = p.stat()
                ckey = (str(p), st.st_mtime_ns, st.st_size)
                if _STATE_MEM_CACHE["key"] == ckey and isinstance(_STATE_MEM_CACHE["data"], dict):
                    return dict(_STATE_MEM_CACHE["data"])
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    _STATE_MEM_CACHE["key"] = ckey
                    _STATE_MEM_CACHE["data"] = data
                    return dict(data)
            except Exception as exc:
                _log.warning("Failed to read MCP state file %s: %s", p, exc)
    return {"last_sync": "", "indexed_count": 0}


def save_mcp_skill_state(state: dict) -> dict:
    """Atomically save dynamic runtime state to overlay file (thread-safe; never corrupts JSON)."""
    with _STATE_FILE_LOCK:
        p = _repo_root() / STATE_FILE_PATH
        p.parent.mkdir(parents=True, exist_ok=True)
        current: dict = {"last_sync": "", "indexed_count": 0}
        if p.is_file():
            try:
                st = p.stat()
                ckey = (str(p), st.st_mtime_ns, st.st_size)
                if _STATE_MEM_CACHE["key"] == ckey and isinstance(_STATE_MEM_CACHE["data"], dict):
                    current = dict(_STATE_MEM_CACHE["data"])
                else:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        current = data
            except Exception as _exc:
                _log.debug("save_mcp_skill_state ignored error: %s", _exc, exc_info=True)
        current.update(state)
        payload = json.dumps(current, indent=2, ensure_ascii=False)
        tmp = p.with_suffix(p.suffix + f".tmp.{os.getpid()}.{threading.get_ident()}")
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(str(tmp), str(p))
        except OSError:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError as _exc:
                _log.debug("save_mcp_skill_state ignored error: %s", _exc, exc_info=True)
            p.write_text(payload, encoding="utf-8")
        try:
            st_after = p.stat()
            _STATE_MEM_CACHE["key"] = (str(p), st_after.st_mtime_ns, st_after.st_size)
            _STATE_MEM_CACHE["data"] = dict(current)
        except OSError:
            _STATE_MEM_CACHE["key"] = None
            _STATE_MEM_CACHE["data"] = None
        return dict(current)


def get_source_snapshots() -> Dict[str, dict]:
    """Load per-source subfolder snapshots from dedicated mcp_skills_snapshots.json (keeps state file tiny)."""
    p = _repo_root() / SNAPSHOTS_FILE_PATH
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception as exc:
            _log.warning("Failed to read MCP snapshots file %s: %s", p, exc)
    # Fallback: legacy snapshots stored inside mcp_skills_state.json
    legacy = get_mcp_skill_state().get("source_snapshots")
    return dict(legacy) if isinstance(legacy, dict) else {}


def save_source_snapshots(snapshots: Dict[str, dict]) -> None:
    """Atomically persist per-source subfolder snapshots into dedicated mcp_skills_snapshots.json."""
    p = _repo_root() / SNAPSHOTS_FILE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(snapshots or {}, indent=2, ensure_ascii=False)
    tmp = p.with_suffix(p.suffix + f".tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(str(tmp), str(p))
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError as _exc:
            _log.debug("save_source_snapshots ignored error: %s", _exc, exc_info=True)
        p.write_text(payload, encoding="utf-8")


def get_mcp_skill_config() -> dict:
    """Read MCP skill configuration (merged with overlay runtime state)."""
    path = _config_path()
    default_cfg = {
        "enabled": True,
        "auto_sync_enabled": True,
        "sync_on_startup": True,
        "startup_delay_hours": DEFAULT_STARTUP_DELAY_HOURS,
        "sync_interval_hours": DEFAULT_SYNC_INTERVAL_HOURS,
        "sync_max_ram_gb": DEFAULT_SYNC_MAX_RAM_GB,
        "sync_auto_split_mb": DEFAULT_SYNC_AUTO_SPLIT_MB,
        "repo_url": DEFAULT_SKILL_REPO_URL,
        "local_path": DEFAULT_SKILL_LOCAL_PATH,
        "collection_name": DEFAULT_COLLECTION_NAME,
        "sources": [dict(s) for s in DEFAULT_SOURCES],
        "aosp_versions": [dict(v) for v in DEFAULT_AOSP_VERSIONS],
        "projects": [dict(p) for p in DEFAULT_PROJECTS],
        "last_sync": "",
        "indexed_count": 0,
    }
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                # Auto-backfill persistent UUIDs for legacy sources stored without one
                if isinstance(data.get("sources"), list) and data["sources"]:
                    import uuid as _uuid
                    backfilled = False
                    for s in data["sources"]:
                        if isinstance(s, dict) and not str(s.get("uuid") or "").strip():
                            s["uuid"] = str(_uuid.uuid4())
                            backfilled = True
                    if backfilled:
                        try:
                            path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
                        except OSError as _exc:
                            _log.debug("get_mcp_skill_config ignored error: %s", _exc, exc_info=True)
                default_cfg.update(data)
                # Ensure sources list exists
                if "sources" not in data or not data.get("sources"):
                    default_cfg["sources"] = [dict(s) for s in DEFAULT_SOURCES]
                # Merge or load custom AOSP versions
                if "aosp_versions" in data and isinstance(data["aosp_versions"], list) and data["aosp_versions"]:
                    known_ids = {v["id"] for v in DEFAULT_AOSP_VERSIONS}
                    merged_vers = [dict(v) for v in DEFAULT_AOSP_VERSIONS]
                    for custom in data["aosp_versions"]:
                        if isinstance(custom, dict) and custom.get("id") and custom["id"] not in known_ids:
                            merged_vers.append(custom)
                            known_ids.add(custom["id"])
                    default_cfg["aosp_versions"] = merged_vers
                # Load projects (editable & disable-only; always keep defaults)
                if "projects" in data and isinstance(data["projects"], list) and data["projects"]:
                    merged_projs = []
                    seen_pids = set()
                    for item in data["projects"]:
                        if isinstance(item, dict) and item.get("id"):
                            pid = str(item["id"]).strip().lower()
                            if pid and pid not in seen_pids:
                                merged_projs.append({
                                    "id": pid,
                                    "name": str(item.get("name") or pid).strip(),
                                    "enabled": bool(item.get("enabled", True)),
                                    "docs_path": str(item.get("docs_path") or "").strip(),
                                })
                                seen_pids.add(pid)
                    for dp in DEFAULT_PROJECTS:
                        if dp["id"] not in seen_pids:
                            merged_projs.append(dict(dp))
                    default_cfg["projects"] = merged_projs
        except Exception as _exc:
            _log.debug("get_mcp_skill_config ignored error: %s", _exc, exc_info=True)
    # Merge overlay dynamic state without modifying static config file
    state = get_mcp_skill_state()
    default_cfg.update(state)
    return default_cfg


def save_mcp_skill_config(cfg: dict) -> dict:
    """Save static MCP skill configuration (stripping dynamic runtime state)."""
    # Extract dynamic state if passed
    state_updates = {}
    cleaned = dict(cfg)
    for k in ["last_sync", "indexed_count"]:
        if k in cleaned:
            state_updates[k] = cleaned.pop(k)
    if state_updates:
        save_mcp_skill_state(state_updates)

    # Clean and validate custom AOSP versions if passed
    if "aosp_versions" in cleaned and isinstance(cleaned["aosp_versions"], list):
        sanitized_versions = []
        for v in cleaned["aosp_versions"]:
            if not isinstance(v, dict) or not v.get("id"):
                continue
            v_id = str(v["id"]).strip().lower()
            if not v_id:
                continue
            v_name = str(v.get("name") or v_id).strip()
            v_api = int(v["api_level"]) if v.get("api_level") else None
            is_auto = bool(v_id == "auto" or v.get("is_auto"))
            is_custom = bool(v_id not in {"auto", "a16", "a15", "a14", "a13", "a12"})
            sanitized_versions.append({
                "id": v_id,
                "name": v_name,
                "api_level": v_api,
                "is_auto": is_auto,
                "is_custom": is_custom,
            })
        cleaned["aosp_versions"] = sanitized_versions

    # Clean and validate projects if passed (edit & disable only — never delete existing projects)
    if "projects" in cleaned and isinstance(cleaned["projects"], list):
        existing_cfg = get_mcp_skill_config()
        existing_projs = {
            str(p["id"]).strip().lower(): dict(p)
            for p in (existing_cfg.get("projects") or DEFAULT_PROJECTS)
            if isinstance(p, dict) and p.get("id")
        }
        incoming_order = []
        seen_pids = set()
        for p in cleaned["projects"]:
            if not isinstance(p, dict) or not p.get("id"):
                continue
            p_id = re.sub(r"[^a-z0-9_\-]", "_", str(p["id"]).strip().lower()).strip("_")
            if not p_id or p_id in seen_pids:
                continue
            seen_pids.add(p_id)
            incoming_order.append({
                "id": p_id,
                "name": str(p.get("name") or p_id).strip(),
                "enabled": bool(p.get("enabled", True)),
                "docs_path": str(p.get("docs_path") or "").strip(),
            })
        # Preserve any previously saved project that was omitted (no deletion allowed)
        for pid, old_p in existing_projs.items():
            if pid not in seen_pids:
                incoming_order.append({
                    "id": pid,
                    "name": str(old_p.get("name") or pid).strip(),
                    "enabled": bool(old_p.get("enabled", False)),
                    "docs_path": str(old_p.get("docs_path") or "").strip(),
                })
        cleaned["projects"] = incoming_order

    # Clean and validate sources if passed
    removed_sources = []
    if "sources" in cleaned and isinstance(cleaned["sources"], list):
        prev_all_sources = get_all_configured_sources()
        public_sources = []
        private_sources = []
        kept_ids = set()
        for i, s in enumerate(cleaned["sources"]):
            if not isinstance(s, dict):
                continue
            local_path = str(s.get("local_path", "")).strip()
            if not local_path:
                continue
            name = str(s.get("name", "")).strip() or f"Source {i+1}"
            s_id = str(s.get("id", "")).strip()
            if not s_id:
                s_id = local_path.replace("\\", "/").rstrip("/").split("/")[-1].lower().replace("-", "_").replace(".", "_")
            kept_ids.add(s_id.lower())
            is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
            import uuid as _uuid
            s_uuid = str(s.get("uuid") or "").strip() or str(_uuid.uuid4())
            entry = {
                "uuid": s_uuid,
                "id": s_id,
                "name": name,
                "local_path": local_path,
                "repo_url": str(s.get("repo_url", "")).strip(),
                "project": str(s.get("project", "")).strip() or "aosp_aaos",
                "aosp_version": str(s.get("aosp_version", "")).strip(),
                "api_level": int(s.get("api_level")) if s.get("api_level") else None,
                "branch": str(s.get("branch", "")).strip(),
                "enabled": bool(s.get("enabled", True)),
                "visibility": "private" if is_priv else "public",
                "is_private": is_priv,
            }
            if is_priv:
                private_sources.append(entry)
            else:
                public_sources.append(entry)

        removed_sources = [ps for ps in prev_all_sources if str(ps.get("id", "")).lower() not in kept_ids]
        save_private_sources(private_sources)
        cleaned["sources"] = public_sources
        if public_sources and not cleaned.get("local_path"):
            cleaned["local_path"] = public_sources[0]["local_path"]
            cleaned["repo_url"] = public_sources[0]["repo_url"]

    # Read existing static config only
    path = _config_path()
    current = {}
    if path.is_file():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except Exception as _exc:
            _log.debug("save_mcp_skill_config ignored error: %s", _exc, exc_info=True)
    current.update(cleaned)
    for k in ["last_sync", "indexed_count"]:
        current.pop(k, None)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")

    # If any source was permanently deleted (not just disabled), purge its VectorDB chunks & hash cache.
    if removed_sources:
        try:
            purge_removed_sources(removed_sources)
        except Exception as _exc:
            _log.debug("save_mcp_skill_config ignored error: %s", _exc, exc_info=True)

    return get_mcp_skill_config()


def _vectordb_base_dir() -> Path:
    """Return active ChromaDB storage base directory.

    Uses custom `chroma.storage_dir` from `ai_vectordb.json` when configured;
    otherwise falls back to `<_repo_root()>/ai_agent/data` (keeping test patches
    of `_repo_root()` working seamlessly).
    """
    try:
        from .db import get_vector_db_config
    except ImportError:
        from db import get_vector_db_config
    raw = str((get_vector_db_config().get("chroma") or {}).get("storage_dir") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        if p.is_absolute():
            return p.resolve()
    return (_repo_root() / "ai_agent" / "data").resolve()


def purge_removed_sources(removed_sources: List[dict], collection_name: str = "telua_knowledge") -> dict:
    """Remove VectorDB chunks, hash cache entries, and any newly-empty shards for deleted sources."""
    if not removed_sources:
        return {"deleted_docs": 0, "dropped_shards": [], "purged_hashes": 0}
    try:
        from .db import (
            get_vector_db,
            get_vector_db_config,
            shard_key as _shard_key,
            shard_part_for_path as _shard_part_for_path,
        )
    except ImportError:
        from db import (
            get_vector_db,
            get_vector_db_config,
            shard_key as _shard_key,
            shard_part_for_path as _shard_part_for_path,
        )

    vdb = get_vector_db(base_dir=_vectordb_base_dir())
    backend = vdb.backend_name
    deleted_docs = 0
    dropped_shards = []
    affected_shards = set()
    removed_ids = []

    db_ok, _ = vdb.is_available()
    for src in removed_sources:
        s_id = str(src.get("id") or "").strip()
        if not s_id:
            continue
        removed_ids.append(s_id)
        proj = str(src.get("project") or "aosp_aaos")
        ver = str(src.get("aosp_version") or "")
        affected_shards.add((proj, ver, _shard_key(proj, ver)))
        if db_ok:
            try:
                deleted_docs += vdb.delete_by_source(
                    source_id=s_id,
                    project=proj,
                    aosp_version=ver,
                    collection_name=collection_name,
                )
            except Exception as _exc:
                _log.debug("purge_removed_sources ignored error: %s", _exc, exc_info=True)

    # Drop any affected shard that now has 0 docs remaining
    if db_ok and affected_shards:
        try:
            st = vdb.status(collection_name=collection_name)
            shard_counts = {sh["key"]: sh.get("doc_count", 0) for sh in (st.get("shards") or [])}
            for proj, ver, sk in affected_shards:
                if sk in shard_counts and shard_counts[sk] == 0:
                    if vdb.drop_shard(project=proj, aosp_version=ver, collection_name=collection_name):
                        dropped_shards.append(sk)
        except Exception as _exc:
            _log.debug("purge_removed_sources ignored error: %s", _exc, exc_info=True)

    # Purge hash cache entries for deleted sources so re-adding later indexes cleanly
    purged_hashes = 0
    if removed_ids:
        hashes = _load_skill_hashes(backend=backend)
        prefixes = tuple(f"skill_{sid}_" for sid in removed_ids)
        to_del = [k for k in hashes if k.startswith(prefixes)]
        for k in to_del:
            hashes.pop(k, None)
        purged_hashes = len(to_del)
        if purged_hashes:
            _save_skill_hashes(hashes, backend=backend)

    try:
        get_vectordb_disk_usage(refresh=True)
    except Exception as _exc:
        _log.debug("purge_removed_sources ignored error: %s", _exc, exc_info=True)

    return {
        "deleted_docs": deleted_docs,
        "dropped_shards": dropped_shards,
        "purged_hashes": purged_hashes,
    }


def prune_unused_vectordb_shards(collection_name: str = "telua_knowledge") -> dict:
    """Delete renamed or unused VectorDB shard folders (including their bm25s/ sidecars)
    that no longer correspond to any configured knowledge source, and purge orphan hash entries.
    """
    try:
        from .db import (
            get_vector_db,
            parse_shard_key as _parse_shard_key,
            parse_shard_part as _parse_shard_part,
            shard_key as _shard_key,
            strip_shard_part as _strip_shard_part,
        )
    except ImportError:
        from db import (
            get_vector_db,
            parse_shard_key as _parse_shard_key,
            parse_shard_part as _parse_shard_part,
            shard_key as _shard_key,
            strip_shard_part as _strip_shard_part,
        )

    sources = get_all_configured_sources()
    active_shards = set()
    active_source_ids = set()
    for s in sources:
        sid = str(s.get("id") or "").strip()
        if sid:
            active_source_ids.add(sid)
        proj = str(s.get("project") or "aosp_aaos").strip()
        ver = str(s.get("aosp_version") or "").strip()
        active_shards.add(_shard_key(proj, ver))

    # Built-in AI.md CLI reference indexes into default aosp_aaos shard when present
    if (_repo_root() / "AI.md").is_file():
        active_shards.add(_shard_key("aosp_aaos", ""))
        active_source_ids.add("telua_cli_ref")

    base_dir = _vectordb_base_dir()
    vdb = get_vector_db(base_dir=base_dir)
    backend = vdb.backend_name
    shards_dir = base_dir / "shards"

    dropped_shards: List[str] = []
    if shards_dir.is_dir():
        for child in sorted(shards_dir.iterdir()):
            if not child.is_dir():
                continue
            sk = child.name
            base_sk = _strip_shard_part(sk)
            if sk in active_shards or base_sk in active_shards:
                continue
            sp, sv = _parse_shard_key(sk)
            s_part = _parse_shard_part(sk)
            dropped = False
            try:
                drop_kw = {"project": sp, "aosp_version": sv, "collection_name": collection_name}
                if s_part > 0:
                    drop_kw["shard_part"] = s_part
                dropped = bool(vdb.drop_shard(**drop_kw))
            except Exception:
                dropped = False
            if child.exists():
                try:
                    shutil.rmtree(child, ignore_errors=True)
                    dropped = not child.exists()
                except OSError as _exc:
                    _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)
            if dropped or not child.exists():
                dropped_shards.append(sk)

    # Purge hash cache entries belonging to deleted/renamed source IDs or dropped shards
    purged_hashes = 0
    try:
        hashes = _load_skill_hashes(backend=backend)
        if hashes:
            active_prefixes = tuple(f"skill_{sid}_" for sid in active_source_ids)
            dropped_set = set(dropped_shards)
            to_del = []
            for k, val in hashes.items():
                val_shard = val.get("shard", "") if isinstance(val, dict) else ""
                if (val_shard and val_shard in dropped_set) or (
                    k.startswith("skill_") and active_prefixes and not k.startswith(active_prefixes)
                ):
                    to_del.append(k)
            for k in to_del:
                hashes.pop(k, None)
            purged_hashes = len(to_del)
            if purged_hashes:
                _save_skill_hashes(hashes, backend=backend)
    except Exception as _exc:
        _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)

    invalidate_skill_scan_cache()
    try:
        from .agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)
    db_usage = {}
    try:
        db_usage = get_vectordb_disk_usage(refresh=True)
    except Exception as _exc:
        _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)
    return {
        "dropped_shards": dropped_shards,
        "purged_hashes": purged_hashes,
        "active_shards": sorted(active_shards),
        "db_usage": db_usage,
    }


_AOSP_MARKER_DIRS = {"frameworks", "packages", "hardware", "vendor", "system", "build", "device", "prebuilts", "external"}
_AOSP_HEAVY_SKIP_DIRS = {
    "out", "prebuilts", "external", "cts", "sdk", "art", "dalvik", "bionic",
    "kernel", "ndk", "toolchain", "developers", "development", "test", "tools",
    "bootable", "pdk", "libcore", "compatibility", "gts", "vts", "sts",
}
_AOSP_RECOMMENDED_RELPATHS = [
    ("packages/services/Car", "CarService, CarManager, AAOS core"),
    ("packages/apps", "System & OEM apps"),
    ("packages/modules", "Mainline modules"),
    ("frameworks/opt", "Optional framework libraries"),
    ("frameworks/base/services", "SystemServer & core framework services"),
    ("frameworks/av", "Media / AV framework"),
    ("frameworks/native", "Native Binder / SurfaceFlinger"),
    ("hardware/interfaces", "AIDL / HIDL HAL interfaces"),
    ("system/core", "Core system daemons & init"),
    ("system/sepolicy", "SELinux policies"),
    ("device", "Device configs & overlays"),
]


def _estimate_indexable_dir_size(
    path: Path,
    *,
    deadline: Optional[float] = None,
    max_file_bytes: int = 2 * 1024 * 1024,
) -> Tuple[int, int, bool]:
    """Fast iterative size & file-count scan of indexable (`SKILL_VALID_EXTS`) files under `path`.

    Skips `SKILL_IGNORE_DIRS`, hidden dirs, and symlinks so numbers match actual VectorDB sync.
    Returns ``(total_bytes, file_count, timed_out)``.
    """
    if not path.is_dir():
        return 0, 0, False
    total_bytes = 0
    file_count = 0
    stack = [str(path)]
    ignore_low = {d.lower() for d in SKILL_IGNORE_DIRS}
    while stack:
        if deadline is not None and time.monotonic() >= deadline:
            return total_bytes, file_count, True
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if name.lower() not in ignore_low:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            ext = os.path.splitext(name)[1].lower()
                            if ext not in SKILL_VALID_EXTS:
                                continue
                            sz = entry.stat(follow_symlinks=False).st_size
                            if sz <= max_file_bytes:
                                total_bytes += sz
                                file_count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, file_count, False


def discover_aosp_subfolders(
    root_path: str,
    base_project: str = "aosp_aaos",
    base_version: str = "",
    max_size_mb: int = 0,
    max_depth: int = 3,
) -> Tuple[Optional[dict], str]:
    """Subfolder discovery for splitting a large AOSP/code tree into isolated Knowledge Sources & shards.

    When ``max_size_mb > 0`` (e.g. 40 MB), estimates indexable code/doc size per subfolder and
    recursively splits any non-heavy folder exceeding ``max_size_mb`` (up to ``max_depth`` levels)
    so each resulting ChromaDB shard stays compact (~300–400 MB) and fast to repair/re-sync.
    """
    raw = str(root_path or "").strip()
    if not raw:
        return None, "Please enter a local folder path first (e.g. /home/dev/aosp_a16)."

    p = Path(raw)
    if not p.is_dir():
        p = (_repo_root() / raw).resolve()
    if not p.is_dir():
        return None, f"Directory not found on disk: {raw}"

    p = p.resolve()
    detected = detect_aosp_version_from_path(p)
    clean_proj = re.sub(r"[^a-z0-9_\-]", "_", str(base_project or "aosp_aaos").strip().lower()).strip("_") or "aosp_aaos"
    if clean_proj == "__manage__":
        clean_proj = "aosp_aaos"
    eff_ver = str(base_version or "").strip().lower()
    if eff_ver in ("", "auto", "__manage__", "custom"):
        eff_ver = str(detected.get("aosp_version") or "").strip().lower()

    try:
        limit_mb = max(0, min(int(max_size_mb or 0), 2000))
    except (TypeError, ValueError):
        limit_mb = 0
    limit_bytes = limit_mb * 1024 * 1024
    max_split_depth = max(1, min(int(max_depth or 3), 5))
    scan_deadline = time.monotonic() + 8.0 if limit_mb > 0 else None
    ignore_low = {d.lower() for d in SKILL_IGNORE_DIRS}

    existing_paths = set()
    for s in get_all_configured_sources():
        rp = str(s.get("resolved_path") or "").strip()
        if rp:
            try:
                existing_paths.add(str(Path(rp).resolve()).lower())
            except Exception:
                existing_paths.add(rp.lower())

    top_dirs = []
    try:
        with os.scandir(str(p)) as it:
            for entry in it:
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                top_dirs.append(entry.name)
    except OSError as exc:
        return None, f"Cannot list directory '{p}': {exc}"

    top_set = set(top_dirs)
    is_aosp = len(top_set & _AOSP_MARKER_DIRS) >= 2
    root_label = p.name or "source"
    candidates: List[dict] = []
    seen_rel = set()
    try:
        from .db import shard_key as _shard_key
    except ImportError:
        from db import shard_key as _shard_key

    def _make_candidate_entry(
        rel_norm: str,
        full: Path,
        recommended: bool,
        heavy: bool,
        reason: str,
        *,
        size_bytes: Optional[int] = None,
        file_count: Optional[int] = None,
        auto_split: bool = False,
        over_limit: bool = False,
    ) -> dict:
        slug = re.sub(r"[^a-z0-9_]+", "_", rel_norm.lower()).strip("_")
        # Preserve tail segments when deep paths exceed 28 chars so sibling shards never collide
        if len(slug) > 28:
            parts = [pt for pt in rel_norm.lower().split("/") if pt]
            tail = "_".join(re.sub(r"[^a-z0-9]+", "", pt)[:10] for pt in parts[-3:])
            short_slug = tail[:28].strip("_") or slug[:28].strip("_") or "sub"
        else:
            short_slug = slug or "sub"
        shard_proj = f"{clean_proj}_{short_slug}"
        est_vdb_human = _format_bytes(int(size_bytes * 9)) if size_bytes is not None and size_bytes > 0 else ""
        return {
            "rel_path": rel_norm,
            "full_path": str(full),
            "suggested_name": f"{root_label} · {rel_norm}",
            "suggested_id": re.sub(r"[^a-z0-9_]+", "_", f"{root_label}_{rel_norm}".lower()).strip("_")[:64],
            "suggested_shard_project": shard_proj,
            "isolated_shard_key": _shard_key(shard_proj, eff_ver),
            "shared_shard_key": _shard_key(clean_proj, eff_ver),
            "recommended": recommended,
            "heavy": heavy,
            "reason": reason,
            "already_added": str(full).lower() in existing_paths,
            "size_bytes": size_bytes,
            "size_human": _format_bytes(size_bytes) if size_bytes is not None else "",
            "file_count": file_count,
            "est_vdb_human": est_vdb_human,
            "auto_split": auto_split,
            "over_limit": over_limit,
        }

    def _add_candidate(rel: str, recommended: bool, heavy: bool, reason: str, _depth: int = 0, _auto_split: bool = False):
        rel_norm = rel.replace("\\", "/").strip("/")
        if not rel_norm or rel_norm in seen_rel:
            return
        full = (p / rel_norm).resolve()
        if not full.is_dir():
            return

        if limit_mb <= 0 or heavy:
            seen_rel.add(rel_norm)
            candidates.append(_make_candidate_entry(rel_norm, full, recommended, heavy, reason))
            return

        sz_b, f_cnt, timed_out = _estimate_indexable_dir_size(full, deadline=scan_deadline)
        # Skip empty folders generated during recursive auto-splitting
        if _auto_split and f_cnt == 0:
            return

        if sz_b > limit_bytes and _depth < max_split_depth and not timed_out:
            child_dirs = []
            try:
                with os.scandir(str(full)) as cit:
                    for ce in cit:
                        if ce.name.startswith(".") or ce.is_symlink():
                            continue
                        if ce.is_dir(follow_symlinks=False) and ce.name.lower() not in ignore_low:
                            child_dirs.append(ce.name)
            except OSError:
                child_dirs = []
            # Recursively split when folder has manageable immediate children (1..30)
            if 1 <= len(child_dirs) <= 30:
                before_len = len(candidates)
                for cn in sorted(child_dirs):
                    _add_candidate(
                        f"{rel_norm}/{cn}",
                        recommended=recommended,
                        heavy=False,
                        reason=f"Auto-split from {rel_norm} (>{limit_mb} MB)",
                        _depth=_depth + 1,
                        _auto_split=True,
                    )
                if len(candidates) > before_len:
                    return

        seen_rel.add(rel_norm)
        candidates.append(_make_candidate_entry(
            rel_norm,
            full,
            recommended=(recommended and f_cnt > 0),
            heavy=heavy,
            reason=reason,
            size_bytes=sz_b,
            file_count=f_cnt,
            auto_split=_auto_split,
            over_limit=(sz_b > limit_bytes),
        ))

    if is_aosp:
        # 1. Curated AOSP engineering domain subfolders
        covered_tops = set()
        for rel, desc in _AOSP_RECOMMENDED_RELPATHS:
            if (p / rel).is_dir():
                _add_candidate(rel, recommended=True, heavy=False, reason=desc)
                covered_tops.add(rel.split("/")[0])

        # 1b. Expand vendor/<oem_dir> children as recommended OEM vendor subfolders
        vendor_dir = p / "vendor"
        if vendor_dir.is_dir():
            try:
                v_children = sorted(
                    e.name for e in os.scandir(str(vendor_dir))
                    if not e.name.startswith(".") and e.is_dir(follow_symlinks=False)
                )
            except OSError:
                v_children = []
            if v_children:
                for vc in v_children:
                    _add_candidate(f"vendor/{vc}", recommended=True, heavy=False, reason="OEM / vendor implementation")
                covered_tops.add("vendor")

        # 2. Remaining top-level directories (mark heavy/noisy AOSP dirs clearly)
        for td_name in sorted(top_dirs):
            if td_name in covered_tops:
                continue
            low = td_name.lower()
            if low in _AOSP_HEAVY_SKIP_DIRS:
                _add_candidate(td_name, recommended=False, heavy=True, reason="Heavy / noisy AOSP dir — skip unless needed")
            else:
                _add_candidate(td_name, recommended=False, heavy=False, reason="Optional AOSP top-level folder")
    else:
        ignore_non_aosp = {"node_modules", "__pycache__", "out", "dist", "build", "target", "venv"}
        for td_name in sorted(top_dirs):
            low = td_name.lower()
            is_heavy = low in ignore_non_aosp or low in _AOSP_HEAVY_SKIP_DIRS or low in ignore_low
            _add_candidate(
                td_name,
                recommended=not is_heavy,
                heavy=is_heavy,
                reason="Build/test/vendor folder — usually skip" if is_heavy else "Subfolder",
            )

    total_bytes = sum(int(c.get("size_bytes") or 0) for c in candidates if c.get("size_bytes") is not None)
    return {
        "root_path": str(p),
        "root_name": root_label,
        "is_aosp": is_aosp,
        "base_project": clean_proj,
        "detected_version": eff_ver,
        "max_size_mb": limit_mb,
        "total_size_bytes": total_bytes,
        "total_size_human": _format_bytes(total_bytes) if total_bytes > 0 else "",
        "subfolders": candidates,
        "recommended_count": sum(1 for c in candidates if c["recommended"] and not c["already_added"]),
    }, ""


def resolve_project_docs_dir(project_id: str = "") -> Optional[Path]:
    """Resolve the active Sphinx docs directory for a project (used by AI Agent & tel docs).

    Lookup order:
      1. Project's configured `docs_path` in mcp_skills_config.json
      2. Default `./docs` under repo root if it contains Sphinx markers (index.rst/metadata.json/conf.py)
    """
    root = _repo_root()
    cfg = get_mcp_skill_config()
    pid = str(project_id or "").strip().lower()
    for p in (cfg.get("projects") or []):
        if not isinstance(p, dict):
            continue
        if pid and str(p.get("id", "")).strip().lower() != pid:
            continue
        dp = str(p.get("docs_path") or "").strip()
        if dp:
            # Preserve POSIX paths like /home/... without mangling on Windows
            if os.name == "nt" and dp.startswith("/"):
                return Path(dp)
            cand = Path(dp)
            return cand.resolve() if cand.is_absolute() else (root / dp).resolve()
        if pid:
            break
    # Fallback: ./docs if it is a Sphinx docs directory
    default_docs = (root / "docs").resolve()
    if default_docs.is_dir() and any((default_docs / f).is_file() for f in ("index.rst", "metadata.json", "conf.py")):
        return default_docs
    return None


def resolve_skill_dir() -> Path:
    """Resolve primary skill directory (backward-compatible)."""
    cfg = get_mcp_skill_config()
    rel = cfg.get("local_path") or DEFAULT_SKILL_LOCAL_PATH
    root = _repo_root()
    p = Path(rel)
    if not p.is_dir():
        p = (root / rel).resolve()
    if p.is_dir():
        return p
    candidates = [
        root / "repos" / "telua_skill" / "Java_Android",
        root / "telua_skill" / "Java_Android",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return p


def get_all_configured_sources() -> List[dict]:
    """Return all configured sources (public config + private overlay) with resolution status."""
    cfg = get_mcp_skill_config()
    public_sources = cfg.get("sources") or DEFAULT_SOURCES
    private_sources = get_private_sources()

    # Combine public and private sources
    seen_ids = set()
    combined = []
    # Private sources come first or override matching IDs
    for s in private_sources:
        s_copy = dict(s)
        s_copy["visibility"] = "private"
        s_copy["is_private"] = True
        combined.append(s_copy)
        seen_ids.add(s_copy.get("id"))

    for s in public_sources:
        if s.get("id") not in seen_ids:
            s_copy = dict(s)
            s_copy["visibility"] = s_copy.get("visibility", "public")
            s_copy["is_private"] = (s_copy.get("visibility") == "private")
            combined.append(s_copy)
            seen_ids.add(s_copy.get("id"))

    sources = combined
    root = _repo_root()
    result = []

    for s in sources:
        rel = str(s.get("local_path", "")).strip()
        # 1. Try absolute or direct path
        p = Path(rel)
        if not p.is_dir():
            # 2. Try relative to repo root
            p = (root / rel).resolve()
        if not p.is_dir():
            # 3. Try under repos/
            for cand in [root / rel, root / "repos" / rel]:
                if cand.is_dir():
                    p = cand.resolve()
                    break

        exists = p.is_dir()
        s_id = s.get("id") or (p.name if exists else (rel.replace("\\", "/").rstrip("/").split("/")[-1] or "source"))
        raw_proj = str(s.get("project", "")).strip()
        raw_ver = str(s.get("aosp_version", "")).strip()
        raw_api = s.get("api_level")
        raw_br = str(s.get("branch", "")).strip()
        # Only inspect parent version_defaults.mk / .git/HEAD when metadata is missing
        if exists and (not raw_proj or not raw_ver):
            detected = detect_aosp_version_from_path(p)
        else:
            detected = {}
        default_proj = _DEFAULT_PROJECT_BY_SOURCE_ID.get(s_id, "aosp_aaos")
        final_proj = raw_proj or detected.get("project") or default_proj
        final_ver = raw_ver or detected.get("aosp_version") or ""
        final_api = raw_api or detected.get("api_level")
        final_br = raw_br or detected.get("branch") or ""

        result.append({
            "uuid": str(s.get("uuid") or "").strip(),
            "id": s_id,
            "name": s.get("name") or s_id,
            "repo_url": s.get("repo_url", ""),
            "local_path": rel,
            "project": final_proj,
            "aosp_version": final_ver,
            "api_level": final_api,
            "branch": final_br,
            "enabled": s.get("enabled", True),
            "visibility": s.get("visibility", "public"),
            "is_private": bool(s.get("visibility") == "private" or s.get("is_private")),
            "exists": exists,
            "resolved_path": str(p) if exists else "",
            "dir": p if exists else None,
        })
    return result


def _dir_size_bytes(path: Path, exclude_names: set = None) -> int:
    """Fast iterative directory size calculation (never follows symlinks)."""
    if not path.is_dir():
        return 0
    total = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if exclude_names and entry.name in exclude_names:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            # On POSIX, sparse files (e.g. corrupted HNSW link_lists.bin) can report TB st_size;
                            # prefer actual allocated disk blocks when available.
                            blocks_b = getattr(st, "st_blocks", 0) * 512
                            total += min(st.st_size, blocks_b) if blocks_b > 0 else st.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _format_bytes(n: int) -> str:
    """Format byte count as human-readable B / KB / MB / GB."""
    val = float(max(0, int(n or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{int(val)} B" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return "0 B"


def _sqlite_shard_source_chunks(shard_dir: Path) -> Dict[str, int]:
    """Read exact chunk counts grouped by `source_id` directly from chroma.sqlite3 (read-only, <2ms)."""
    sqlite_file = shard_dir / "chroma.sqlite3"
    if not sqlite_file.is_file():
        return {}
    import sqlite3
    from urllib.parse import quote as _url_quote
    conn = None
    try:
        uri = f"file:{_url_quote(str(sqlite_file.resolve()))}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        rows = conn.execute(
            """
            SELECT string_value, COUNT(*)
            FROM embedding_metadata
            WHERE key = 'source_id' AND string_value IS NOT NULL AND string_value != ''
            GROUP BY string_value
            """
        ).fetchall()
        return {str(r[0]): int(r[1]) for r in rows if r and r[0] and int(r[1] or 0) > 0}
    except Exception:
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception as _exc:
                _log.debug("_sqlite_shard_source_chunks ignored error: %s", _exc, exc_info=True)


_DB_USAGE_BG_LOCK = threading.Lock()
_DB_USAGE_BG_RUNNING = False


def _disk_shard_count(base_dir: Optional[Path] = None) -> int:
    """O(1) count of shard folders containing chroma.sqlite3 (single-level scandir, <1ms)."""
    shards_dir = (base_dir or _vectordb_base_dir()) / "shards"
    if not shards_dir.is_dir():
        return 0
    try:
        return sum(1 for c in shards_dir.iterdir() if c.is_dir() and (c / "chroma.sqlite3").is_file())
    except OSError:
        return -1


def _start_bg_usage_refresh() -> None:
    """Trigger a single background db_usage refresh so callers never block on disk scan."""
    global _DB_USAGE_BG_RUNNING
    with _DB_USAGE_BG_LOCK:
        if _DB_USAGE_BG_RUNNING:
            return
        _DB_USAGE_BG_RUNNING = True

        def _bg_refresh_usage():
            global _DB_USAGE_BG_RUNNING
            try:
                get_vectordb_disk_usage(refresh=True, allow_scan=True)
            except Exception as _exc:
                _log.debug("_bg_refresh_usage ignored error: %s", _exc, exc_info=True)
            finally:
                with _DB_USAGE_BG_LOCK:
                    _DB_USAGE_BG_RUNNING = False

        threading.Thread(target=_bg_refresh_usage, name="telua-db-usage-bg", daemon=True).start()


def get_vectordb_disk_usage(refresh: bool = False, allow_scan: bool = True) -> dict:
    """Return disk usage of local VectorDB shards, BM25s sidecars, and per-source proportional share.

    - Fast path (refresh=False): reads cached `db_usage` directly from
      `config/overlay/ai_agent/mcp_skills_state.json` without scanning disk.
    - When `allow_scan=False` (used by `?lite=1` UI endpoints) and no cached snapshot exists yet,
      returns an immediate empty placeholder in <1ms and triggers a single background refresh
      thread so the UI never stalls on large VectorDB shards or HGFS.
    - Refresh path (refresh=True, or `allow_scan=True` on first run): computes sizes
      via iterative os.scandir + read-only SQLite chunk counts and persists into `mcp_skills_state.json`.
    """
    global _DB_USAGE_BG_RUNNING
    if not refresh:
        try:
            cached = get_mcp_skill_state().get("db_usage")
            if (
                isinstance(cached, dict)
                and "total_bytes" in cached
                and isinstance(cached.get("per_shard"), dict)
                and isinstance(cached.get("per_source"), dict)
            ):
                # Stale-shard detection: a hard-killed sync (OOM / crash / Ctrl-C) never
                # reaches the end-of-sync refresh, leaving the cached snapshot blind to
                # newly created shard folders. Compare cached shard_count against a <1ms
                # single-level scandir; on mismatch serve the stale snapshot with
                # pending_scan=True and refresh it in the background.
                disk_shards = _disk_shard_count()
                cached_shards = int(cached.get("shard_count") or 0)
                if disk_shards >= 0 and disk_shards != cached_shards:
                    out = dict(cached)
                    out["pending_scan"] = True
                    out["stale_cache"] = True
                    _start_bg_usage_refresh()
                    return out
                return cached
        except Exception as _exc:
            _log.debug("get_vectordb_disk_usage ignored error: %s", _exc, exc_info=True)
        if not allow_scan:
            _start_bg_usage_refresh()
            return {
                "total_bytes": 0,
                "total_human": "0 B",
                "vectordb_bytes": 0,
                "vectordb_human": "0 B",
                "bm25_bytes": 0,
                "bm25_human": "0 B",
                "shard_count": 0,
                "per_shard": {},
                "per_source": {},
                "pending_scan": True,
            }

    base_dir = _vectordb_base_dir()
    shards_dir = base_dir / "shards"
    per_shard: Dict[str, dict] = {}
    per_source: Dict[str, dict] = {}
    total_vdb = 0
    total_bm25 = 0

    if shards_dir.is_dir():
        for child in sorted(shards_dir.iterdir()):
            if not child.is_dir():
                continue
            sk = child.name
            bm25_b = _dir_size_bytes(child / "bm25s")
            vdb_b = _dir_size_bytes(child, exclude_names={"bm25s"})
            sh_total = vdb_b + bm25_b
            total_vdb += vdb_b
            total_bm25 += bm25_b

            src_chunks = _sqlite_shard_source_chunks(child)
            total_chunks = sum(src_chunks.values())
            shared_count = len(src_chunks)
            if total_chunks > 0:
                for sid, cnt in src_chunks.items():
                    ratio = cnt / float(total_chunks)
                    sv_b = int(round(vdb_b * ratio))
                    sb_b = int(round(bm25_b * ratio))
                    per_source[f"{sk}::{sid}"] = {
                        "vectordb_bytes": sv_b,
                        "vectordb_human": _format_bytes(sv_b),
                        "bm25_bytes": sb_b,
                        "bm25_human": _format_bytes(sb_b),
                        "total_bytes": sv_b + sb_b,
                        "total_human": _format_bytes(sv_b + sb_b),
                        "chunks": cnt,
                        "shared_with": shared_count,
                    }

            per_shard[sk] = {
                "vectordb_bytes": vdb_b,
                "vectordb_human": _format_bytes(vdb_b),
                "bm25_bytes": bm25_b,
                "bm25_human": _format_bytes(bm25_b),
                "total_bytes": sh_total,
                "total_human": _format_bytes(sh_total),
                "source_count": shared_count,
                "total_chunks": total_chunks,
            }

    legacy_db = base_dir / "chroma.sqlite3"
    if legacy_db.is_file():
        try:
            total_vdb += legacy_db.stat().st_size
        except OSError as _exc:
            _log.debug("get_vectordb_disk_usage ignored error: %s", _exc, exc_info=True)

    grand_total = total_vdb + total_bm25
    usage = {
        "total_bytes": grand_total,
        "total_human": _format_bytes(grand_total),
        "vectordb_bytes": total_vdb,
        "vectordb_human": _format_bytes(total_vdb),
        "bm25_bytes": total_bm25,
        "bm25_human": _format_bytes(total_bm25),
        "shard_count": len(per_shard),
        "per_shard": per_shard,
        "per_source": per_source,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        save_mcp_skill_state({"db_usage": usage})
    except Exception as _exc:
        _log.debug("get_vectordb_disk_usage ignored error: %s", _exc, exc_info=True)
    return usage


# SOURCE_SYNC_* constants are imported from ai_defaults (Single Source of Truth)


def _recover_stale_sync_statuses() -> None:
    """Clear IS_SYNC flags left behind by a hard-killed sync (OOM / crash / Ctrl-C).

    A sync that never reaches its end-of-run status update leaves every source stuck
    in IS_SYNC forever. When no sync is actually running, recompute each stuck source
    from real chunk counts in the shards (same logic as the cancel path).
    """
    try:
        raw = get_mcp_skill_state().get("source_sync_status")
        if not isinstance(raw, dict) or not raw:
            return
        stuck = {str(k): str(v) for k, v in raw.items() if v == SOURCE_SYNC_IS_SYNC}
        if not stuck:
            return
        # A live sync owns these flags — never touch them while it is running.
        # Read _SYNC_PROGRESS directly (never call get_sync_progress(), which calls
        # get_source_sync_statuses() -> _recover_stale_sync_statuses() -> infinite recursion).
        with _SYNC_STATE_LOCK:
            sync_running = bool(_SYNC_PROGRESS.get("running"))
        if _CHROMA_LOCK.locked() or sync_running:
            return
        usage = get_vectordb_disk_usage(refresh=False, allow_scan=False)
        per_source = (usage or {}).get("per_source") or {}
        recovered = {}
        for sid in stuck:
            has_chunks = any(
                k.endswith(f"::{sid}") and int((v or {}).get("chunks") or 0) > 0
                for k, v in per_source.items()
            )
            recovered[sid] = SOURCE_SYNC_READY if has_chunks else SOURCE_SYNC_NOT_SYNCED
        set_source_sync_statuses(recovered)
        _log.info("Recovered %d stale IS_SYNC status(es) after interrupted sync: %s",
                  len(recovered), ", ".join(sorted(recovered)))
    except Exception as _exc:
        _log.debug("_recover_stale_sync_statuses ignored error: %s", _exc, exc_info=True)


def get_source_sync_statuses() -> Dict[str, str]:
    """Return persisted per-source sync status map (`NOT_SYNCED` | `IS_SYNC` | `READY` | `ERROR`)."""
    try:
        raw = get_mcp_skill_state().get("source_sync_status")
        if isinstance(raw, dict):
            out = {str(k): str(v) for k, v in raw.items() if k and v}
            if any(v == SOURCE_SYNC_IS_SYNC for v in out.values()):
                _recover_stale_sync_statuses()
                raw = get_mcp_skill_state().get("source_sync_status")
                if isinstance(raw, dict):
                    out = {str(k): str(v) for k, v in raw.items() if k and v}
            return out
    except Exception as _exc:
        _log.debug("get_source_sync_statuses ignored error: %s", _exc, exc_info=True)
    return {}


def get_source_sync_status(source_id: str, *, has_data: bool = False) -> str:
    """Single canonical getter for one source's live sync status (shared by GUI, AI Agent, and MCP)."""
    sid = str(source_id or "").strip()
    if not sid:
        return SOURCE_SYNC_NOT_SYNCED
    saved = get_source_sync_statuses().get(sid)
    return _resolve_effective_source_sync_status(sid, saved, has_data)


def set_source_sync_statuses(updates: Dict[str, str]) -> None:
    """Single canonical setter for per-source sync statuses.

    Keeps in-memory `_ACTIVE_SYNCING_SOURCES`, persisted `mcp_skills_state.json`,
    and AI Agent search cache 100% synchronized.
    """
    if not updates:
        return
    clean = {str(k).strip(): str(v).strip() for k, v in updates.items() if k and v}
    if not clean:
        return
    any_became_ready = False
    with _SYNC_STATE_LOCK:
        for sid, st in clean.items():
            if st == SOURCE_SYNC_IS_SYNC:
                _ACTIVE_SYNCING_SOURCES.add(sid)
            else:
                _ACTIVE_SYNCING_SOURCES.discard(sid)
                if st == SOURCE_SYNC_READY:
                    any_became_ready = True
    try:
        raw_cur = get_mcp_skill_state().get("source_sync_status")
        cur = {str(k): str(v) for k, v in raw_cur.items() if k and v} if isinstance(raw_cur, dict) else {}
        cur.update(clean)
        save_mcp_skill_state({"source_sync_status": cur})
    except Exception as _exc:
        _log.debug("set_source_sync_statuses ignored error: %s", _exc, exc_info=True)
    if any_became_ready:
        try:
            from .agent_tools import invalidate_search_knowledge_cache
            invalidate_search_knowledge_cache()
        except Exception as _exc:
            _log.debug("set_source_sync_statuses ignored error: %s", _exc, exc_info=True)


def set_source_sync_status(source_id: str, status: str) -> None:
    """Single canonical setter for one source's sync status (`IS_SYNC` | `READY` | `NOT_SYNCED` | `ERROR`)."""
    sid = str(source_id or "").strip()
    st = str(status or "").strip()
    if sid and st:
        set_source_sync_statuses({sid: st})


def get_source_last_synced_map() -> Dict[str, str]:
    """Return persisted per-source last VectorDB sync timestamp map (`{source_id: 'YYYY-MM-DD HH:MM:SS'}`)."""
    try:
        raw = get_mcp_skill_state().get("source_last_synced")
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items() if k and v}
    except Exception as _exc:
        _log.debug("get_source_last_synced_map ignored error: %s", _exc, exc_info=True)
    return {}


def set_source_last_synced(updates: Dict[str, str]) -> None:
    """Persist per-source last VectorDB sync timestamps."""
    if not updates:
        return
    clean = {str(k).strip(): str(v).strip() for k, v in updates.items() if k and v}
    if not clean:
        return
    try:
        raw_cur = get_mcp_skill_state().get("source_last_synced")
        cur = {str(k): str(v) for k, v in raw_cur.items() if k and v} if isinstance(raw_cur, dict) else {}
        cur.update(clean)
        save_mcp_skill_state({"source_last_synced": cur})
    except Exception as _exc:
        _log.debug("set_source_last_synced ignored error: %s", _exc, exc_info=True)


def _is_skill_priority_source(src: dict) -> bool:
    sid = str(src.get("id") or "").strip().lower()
    name = str(src.get("name") or "").strip().lower()
    lpath = str(src.get("local_path") or "").strip().lower()
    if sid in ("telua_skill", "claude_code_java", "telua_cli_ref"):
        return True
    return ("skill" in sid) or ("skill" in name) or ("telua_skill" in lpath)


def _source_sync_priority_key(src: dict, cached_sizes: Dict[str, dict]) -> Tuple[int, int, str]:
    """Sort key prioritizing skill sources first, then docs/small sources, then large codebases."""
    sid = str(src.get("id") or "").strip()
    est_b = int((cached_sizes.get(sid) or {}).get("bytes") or 0)
    if _is_skill_priority_source(src):
        return (0, est_b, sid)
    if 0 < est_b <= 10 * 1024 * 1024:
        return (1, est_b, sid)
    low = f"{sid} {src.get('name', '')} {src.get('project', '')}".lower()
    if any(k in low for k in ("doc", "guide", "rule", "confluence", "wiki", "work_experience", "playbook", "lesson")):
        return (1, est_b, sid)
    return (2, est_b if est_b > 0 else 10**12, sid)


def _resolve_effective_source_sync_status(
    sid: str,
    saved_status: Optional[str],
    has_data: bool,
) -> str:
    """Compute live per-source sync status, never showing stale IS_SYNC for non-active sources.

    - Only sources currently in `_ACTIVE_SYNCING_SOURCES` (while `_SYNC_PROGRESS['running']` is True)
      are reported as `IS_SYNC`.
    - Stale `IS_SYNC` left on disk from an earlier crash/restart or queued/already-finished source
      self-heals to `READY` (if indexed data exists) or `NOT_SYNCED`.
    """
    with _SYNC_STATE_LOCK:
        is_running = bool(_SYNC_PROGRESS.get("running"))
        active_now = set(_ACTIVE_SYNCING_SOURCES)
    if is_running and sid in active_now:
        return SOURCE_SYNC_IS_SYNC
    if saved_status == SOURCE_SYNC_IS_SYNC:
        return SOURCE_SYNC_READY if has_data else SOURCE_SYNC_NOT_SYNCED
    if saved_status:
        return saved_status
    return SOURCE_SYNC_READY if has_data else SOURCE_SYNC_NOT_SYNCED


def check_matching_sources_sync_status(
    project: str = "",
    aosp_version: str = "",
    source_id: str = "",
) -> Dict[str, List[dict]]:
    """Inspect sync statuses (`IS_SYNC`, `NOT_SYNCED`, `READY`, `ERROR`) of enabled sources matching a query filter."""
    out: Dict[str, List[dict]] = {"syncing": [], "not_synced": [], "ready": [], "error": []}
    try:
        p_f = str(project or "").strip().lower()
        v_f = str(aosp_version or "").strip().lower()
        s_f = str(source_id or "").strip().lower()
        statuses = get_source_sync_statuses()
        usage = get_vectordb_disk_usage(refresh=False, allow_scan=False)
        per_source = (usage or {}).get("per_source") or {}
        for s in get_all_configured_sources():
            if not bool(s.get("enabled", True)):
                continue
            sid = str(s.get("id") or "").strip()
            sp = str(s.get("project") or "aosp_aaos").strip().lower()
            sv = str(s.get("aosp_version") or "").strip().lower()
            if s_f and sid.lower() != s_f:
                continue
            if p_f and sp != p_f:
                continue
            if v_f and sv and sv != v_f:
                continue
            has_chunks = any(
                k.endswith(f"::{sid}") and int((v or {}).get("chunks") or 0) > 0
                for k, v in per_source.items()
            )
            st = get_source_sync_status(sid, has_data=has_chunks)
            entry = {"id": sid, "name": str(s.get("name") or sid), "status": st, "has_data": has_chunks}
            if st == SOURCE_SYNC_IS_SYNC:
                out["syncing"].append(entry)
                if has_chunks:
                    # Completed shard parts are already queryable even while remaining parts sync
                    out["ready"].append(entry)
            elif st == SOURCE_SYNC_NOT_SYNCED:
                out["not_synced"].append(entry)
            elif st == SOURCE_SYNC_ERROR:
                out["error"].append(entry)
            else:
                out["ready"].append(entry)
    except Exception as _exc:
        _log.debug("check_matching_sources_sync_status ignored error: %s", _exc, exc_info=True)
    return out


def serialize_mcp_source(s: dict, count_map: dict = None, disk_usage: dict = None) -> dict:
    """Serialize a configured source dict for JSON API responses (including VectorDB & BM25s paths and per-source disk sizes)."""
    try:
        from .db import shard_key as _shard_key
    except ImportError:
        from db import shard_key as _shard_key

    proj = s.get("project", "aosp_aaos")
    ver = s.get("aosp_version", "")
    sk = _shard_key(proj, ver)
    vdb_dir = (_vectordb_base_dir() / "shards" / sk).resolve()
    bm25_dir = vdb_dir / "bm25s"
    try:
        vdb_rel = vdb_dir.relative_to(_repo_root().resolve()).as_posix()
        bm25_rel = bm25_dir.relative_to(_repo_root().resolve()).as_posix()
    except ValueError:
        vdb_rel = str(vdb_dir)
        bm25_rel = str(bm25_dir)
    per_shard_map = (disk_usage or {}).get("per_shard") or {}
    per_source_map = (disk_usage or {}).get("per_source") or {}
    # Match both unsplit base shard (`sk`) and auto-split part shards (`sk__p1`, `sk__p2`, ...)
    part_prefix = f"{sk}__p"
    matched_shard_keys = [
        k for k in sorted(per_shard_map.keys())
        if k == sk or (k.startswith(part_prefix) and k[len(part_prefix):].isdigit())
    ]
    matched_src_entries = [
        (k, per_source_map[f"{k}::{s['id']}"])
        for k in matched_shard_keys
        if f"{k}::{s['id']}" in per_source_map
    ]
    part_keys = [k for k in matched_shard_keys if k.startswith(part_prefix)]
    if matched_src_entries:
        eff_vdb_b = sum(int(e.get("vectordb_bytes") or 0) for _, e in matched_src_entries)
        eff_bm25_b = sum(int(e.get("bm25_bytes") or 0) for _, e in matched_src_entries)
        indexed_chunks = sum(int(e.get("chunks") or 0) for _, e in matched_src_entries)
        is_shared = any(int(e.get("shared_with", 1)) > 1 for _, e in matched_src_entries)
        eff_vdb_h = _format_bytes(eff_vdb_b)
        eff_bm25_h = _format_bytes(eff_bm25_b)
        sh_total_h = _format_bytes(sum(int((per_shard_map.get(k) or {}).get("total_bytes") or 0) for k in matched_shard_keys))
    else:
        sh_usage = per_shard_map.get(sk)
        if sh_usage is None:
            if disk_usage is not None:
                vdb_b, bm25_b = 0, 0
            else:
                vdb_b = _dir_size_bytes(vdb_dir, exclude_names={"bm25s"}) if vdb_dir.is_dir() else 0
                bm25_b = _dir_size_bytes(bm25_dir) if bm25_dir.is_dir() else 0
            sh_usage = {
                "vectordb_bytes": vdb_b,
                "vectordb_human": _format_bytes(vdb_b),
                "bm25_bytes": bm25_b,
                "bm25_human": _format_bytes(bm25_b),
                "total_bytes": vdb_b + bm25_b,
                "total_human": _format_bytes(vdb_b + bm25_b),
                "source_count": 0,
                "total_chunks": 0,
            }
        if int(sh_usage.get("total_chunks", 0)) > 0:
            eff_vdb_b, eff_vdb_h = 0, "0 B"
            eff_bm25_b, eff_bm25_h = 0, "0 B"
            indexed_chunks = 0
            is_shared = int(sh_usage.get("source_count", 0)) > 1
        else:
            eff_vdb_b = sh_usage["vectordb_bytes"]
            eff_vdb_h = sh_usage["vectordb_human"]
            eff_bm25_b = sh_usage["bm25_bytes"]
            eff_bm25_h = sh_usage["bm25_human"]
            indexed_chunks = 0
            is_shared = False
        sh_total_h = sh_usage["total_human"]

    saved_parts_map = get_mcp_skill_state().get("source_shard_parts") or {}
    saved_parts = int(saved_parts_map.get(s["id"]) or 0) if isinstance(saved_parts_map, dict) else 0
    # Sources listed in interrupted_sync_sources had their last sync cancelled/aborted
    # mid-way (partial chunks only). They stay queryable but their index is stale until
    # the next resume sync finishes them — surfaced so the UI can show a warning badge.
    _state_snapshot = get_mcp_skill_state()
    _interrupted_ids = _state_snapshot.get("interrupted_sync_sources") or []
    is_sync_interrupted = bool(s["id"] and isinstance(_interrupted_ids, list) and s["id"] in _interrupted_ids)
    shard_parts_count = len(part_keys) if len(part_keys) > 1 else (saved_parts if saved_parts > 1 else 1)
    ready_parts_count = sum(
        1 for pk in part_keys
        if (_vectordb_base_dir() / "shards" / pk / "chroma.sqlite3").is_file()
        and int((per_shard_map.get(pk) or {}).get("total_chunks") or 0) > 0
    ) if part_keys else (1 if (indexed_chunks > 0 or ((vdb_dir / "chroma.sqlite3").is_file() and eff_vdb_b > 0)) else 0)
    any_vdb_exists = (vdb_dir / "chroma.sqlite3").is_file() or any(
        (_vectordb_base_dir() / "shards" / pk / "chroma.sqlite3").is_file() for pk in part_keys
    )
    any_bm25_exists = bm25_dir.is_dir() or any(
        (_vectordb_base_dir() / "shards" / pk / "bm25s").is_dir() for pk in part_keys
    )

    # Source folder size & file count (cached from last sync or in-memory scan — zero disk scan on page load)
    cached_src_sizes = get_cached_source_sizes()
    src_sz = cached_src_sizes.get(s["id"]) or {}
    src_size_b = int(src_sz.get("bytes") or 0)
    src_size_h = _format_bytes(src_size_b) if src_size_b > 0 else ""
    eff_count = (count_map or {}).get(s["id"], 0) or int(src_sz.get("files") or 0)

    eff_sync_status = get_source_sync_status(
        s["id"],
        has_data=bool(indexed_chunks > 0 or any_vdb_exists),
    )

    last_synced_at = get_source_last_synced_map().get(s["id"], "")
    if not last_synced_at and any_vdb_exists and not is_shared:
        try:
            sq_candidates = [vdb_dir / "chroma.sqlite3"] + [
                _vectordb_base_dir() / "shards" / pk / "chroma.sqlite3" for pk in part_keys
            ]
            mtimes = [p.stat().st_mtime for p in sq_candidates if p.is_file()]
            if mtimes:
                last_synced_at = datetime.fromtimestamp(max(mtimes)).strftime("%Y-%m-%d %H:%M:%S")
        except OSError as _exc:
            _log.debug("serialize_mcp_source ignored error: %s", _exc, exc_info=True)

    is_git_repo = bool(str(s.get("repo_url") or "").strip())
    if not is_git_repo:
        rp_str = str(s.get("resolved_path") or "").strip()
        if rp_str:
            try:
                cur_g = Path(rp_str)
                if cur_g.is_dir():
                    for _ in range(3):
                        if (cur_g / ".git").exists():
                            is_git_repo = True
                            break
                        if cur_g.parent == cur_g:
                            break
                        cur_g = cur_g.parent
            except OSError as _exc:
                _log.debug("serialize_mcp_source ignored error: %s", _exc, exc_info=True)

    return {
        "uuid": str(s.get("uuid") or "").strip(),
        "id": s["id"],
        "name": s["name"],
        "sync_status": eff_sync_status,
        "sync_interrupted": is_sync_interrupted,
        "last_synced_at": last_synced_at,
        "is_git_repo": is_git_repo,
        "repo_url": s.get("repo_url", ""),
        "local_path": s.get("local_path", ""),
        "project": proj,
        "aosp_version": ver,
        "api_level": s.get("api_level"),
        "branch": s.get("branch", ""),
        "enabled": bool(s.get("enabled", True)),
        "visibility": s.get("visibility", "public"),
        "is_private": bool(s.get("visibility") == "private" or s.get("is_private")),
        "exists": bool(s.get("exists", False)),
        "resolved_path": s.get("resolved_path", ""),
        "count": eff_count,
        "source_size_bytes": src_size_b,
        "source_size_human": src_size_h,
        "shard_key": sk,
        "shard_parts": shard_parts_count,
        "ready_parts": ready_parts_count,
        "queryable": bool(indexed_chunks > 0 or ready_parts_count > 0 or any_vdb_exists),
        "shard_keys": matched_shard_keys or [sk],
        "vectordb_path": str(vdb_dir),
        "vectordb_rel_path": vdb_rel,
        "vectordb_exists": any_vdb_exists,
        "vectordb_size_bytes": eff_vdb_b,
        "vectordb_size_human": eff_vdb_h,
        "bm25_path": str(bm25_dir),
        "bm25_rel_path": bm25_rel,
        "bm25_exists": any_bm25_exists,
        "bm25_size_bytes": eff_bm25_b,
        "bm25_size_human": eff_bm25_h,
        "indexed_chunks": indexed_chunks,
        "is_shared_shard": is_shared,
        "shard_total_size_human": sh_total_h,
    }


def _strip_source_runtime_fields(s: dict) -> dict:
    """Keep only persistent fields when rewriting the sources list."""
    is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
    return {
        "uuid": str(s.get("uuid") or "").strip(),
        "id": str(s.get("id") or "").strip(),
        "name": str(s.get("name") or "").strip(),
        "local_path": str(s.get("local_path") or "").strip(),
        "repo_url": str(s.get("repo_url") or "").strip(),
        "project": str(s.get("project") or "aosp_aaos").strip(),
        "aosp_version": str(s.get("aosp_version") or "").strip(),
        "api_level": s.get("api_level"),
        "branch": str(s.get("branch") or "").strip(),
        "enabled": bool(s.get("enabled", True)),
        "visibility": "private" if is_priv else "public",
        "is_private": is_priv,
    }


def add_mcp_source(payload: dict) -> Tuple[Optional[dict], List[dict], str]:
    """Atomically add a single knowledge source on the backend (never overwrites unrelated sources)."""
    if not isinstance(payload, dict):
        return None, [], "Invalid JSON payload."
    repo_url = str(payload.get("repo_url") or "").strip()
    local_path = str(payload.get("local_path") or "").strip()
    if repo_url and not local_path:
        slug = re.sub(r"[^a-zA-Z0-9._-]", "_", repo_url.rstrip("/").split("/")[-1].removesuffix(".git")) or "git_repo"
        local_path = f"repos/{slug}"
    if not local_path:
        return None, [], "Missing 'local_path' (or 'repo_url') for knowledge source."

    name = str(payload.get("name") or "").strip() or local_path.replace("\\", "/").rstrip("/").split("/")[-1] or "Custom Source"
    raw_id = str(payload.get("id") or "").strip()
    if not raw_id:
        raw_id = re.sub(r"[^a-z0-9_]", "", local_path.replace("\\", "_").replace("/", "_").lower())
    if not raw_id:
        raw_id = re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_") or "source"

    existing = get_all_configured_sources()
    existing_ids = {str(s.get("id") or "").strip().lower() for s in existing}
    if raw_id.lower() in existing_ids:
        return None, [serialize_mcp_source(s) for s in existing], f"Knowledge source with id '{raw_id}' already exists."

    vis_raw = str(payload.get("visibility") or "").strip().lower()
    is_priv = (vis_raw == "private") if vis_raw in ("private", "public") else bool(payload.get("is_private", True))
    aosp_ver = str(payload.get("aosp_version") or "").strip()
    if aosp_ver in ("auto", "__manage__", "custom"):
        aosp_ver = ""
    project = str(payload.get("project") or "").strip()
    if not project or project == "__manage__":
        project = "aosp_aaos"

    import uuid as _uuid
    new_uuid = str(payload.get("uuid") or "").strip() or str(_uuid.uuid4())
    new_entry = {
        "uuid": new_uuid,
        "id": raw_id,
        "name": name,
        "local_path": local_path,
        "repo_url": repo_url,
        "project": project,
        "aosp_version": aosp_ver,
        "api_level": payload.get("api_level"),
        "branch": str(payload.get("branch") or "").strip(),
        "enabled": bool(payload.get("enabled", True)),
        "visibility": "private" if is_priv else "public",
        "is_private": is_priv,
    }
    merged = [_strip_source_runtime_fields(s) for s in existing] + [new_entry]
    save_mcp_skill_config({"sources": merged})
    invalidate_skill_scan_cache()
    try:
        from .agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("add_mcp_source ignored error: %s", _exc, exc_info=True)
    fresh = get_all_configured_sources()
    created = next((s for s in fresh if str(s.get("id") or "").lower() == raw_id.lower()), None)
    return (serialize_mcp_source(created) if created else new_entry), [serialize_mcp_source(s) for s in fresh], ""


def update_mcp_source(source_id: str, updates: dict) -> Tuple[Optional[dict], List[dict], str]:
    """Atomically update a single knowledge source by ID on the backend."""
    target_id = str(source_id or "").strip().lower()
    if not target_id:
        return None, [], "Missing source_id."
    if not isinstance(updates, dict):
        return None, [], "Invalid update payload."

    existing = get_all_configured_sources()
    merged = []
    matched = False
    matched_id = ""
    old_snapshot = None
    new_snapshot = None
    for s in existing:
        item = _strip_source_runtime_fields(s)
        is_match = (
            (item["uuid"] and item["uuid"].lower() == target_id)
            or item["id"].lower() == target_id
        )
        if is_match:
            matched = True
            old_snapshot = dict(item)
            if not item["uuid"]:
                import uuid as _uuid
                item["uuid"] = str(_uuid.uuid4())
            matched_id = item["uuid"] or item["id"]
            if "name" in updates and str(updates["name"]).strip():
                item["name"] = str(updates["name"]).strip()
            if "local_path" in updates and str(updates["local_path"]).strip():
                item["local_path"] = str(updates["local_path"]).strip()
            if "repo_url" in updates:
                item["repo_url"] = str(updates["repo_url"] or "").strip()
            if "project" in updates and str(updates["project"]).strip():
                item["project"] = str(updates["project"]).strip()
            if "aosp_version" in updates:
                av = str(updates["aosp_version"] or "").strip()
                item["aosp_version"] = "" if av in ("auto", "__manage__", "custom") else av
            if "branch" in updates:
                item["branch"] = str(updates["branch"] or "").strip()
            if "enabled" in updates:
                item["enabled"] = bool(updates["enabled"])
            if "visibility" in updates or "is_private" in updates:
                vis_raw = str(updates.get("visibility") or "").strip().lower()
                is_priv = (vis_raw == "private") if vis_raw in ("private", "public") else bool(updates.get("is_private"))
                item["visibility"] = "private" if is_priv else "public"
                item["is_private"] = is_priv
            new_snapshot = dict(item)
        merged.append(item)

    if not matched:
        return None, [serialize_mcp_source(s) for s in existing], f"Knowledge source '{source_id}' not found."

    save_mcp_skill_config({"sources": merged})

    # If the source moved to a different shard (project/aosp_version changed) or changed local_path,
    # purge its old chunks from the previous shard and prune any now-unused shard folder.
    if old_snapshot and new_snapshot:
        try:
            from .db import shard_key as _shard_key
        except ImportError:
            from db import shard_key as _shard_key
        old_sk = _shard_key(old_snapshot.get("project", "aosp_aaos"), old_snapshot.get("aosp_version", ""))
        new_sk = _shard_key(new_snapshot.get("project", "aosp_aaos"), new_snapshot.get("aosp_version", ""))
        path_changed = old_snapshot.get("local_path", "") != new_snapshot.get("local_path", "")
        if old_sk != new_sk or path_changed:
            try:
                purge_removed_sources([old_snapshot])
            except Exception as _exc:
                _log.debug("update_mcp_source ignored error: %s", _exc, exc_info=True)
            if old_sk != new_sk:
                try:
                    prune_unused_vectordb_shards()
                except Exception as _exc:
                    _log.debug("update_mcp_source ignored error: %s", _exc, exc_info=True)

    invalidate_skill_scan_cache()
    try:
        from .agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("update_mcp_source ignored error: %s", _exc, exc_info=True)
    fresh = get_all_configured_sources()
    updated = next(
        (
            s for s in fresh
            if (str(s.get("uuid") or "").lower() == matched_id.lower())
            or (str(s.get("id") or "").lower() == target_id)
        ),
        None,
    )
    return (serialize_mcp_source(updated) if updated else None), [serialize_mcp_source(s) for s in fresh], ""


def delete_mcp_source(source_id: str) -> Tuple[Optional[dict], List[dict], str]:
    """Atomically delete a single knowledge source by UUID or ID on the backend (and purge its VectorDB chunks)."""
    target_id = str(source_id or "").strip().lower()
    if not target_id:
        return None, [], "Missing source_id."

    existing = get_all_configured_sources()
    remaining = []
    removed = None
    for s in existing:
        s_uuid = str(s.get("uuid") or "").strip().lower()
        s_id = str(s.get("id") or "").strip().lower()
        if (s_uuid and s_uuid == target_id) or s_id == target_id:
            removed = serialize_mcp_source(s)
        else:
            remaining.append(_strip_source_runtime_fields(s))

    if removed is None:
        return None, [serialize_mcp_source(s) for s in existing], f"Knowledge source '{source_id}' not found."

    save_mcp_skill_config({"sources": remaining})
    invalidate_skill_scan_cache()
    try:
        from .agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("delete_mcp_source ignored error: %s", _exc, exc_info=True)
    fresh = get_all_configured_sources()
    return removed, [serialize_mcp_source(s) for s in fresh], ""


def resolve_skill_sources() -> List[dict]:
    """Resolve all configured and enabled skill source repositories."""
    sources = get_all_configured_sources()
    return [s for s in sources if s.get("enabled", True) and s.get("exists", False)]


SKILL_VALID_EXTS = {
    ".md", ".rst", ".puml", ".plantuml", ".uml", ".mmd", ".mermaid", ".skill",
    ".java", ".kt", ".aidl", ".c", ".cpp", ".h", ".hpp", ".py",
    ".sh", ".bat", ".config", ".json", ".xml", ".bp", ".mk", ".rc", ".te", ".template",
}
# Directories pruned while walking (never descended into). ".repo" and "out" are
# added for AOSP trees; "_build" skips Sphinx compiled HTML output.
SKILL_IGNORE_DIRS = {
    ".git", ".github", ".claude", "node_modules", "target", "build", "_build",
    ".idea", ".repo", "out", "__pycache__", ".gradle",
    "assets", "prebuilts", "testdata", "test-data", "dist", ".venv", "venv", ".pytest_cache",
}
SKILL_CODE_EXTS = {".java", ".kt", ".kts", ".c", ".cpp", ".cc", ".cxx", ".h", ".hpp",
                   ".py", ".js", ".ts", ".rs", ".go", ".aidl"}
SKILL_CONFIG_EXTS = {".bp", ".xml", ".rc", ".mk", ".te", ".config", ".json"}
# Bump whenever CodeStructureEngine chunking logic improves so incremental sync
# automatically re-chunks existing code files and replaces stale/mislabelled chunks.
CHUNKER_VERSION = 2


def _parse_skill_metadata_text(default_title: str, head_text: str) -> Tuple[str, str]:
    """Extract (title, summary) from the first ~1500 chars of a file."""
    title = default_title
    summary = ""
    try:
        # Parse YAML frontmatter if available
        if head_text.startswith("---"):
            fm_end = head_text.find("---", 3)
            if fm_end != -1:
                fm_text = head_text[3:fm_end]
                for line in fm_text.splitlines():
                    line = line.strip()
                    if line.startswith("name:"):
                        title = line.split(":", 1)[1].strip()
                    elif line.startswith("description:"):
                        summary = line.split(":", 1)[1].strip()

        # Fallback to markdown heading, RST underlined title, or PlantUML title
        if not summary or title == default_title:
            raw_lines = [l.strip() for l in head_text.splitlines()]
            for i, line in enumerate(raw_lines):
                if line.startswith("#") and title == default_title:
                    title = line.lstrip("#").strip()
                    break
                if line.lower().startswith("title ") and title == default_title:
                    title = line[6:].strip()
                    break
                # RST heading: non-empty line followed by === or --- or ~~~ underline
                if (title == default_title and line and i + 1 < len(raw_lines)
                        and len(raw_lines[i + 1]) >= 3
                        and len(set(raw_lines[i + 1])) == 1
                        and raw_lines[i + 1][0] in "=-~^*+#"):
                    title = line
                    break
        if not summary:
            # Pick first non-empty lines
            lines = [l.strip() for l in head_text.splitlines() if l.strip() and not l.strip().startswith("---") and not l.strip().startswith("#")]
            summary = " ".join(lines[:3]).strip()
    except Exception as _exc:
        _log.debug("_parse_skill_metadata_text ignored error: %s", _exc, exc_info=True)
    return title, summary[:300]


def _parse_skill_metadata(file_path: Path, ext: str) -> Tuple[str, str]:
    """Extract (title, summary) from file content or YAML frontmatter."""
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as fh:
            head_text = fh.read(1500)
    except Exception:
        return file_path.name, ""
    return _parse_skill_metadata_text(file_path.name, head_text)


def _skill_category(s_id: str, rel: str) -> str:
    parts = rel.split("/")
    if s_id == "claude_code_java" and parts[0] == "skills" and len(parts) > 1:
        return parts[1]  # e.g. "concurrency-review", "spring-boot-patterns"
    return parts[0] if len(parts) > 1 else "root"


def _iter_source_files(base_dir, should_stop=None, on_error=None):
    """Fast iterative directory walk (os.scandir) that prunes ignored dirs.

    Yields (full_path, rel_posix, ext, size, mtime). Unlike Path.rglob, ignored
    directories (.git, .repo, out, ...) are never descended into, which matters a
    lot on 100-200 GB AOSP trees.
    """
    base = os.path.abspath(str(base_dir))
    prefix = base.rstrip("\\/") + os.sep
    stack = [base]
    n = 0
    while stack:
        if should_stop is not None and should_stop():
            return
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError as e:
            if on_error is not None:
                on_error(e)
            continue
        with it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name.lower() not in SKILL_IGNORE_DIRS:
                            stack.append(entry.path)
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    ext = os.path.splitext(entry.name)[1].lower()
                    if ext not in SKILL_VALID_EXTS:
                        continue
                    st = entry.stat(follow_symlinks=False)
                    full = entry.path
                    rel = full[len(prefix):] if full.startswith(prefix) else os.path.relpath(full, base)
                    n += 1
                    if should_stop is not None and (n & 1023) == 0 and should_stop():
                        return
                    yield full, rel.replace("\\", "/"), ext, st.st_size, st.st_mtime
                except OSError as e:
                    if on_error is not None:
                        on_error(e)
                    continue


def _resolve_sources_with_fallback() -> List[dict]:
    sources = resolve_skill_sources()
    if not sources:
        primary = resolve_skill_dir()
        if primary.is_dir():
            sources = [{
                "id": "telua_skill",
                "name": "Telua Java/Android",
                "repo_url": DEFAULT_SKILL_REPO_URL,
                "local_path": DEFAULT_SKILL_LOCAL_PATH,
                "dir": primary,
            }]
    return sources


def _make_skill_entry(src: dict, rel: str, ext: str, size: int, title: str = "", summary: str = "") -> dict:
    s_id = src["id"]
    name = rel.rsplit("/", 1)[-1]
    return {
        "name": name,
        "title": title or name,
        "rel_path": rel,
        "scoped_path": f"{s_id}/{rel}",
        "source_id": s_id,
        "source_name": src["name"],
        "project": src.get("project", "aosp_aaos"),
        "aosp_version": src.get("aosp_version", ""),
        "api_level": src.get("api_level"),
        "branch": src.get("branch", ""),
        "category": _skill_category(s_id, rel),
        "size_bytes": size,
        "ext": ext,
        "summary": summary,
        "visibility": src.get("visibility", "public"),
        "is_private": bool(src.get("visibility") == "private" or src.get("is_private")),
    }


# Directory listing cache: walking a 200 GB tree takes a long time, and the web UI
# calls /api/ai/mcp/config + /api/ai/mcp/skills together on every refresh.
_SCAN_CACHE: dict = {"key": None, "ts": 0.0, "items": None}
_SCAN_LOCK = threading.Lock()
SCAN_CACHE_TTL_S = 120.0


def invalidate_skill_scan_cache() -> None:
    with _SCAN_LOCK:
        _SCAN_CACHE.update({"key": None, "ts": 0.0, "items": None})
    try:
        from .agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("invalidate_skill_scan_cache ignored error: %s", _exc, exc_info=True)


def get_cached_skill_counts_by_source() -> Dict[str, int]:
    """Non-blocking O(1) lookup of per-source skill file counts from the in-memory scan cache (never walks disk)."""
    with _SCAN_LOCK:
        items = _SCAN_CACHE.get("items")
    if not items:
        return {}
    by_src: Dict[str, int] = {}
    for s in items:
        sid = s.get("source_id")
        if sid:
            by_src[sid] = by_src.get(sid, 0) + 1
    return by_src


def get_cached_source_sizes() -> Dict[str, dict]:
    """Return cached per-source folder sizes & file counts (from mcp_skills_state.json + in-memory _SCAN_CACHE).

    Zero disk scanning — safe to call on every page load even for 100-200 GB AOSP sources.
    """
    out: Dict[str, dict] = {}
    try:
        saved = get_mcp_skill_state().get("source_sizes")
        if isinstance(saved, dict):
            for sid, info in saved.items():
                if isinstance(info, dict):
                    out[str(sid)] = {
                        "bytes": int(info.get("bytes") or 0),
                        "files": int(info.get("files") or 0),
                    }
    except Exception as _exc:
        _log.debug("get_cached_source_sizes ignored error: %s", _exc, exc_info=True)
    with _SCAN_LOCK:
        items = _SCAN_CACHE.get("items")
    if items:
        live: Dict[str, dict] = {}
        for s in items:
            sid = s.get("source_id")
            if not sid:
                continue
            entry = live.setdefault(sid, {"bytes": 0, "files": 0})
            entry["bytes"] += int(s.get("size_bytes") or 0)
            entry["files"] += 1
        out.update(live)
    return out


def _sources_cache_key(sources: List[dict]) -> str:
    return json.dumps([{k: (str(v) if isinstance(v, Path) else v) for k, v in s.items()} for s in sources],
                      sort_keys=True, default=str)


def scan_skills(source_id: Optional[str] = None, limit: Optional[int] = None, with_meta: bool = True) -> List[dict]:
    """Scan all skill, rule, template, and script files across all configured skill sources.

    - The directory walk result is cached for SCAN_CACHE_TTL_S seconds (concurrent
      callers wait for one walk instead of walking the tree twice).
    - with_meta=False skips reading file heads (title/summary) -> just a listing.
    - limit caps the number of returned entries (metadata only parsed for those).
    """
    sources = _resolve_sources_with_fallback()
    if not sources:
        return []

    with _SCAN_LOCK:
        key = _sources_cache_key(sources)
        cached = _SCAN_CACHE.get("items")
        if cached is not None and _SCAN_CACHE.get("key") == key and (time.time() - _SCAN_CACHE["ts"]) < SCAN_CACHE_TTL_S:
            items = cached
        else:
            items = []
            for src in sources:
                for full, rel, ext, size, _mtime in _iter_source_files(src["dir"]):
                    entry = _make_skill_entry(src, rel, ext, size)
                    entry["_full"] = full
                    items.append(entry)
            items.sort(key=lambda s: (s["source_id"], s["category"], s["name"]))
            _SCAN_CACHE.update({"key": key, "ts": time.time(), "items": items})

    if source_id:
        sid = source_id.lower()
        items = [s for s in items if s["source_id"].lower() == sid]
    if limit is not None and limit >= 0:
        items = items[:limit]

    out = []
    for s in items:
        d = dict(s)
        full = d.pop("_full", None)
        if with_meta and full:
            d["title"], d["summary"] = _parse_skill_metadata_text(d["name"], _read_head(full))
        out.append(d)
    return out


def _read_head(full_path: str, n: int = 1500) -> str:
    try:
        with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read(n)
    except Exception:
        return ""


def get_skill_content(rel_path: str) -> Optional[dict]:
    """Retrieve the full text content of a skill file by name, relative path, or scoped path."""
    sources = resolve_skill_sources()
    if not sources:
        primary = resolve_skill_dir()
        if primary.is_dir():
            sources = [{"id": "telua_skill", "name": "Telua Java/Android", "dir": primary, "local_path": DEFAULT_SKILL_LOCAL_PATH}]
        else:
            return None

    clean_query = rel_path.strip().lstrip("/\\")

    for src in sources:
        base_dir = src["dir"]
        s_id = src["id"]
        s_name = src["name"]

        target_file = None
        target_rel = None

        # 1. Match scoped path: e.g. "claude_code_java/skills/concurrency-review/SKILL.md"
        if clean_query.startswith(f"{s_id}/"):
            sub_query = clean_query[len(s_id) + 1:]
            candidate = (base_dir / sub_query).resolve()
            if candidate.is_file() and str(candidate).startswith(str(base_dir.resolve())):
                target_file = candidate
                target_rel = sub_query

        # 2. Match exact relative path in base_dir
        if not target_file:
            candidate = (base_dir / clean_query).resolve()
            if candidate.is_file() and str(candidate).startswith(str(base_dir.resolve())):
                target_file = candidate
                target_rel = clean_query

        # 3. Match skill folder name (e.g. "concurrency-review" -> SKILL.md)
        if not target_file:
            for skill_dir in [base_dir / "skills" / clean_query, base_dir / clean_query]:
                if skill_dir.is_dir():
                    for cand_name in ["SKILL.md", "README.md"]:
                        cand_file = skill_dir / cand_name
                        if cand_file.is_file():
                            target_file = cand_file
                            target_rel = cand_file.relative_to(base_dir).as_posix()
                            break
                if target_file:
                    break

        # 4. Search by filename across files in this source
        if not target_file:
            # Pruned walk: never descends into .git/.repo/out/... (unlike rglob)
            wanted = clean_query.lower()
            for full, rel, _ext, _size, _mtime in _iter_source_files(base_dir):
                file_name = rel.rsplit("/", 1)[-1].lower()
                if wanted in (file_name, os.path.splitext(file_name)[0]):
                    target_file = Path(full)
                    target_rel = rel
                    break

        if target_file and target_file.is_file():
            try:
                # Raises ValueError when the resolved file is outside this skill source
                target_file.resolve().relative_to(base_dir.resolve())
                content = target_file.read_text(encoding="utf-8", errors="replace")
                parts = target_rel.split("/")
                if s_id == "claude_code_java" and parts[0] == "skills" and len(parts) > 1:
                    category = parts[1]
                else:
                    category = parts[0] if len(parts) > 1 else "root"

                title, summary = _parse_skill_metadata(target_file, target_file.suffix.lower())

                return {
                    "name": target_file.name,
                    "title": title,
                    "rel_path": target_rel,
                    "scoped_path": f"{s_id}/{target_rel}",
                    "source_id": s_id,
                    "source_name": s_name,
                    "category": category,
                    "content": content,
                    "size": len(content),
                    "summary": summary,
                }
            except Exception:
                continue

    return None


HASH_FILE_CANDIDATES = _ai_cfg_candidates("mcp_skills_hashes.json")


def _hash_filename(backend: str = "chroma") -> str:
    b = re.sub(r"[^a-z0-9_\-]", "_", str(backend or "chroma").strip().lower()).strip("_") or "chroma"
    return f"mcp_skills_hashes_{b}.json"


def _is_chroma(backend: str) -> bool:
    return str(backend or "chroma").strip().lower() == "chroma"


def _load_skill_hashes(backend: str = "chroma", base_dir: Optional[Path] = None) -> dict:
    """Load incremental sync hashes isolated per VectorDB backend (chroma, weaviate, ...).

    ChromaDB hashes live in the storage folder; old config-folder files
    (including legacy mcp_skills_hashes.json) are moved there on first load.
    """
    try:
        from .hash_store import load_chroma_hashes
    except ImportError:
        from hash_store import load_chroma_hashes
    root = _repo_root()
    fname = _hash_filename(backend)
    cands = list(_ai_cfg_candidates(fname))
    if _is_chroma(backend):
        cands.extend(HASH_FILE_CANDIDATES)
        target = (base_dir or _vectordb_base_dir()) / fname
        return load_chroma_hashes(target, [root / c for c in cands])
    for cand in cands:
        p = root / cand
        if p.is_file():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception as _exc:
                _log.debug("_load_skill_hashes ignored error: %s", _exc, exc_info=True)
    return {}


def _save_skill_hashes(hashes: dict, backend: str = "chroma", base_dir: Optional[Path] = None):
    try:
        from .hash_store import save_hashes
    except ImportError:
        from hash_store import save_hashes
    fname = _hash_filename(backend)
    if _is_chroma(backend):
        path = (base_dir or _vectordb_base_dir()) / fname
    else:
        path = _ai_overlay_file(fname)
    save_hashes(hashes, path)


def _retry_hash_entry(prev, new_entry: dict) -> dict:
    """Hash entry for a file whose write/delete failed.

    The empty hash forces a re-index on the next sync, and the chunk ids stay
    tracked so leftover chunks can still be deleted then.
    """
    old = prev if isinstance(prev, dict) else {}
    entry = dict(new_entry, h="", m=-1)
    if old.get("k") and old["k"] != new_entry.get("k"):
        # Shard move: keep pointing at the old shard so its chunks are deleted on retry
        entry["k"] = old["k"]
        entry["ids"] = list(old.get("ids") or [])
    else:
        entry["ids"] = list(dict.fromkeys([*(old.get("ids") or []), *(new_entry.get("ids") or [])]))
    return entry

# ------------------------------------------------------------------------------
# Threaded sync pipeline with live progress
#
#   walker thread (1)  --file_q-->  reader threads (N)  --doc_q-->  writer thread (1)
#   os.scandir, prune               read + md5 + chunk              ChromaDB upsert
#
# - Queues are bounded -> memory stays flat even for 100-200 GB sources.
# - Only ONE thread writes to ChromaDB (SQLite / HNSW index is not happy with
#   concurrent writers); readers parallelise disk I/O + chunking.
# - Incremental: files whose (size, mtime) are unchanged are skipped WITHOUT
#   reading them; hashes are checkpointed every 30 s so a crash/cancel resumes.
# - Progress lives in _SYNC_PROGRESS; Flask only reads a snapshot of it.
# ------------------------------------------------------------------------------

_CHROMA_LOCK = threading.Lock()
_SYNC_STATE_LOCK = threading.Lock()
_SYNC_CANCEL = threading.Event()
_SYNC_PROGRESS: dict = {}
_ACTIVE_SYNCING_SOURCES: set = set()
_HASH_CHECKPOINT_S = 30.0


def _new_progress(trigger: str) -> dict:
    return {
        "running": True,
        "phase": "starting",
        "trigger": trigger,
        "started_at": time.time(),
        "finished_at": None,
        "sources_total": 0,
        "current_source": "",
        "scan_done": False,
        "files_discovered": 0,
        "bytes_discovered": 0,
        "files_processed": 0,
        "bytes_processed": 0,
        "files_indexed": 0,
        "files_skipped": 0,
        "files_too_large": 0,
        "files_failed": 0,
        "chunks_written": 0,
        "batches_written": 0,
        "current_file": "",
        "active_stage": "Initializing…",
        "recent_events": [],
        "bm25_events": [],
        "bm25_running": False,
        "errors": 0,
        "last_error": "",
        "reader_threads": 0,
        "embed_workers": 0,
        "writer_threads": 0,
        "batch_size": 50,
        "ram_avail_gb": 0.0,
        "ram_total_gb": 0.0,
        "ram_min_avail_gb": 0.0,
        "proc_ram_gb": 0.0,
        "proc_ram_peak_gb": 0.0,
        "cancel_requested": False,
        "result": None,
    }


def _prog_set(**kw) -> None:
    with _SYNC_STATE_LOCK:
        _SYNC_PROGRESS.update(kw)


def _prog_inc(**kw) -> None:
    with _SYNC_STATE_LOCK:
        for k, v in kw.items():
            _SYNC_PROGRESS[k] = _SYNC_PROGRESS.get(k, 0) + v


def _prog_error(msg: str) -> None:
    with _SYNC_STATE_LOCK:
        _SYNC_PROGRESS["errors"] = _SYNC_PROGRESS.get("errors", 0) + 1
        _SYNC_PROGRESS["last_error"] = msg[:500]
    _prog_event(f"❌ {msg[:180]}")


def _prog_bm25_event(msg: str, running: Optional[bool] = None) -> None:
    """Append a timestamped BM25s activity line (kept in its own buffer so VectorDB batch logs never evict it)."""
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg[:220]}"
    with _SYNC_STATE_LOCK:
        if running is not None:
            _SYNC_PROGRESS["bm25_running"] = bool(running)
        evts = _SYNC_PROGRESS.get("bm25_events")
        if not isinstance(evts, list):
            evts = []
            _SYNC_PROGRESS["bm25_events"] = evts
        evts.append(line)
        if len(evts) > 10:
            del evts[:-10]
    _prog_event(msg)


def _prog_event(msg: str, stage: Optional[str] = None) -> None:
    """Append a timestamped backend activity entry (keeps last 8 entries for live UI feed)."""
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg[:220]}"
    with _SYNC_STATE_LOCK:
        if stage is not None:
            _SYNC_PROGRESS["active_stage"] = stage
        evts = _SYNC_PROGRESS.get("recent_events")
        if not isinstance(evts, list):
            evts = []
            _SYNC_PROGRESS["recent_events"] = evts
        evts.append(line)
        if len(evts) > 12:
            del evts[:-12]


def get_sync_progress() -> dict:
    """Thread-safe snapshot of the current / last sync job (cheap; safe to poll).

    Falls back to the last persisted sync summary in `mcp_skills_state.json`
    so the UI still displays the last sync time, duration, and stats after a server restart.
    """
    with _SYNC_STATE_LOCK:
        p = dict(_SYNC_PROGRESS)
        active_now = sorted(_ACTIVE_SYNCING_SOURCES) if p.get("running") else []
    if not p:
        try:
            saved = get_mcp_skill_state().get("last_sync_progress")
            if isinstance(saved, dict) and saved.get("phase") not in (None, "", "idle"):
                out = dict(saved)
                out["running"] = False
                out["active_syncing_sources"] = []
                out["source_statuses"] = get_source_sync_statuses()
                if not out.get("ram_total_gb"):
                    try:
                        out["ram_avail_gb"], out["ram_total_gb"] = _detect_available_ram_gb()
                    except Exception as _exc:
                        _log.debug("get_sync_progress ignored error: %s", _exc, exc_info=True)
                return out
        except Exception as _exc:
            _log.debug("get_sync_progress ignored error: %s", _exc, exc_info=True)
        return {"running": False, "phase": "idle", "active_syncing_sources": [], "source_statuses": get_source_sync_statuses()}
    end = p.get("finished_at") or time.time()
    started_at = p.get("started_at") or end
    elapsed = max(0.001, end - started_at)
    if p.get("running") or not p.get("ram_total_gb"):
        try:
            avail_gb, total_gb = _detect_available_ram_gb()
            p["ram_avail_gb"] = avail_gb
            p["ram_total_gb"] = total_gb
            rss_gb, hwm_gb = _detect_process_ram_gb()
            if rss_gb > 0:
                p["proc_ram_gb"] = rss_gb
            if p.get("running"):
                with _SYNC_STATE_LOCK:
                    prev_peak = float(_SYNC_PROGRESS.get("proc_ram_peak_gb") or 0.0)
                    new_peak = max(prev_peak, rss_gb, hwm_gb)
                    _SYNC_PROGRESS["proc_ram_gb"] = rss_gb
                    _SYNC_PROGRESS["proc_ram_peak_gb"] = round(new_peak, 2)
                    prev_min = float(_SYNC_PROGRESS.get("ram_min_avail_gb") or 0.0)
                    new_min = avail_gb if prev_min <= 0 else min(prev_min, avail_gb)
                    _SYNC_PROGRESS["ram_min_avail_gb"] = round(new_min, 1)
                    p["proc_ram_peak_gb"] = _SYNC_PROGRESS["proc_ram_peak_gb"]
                    p["ram_min_avail_gb"] = _SYNC_PROGRESS["ram_min_avail_gb"]
            elif not p.get("proc_ram_peak_gb") and (rss_gb > 0 or hwm_gb > 0):
                p["proc_ram_peak_gb"] = round(max(rss_gb, hwm_gb), 2)
        except Exception as _exc:
            _log.debug("get_sync_progress ignored error: %s", _exc, exc_info=True)
    files_proc = int(p.get("files_processed") or 0)
    bytes_proc = int(p.get("bytes_processed") or 0)
    files_disc = int(p.get("files_discovered") or 0)
    fps = files_proc / elapsed
    p["elapsed_s"] = round(elapsed, 1)
    p["files_per_s"] = round(fps, 1)
    p["chunks_per_s"] = round(p.get("chunks_written", 0) / elapsed, 1)
    p["mb_per_s"] = round(bytes_proc / elapsed / 1048576.0, 2)
    p["percent"] = None
    p["eta_s"] = None
    if files_disc:
        if p.get("scan_done"):
            p["percent"] = round(min(100.0, 100.0 * files_proc / files_disc), 1)
            if p.get("running") and fps > 0:
                p["eta_s"] = round((files_disc - files_proc) / fps)
    p["active_syncing_sources"] = active_now
    try:
        st_map = dict(get_source_sync_statuses())
        if p.get("running"):
            for sid in active_now:
                st_map[sid] = SOURCE_SYNC_IS_SYNC
        p["source_statuses"] = st_map
    except Exception:
        p["source_statuses"] = {sid: SOURCE_SYNC_IS_SYNC for sid in active_now}
    p["source_last_synced"] = get_source_last_synced_map()
    return p


def _cfg_int(cfg: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(cfg.get(key, default))))
    except (TypeError, ValueError):
        return default


def _skill_doc_id(s_id: str, rel: str) -> str:
    clean_rel = rel.replace('/', '_').replace('\\', '_').replace('.', '_').replace('-', '_')
    return f"skill_{s_id}_{clean_rel}"


def _sync_ram_log(stage: str, detail: str = "") -> None:
    """Emit a concise, timestamped RAM & progress telemetry line via rotating ai_log + stderr."""
    try:
        avail_gb, total_gb = _detect_available_ram_gb()
        rss_gb, hwm_gb = _detect_process_ram_gb()
        det = f" {detail}" if detail else ""
        msg = (
            f"[Telua Sync] {stage}{det} | "
            f"RAM free={avail_gb:.1f}/{total_gb:.1f}GB | RSS={rss_gb:.2f}GB (Peak {hwm_gb:.2f}GB)"
        )
        _log.info(msg)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sys.stderr.write(f"[{ts}] {msg}\n")
        sys.stderr.flush()
    except Exception as _exc:
        _log.debug("_sync_ram_log ignored error: %s", _exc, exc_info=True)


def _pre_sync_git_sources(cfg: dict, timeout_s: int = 20) -> dict:
    """Best-effort `git clone / pull --ff-only` for enabled sources with a repo_url before VectorDB sync.

    - Respects `cfg.get("auto_git_pull", True)` (set False for strictly offline runs).
    - Uses short per-repo timeout and NEVER raises or aborts VectorDB indexing if offline/dirty.
    """
    summary = {"enabled": bool(cfg.get("auto_git_pull", True)), "synced": [], "warnings": []}
    if not summary["enabled"]:
        return summary
    try:
        all_sources = get_all_configured_sources()
    except Exception:
        return summary
    for src in all_sources:
        if not src.get("enabled", True):
            continue
        repo_url = str(src.get("repo_url") or "").strip()
        if not repo_url:
            continue
        sid = str(src.get("id") or "").strip()
        if not sid:
            continue
        _sync_ram_log("GIT_PULL", f"source={sid} timeout={timeout_s}s")
        try:
            ok, msg, meta = sync_git_source(source_id=sid, timeout_s=timeout_s)
            if ok:
                summary["synced"].append({"id": sid, "action": meta.get("action", "pull"), "message": msg})
            else:
                summary["warnings"].append({"id": sid, "message": msg})
                _sync_ram_log("GIT_PULL_SKIP", f"source={sid} reason={str(msg)[:120]}")
        except Exception as exc:
            summary["warnings"].append({"id": sid, "message": str(exc)})
            _sync_ram_log("GIT_PULL_SKIP", f"source={sid} reason={str(exc)[:120]}")
    return summary


def _detect_process_ram_gb() -> Tuple[float, float]:
    """Return (current_rss_gb, peak_rss_gb) for this Telua web process (Linux /proc/self/status & Windows)."""
    # 1. Linux /proc/self/status (VmRSS = current, VmHWM = kernel high-water-mark peak)
    try:
        st = Path("/proc/self/status")
        if st.is_file():
            rss_kb = 0
            hwm_kb = 0
            for line in st.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    rss_kb = int(line.split()[1])
                elif line.startswith("VmHWM:"):
                    hwm_kb = int(line.split()[1])
            if rss_kb > 0 or hwm_kb > 0:
                return round(rss_kb / (1024.0 * 1024.0), 2), round(hwm_kb / (1024.0 * 1024.0), 2)
    except Exception as _exc:
        _log.debug("_detect_process_ram_gb ignored error: %s", _exc, exc_info=True)
    # 2. Windows GetProcessMemoryInfo
    if os.name == "nt":
        try:
            import ctypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            hproc = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
                gb = 1024.0 ** 3
                return round(pmc.WorkingSetSize / gb, 2), round(pmc.PeakWorkingSetSize / gb, 2)
        except Exception as _exc:
            _log.debug("_detect_process_ram_gb ignored error: %s", _exc, exc_info=True)
    return 0.0, 0.0


def _detect_available_ram_gb() -> Tuple[float, float]:
    """Return (available_gb, total_gb) via shared ai_utils helper."""
    try:
        from .ai_utils import detect_available_ram_gb
    except ImportError:
        from ai_utils import detect_available_ram_gb
    return detect_available_ram_gb(default_avail_gb=8.0, default_total_gb=8.0)


def trigger_bm25s_sync(
    vdb,
    *,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    shard_keys: Optional[List[str]] = None,
    async_mode: bool = True,
    label: str = "",
    is_final: Optional[bool] = None,
) -> dict:
    """Single clean entry point to trigger BM25s index build for specific shards or all shards.

    Runs on the dedicated BM25s thread pool when `async_mode=True` so VectorDB embedding
    never blocks waiting for BM25s. Never raises.
    """
    if vdb is None:
        return {"scheduled": False, "mode": "none"}
    keys = [str(k).strip() for k in (shard_keys or []) if str(k).strip()] or None
    try:
        if async_mode:
            warm_async = getattr(vdb, "warmup_bm25_snapshots_async", None)
            if callable(warm_async):
                try:
                    ok = bool(warm_async(collection_name=collection_name, shard_keys=keys, is_final=is_final))
                except TypeError:
                    ok = bool(warm_async(collection_name=collection_name, shard_keys=keys))
                if ok and label:
                    _prog_event(f"⚡ BM25s sync started in parallel: {label}")
                return {"scheduled": ok, "mode": "async", "shards": keys or ["all"]}
        warm_sync = getattr(vdb, "warmup_bm25_snapshots", None)
        if callable(warm_sync):
            res = warm_sync(collection_name=collection_name, shard_keys=keys)
            return {"scheduled": True, "mode": "sync", "result": res, "shards": keys or ["all"]}
    except Exception as exc:
        _prog_error(f"bm25s sync ({label or 'all'}): {exc}")
        return {"scheduled": False, "mode": "error", "error": str(exc)}
    return {"scheduled": False, "mode": "unsupported"}


def sync_vector_and_bm25s_for_source(
    source_id: str = "",
    *,
    incremental: bool = True,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    trigger: str = "api",
) -> dict:
    """Explicit high-level entry point: run VectorDB indexing + parallel BM25s sync for one source (or all)."""
    sid = str(source_id or "").strip()
    return sync_skills_to_chroma(
        collection_name=collection_name,
        incremental=incremental,
        trigger=trigger,
        source_ids=[sid] if sid else None,
    )


def _auto_sync_concurrency(
    avail_gb: Optional[float] = None,
    cpu_count: Optional[int] = None,
    model: str = "all-MiniLM-L6-v2",
    bge_runtime: str = "local_onnx",
) -> Dict[str, int]:
    """Auto-scale reader threads, parallel embed workers, ONNX sessions, and batch size via shared profile."""
    if avail_gb is None:
        avail_gb, _tot = _detect_available_ram_gb()
    try:
        from .db.embeddings import compute_sync_runtime_profile
    except ImportError:
        from db.embeddings import compute_sync_runtime_profile
    return compute_sync_runtime_profile(
        eff_ram_gb=avail_gb,
        cpu_count=cpu_count,
        model=model,
        bge_runtime=bge_runtime,
    )


def _run_sync_pipeline(
    collection_name: str,
    incremental: bool,
    source_ids: Optional[List[str]] = None,
) -> dict:
    """Run the walker/readers/writer pipeline. Caller must hold _CHROMA_LOCK."""
    import queue

    cfg = get_mcp_skill_config()
    target_id_set = {str(x).strip() for x in (source_ids or []) if str(x).strip()}
    git_sync_summary = (
        {}
        if target_id_set
        else _pre_sync_git_sources(cfg, timeout_s=_cfg_int(cfg, "git_pull_timeout_s", 20, 5, 120))
    )

    sources = _resolve_sources_with_fallback()
    if target_id_set:
        sources = [s for s in sources if str(s.get("id") or "") in target_id_set]
    if not sources:
        return {"ok": False, "error": "No active skill sources found to index.", "indexed": 0, "git_sync": git_sync_summary}

    from .code_structure_engine import CodeStructureEngine
    try:
        from .db import (
            get_vector_db,
            get_vector_db_config,
            shard_key as _shard_key,
            shard_part_for_path as _shard_part_for_path,
        )
    except ImportError:
        from db import (
            get_vector_db,
            get_vector_db_config,
            shard_key as _shard_key,
            shard_part_for_path as _shard_part_for_path,
        )

    avail_ram_gb, total_ram_gb = _detect_available_ram_gb()
    ram_limit_gb = _cfg_int(cfg, "sync_max_ram_gb", DEFAULT_SYNC_MAX_RAM_GB, 0, 2048)  # 0 = unlimited
    eff_ram_gb = min(avail_ram_gb, float(ram_limit_gb)) if ram_limit_gb > 0 else avail_ram_gb
    vdb_cfg_pre = get_vector_db_config()
    embed_cfg_pre = (vdb_cfg_pre.get("embedding") or {}) if isinstance(vdb_cfg_pre, dict) else {}
    embed_model_pre = str(embed_cfg_pre.get("model") or DEFAULT_EMBEDDING_MODEL).strip()
    bge_runtime_pre = str(embed_cfg_pre.get("bge_runtime") or DEFAULT_BGE_RUNTIME).strip()
    auto_conc = _auto_sync_concurrency(
        avail_gb=eff_ram_gb,
        model=embed_model_pre,
        bge_runtime=bge_runtime_pre,
    )
    try:
        from .db.embeddings import set_active_sync_profile
        set_active_sync_profile(auto_conc)
    except Exception as _exc:
        _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
    n_readers = _cfg_int(cfg, "sync_reader_threads", auto_conc["readers"], 1, 32)
    n_embed_workers = _cfg_int(cfg, "sync_embed_workers", auto_conc["embed_workers"], 1, 16)
    batch_size = _cfg_int(cfg, "sync_batch_size", auto_conc["batch_size"], 10, 1000)
    max_file_bytes = _cfg_int(cfg, "sync_max_file_kb", DEFAULT_SYNC_MAX_FILE_KB, 16, 102400) * 1024

    chroma_base = _vectordb_base_dir()
    chroma_base.mkdir(parents=True, exist_ok=True)
    vdb = get_vector_db(base_dir=chroma_base)
    db_ok, db_err = vdb.is_available()
    if not db_ok:
        return {"ok": False, "error": db_err or "VectorDB backend not available.", "indexed": 0}

    # Prioritize skill & small/doc sources FIRST so coding rules/skills become READY in seconds
    # before large 100-300 MB codebases start indexing.
    cached_sizes_pre = get_cached_source_sizes()
    sources = sorted(sources, key=lambda s: _source_sync_priority_key(s, cached_sizes_pre))

    # NOTE: sources are marked IS_SYNC lazily in the walker (when their scan actually
    # starts), NOT here — pre-marking everything made the UI show IS_SYNC for sources
    # that were still queued behind large codebases.

    # Sharded VectorDB: 1 dedicated writer thread per shard (auto-splits sources > sync_auto_split_mb into __p1..__pN)
    import math as _math
    import zlib as _zlib
    auto_split_mb = _cfg_int(cfg, "sync_auto_split_mb", DEFAULT_SYNC_AUTO_SPLIT_MB, 0, 2000)
    auto_split_bytes = auto_split_mb * 1024 * 1024
    prev_saved_parts_map = get_mcp_skill_state().get("source_shard_parts") or {}
    if not isinstance(prev_saved_parts_map, dict):
        prev_saved_parts_map = {}
    source_part_counts: Dict[str, int] = {}
    shard_specs: Dict[str, Tuple[str, str, int]] = {}
    for src in sources:
        sid = str(src.get("id") or "")
        p = str(src.get("project") or "aosp_aaos")
        v = str(src.get("aosp_version") or "")
        n_parts = 1
        if auto_split_bytes > 0 and vdb.backend_name == "chroma":
            pinned_parts = int(prev_saved_parts_map.get(sid) or 0) if incremental else 0
            if pinned_parts >= 1:
                # Keep existing shard count stable on incremental sync even if the folder grows
                # (changing N -> N+1 remaps ~90% of hash(path) % N files). Only Regenerate
                # (incremental=False) recalculates shard count from scratch.
                n_parts = min(pinned_parts, 32)
            else:
                est_bytes = int((cached_sizes_pre.get(sid) or {}).get("bytes") or 0)
                if est_bytes <= 0 and src.get("dir"):
                    try:
                        est_bytes, _, _ = _estimate_indexable_dir_size(
                            Path(src["dir"]),
                            deadline=time.monotonic() + 4.0,
                            max_file_bytes=max_file_bytes,
                        )
                    except Exception:
                        est_bytes = 0
                if est_bytes > auto_split_bytes:
                    n_parts = max(2, min(int(_math.ceil(est_bytes / float(auto_split_bytes))), 32))
                    _prog_event(
                        f"✂️ Auto-sharding '{src.get('name') or sid}' ({_format_bytes(est_bytes)}) "
                        f"into {n_parts} shards (threshold > {auto_split_mb} MB)"
                    )
        source_part_counts[sid] = n_parts
        if n_parts > 1:
            for pt in range(1, n_parts + 1):
                sk = _shard_key(p, v, part=pt)
                if sk not in shard_specs:
                    shard_specs[sk] = (p, v, pt)
        else:
            sk = _shard_key(p, v)
            if sk not in shard_specs:
                shard_specs[sk] = (p, v, 0)

    # Always include built-in AI.md (Telua CLI reference) in the shared shard if present (full sync only)
    ai_md_path = _repo_root() / "AI.md"
    ai_md_src = None
    if not target_id_set and ai_md_path.is_file():
        ai_md_src = {
            "id": "telua_cli_ref",
            "name": "Telua CLI Reference (AI.md)",
            "project": "aosp_aaos",
            "aosp_version": "",
            "api_level": None,
            "branch": "",
            "visibility": "public",
            "is_private": False,
            "dir": _repo_root(),
        }
        sk_cli = _shard_key("aosp_aaos", "")
        if sk_cli not in shard_specs:
            shard_specs[sk_cli] = ("aosp_aaos", "", 0)

    q_mult = 64 if eff_ram_gb >= 24.0 else 16
    shard_queues: Dict[str, "queue.Queue"] = {
        sk: queue.Queue(maxsize=max(64, n_readers * q_mult))
        for sk in shard_specs
    }

    db_backend = vdb.backend_name
    try:
        vdb_cfg_now = get_vector_db_config()
        embed_model_now = str((vdb_cfg_now.get("embedding") or {}).get("model") or "all-MiniLM-L6-v2")
    except Exception:
        embed_model_now = "all-MiniLM-L6-v2"
    # Pinned to this run's storage folder, even if the config changes mid-sync
    previous_hashes = _load_skill_hashes(backend=db_backend, base_dir=chroma_base)

    # Auto-repair corrupted ChromaDB shards BEFORE starting readers/embedders:
    # A corrupted HNSW segment (e.g. bloated sparse link_lists.bin after a crash/OOM)
    # cannot be opened by ChromaDB, so continuing without dropping it would waste CPU
    # embedding thousands of chunks that all fail on upsert.
    if db_backend == "chroma":
        try:
            from .db.chroma.store import _inspect_shard_health
        except ImportError:
            from db.chroma.store import _inspect_shard_health
        repaired_shards: List[str] = []
        for sk, (sp, sv, s_part) in list(shard_specs.items()):
            shard_dir = chroma_base / "shards" / sk
            if not shard_dir.is_dir():
                continue
            healthy, warn = _inspect_shard_health(shard_dir)
            if not healthy:
                try:
                    drop_kw = {"collection_name": collection_name}
                    if s_part > 0:
                        drop_kw["shard_part"] = s_part
                    vdb.drop_shard(sp, sv, **drop_kw)
                    if shard_dir.exists():
                        shutil.rmtree(shard_dir, ignore_errors=True)
                    repaired_shards.append(sk)
                    _prog_event(f"🧹 Auto-dropped corrupted shard '{sk}' ({warn}) — recreating cleanly…")
                    _sync_ram_log("REPAIR", f"dropped corrupted shard={sk} reason={warn}")
                except Exception as exc:
                    _prog_error(f"auto_repair[{sk}]: {exc}")
        if repaired_shards and previous_hashes:
            repaired_set = set(repaired_shards)
            for hk in [
                k for k, v in previous_hashes.items()
                if isinstance(v, dict) and str(v.get("k") or "") in repaired_set
            ]:
                previous_hashes.pop(hk, None)

    # Self-healing incremental sync: if a source has stale "ghost" hashes in mcp_skills_hashes_*.json
    # but actually has 0 chunks in its target ChromaDB shard on disk (e.g. after shard wipe/move/recovery),
    # evict those stale hashes so incremental sync automatically re-indexes the missing source.
    # For auto-split sources (__p1..__pN), check each part shard individually so finished parts
    # NEVER have their hashes wiped and never re-sync from scratch!
    if incremental and db_backend == "chroma" and previous_hashes:
        try:
            shard_actual_sources: Dict[str, Dict[str, int]] = {}
            for sk in shard_specs:
                shard_actual_sources[sk] = _sqlite_shard_source_chunks(chroma_base / "shards" / sk)
            all_sync_sources = list(sources) + ([ai_md_src] if ai_md_src is not None else [])
            missing_prefixes = []
            for src in all_sync_sources:
                sid = str(src.get("id") or "").strip()
                if not sid:
                    continue
                n_parts_chk = source_part_counts.get(sid, 1)
                if n_parts_chk > 1:
                    base_sk = _shard_key(src.get("project"), src.get("aosp_version"))
                    total_chunks_src = sum(
                        shard_actual_sources.get(f"{base_sk}__p{pi}", {}).get(sid, 0)
                        for pi in range(1, n_parts_chk + 1)
                    )
                    if total_chunks_src <= 0:
                        missing_prefixes.append(f"skill_{sid}_")
                    else:
                        empty_part_keys = {
                            f"{base_sk}__p{pi}"
                            for pi in range(1, n_parts_chk + 1)
                            if shard_actual_sources.get(f"{base_sk}__p{pi}", {}).get(sid, 0) <= 0
                        }
                        if empty_part_keys:
                            pfx_s = f"skill_{sid}_"
                            evicted_p = 0
                            for hk in [
                                k for k, v in previous_hashes.items()
                                if k.startswith(pfx_s) and isinstance(v, dict) and str(v.get("k") or "") in empty_part_keys
                            ]:
                                previous_hashes.pop(hk, None)
                                evicted_p += 1
                            if evicted_p:
                                _log.warning(
                                    "[Telua Sync] EVICT_HASHES source=%s empty_parts=%s evicted=%d",
                                    sid, sorted(empty_part_keys), evicted_p,
                                )
                else:
                    sk = _shard_key(src.get("project"), src.get("aosp_version"))
                    if shard_actual_sources.get(sk, {}).get(sid, 0) <= 0:
                        missing_prefixes.append(f"skill_{sid}_")
            if missing_prefixes:
                pfx_t = tuple(missing_prefixes)
                evicted_all = 0
                for k in [hk for hk in previous_hashes if hk.startswith(pfx_t)]:
                    previous_hashes.pop(k, None)
                    evicted_all += 1
                if evicted_all:
                    _log.warning(
                        "[Telua Sync] EVICT_HASHES prefixes=%s evicted=%d (0 chunks on disk)",
                        missing_prefixes, evicted_all,
                    )
        except Exception as _exc:
            _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)

    current_hashes = dict(previous_hashes)                    # guarded by hash_lock across shard writers
    hash_lock = threading.Lock()
    last_hash_save = [time.time()]
    _last_prog_sig = [(-1, -1, 0)]  # (files_processed, chunks_written, stall_streak)

    _prog_set(
        phase="indexing",
        backend=db_backend,
        embedding_model=embed_model_now,
        sources_total=len(sources),
        reader_threads=n_readers,
        embed_workers=n_embed_workers,
        writer_threads=len(shard_specs),
        batch_size=batch_size,
        ram_avail_gb=avail_ram_gb,
        ram_total_gb=total_ram_gb,
        ram_limit_gb=ram_limit_gb,
        ram_effective_gb=round(eff_ram_gb, 1),
        shards=sorted(shard_specs.keys()),
    )
    cap_str = f"{ram_limit_gb}GB" if ram_limit_gb > 0 else "Unlimited"
    _sync_ram_log(
        "START",
        f"model={embed_model_now} sources={len(sources)} shards={len(shard_specs)} "
        f"threads={n_readers}R/{n_embed_workers}E/{len(shard_specs)}W batch={batch_size} "
        f"cap={cap_str} eff={eff_ram_gb:.1f}GB incremental={incremental}",
    )
    _prog_event(
        f"🚀 Sync started: {', '.join(str(s.get('name') or s.get('id') or '') for s in sources[:4])}"
        + (f" (+{len(sources) - 4} more)" if len(sources) > 4 else "")
        + f" · {embed_model_now} · {len(shard_specs)} shard(s)",
        stage="Scanning & Indexing…",
    )

    file_q: "queue.Queue" = queue.Queue(maxsize=50000)
    abort = threading.Event()
    SENTINEL = None

    def stopped() -> bool:
        return abort.is_set() or _SYNC_CANCEL.is_set()

    def put(q, item) -> bool:
        while True:
            try:
                q.put(item, timeout=0.5)
                return True
            except queue.Full:
                if stopped():
                    return False

    def checkpoint_hashes(force: bool = False, log_progress: bool = True) -> None:
        with hash_lock:
            now = time.time()
            if force or (now - last_hash_save[0] > _HASH_CHECKPOINT_S):
                _save_skill_hashes(current_hashes, backend=db_backend, base_dir=chroma_base)
                last_hash_save[0] = now
                _prog_event(f"💾 Checkpointed {len(current_hashes):,} file hashes to disk")
                if log_progress:
                    with _SYNC_STATE_LOCK:
                        fp_n = _SYNC_PROGRESS.get("files_processed", 0)
                        fd_n = _SYNC_PROGRESS.get("files_discovered", 0)
                        fi_n = _SYNC_PROGRESS.get("files_indexed", 0)
                        fs_n = _SYNC_PROGRESS.get("files_skipped", 0)
                        cw_n = _SYNC_PROGRESS.get("chunks_written", 0)
                        bw_n = _SYNC_PROGRESS.get("batches_written", 0)
                        cur_src_n = _SYNC_PROGRESS.get("current_source", "")
                    _sync_ram_log(
                        "PROGRESS",
                        f"files={fp_n}/{fd_n} indexed={fi_n} skipped={fs_n} chunks={cw_n} batches={bw_n} src={cur_src_n!r}",
                    )
                    prev_fp, prev_cw, streak = _last_prog_sig[0]
                    if fp_n == prev_fp and cw_n == prev_cw:
                        streak += 1
                        if streak >= 2:
                            _log.warning(
                                "[Telua Sync] STALL_WARNING no progress for %d checkpoints (files=%d/%d chunks=%d src=%r)",
                                streak, fp_n, fd_n, cw_n, cur_src_n,
                            )
                    else:
                        streak = 0
                    _last_prog_sig[0] = (fp_n, cw_n, streak)

    # ---------------- walker ----------------
    try:
        from .mcp_sync_snapshot import (
            can_use_source_snapshot as _can_use_source_snapshot,
            compute_subfolder_snapshots as _compute_subfolder_snapshots,
            get_git_repo_fingerprint as _get_git_repo_fingerprint,
        )
    except ImportError:
        from mcp_sync_snapshot import (
            can_use_source_snapshot as _can_use_source_snapshot,
            compute_subfolder_snapshots as _compute_subfolder_snapshots,
            get_git_repo_fingerprint as _get_git_repo_fingerprint,
        )

    prev_snapshots: Dict[str, dict] = get_source_snapshots()
    prev_sync_statuses = get_source_sync_statuses()
    new_snapshots: Dict[str, dict] = {}
    cur_exts_sig = hashlib.md5(",".join(sorted(SKILL_VALID_EXTS)).encode("utf-8")).hexdigest()[:12]

    def _source_has_retry_or_missing_hashes(sid_chk: str) -> Tuple[bool, bool]:
        pfx = f"skill_{sid_chk}_"
        has_any = False
        has_retry = False
        for hk, hv in previous_hashes.items():
            if hk.startswith(pfx):
                has_any = True
                if isinstance(hv, dict) and not hv.get("h"):
                    has_retry = True
                    break
        return has_any, has_retry

    source_size_acc: Dict[str, dict] = {}
    seen_by_source: Dict[str, set] = {}   # only sources whose scan was complete
    src_track_lock = threading.Lock()
    src_pending: Dict[str, int] = {}
    src_scan_done: Dict[str, bool] = {}
    src_marked_active: set = set()
    src_marked_done: set = set()
    src_written_shards: Dict[str, set] = {}
    src_synced_at: Dict[str, str] = {}
    # Per-part (__p1..__pN) tracking for parallel BM25s warmup as soon as each shard part finishes
    part_pending: Dict[str, int] = {}
    part_enqueue_done: Dict[str, bool] = {}
    part_had_writes: set = set()
    part_warmed: set = set()
    with _SYNC_STATE_LOCK:
        _ACTIVE_SYNCING_SOURCES.clear()
        if target_id_set:
            _ACTIVE_SYNCING_SOURCES.update(target_id_set)

    def _mark_source_active(sid: str) -> None:
        if not sid:
            return
        newly = False
        with src_track_lock:
            if sid not in src_marked_active and sid not in src_marked_done:
                src_marked_active.add(sid)
                newly = True
        if newly:
            set_source_sync_status(sid, SOURCE_SYNC_IS_SYNC)

    def _maybe_finish_source(sid: str) -> None:
        if not sid:
            return
        finished = False
        written_sh: List[str] = []
        with src_track_lock:
            if (
                sid not in src_marked_done
                and src_scan_done.get(sid)
                and src_pending.get(sid, 0) <= 0
            ):
                src_marked_done.add(sid)
                finished = True
                written_sh = sorted(src_written_shards.get(sid) or ())
        if finished:
            if not stopped():
                set_source_sync_status(sid, SOURCE_SYNC_READY)
                if written_sh or not incremental or not get_source_last_synced_map().get(sid):
                    ts_done = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    src_synced_at[sid] = ts_done
                    set_source_last_synced({sid: ts_done})
                if sid in new_snapshots:
                    try:
                        snaps_cur = get_source_snapshots()
                        snaps_cur[sid] = new_snapshots[sid]
                        save_source_snapshots(snaps_cur)
                    except Exception as _exc:
                        _log.debug("_maybe_finish_source ignored error: %s", _exc, exc_info=True)
                if written_sh:
                    try:
                        checkpoint_hashes(force=True)
                    except Exception as _exc:
                        _log.debug("_maybe_finish_source ignored error: %s", _exc, exc_info=True)
                _prog_event(f"✅ Source READY: {sid}")
                # Build BM25s immediately for this source's shards instead of waiting for remaining large sources
                if written_sh:
                    trigger_bm25s_sync(
                        vdb,
                        collection_name=collection_name,
                        shard_keys=written_sh,
                        async_mode=True,
                        label=f"{sid} ({len(written_sh)} shard(s))",
                    )
            else:
                with _SYNC_STATE_LOCK:
                    _ACTIVE_SYNCING_SOURCES.discard(sid)

    def _maybe_warm_finished_part(part_s_key: str) -> None:
        if not part_s_key:
            return
        should_warm = False
        with src_track_lock:
            if (
                part_s_key not in part_warmed
                and part_enqueue_done.get(part_s_key)
                and part_pending.get(part_s_key, 0) <= 0
                and part_s_key in part_had_writes
            ):
                part_warmed.add(part_s_key)
                should_warm = True
                # Avoid redundant duplicate warmup when the whole parent source later finishes
                for wset in src_written_shards.values():
                    wset.discard(part_s_key)
        if should_warm and not stopped():
            done_cnt = len(part_warmed)
            _log.info("[Telua Sync] PART_DONE part=%s done_parts=%d", part_s_key, done_cnt)
            _prog_event(f"✅ Part DONE: [{part_s_key}] ({done_cnt} part(s) ready for query)")
            trigger_bm25s_sync(
                vdb,
                collection_name=collection_name,
                shard_keys=[part_s_key],
                async_mode=True,
                label=f"[{part_s_key}]",
            )

    def _mark_source_file_done(sid: str, part_s_key: str = "") -> None:
        if sid:
            with src_track_lock:
                src_pending[sid] = max(0, src_pending.get(sid, 0) - 1)
                if part_s_key:
                    part_pending[part_s_key] = max(0, part_pending.get(part_s_key, 0) - 1)
            if part_s_key:
                _maybe_warm_finished_part(part_s_key)
            _maybe_finish_source(sid)

    def walker():
        try:
            if ai_md_src is not None and not stopped():
                ai_sid = str(ai_md_src.get("id") or "")
                try:
                    st = ai_md_path.stat()
                    if ai_sid:
                        with src_track_lock:
                            src_pending[ai_sid] = src_pending.get(ai_sid, 0) + 1
                    if put(file_q, (ai_md_src, str(ai_md_path), "AI.md", ".md", st.st_size, st.st_mtime)):
                        _prog_inc(files_discovered=1, bytes_discovered=st.st_size)
                    elif ai_sid:
                        with src_track_lock:
                            src_pending[ai_sid] = max(0, src_pending.get(ai_sid, 0) - 1)
                except OSError as _exc:
                    _log.debug("walker ignored error: %s", _exc, exc_info=True)
                if ai_sid:
                    with src_track_lock:
                        src_scan_done[ai_sid] = True
                    _maybe_finish_source(ai_sid)
            for src in sources:
                if stopped():
                    break
                sid = str(src.get("id") or "")
                _prog_set(current_source=src.get("name") or sid)

                has_any_h, has_retry_h = _source_has_retry_or_missing_hashes(sid) if sid else (False, False)
                is_ready_prev = bool(sid and prev_sync_statuses.get(sid) == SOURCE_SYNC_READY and has_any_h)
                prev_snap = prev_snapshots.get(sid) if (incremental and sid) else None
                cur_parts = source_part_counts.get(sid, 1)
                allow_snap = bool(
                    incremental
                    and sid
                    and _can_use_source_snapshot(
                        prev_snap,
                        cur_model=embed_model_now,
                        cur_parts=cur_parts,
                        cur_chunker_v=CHUNKER_VERSION,
                        has_retry_entries=has_retry_h,
                        source_is_ready=is_ready_prev,
                        cur_exts_sig=cur_exts_sig,
                    )
                )

                _log.info(
                    "[Telua Sync] SOURCE_ENTER sid=%s parts=%d incremental=%s allow_snap=%s prev_status=%s has_hashes=%s has_retry=%s",
                    sid, cur_parts, incremental, allow_snap, prev_sync_statuses.get(sid, ""), has_any_h, has_retry_h,
                )

                # Layer 1: Git Fast-Path (~50 ms) — skip whole clean repo if HEAD is unchanged
                git_fp = _get_git_repo_fingerprint(src["dir"]) if (incremental and sid) else None
                if (
                    allow_snap
                    and git_fp
                    and git_fp.get("clean")
                    and prev_snap.get("git_head")
                    and prev_snap.get("git_head") == git_fp.get("head")
                ):
                    prev_sz = cached_sizes_pre.get(sid) or {}
                    pf = int(prev_sz.get("files") or 0)
                    pb = int(prev_sz.get("bytes") or 0)
                    if pf or pb:
                        source_size_acc[sid] = {"bytes": pb, "files": pf}
                        _prog_inc(
                            files_discovered=pf,
                            files_processed=pf,
                            files_skipped=pf,
                            bytes_discovered=pb,
                            bytes_processed=pb,
                        )
                    new_snapshots[sid] = dict(prev_snap)
                    with src_track_lock:
                        src_scan_done[sid] = True
                        src_marked_done.add(sid)
                    _prog_event(f"⚡ Skipped unchanged Git source: {sid} ({git_fp['head'][:8]})")
                    continue

                # Layer 2: Per-subfolder (mtime, size) snapshot — skip unchanged subfolders
                dir_hashes, files_by_dir, s_bytes, s_files, scan_errors = _compute_subfolder_snapshots(
                    src["dir"], SKILL_VALID_EXTS, SKILL_IGNORE_DIRS, should_stop=stopped
                )
                prev_dirs = (prev_snap.get("dirs") or {}) if (allow_snap and isinstance(prev_snap, dict)) else {}
                seen_ids: set = set()
                skipped_dirs = 0
                skipped_files_fast = 0
                to_enqueue: List[Tuple[str, str, str, int, float]] = []
                for rel_dir, d_files in files_by_dir.items():
                    if stopped():
                        return
                    for _full, rel, _ext, _sz, _mt in d_files:
                        seen_ids.add(_skill_doc_id(sid, rel))
                    if allow_snap and prev_dirs.get(rel_dir) == dir_hashes.get(rel_dir):
                        d_cnt = len(d_files)
                        d_bytes = sum(f[3] for f in d_files)
                        _prog_inc(
                            files_discovered=d_cnt,
                            files_processed=d_cnt,
                            files_skipped=d_cnt,
                            bytes_discovered=d_bytes,
                            bytes_processed=d_bytes,
                        )
                        skipped_dirs += 1
                        skipped_files_fast += d_cnt
                        continue
                    to_enqueue.extend(d_files)

                # For auto-split sources (e.g. 300 MB -> 10 shards __p1..__p10), enqueue files
                # part-by-part (__p1 first, then __p2, ...) so each shard finishes quickly and
                # remains immediately queryable with zero lock contention on the other parts.
                if cur_parts > 1 and len(to_enqueue) > 1:
                    to_enqueue.sort(key=lambda f: _shard_part_for_path(f[1], cur_parts))
                    _prog_event(
                        f"🧩 {sid}: syncing {len(to_enqueue):,} file(s) part-by-part across {cur_parts} shards "
                        f"(__p1..__p{cur_parts})"
                    )
                _log.info(
                    "[Telua Sync] SOURCE_PLAN sid=%s total=%d skipped_dirs=%d skipped_files=%d to_enqueue=%d parts=%d",
                    sid, s_files, skipped_dirs, skipped_files_fast, len(to_enqueue), cur_parts,
                )

                prev_part_key = ""
                enqueued_doc_ids: set = set()
                dup_logged = 0
                for full, rel, ext, size, mtime in to_enqueue:
                    if sid:
                        _did_chk = _skill_doc_id(sid, rel)
                        if _did_chk in enqueued_doc_ids:
                            dup_logged += 1
                            if dup_logged <= 5:
                                _log.warning("[Telua Sync] LOOP_WARNING duplicate enqueue sid=%s rel=%s", sid, rel)
                            continue
                        enqueued_doc_ids.add(_did_chk)
                    cur_part_key = ""
                    if cur_parts > 1:
                        p_idx_w = _shard_part_for_path(rel, cur_parts)
                        cur_part_key = _shard_key(src.get("project"), src.get("aosp_version"), part=p_idx_w)
                        if cur_part_key != prev_part_key:
                            if prev_part_key:
                                with src_track_lock:
                                    part_enqueue_done[prev_part_key] = True
                                _maybe_warm_finished_part(prev_part_key)
                            _log.info("[Telua Sync] PART_ENQUEUE sid=%s part=%s/%d", sid, cur_part_key, cur_parts)
                            prev_part_key = cur_part_key
                    if sid:
                        with src_track_lock:
                            src_pending[sid] = src_pending.get(sid, 0) + 1
                            if cur_part_key:
                                part_pending[cur_part_key] = part_pending.get(cur_part_key, 0) + 1
                    if not put(file_q, (src, full, rel, ext, size, mtime)):
                        if sid:
                            with src_track_lock:
                                src_pending[sid] = max(0, src_pending.get(sid, 0) - 1)
                                if cur_part_key:
                                    part_pending[cur_part_key] = max(0, part_pending.get(cur_part_key, 0) - 1)
                        return
                    _prog_inc(files_discovered=1, bytes_discovered=size)
                if prev_part_key:
                    with src_track_lock:
                        part_enqueue_done[prev_part_key] = True
                    _maybe_warm_finished_part(prev_part_key)

                if skipped_dirs > 0:
                    _prog_event(f"⚡ {sid}: skipped {skipped_dirs} unchanged subfolder(s) ({skipped_files_fast:,} files)")

                if sid:
                    source_size_acc[sid] = {"bytes": s_bytes, "files": s_files}
                    if not scan_errors and not stopped():
                        new_snapshots[sid] = {
                            "model": embed_model_now,
                            "parts": cur_parts,
                            "cv": CHUNKER_VERSION,
                            "exts_sig": cur_exts_sig,
                            "git_head": (git_fp["head"] if (git_fp and git_fp.get("clean")) else ""),
                            "dirs": dir_hashes,
                        }
                    with src_track_lock:
                        src_scan_done[sid] = True
                    _maybe_finish_source(sid)
                # An empty or partly unreadable scan (e.g. unmounted tree) must never trigger deletes
                if sid and s_files and not scan_errors and not stopped():
                    seen_by_source[sid] = seen_ids
        except Exception as e:
            _prog_error(f"scan: {e}")
        finally:
            _prog_set(scan_done=True)
            for _ in range(n_readers):
                put(file_q, SENTINEL)

    # ---------------- readers ----------------
    def build_records(src, rel, ext, size, content):
        s_id = src["id"]
        doc_id = _skill_doc_id(s_id, rel)
        title, summary = _parse_skill_metadata_text(rel.rsplit("/", 1)[-1], content[:1500])
        s = _make_skill_entry(src, rel, ext, size, title, summary)
        is_priv = s["is_private"]
        proj = str(s.get("project") or "aosp_aaos").strip().lower()
        aosp_ver = str(s.get("aosp_version") or "").strip().lower()
        api_lvl = s.get("api_level") or 0
        abs_file_path = ""
        try:
            src_base = src.get("dir")
            if src_base:
                abs_file_path = (Path(src_base) / rel).resolve().as_posix()
        except Exception:
            abs_file_path = ""
        metadata = {
            "source_id": s_id,
            "source_name": s["source_name"],
            "project": proj,
            "aosp_version": aosp_ver,
            "api_level": api_lvl,
            "branch": s.get("branch") or "",
            "category": s["category"],
            "name": s["name"],
            "title": s["title"],
            "rel_path": rel,
            "scoped_path": s["scoped_path"],
            "abs_path": abs_file_path,
            "source": f"{s_id}/{rel}",
            "ext": ext,
            "type": "agent_skill",
            "visibility": "private" if is_priv else "public",
            "is_private": is_priv,
            "indexed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if ext in SKILL_CODE_EXTS:
            # AST / Structure-Aware Semantic Chunking for source code
            chunks = CodeStructureEngine.chunk_code_for_vector_db(content, rel, metadata, max_chunk_chars=4000)
            return [(ch["id"], ch["document"], ch["metadata"]) for ch in chunks]
        if ext in SKILL_CONFIG_EXTS:
            # Structure-aware chunking for AOSP build/config files (.bp, .xml, .rc, .mk, .te, .config, .json)
            chunks = CodeStructureEngine.chunk_config_for_vector_db(content, rel, metadata, max_chunk_chars=3500)
            return [(ch["id"], ch["document"], ch["metadata"]) for ch in chunks]
        # Section-chunk AI.md by '## ' headings so search_knowledge pulls only the relevant CLI section (~200-400 tokens)
        if s_id == "telua_cli_ref" and "\n## " in content:
            raw_sections = re.split(r"(?m)^(?=## )", content)
            out_recs = []
            for idx, sec in enumerate(raw_sections):
                sec = sec.strip()
                if not sec:
                    continue
                sec_title = sec.splitlines()[0].lstrip("#").strip()
                sec_meta = dict(metadata)
                sec_meta["title"] = sec_title or s["title"]
                sec_meta["category"] = "telua_cli"
                sec_doc = (
                    f"PROJECT: {proj} | AOSP_VERSION: generic | SOURCE: Telua CLI Reference (AI.md)\n"
                    f"SECTION: {sec_title}\n\n"
                    f"{sec[:4000]}"
                )
                out_recs.append((f"{doc_id}_sec_{idx}", sec_doc, sec_meta))
            if out_recs:
                return out_recs
        full_doc = (
            f"PROJECT: {proj} | AOSP_VERSION: {aosp_ver or 'generic'} | API_LEVEL: {api_lvl or 'N/A'}\n"
            f"SOURCE: {s['source_name']} ({s_id})\n"
            f"CATEGORY: {s['category']}\n"
            f"TITLE: {s['title']}\n"
            f"FILE: {s['name']} (Path: {s['scoped_path']})\n"
            f"SUMMARY: {s['summary']}\n\n"
            f"{content}"
        )
        return [(doc_id, full_doc[:15000], metadata)]

    def reader():
        try:
            while True:
                try:
                    item = file_q.get(timeout=0.5)
                except queue.Empty:
                    if stopped():
                        return
                    continue
                if item is SENTINEL or stopped():
                    return
                src, full, rel, ext, size, mtime = item
                s_id = str(src.get("id") or "")
                _mark_source_active(s_id)
                doc_id = _skill_doc_id(src["id"], rel)
                n_parts_src = source_part_counts.get(s_id, 1)
                part_idx = _shard_part_for_path(rel, n_parts_src)
                s_key = _shard_key(src.get("project"), src.get("aosp_version"), part=part_idx)
                part_sk_track = s_key if part_idx > 0 else ""
                target_q = shard_queues[s_key]
                try:
                    if size > max_file_bytes:
                        _prog_inc(files_processed=1, files_too_large=1, bytes_processed=size)
                        _mark_source_file_done(s_id, part_sk_track)
                        continue
                    prev = previous_hashes.get(doc_id) if incremental else None
                    mtime_r = round(mtime, 3)
                    need_cv = CHUNKER_VERSION if ext in SKILL_CODE_EXTS else 0
                    # Fast path: unchanged size + mtime + shard key + chunker version -> skip without reading the file
                    if (isinstance(prev, dict)
                            and prev.get("s") == size
                            and prev.get("m") == mtime_r
                            and prev.get("k") == s_key
                            and (not need_cv or prev.get("cv") == need_cv)):
                        _prog_inc(files_processed=1, files_skipped=1, bytes_processed=size)
                        _mark_source_file_done(s_id, part_sk_track)
                        continue
                    with open(full, "r", encoding="utf-8", errors="replace") as fh:
                        content = fh.read()
                    if not content.strip():
                        _prog_inc(files_processed=1, files_skipped=1, bytes_processed=size)
                        _mark_source_file_done(s_id, part_sk_track)
                        continue
                    file_hash = hashlib.md5(content.encode("utf-8")).hexdigest()
                    prev_h = prev.get("h") if isinstance(prev, dict) else prev
                    prev_k = prev.get("k") if isinstance(prev, dict) else None
                    prev_cv = prev.get("cv") if isinstance(prev, dict) else 0
                    prev_ids = list(prev.get("ids") or []) if isinstance(prev, dict) else []
                    if incremental and prev_h == file_hash and prev_k == s_key and (not need_cv or prev_cv == need_cv):
                        # Content, shard & chunker version unchanged (only touched) -> refresh mtime entry only
                        hash_entry = {"h": file_hash, "m": mtime_r, "s": size, "k": s_key, "ids": prev_ids}
                        if need_cv:
                            hash_entry["cv"] = need_cv
                        put(target_q, ("hash", doc_id, hash_entry, None, None, None, s_id))
                        _prog_inc(files_processed=1, files_skipped=1, bytes_processed=size)
                        continue
                    records = build_records(src, rel, ext, size, content)
                    new_ids = [r[0] for r in records]
                    new_id_set = set(new_ids)
                    hash_entry = {"h": file_hash, "m": mtime_r, "s": size, "k": s_key, "ids": new_ids}
                    if need_cv:
                        hash_entry["cv"] = need_cv
                    # Identify stale chunk IDs (e.g. deleted/renamed/shifted methods or moved shard)
                    stale_same = [oid for oid in prev_ids if oid not in new_id_set] if prev_k == s_key else []
                    stale_other = (prev_k, prev_ids) if (prev_k and prev_k != s_key and prev_ids) else None
                    rel_dir_lbl = rel.rsplit("/", 1)[0] if "/" in rel else "."
                    part_tag = f" · part {part_idx}/{n_parts_src}" if n_parts_src > 1 else ""
                    _prog_set(
                        current_source=f"{src.get('name') or src['id']} [{s_key}{part_tag}]",
                        current_file=f"📁 {rel_dir_lbl} — {rel.rsplit('/', 1)[-1]}",
                    )
                    put(target_q, ("docs", doc_id, hash_entry, records, stale_same, stale_other, s_id))
                    _prog_inc(files_processed=1, bytes_processed=size)
                except Exception as e:
                    _prog_inc(files_processed=1, files_failed=1, bytes_processed=size)
                    _prog_error(f"{src['id']}/{rel}: {e}")
                    _mark_source_file_done(s_id, part_sk_track)
        finally:
            for q in shard_queues.values():
                put(q, SENTINEL)

    # ---------------- writers (1 dedicated writer thread per VectorDB shard) ----------------
    try:
        from .db import parse_shard_key as _parse_shard_key, parse_shard_part as _parse_shard_part
    except ImportError:
        from db import parse_shard_key as _parse_shard_key, parse_shard_part as _parse_shard_part

    try:
        from .db.chroma.store import wait_for_active_queries as _wait_for_active_queries
    except ImportError:
        try:
            from db.chroma.store import wait_for_active_queries as _wait_for_active_queries
        except ImportError:
            def _wait_for_active_queries(timeout_s: float = 5.0, should_stop=None) -> bool:
                return True

    from concurrent.futures import ThreadPoolExecutor as _SyncEmbedPool
    try:
        from .sync_embed_window import EmbedGroup, InFlightWindow
    except ImportError:
        from sync_embed_window import EmbedGroup, InFlightWindow

    # ONE shared embed pool across ALL shards (prevents N_shards x 16 = 80 ONNX sessions -> OOM kill!)
    can_parallel_embed = n_embed_workers > 1 and callable(getattr(vdb, "_compute_embeddings_off_lock", None))
    shared_embed_pool = _SyncEmbedPool(max_workers=n_embed_workers, thread_name_prefix="SyncEmbed") if can_parallel_embed else None

    def make_writer(s_key: str):
        s_proj, s_ver, s_part = shard_specs[s_key]
        doc_q = shard_queues[s_key]
        flush_trigger = batch_size * n_embed_workers if can_parallel_embed else batch_size

        def writer():
            ids: list = []
            docs: list = []
            metas: list = []
            seen: set = set()          # per-batch: VectorDB rejects duplicate ids in one upsert
            stale_ids: list = []       # old chunk IDs in this shard to delete
            stale_other_map: Dict[str, list] = {}  # old_shard_key -> [ids] if source changed shard
            pending: list = []         # (doc_id, hash_entry, is_indexed_file)
            embed_pool = shared_embed_pool

            def commit(group):
                ids, metas, pending = group.ids, group.metas, group.pending
                stale_ids, stale_other_map = group.stale_ids, group.stale_other
                ok = True
                if stale_ids or stale_other_map or ids:
                    # Reader-priority: pause cleanly between batches while any VectorDB query() is active
                    _wait_for_active_queries(timeout_s=5.0, should_stop=stopped)
                    if stopped():
                        group.cancel()
                        return
                if ids:
                    try:
                        last_meta = metas[-1] if metas else {}
                        active_src_lbl = str(last_meta.get("source_name") or last_meta.get("source_id") or s_key).strip()
                        active_file_lbl = str(last_meta.get("rel_path") or last_meta.get("file") or "").strip()
                        _w_part = _parse_shard_part(s_key)
                        _w_total_p = source_part_counts.get(str((metas[0] or {}).get("source_id") or ""), 1) if metas else 1
                        _w_ptag = f" · part {_w_part}/{_w_total_p}" if (_w_part > 0 and _w_total_p > 1) else ""
                        _w_dir = active_file_lbl.rsplit("/", 1)[0] if "/" in active_file_lbl else ""
                        _w_fname = active_file_lbl.rsplit("/", 1)[-1] if active_file_lbl else ""
                        _prog_set(
                            current_source=f"{active_src_lbl} [{s_key}{_w_ptag}]",
                            current_file=(f"📁 {_w_dir} — {_w_fname}" if _w_dir else (f"[{s_key}] {active_file_lbl}" if active_file_lbl else f"[{s_key}] ({len(ids)} chunks)")),
                        )
                        def _commit_one_batch(b_ids, b_docs, b_metas, b_embs):
                            nonlocal ok
                            if stopped():
                                ok = False
                                return False
                            _wait_for_active_queries(timeout_s=5.0, should_stop=stopped)
                            if stopped():
                                ok = False
                                return False
                            bm = b_metas[-1] if b_metas else {}
                            b_file = str(bm.get("rel_path") or bm.get("file") or "").strip()
                            if b_file:
                                _prog_set(current_file=f"[{s_key}] {b_file}", active_stage=f"Committing +{len(b_ids)} chunks to {s_key}")
                            up_kwargs: Dict[str, Any] = {
                                "ids": b_ids,
                                "documents": b_docs,
                                "metadatas": b_metas,
                                "project": s_proj,
                                "aosp_version": s_ver,
                                "collection_name": collection_name,
                            }
                            if b_embs is not None:
                                up_kwargs["embeddings"] = b_embs
                            if s_part > 0:
                                up_kwargs["shard_part"] = s_part
                            vdb.upsert(**up_kwargs)
                            _prog_inc(chunks_written=len(b_ids), batches_written=1)
                            b_num = _SYNC_PROGRESS.get("batches_written", 0)
                            if b_num <= 5 or (b_num % 4 == 0):
                                _prog_event(f"✓ Batch #{b_num} (+{len(b_ids)} chunks) → [{s_key}] {b_file or ''}")
                            return True

                        # Commit each batch as soon as its embedding is ready (poll with stopped() so Cancel is instant)
                        for b_ids, b_docs, b_metas, b_embs in group.batches(should_stop=stopped):
                            if not _commit_one_batch(b_ids, b_docs, b_metas, b_embs):
                                break
                    except Exception as e:
                        ok = False
                        _prog_error(f"upsert[{s_key}]: {e}")
                # Delete stale chunks only after the new ones are safely written
                if ok and stale_ids:
                    try:
                        del_kw = {"project": s_proj, "aosp_version": s_ver, "collection_name": collection_name}
                        if s_part > 0:
                            del_kw["shard_part"] = s_part
                        vdb.delete_ids(stale_ids, **del_kw)
                    except Exception as e:
                        ok = False
                        _prog_error(f"delete_stale[{s_key}]: {e}")
                if ok and stale_other_map:
                    for old_sk, oids in stale_other_map.items():
                        try:
                            op, ov = _parse_shard_key(old_sk)
                            o_part = _parse_shard_part(old_sk)
                            del_kw = {"project": op, "aosp_version": ov, "collection_name": collection_name}
                            if o_part > 0:
                                del_kw["shard_part"] = o_part
                            vdb.delete_ids(oids, **del_kw)
                        except Exception as e:
                            ok = False
                            _prog_error(f"delete_moved[{old_sk}]: {e}")
                n_files = sum(1 for p in pending if p[2])
                with hash_lock:
                    for did, he, is_file, _psid in pending:
                        if ok:
                            current_hashes[did] = he
                        elif is_file:
                            current_hashes[did] = _retry_hash_entry(current_hashes.get(did), he)
                if ok and (n_files or stale_other_map):
                    with src_track_lock:
                        if s_part > 0 and n_files:
                            part_had_writes.add(s_key)
                        for _did, _he, is_f, psid in pending:
                            if is_f and psid:
                                src_written_shards.setdefault(psid, set()).add(s_key)
                                for old_sk in stale_other_map:
                                    src_written_shards.setdefault(psid, set()).add(old_sk)
                part_sk_w = s_key if s_part > 0 else ""
                for _did, _he, _is_file, psid in pending:
                    _mark_source_file_done(psid, part_sk_w)
                if ok:
                    if n_files:
                        _prog_inc(files_indexed=n_files)
                elif n_files:
                    _prog_inc(files_failed=n_files)
                group.cancel()  # no-op unless the batch loop stopped early
                checkpoint_hashes(force=False)

            window = InFlightWindow(commit, max_groups=2)

            def flush():
                nonlocal ids, docs, metas, seen, stale_ids, stale_other_map, pending
                group = EmbedGroup(ids, docs, metas, batch_size, stale_ids, stale_other_map, pending)
                ids, docs, metas, seen, stale_ids, stale_other_map, pending = [], [], [], set(), [], {}, []
                if embed_pool is not None and group.ids and not stopped():
                    try:
                        get_col = getattr(vdb, "_get_collection", None)
                        col_handle = (
                            (get_col(s_proj, s_ver, collection_name, shard_part=s_part) if s_part > 0 else get_col(s_proj, s_ver, collection_name))
                            if callable(get_col)
                            else None
                        )
                        group.submit(embed_pool, vdb._compute_embeddings_off_lock, col_handle)
                        _prog_set(active_stage=f"Parallel Embedding ({len(group.ids)} chunks · {n_embed_workers} workers)")
                        _prog_event(f"⚡ Dispatched {len(group.ids)} chunks ({len(group.sub_batches)} batches) [{s_key}]")
                    except Exception as e:
                        _prog_error(f"embed dispatch[{s_key}]: {e}")
                window.push(group)

            sentinels = 0
            try:
                while sentinels < n_readers:
                    if stopped():
                        break
                    try:
                        item = doc_q.get(timeout=0.5)
                    except queue.Empty:
                        if stopped():
                            break
                        window.drain()  # readers are idle: commit what is already embedding
                        continue
                    if item is SENTINEL:
                        sentinels += 1
                        continue
                    kind, did, he, records, s_same, s_other, item_sid = item
                    if kind == "docs":
                        if s_same:
                            stale_ids.extend(s_same)
                        if s_other:
                            old_sk, oids = s_other
                            stale_other_map.setdefault(old_sk, []).extend(oids)
                        for rid, doc, meta in records:
                            if rid in seen:
                                continue
                            seen.add(rid)
                            ids.append(rid)
                            docs.append(doc)
                            metas.append(meta)
                        pending.append((did, he, True, item_sid))
                    else:
                        pending.append((did, he, False, item_sid))
                    if len(ids) >= flush_trigger or len(pending) >= 2000:
                        flush()
                        # Cooperative GIL/IO yield between batches so 100GB+ syncs never starve
                        # Flask HTTP handlers, Visual Code BM25s, or AI Agent SSE streaming.
                        if not _SYNC_CANCEL.is_set():
                            time.sleep(0.02)
                if not stopped():
                    flush()
                    window.drain()
            except Exception as e:
                _prog_error(f"writer[{s_key}]: {e}")
                abort.set()
            finally:
                window.cancel()  # empty after a normal drain

        return writer

    threads = [threading.Thread(target=walker, name="ChromaSyncWalker", daemon=True)]
    threads += [threading.Thread(target=reader, name=f"ChromaSyncReader-{i}", daemon=True) for i in range(n_readers)]
    threads += [
        threading.Thread(target=make_writer(sk), name=f"ChromaSyncWriter-{sk}", daemon=True)
        for sk in shard_specs
    ]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        with _SYNC_STATE_LOCK:
            _ACTIVE_SYNCING_SOURCES.clear()
        if shared_embed_pool is not None:
            if stopped():
                # Cancel all queued ONNX futures immediately instead of waiting for the entire backlog
                shared_embed_pool.shutdown(wait=False, cancel_futures=True)
            else:
                shared_embed_pool.shutdown(wait=True)
        try:
            from .db.embeddings import set_sync_cancel_flag
            set_sync_cancel_flag(False)
        except Exception as _exc:
            _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
        # Release all pooled sync ONNX sessions and return freed glibc heap arenas to Linux OS
        freed_s = 0
        try:
            from .db.embeddings import release_sync_bge_sessions
            freed_s = release_sync_bge_sessions()
            if freed_s > 0:
                _prog_event(f"🧹 Released {freed_s} ONNX session(s) & trimmed RAM")
        except Exception:
            import gc
            gc.collect()
        p_end = get_sync_progress()
        _sync_ram_log(
            "DONE",
            f"cancelled={_SYNC_CANCEL.is_set()} indexed={p_end.get('files_indexed', 0)} "
            f"chunks={p_end.get('chunks_written', 0)} elapsed={p_end.get('elapsed_s', 0)}s freed_onnx={freed_s}",
        )

    deleted_shards: set = set()
    if not _SYNC_CANCEL.is_set() and not abort.is_set():
        try:
            from .sync_cleanup import remove_deleted_files
        except ImportError:
            from sync_cleanup import remove_deleted_files

        def _delete_chunks(shard_k, chunk_ids):
            proj, ver = _parse_shard_key(shard_k)
            s_pt = _parse_shard_part(shard_k)
            _wait_for_active_queries(timeout_s=5.0, should_stop=stopped)
            del_kw = {"project": proj, "aosp_version": ver, "collection_name": collection_name}
            if s_pt > 0:
                del_kw["shard_part"] = s_pt
            vdb.delete_ids(chunk_ids, **del_kw)
            if shard_k:
                deleted_shards.add(shard_k)

        all_ids = (
            [str(s.get("id") or "") for s in sources]
            if target_id_set
            else [str(s.get("id") or "") for s in [*(cfg.get("sources") or []), *sources]]
        )
        shard_of_source = {
            str(s.get("id") or ""): _shard_key(s.get("project"), s.get("aosp_version")) for s in sources
        }
        n_removed = remove_deleted_files(current_hashes, seen_by_source, [i for i in all_ids if i],
                                         shard_of_source, _delete_chunks, _prog_error)
        if n_removed:
            _prog_event(f"🗑️ Removed chunks of {n_removed:,} deleted file(s)")

    try:
        checkpoint_hashes(force=True, log_progress=False)
    except Exception as e:
        _prog_error(f"save hashes: {e}")

    cancelled = _SYNC_CANCEL.is_set()

    # BM25 warmup: schedule asynchronously on the dedicated bounded BM25 thread pool
    # right after VectorDB sync finishes so sync completion is never blocked and
    # each shard is protected by a per-shard timeout. For targeted single-source / subset
    # syncs (e.g. Regenerate), only rebuild the shards belonging to those sources.
    bm25_warmup = {"scheduled": False}
    if not cancelled and not abort.is_set():
        post_shards: Optional[List[str]] = None
        post_label = "post-sync (all shards)"
        if target_id_set:
            touched = {k for shs in src_written_shards.values() for k in shs} | deleted_shards
            for s in sources:
                touched.add(_shard_key(s.get("project"), s.get("aosp_version")))
            post_shards = sorted(k for k in touched if k) or None
            if post_shards:
                post_label = f"post-sync ({','.join(post_shards[:3])})"
        bm25_warmup = trigger_bm25s_sync(
            vdb,
            collection_name=collection_name,
            shard_keys=post_shards,
            async_mode=True,
            label=post_label,
            is_final=True,
        )

    p = get_sync_progress()
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db_usage = {}
    try:
        db_usage = get_vectordb_disk_usage(refresh=True)
    except Exception as _exc:
        _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
    if not cancelled and not abort.is_set():
        prev_st = get_mcp_skill_state()
        state_payload = {"last_sync": timestamp, "indexed_count": p["files_discovered"], "db_usage": db_usage}
        if source_size_acc:
            merged_sizes = dict(prev_st.get("source_sizes") or {}) if target_id_set else {}
            merged_sizes.update(source_size_acc)
            state_payload["source_sizes"] = merged_sizes
        if source_part_counts:
            merged_parts = dict(prev_st.get("source_shard_parts") or {}) if target_id_set else {}
            merged_parts.update(source_part_counts)
            state_payload["source_shard_parts"] = merged_parts
        merged_statuses = dict(prev_st.get("source_sync_status") or {})
        merged_last_synced = dict(prev_st.get("source_last_synced") or {})
        for s in sources:
            sid = str(s.get("id") or "")
            if sid:
                merged_statuses[sid] = SOURCE_SYNC_READY
                if sid in src_synced_at:
                    merged_last_synced[sid] = src_synced_at[sid]
                elif src_written_shards.get(sid) or not incremental or not merged_last_synced.get(sid):
                    merged_last_synced[sid] = timestamp
        state_payload["source_sync_status"] = merged_statuses
        state_payload["source_last_synced"] = merged_last_synced
        if new_snapshots:
            merged_snaps = get_source_snapshots()
            merged_snaps.update(new_snapshots)
            save_source_snapshots(merged_snaps)
        # Keep mcp_skills_state.json tiny (strip any legacy inline source_snapshots)
        if "source_snapshots" in prev_st:
            state_payload["source_snapshots"] = {}
        # Sync finished cleanly: clear any previous interrupted-resume list so the
        # next startup sync covers ALL sources again.
        state_payload["interrupted_sync_sources"] = []
        save_mcp_skill_state(state_payload)
    else:
        # Mark interrupted sources clearly instead of leaving them stuck in IS_SYNC forever.
        # Any source NOT in `src_marked_done` (e.g. stopped at 10/30 MB) is ALWAYS recorded in
        # `interrupted_sync_sources` so the next startup sync resumes the remaining files using
        # the checkpointed file hashes — even when partial chunks already exist on disk.
        per_src_now = (db_usage or {}).get("per_source") or {}
        end_statuses = {}
        interrupted_ids = []
        completed_snaps = {}
        for s in sources:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            is_fully_done = sid in src_marked_done
            has_chunks = any(k.endswith(f"::{sid}") and int((v or {}).get("chunks") or 0) > 0 for k, v in per_src_now.items())
            if is_fully_done:
                end_statuses[sid] = SOURCE_SYNC_READY
                if sid in new_snapshots:
                    completed_snaps[sid] = new_snapshots[sid]
            else:
                end_statuses[sid] = SOURCE_SYNC_READY if has_chunks else (SOURCE_SYNC_NOT_SYNCED if cancelled else SOURCE_SYNC_ERROR)
                interrupted_ids.append(sid)
        set_source_sync_statuses(end_statuses)
        # Persist the not-finished sources (and snapshots of any sources that DID finish cleanly)
        try:
            if completed_snaps:
                merged_snaps_i = get_source_snapshots()
                merged_snaps_i.update(completed_snaps)
                save_source_snapshots(merged_snaps_i)
            save_mcp_skill_state({"interrupted_sync_sources": interrupted_ids})
        except Exception as _exc:
            _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
    invalidate_skill_scan_cache()
    try:
        from .agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)

    return {
        "ok": not cancelled and not abort.is_set(),
        "cancelled": cancelled,
        "error": p.get("last_error", "") if abort.is_set() else "",
        "indexed": p["files_indexed"],
        "chunks": p["chunks_written"],
        "skipped": p["files_skipped"],
        "too_large": p["files_too_large"],
        "failed": p["files_failed"],
        "errors": p["errors"],
        "total_files": p["files_discovered"],
        "sources_count": len(sources),
        "shards": sorted(shard_specs.keys()),
        "elapsed_s": p["elapsed_s"],
        "last_sync": timestamp,
        "collection": collection_name,
        "chroma_path": str(chroma_base / "shards"),
        "bm25_warmup": bm25_warmup,
    }


def _run_sync_job(
    collection_name: str,
    incremental: bool,
    source_ids: Optional[List[str]] = None,
) -> dict:
    """Execute a sync job (caller holds _CHROMA_LOCK and has reset the progress)."""
    try:
        res = _run_sync_pipeline(collection_name, incremental, source_ids=source_ids)
    except Exception as e:
        _prog_error(str(e))
        res = {"ok": False, "error": str(e), "indexed": 0}
    phase = "cancelled" if res.get("cancelled") else ("done" if res.get("ok") else "error")
    _prog_set(running=False, phase=phase, finished_at=time.time(), result=res, current_file="")
    try:
        snap = get_sync_progress()
        # Keep a lightweight persisted summary in mcp_skills_state.json so restart preserves last sync info
        persisted = {k: v for k, v in snap.items() if k != "result"}
        persisted["running"] = False
        save_mcp_skill_state({"last_sync_progress": persisted})
    except Exception as _exc:
        _log.debug("_run_sync_job ignored error: %s", _exc, exc_info=True)
    return res


def _reset_progress(trigger: str) -> None:
    _SYNC_CANCEL.clear()
    try:
        from .db.embeddings import set_sync_cancel_flag
        set_sync_cancel_flag(False)
    except Exception as _exc:
        _log.debug("_reset_progress ignored error: %s", _exc, exc_info=True)
    with _SYNC_STATE_LOCK:
        _SYNC_PROGRESS.clear()
        _SYNC_PROGRESS.update(_new_progress(trigger))


def sync_skills_to_chroma(
    collection_name: str = "telua_knowledge",
    incremental: bool = True,
    trigger: str = "manual",
    source_ids: Optional[List[str]] = None,
) -> dict:
    """Blocking sync of configured sources into ChromaDB (used by scheduler / MCP CLI).

    If incremental=True, unchanged files (size+mtime, then MD5) are not re-embedded.
    Returns immediately with busy=True if another sync is already running.
    """
    if not _CHROMA_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "A ChromaDB sync is already running.", "indexed": 0}
    try:
        _reset_progress(trigger)
        return _run_sync_job(collection_name, incremental, source_ids=source_ids)
    finally:
        _CHROMA_LOCK.release()


def start_sync_job(
    collection_name: str = "telua_knowledge",
    incremental: bool = True,
    trigger: str = "web",
    source_ids: Optional[List[str]] = None,
    pre_hook=None,
) -> dict:
    """Start a sync in a background thread and return immediately (for Flask)."""
    if not _CHROMA_LOCK.acquire(blocking=False):
        return {"ok": True, "started": False, "already_running": True, "progress": get_sync_progress()}
    try:
        _reset_progress(trigger)

        def _bg():
            try:
                if callable(pre_hook):
                    pre_hook()
                    if _SYNC_CANCEL.is_set():
                        _prog_set(running=False, phase="cancelled", finished_at=time.time())
                        return
                _run_sync_job(collection_name, incremental, source_ids=source_ids)
            except Exception as exc:
                _prog_error(str(exc))
                _prog_set(running=False, phase="error", finished_at=time.time())
            finally:
                _CHROMA_LOCK.release()

        try:
            from .ai_executors import get_sync_pool
        except ImportError:
            from ai_executors import get_sync_pool
        get_sync_pool().submit(_bg)
    except Exception:
        _CHROMA_LOCK.release()
        raise
    return {"ok": True, "started": True, "progress": get_sync_progress()}


def reindex_mcp_source(source_key: str, collection_name: str = "telua_knowledge") -> Tuple[dict, int]:
    """Purge VectorDB chunks & hashes for ONE source and regenerate it in the background (returns immediately)."""
    key = str(source_key or "").strip()
    if not key:
        return {"ok": False, "error": "Missing source key."}, 400
    if _CHROMA_LOCK.locked() or get_sync_progress().get("running"):
        return {"ok": False, "error": "A VectorDB sync is already running. Wait or cancel it first."}, 409

    all_sources = get_all_configured_sources()
    target = next(
        (s for s in all_sources if str(s.get("uuid") or "") == key or str(s.get("id") or "") == key),
        None,
    )
    if not target:
        return {"ok": False, "error": f"Knowledge Source '{key}' not found."}, 404
    if not bool(target.get("enabled", True)):
        return {"ok": False, "error": f"Source '{target.get('name') or key}' is disabled. Enable it first."}, 400
    if not target.get("exists", False):
        return {"ok": False, "error": f"Source directory not found on disk: {target.get('local_path') or key}"}, 400

    sid = str(target["id"])
    sname = str(target.get("name") or sid)

    def _purge_before_sync():
        t_purge = time.monotonic()
        _log.info("[Telua Purge] START source=%s (%s)", sid, sname)
        _prog_set(current_source=sname, active_stage=f"🧹 Purging old chunks for {sname}…")
        _prog_event(f"🧹 Purging old VectorDB chunks & hashes for '{sname}'…", stage="Purging old chunks…")
        purge_res = purge_removed_sources([target], collection_name=collection_name)
        try:
            snaps = get_source_snapshots()
            if sid in snaps:
                snaps.pop(sid, None)
                save_source_snapshots(snaps)
        except Exception as _exc:
            _log.debug("_purge_before_sync ignored error: %s", _exc, exc_info=True)
        purge_s = round(time.monotonic() - t_purge, 1)
        _log.info(
            "[Telua Purge] DONE source=%s elapsed=%.1fs deleted_docs=%d purged_hashes=%d",
            sid, purge_s, int(purge_res.get("deleted_docs") or 0), int(purge_res.get("purged_hashes") or 0),
        )
        _prog_event(
            f"✓ Purged {int(purge_res.get('deleted_docs') or 0):,} old chunk(s), "
            f"{int(purge_res.get('purged_hashes') or 0):,} hash(es) for '{sname}' in {purge_s}s — starting fresh sync…"
        )

    res = start_sync_job(
        collection_name=collection_name,
        incremental=False,
        trigger=f"reindex:{sid}",
        source_ids=[sid],
        pre_hook=_purge_before_sync,
    )
    if res.get("started"):
        set_source_sync_status(sid, SOURCE_SYNC_IS_SYNC)
        _prog_set(
            current_source=sname,
            active_stage=f"🧹 Purging old chunks for {sname}…",
            sources_total=1,
        )
        res["progress"] = get_sync_progress()
    res["source_id"] = sid
    res["source_name"] = sname
    res["sync_status"] = SOURCE_SYNC_IS_SYNC if res.get("started") else get_source_sync_status(sid)
    res["source_statuses"] = (res.get("progress") or {}).get("source_statuses") or {sid: res["sync_status"]}
    return res, 202


def _adaptive_split_folder_tree(
    root_dir: Path,
    *,
    target_bytes: int = 0,
    max_depth: int = 4,
) -> Tuple[List[dict], int, int, int]:
    """Single-pass adaptive subfolder splitting algorithm for large AOSP / code trees.

    1. Walks `root_dir` ONCE to build an exact in-memory directory tree with
       `(own_bytes, own_files, total_bytes, total_files, children)`.
    2. Computes a relative target size when `target_bytes == 0`:
       - Small trees (< 15 MB): keep natural top-level folders (no over-splitting).
       - Large trees (e.g. 300 MB `frameworks/base`): `clamp(total_bytes // 6, 15 MB, 60 MB)`
         so folders split into balanced, meaningful modules rather than a rigid 30 MB cut.
    3. Recursively drills down into any folder exceeding `target_bytes` (automatically
       unwrapping single-child wrapper chains like `core/java/com/android/...` without
       wasting depth levels) up to `max_depth`.

    Returns `(items, total_bytes, total_files, eff_target_bytes)`.
    """
    # Build tree nodes keyed by relative posix path ("." for root)
    nodes: Dict[str, dict] = {}

    def _get_node(rel_k: str) -> dict:
        nd = nodes.get(rel_k)
        if nd is None:
            nd = {
                "rel": rel_k,
                "own_bytes": 0,
                "own_files": 0,
                "total_bytes": 0,
                "total_files": 0,
                "children": [],
            }
            nodes[rel_k] = nd
        return nd

    _get_node(".")
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKILL_IGNORE_DIRS and not d.startswith(".")
        ]
        rel_p = Path(dirpath).relative_to(root_dir)
        rel_k = "." if not rel_p.parts else rel_p.as_posix()
        nd = _get_node(rel_k)
        for d in dirnames:
            child_k = d if rel_k == "." else f"{rel_k}/{d}"
            _get_node(child_k)
            nd["children"].append(child_k)
        for fn in filenames:
            ext = Path(fn).suffix.lower()
            if ext not in SKILL_VALID_EXTS:
                continue
            try:
                sz = (Path(dirpath) / fn).stat().st_size
            except OSError:
                continue
            nd["own_bytes"] += sz
            nd["own_files"] += 1

    # Bottom-up aggregation (deepest paths first)
    for rel_k in sorted(nodes.keys(), key=lambda k: (0 if k == "." else k.count("/") + 1), reverse=True):
        nd = nodes[rel_k]
        tb = nd["own_bytes"]
        tf = nd["own_files"]
        non_empty_children = []
        for ck in nd["children"]:
            cnd = nodes[ck]
            if cnd["total_files"] > 0:
                tb += cnd["total_bytes"]
                tf += cnd["total_files"]
                non_empty_children.append(ck)
        nd["total_bytes"] = tb
        nd["total_files"] = tf
        nd["children"] = non_empty_children

    root_nd = nodes["."]
    total_bytes = root_nd["total_bytes"]
    total_files = root_nd["total_files"]

    # Determine effective target threshold
    # target_bytes < 0  -> top-level only (no recursive split)
    # target_bytes == 0 -> default to configured sync_auto_split_mb (e.g. 30 MB)
    # target_bytes > 0  -> explicit user threshold
    if target_bytes < 0:
        eff_target = 0
    elif target_bytes == 0:
        cfg_split_mb = _cfg_int(get_mcp_skill_config(), "sync_auto_split_mb", DEFAULT_SYNC_AUTO_SPLIT_MB, 0, 2000)
        eff_target = cfg_split_mb * 1024 * 1024 if cfg_split_mb > 0 else 0
    else:
        eff_target = int(target_bytes)

    items: List[dict] = []

    def _emit_subtree(rel_k: str, depth: int) -> None:
        nd = nodes[rel_k]
        if nd["total_files"] <= 0:
            return
        # Unwrap single-child wrapper directories (e.g. core/java/android/...) without burning depth
        cur_k = rel_k
        cur_nd = nd
        while (
            eff_target > 0
            and cur_nd["total_bytes"] > eff_target
            and len(cur_nd["children"]) == 1
            and cur_nd["own_files"] == 0
        ):
            cur_k = cur_nd["children"][0]
            cur_nd = nodes[cur_k]

        should_split = (
            eff_target > 0
            and cur_nd["total_bytes"] > eff_target
            and depth < max_depth
            and len(cur_nd["children"]) >= 1
        )
        if not should_split:
            items.append({
                "rel_path": cur_k,
                "bytes": cur_nd["total_bytes"],
                "files": cur_nd["total_files"],
                "auto_split": cur_k != rel_k or depth > 1,
            })
            return

        for ck in cur_nd["children"]:
            _emit_subtree(ck, depth + 1)
        if cur_nd["own_files"] > 0:
            items.append({
                "rel_path": cur_k,
                "bytes": cur_nd["own_bytes"],
                "files": cur_nd["own_files"],
                "direct_only": True,
                "auto_split": True,
            })

    if root_nd["children"]:
        for ck in root_nd["children"]:
            _emit_subtree(ck, depth=1)
    if root_nd["own_files"] > 0:
        items.append({
            "rel_path": ".",
            "bytes": root_nd["own_bytes"],
            "files": root_nd["own_files"],
            "direct_only": True,
            "auto_split": False,
        })

    return items, total_bytes, total_files, eff_target


def list_source_subfolders(source_key: str, target_mb: Optional[int] = None) -> Tuple[dict, int]:
    """List balanced subfolders of a configured Knowledge Source using adaptive relative splitting.

    - `target_mb=None` or `0`: Auto-relative mode (splits folders > clamp(total/6, 15..60 MB),
      unwrapping single-child wrapper dirs like `core/java/android/...`).
    - `target_mb=-1`: Top-level folders only (no recursive split).
    - `target_mb > 0`: Explicit threshold in MB (e.g. 20, 40, 60).
    """
    key = str(source_key or "").strip()
    if not key:
        return {"ok": False, "error": "Missing source key."}, 400
    all_sources = get_all_configured_sources()
    target = next(
        (s for s in all_sources if str(s.get("uuid") or "") == key or str(s.get("id") or "") == key),
        None,
    )
    if not target:
        return {"ok": False, "error": f"Knowledge Source '{key}' not found."}, 404
    raw_root = str(target.get("resolved_path") or target.get("local_path") or "").strip()
    root_dir = Path(raw_root)
    if not root_dir.is_dir():
        root_dir = (_repo_root() / raw_root).resolve()
    if not root_dir.is_dir():
        return {"ok": False, "error": f"Source directory not found on disk: {raw_root}"}, 400
    root_dir = root_dir.resolve()

    sid = str(target.get("id") or "")
    sname = str(target.get("name") or sid)
    proj = str(target.get("project") or "aosp_aaos")
    ver = str(target.get("aosp_version") or "")
    vis = str(target.get("visibility") or ("private" if target.get("is_private") else "public"))

    existing_paths = set()
    for s in all_sources:
        rp = str(s.get("resolved_path") or s.get("local_path") or "").strip()
        if rp:
            try:
                existing_paths.add(Path(rp).resolve().as_posix().lower())
            except OSError:
                existing_paths.add(rp.replace("\\", "/").rstrip("/").lower())

    prog = get_sync_progress()
    parent_status = get_source_sync_status(sid, has_data=bool(target.get("exists")))
    active_file_str = str(prog.get("current_file") or "") if prog.get("running") else ""
    snap_dirs = {}
    try:
        snap = get_source_snapshots().get(sid)
        if isinstance(snap, dict) and isinstance(snap.get("dirs"), dict):
            snap_dirs = snap["dirs"]
    except Exception as _exc:
        _log.debug("list_source_subfolders ignored error: %s", _exc, exc_info=True)

    try:
        t_mb = 0 if target_mb is None else int(target_mb)
    except (TypeError, ValueError):
        t_mb = 0
    target_bytes = -1 if t_mb < 0 else (t_mb * 1024 * 1024 if t_mb > 0 else 0)

    try:
        raw_items, total_bytes, total_files, eff_target = _adaptive_split_folder_tree(
            root_dir, target_bytes=target_bytes, max_depth=4
        )
    except OSError as exc:
        return {"ok": False, "error": f"Failed to scan subfolders: {exc}"}, 500

    folders = []
    for it in raw_items:
        rel_p = it["rel_path"]
        is_direct = bool(it.get("direct_only"))
        if rel_p == ".":
            full_p = root_dir
            already_added = True
            disp_name = "(root files)"
        else:
            full_p = (root_dir / rel_p).resolve()
            already_added = is_direct or (full_p.as_posix().lower() in existing_paths)
            disp_name = f"{rel_p} (direct files)" if is_direct else rel_p

        folder_status = parent_status
        if parent_status == SOURCE_SYNC_IS_SYNC:
            if rel_p != "." and (f"📁 {rel_p}" in active_file_str or f"/{rel_p}/" in active_file_str):
                folder_status = SOURCE_SYNC_IS_SYNC
            elif any(d == rel_p or d.startswith(f"{rel_p}/") for d in snap_dirs):
                folder_status = SOURCE_SYNC_READY
        folders.append({
            "name": disp_name,
            "rel_path": rel_p,
            "full_path": full_p.as_posix(),
            "file_count": it["files"],
            "size_bytes": it["bytes"],
            "size_human": _format_bytes(it["bytes"]),
            "status": folder_status,
            "auto_split": bool(it.get("auto_split")),
            "already_added": already_added,
            "suggested_id": re.sub(r"[^a-z0-9_]", "_", f"{sid}_{rel_p}".lower()).strip("_"),
            "suggested_name": f"{sname} / {rel_p}" if rel_p != "." else sname,
        })

    folders.sort(key=lambda x: (x["rel_path"] == ".", -x["size_bytes"], x["name"]))
    return {
        "ok": True,
        "source_id": sid,
        "source_name": sname,
        "root_path": root_dir.as_posix(),
        "project": proj,
        "aosp_version": ver,
        "visibility": vis,
        "total_bytes": total_bytes,
        "total_human": _format_bytes(total_bytes),
        "total_files": total_files,
        "target_mb": t_mb,
        "effective_target_human": _format_bytes(eff_target) if eff_target > 0 else "Top-level",
        "folders": folders,
    }, 200


def cancel_sync_job() -> dict:
    """Request immediate cancellation of the running sync (already-written batches are kept)."""
    if not get_sync_progress().get("running") and not _CHROMA_LOCK.locked():
        return {"ok": False, "error": "No sync is running."}
    _SYNC_CANCEL.set()
    try:
        from .db.embeddings import set_sync_cancel_flag
        set_sync_cancel_flag(True)
    except Exception as _exc:
        _log.debug("cancel_sync_job ignored error: %s", _exc, exc_info=True)
    _prog_set(cancel_requested=True, phase="cancelling", active_stage="⏹ Cancelling sync…")
    _prog_event("⏹ Cancel requested by user — stopping queued batches")
    return {"ok": True}


def drain_sync_on_shutdown(timeout_s: float = 8.0) -> dict:
    """Gracefully cancel and wait for any active VectorDB sync batch to flush & checkpoint hashes.

    Called from SIGTERM/SIGINT shutdown handlers so `telua web restart` never cuts through
    an active ChromaDB HNSW/SQLite `upsert()` mid-write. Returns immediately if no sync is running.
    """
    _STOP_EVENT.set()
    is_running = bool(get_sync_progress().get("running")) or _CHROMA_LOCK.locked()
    if not is_running:
        return {"was_running": False, "drained": True, "elapsed_s": 0.0}

    t0 = time.monotonic()
    _SYNC_CANCEL.set()
    _prog_set(cancel_requested=True, phase="cancelling")

    deadline = t0 + max(0.5, float(timeout_s))
    drained = False
    while time.monotonic() < deadline:
        if _CHROMA_LOCK.acquire(timeout=0.05):
            _CHROMA_LOCK.release()
            drained = True
            break
    elapsed = round(time.monotonic() - t0, 3)
    return {"was_running": True, "drained": drained, "elapsed_s": elapsed}


# ==============================================================================
# Background Scheduler (Startup + Periodic Timer e.g. 3h, 6h)
# ==============================================================================

_SCHEDULER_THREAD = None
_STOP_EVENT = threading.Event()


def start_mcp_background_scheduler():
    """Start background scheduler for ChromaDB skills training.
    
    1. Triggers an initial sync 3 seconds after web start.
    2. Runs an incremental sync check every N hours (default 3h or 6h).
    """
    global _SCHEDULER_THREAD
    if _SCHEDULER_THREAD is not None and _SCHEDULER_THREAD.is_alive():
        return

    _STOP_EVENT.clear()

    def _worker():
        # 1. Startup sync (defaults to 1h after startup so web boot stays instant, or 3s if startup_delay_hours == 0)
        cfg = get_mcp_skill_config()
        try:
            delay_h = float(cfg.get("startup_delay_hours", 1) or 0)
        except (ValueError, TypeError):
            delay_h = 1.0
        if delay_h > 0:
            delay_sec = max(30, int(delay_h * 3600))
            for _ in range(delay_sec // 30):
                if _STOP_EVENT.wait(30.0):
                    return
            rem = delay_sec % 30
            if rem and _STOP_EVENT.wait(float(rem)):
                return
        else:
            if _STOP_EVENT.wait(3.0):
                return

        cfg = get_mcp_skill_config()
        if cfg.get("auto_sync_enabled", True) and cfg.get("sync_on_startup", True):
            try:
                # Resume-after-interrupt: when the previous sync ended abnormally
                # (cancel / error / crash), only the unfinished sources are re-synced.
                # Missing/empty key (first run, clean previous sync, hard kill before
                # the state write) falls back to a full sync of ALL sources — safe.
                resume_ids: Optional[List[str]] = None
                try:
                    raw_interrupted = get_mcp_skill_state().get("interrupted_sync_sources")
                    if isinstance(raw_interrupted, list) and raw_interrupted:
                        resume_ids = [str(x).strip() for x in raw_interrupted if str(x).strip()]
                except Exception:
                    resume_ids = None
                if resume_ids:
                    _log.info("[Telua MCP Sync] Startup sync resuming %d interrupted source(s): %s",
                              len(resume_ids), ", ".join(resume_ids))
                res = sync_skills_to_chroma(incremental=True, trigger="startup", source_ids=resume_ids)
                _log.info(
                    "[Telua MCP Sync] Startup sync completed (delay=%g h): %s updated, %s cached "
                    "(total %s skills across %s sources).",
                    delay_h,
                    res.get("indexed", 0),
                    res.get("skipped", 0),
                    res.get("total_files", 0),
                    res.get("sources_count", 0),
                )
            except Exception as e:
                _log.warning("[Telua MCP Sync] Startup sync warning: %s", e)

        # 2. Periodic loop (checks every interval: 3h, 6h, 12h, etc.)
        while not _STOP_EVENT.is_set():
            cfg = get_mcp_skill_config()
            interval_val = cfg.get("sync_interval_hours", 3)
            try:
                interval_hours = float(interval_val)
            except (ValueError, TypeError):
                interval_hours = 3.0
            if interval_hours <= 0:
                return

            sleep_total = max(180, int(interval_hours * 3600))
            for _ in range(sleep_total // 30):
                if _STOP_EVENT.wait(30.0):
                    return

            cfg = get_mcp_skill_config()
            if cfg.get("auto_sync_enabled", True):
                try:
                    res = sync_skills_to_chroma(incremental=True, trigger="scheduled")
                    if res.get("indexed", 0) > 0:
                        _log.info(
                            "[Telua MCP Sync] Periodic (%sh) sync: %s updated.",
                            interval_hours,
                            res.get("indexed"),
                        )
                except Exception as e:
                    _log.warning("[Telua MCP Sync] Periodic sync error: %s", e)

    _SCHEDULER_THREAD = threading.Thread(target=_worker, name="TeluaMcpSyncScheduler", daemon=True)
    _SCHEDULER_THREAD.start()


def stop_mcp_background_scheduler():
    """Stop the background scheduler thread."""
    _STOP_EVENT.set()


# ==============================================================================
# Model Context Protocol (MCP) JSON-RPC 2.0 Server Interface
# Can be run via: python web/ai/telua_mcp_skill.py --mcp
# Re-exported from dedicated submodules for full backward compatibility.
# ==============================================================================

try:
    from .mcp_git_sync import (
        _build_git_auth_args,
        _github_token_file,
        _mask_gh_token,
        _normalize_git_clone_url,
        get_github_token,
        get_github_token_public_status,
        save_github_token,
        sync_git_source,
        test_github_token,
    )
    from .mcp_stdio_legacy import run_mcp_stdio_server
except ImportError:
    from mcp_git_sync import (
        _build_git_auth_args,
        _github_token_file,
        _mask_gh_token,
        _normalize_git_clone_url,
        get_github_token,
        get_github_token_public_status,
        save_github_token,
        sync_git_source,
        test_github_token,
    )
    from mcp_stdio_legacy import run_mcp_stdio_server


if __name__ == "__main__":
    if "--mcp" in sys.argv or "--stdio" in sys.argv:
        run_mcp_stdio_server()
    else:
        # CLI test mode
        cfg = get_mcp_skill_config()
        skills = scan_skills()
        print(f"Telua MCP Multi-Skill Provider: found {len(skills)} skills across {len(resolve_skill_sources())} sources.")
        by_src = {}
        for s in skills:
            by_src[s['source_id']] = by_src.get(s['source_id'], 0) + 1
        print("Skills per source:", by_src)
        categories = sorted(set(s['category'] for s in skills))
        print(f"Total categories ({len(categories)}):", categories[:10], "...")
        if "--sync" in sys.argv:
            print("Syncing all sources to ChromaDB...")
            res = sync_skills_to_chroma()
            print("Sync Result:", res)
