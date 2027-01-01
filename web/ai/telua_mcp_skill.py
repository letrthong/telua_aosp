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
        "branch": "main",
        "enabled": True,
        "visibility": "public",
    },
    {
        "id": "claude_code_java",
        "name": "Claude Code Java Agent Skills",
        "repo_url": "https://github.com/decebals/claude-code-java.git",
        "local_path": "repos/claude-code-java",
        "project": "code_skill",
        "branch": "main",
        "enabled": True,
        "visibility": "public",
    },
    {
        "id": "tests_code_samples",
        "name": "Test Code Samples (Java & C++ Fixtures)",
        "repo_url": "",
        "local_path": "tests/code",
        "project": "aosp_aaos",
        "aosp_version": "samples",
        "branch": "",
        "enabled": False,
        "visibility": "public",
    },
]
_DEFAULT_PROJECT_BY_SOURCE_ID = {s["id"]: s["project"] for s in DEFAULT_SOURCES if s.get("id") and s.get("project")}

DEFAULT_AOSP_VERSIONS = [
    {"id": "auto", "name": "⚡ Auto-detect (A12-A17+)", "is_auto": True},
    {"id": "a17", "name": "Android 17 (Cinnamon Bun)"},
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


try:
    from .mcp.aosp_detect import detect_aosp_version_from_path  # noqa: F401
except ImportError:
    from mcp.aosp_detect import detect_aosp_version_from_path  # noqa: F401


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
            is_custom = bool(v_id not in {"auto", "a17", "a16", "a15", "a14", "a13", "a12"})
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


try:
    from .mcp.disk_and_purge import purge_removed_sources  # noqa: F401
except ImportError:
    from mcp.disk_and_purge import purge_removed_sources  # noqa: F401


try:
    from .mcp.disk_and_purge import prune_unused_vectordb_shards  # noqa: F401
except ImportError:
    from mcp.disk_and_purge import prune_unused_vectordb_shards  # noqa: F401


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


try:
    from .mcp.aosp_discovery import _estimate_indexable_dir_size  # noqa: F401
except ImportError:
    from mcp.aosp_discovery import _estimate_indexable_dir_size  # noqa: F401


try:
    from .mcp.aosp_discovery import discover_aosp_subfolders  # noqa: F401
except ImportError:
    from mcp.aosp_discovery import discover_aosp_subfolders  # noqa: F401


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
            # str() so the dict is JSON-serializable (PosixPath is not);
            # all consumers wrap the value with Path(...) or str(...) themselves.
            "dir": str(p) if exists else None,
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


try:
    from .mcp.disk_and_purge import get_vectordb_disk_usage  # noqa: F401
except ImportError:
    from mcp.disk_and_purge import get_vectordb_disk_usage  # noqa: F401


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


try:
    from .mcp.disk_and_purge import serialize_mcp_source  # noqa: F401
except ImportError:
    from mcp.disk_and_purge import serialize_mcp_source  # noqa: F401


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
                "dir": str(primary),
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
            sources = [{"id": "telua_skill", "name": "Telua Java/Android", "dir": str(primary), "local_path": DEFAULT_SKILL_LOCAL_PATH}]
        else:
            return None

    clean_query = rel_path.strip().lstrip("/\\")

    for src in sources:
        base_dir = Path(src["dir"])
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


try:
    from .mcp.sync_engine import _run_sync_pipeline  # noqa: F401
except ImportError:
    from mcp.sync_engine import _run_sync_pipeline  # noqa: F401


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


try:
    from .mcp.folder_tree import _adaptive_split_folder_tree, list_source_subfolders  # noqa: F401
except ImportError:
    from mcp.folder_tree import _adaptive_split_folder_tree, list_source_subfolders  # noqa: F401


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


try:
    from .mcp.scheduler import start_mcp_background_scheduler, stop_mcp_background_scheduler  # noqa: F401
except ImportError:
    from mcp.scheduler import start_mcp_background_scheduler, stop_mcp_background_scheduler  # noqa: F401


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
