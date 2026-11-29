#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# web/ai/db/__init__.py — VectorDB factory & registry.
#
# To swap vector databases in the future (e.g. Weaviate, Qdrant, LanceDB, FAISS):
#   1. Implement a subclass of VectorDB in web/ai/db/<backend>/store.py
#   2. Register it in _BACKENDS below
#   3. Set TELUA_VECTOR_DB=<backend> (or pass backend="<backend>")
# ==============================================================================

import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Type

from ..ai_config_paths import overlay_file as _ai_overlay_file
from ..ai_notify import _mask_secret
from .base import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_DATA_DIR,
    VectorDB,
    clean_tag,
    parse_shard_key,
    shard_key,
)
from .chroma import ChromaVectorDB
from .weaviate import WeaviateVectorDB

_BACKENDS: Dict[str, Type[VectorDB]] = {
    "chroma": ChromaVectorDB,
    "weaviate": WeaviateVectorDB,
}

_INSTANCE_LOCK = threading.Lock()
_INSTANCES: Dict[Tuple[str, str], VectorDB] = {}
_CFG_LOCK = threading.Lock()

_DEFAULT_VDB_CFG = {
    "backend": "chroma",
    "weaviate": {
        "url": "http://localhost:8080",
        "grpc_port": 50051,
        "api_key": "",
    },
}


def _vectordb_cfg_file() -> Path:
    return _ai_overlay_file("ai_vectordb.json")


def get_vector_db_config() -> dict:
    """Load private VectorDB selection & connection config from config/overlay/ai_agent/ai_vectordb.json."""
    with _CFG_LOCK:
        p = _vectordb_cfg_file()
        cfg = {
            "backend": str(os.environ.get("TELUA_VECTOR_DB") or "chroma").strip().lower(),
            "weaviate": dict(_DEFAULT_VDB_CFG["weaviate"]),
        }
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    b = str(loaded.get("backend") or "").strip().lower()
                    if b in _BACKENDS:
                        cfg["backend"] = b
                    if isinstance(loaded.get("weaviate"), dict):
                        cfg["weaviate"].update(loaded["weaviate"])
            except (OSError, ValueError):
                pass
        if cfg["backend"] not in _BACKENDS:
            cfg["backend"] = "chroma"
        return cfg


def get_vector_db_public_config() -> dict:
    """Return VectorDB config safe for UI display (Weaviate API key masked)."""
    cfg = get_vector_db_config()
    w = cfg["weaviate"]
    w_key = str(w.get("api_key") or "")
    chroma_ok, chroma_msg = ChromaVectorDB().is_available()
    return {
        "backend": cfg["backend"],
        "available_backends": sorted(_BACKENDS.keys()),
        "chroma": {
            "available": chroma_ok,
            "message": chroma_msg or "Local sharded ChromaDB ready (ai_agent/data/shards/)",
            "module_path": "web/ai/db/chroma",
        },
        "weaviate": {
            "url": str(w.get("url") or "http://localhost:8080"),
            "grpc_port": int(w.get("grpc_port") or 50051),
            "has_api_key": bool(w_key),
            "api_key_masked": _mask_secret(w_key),
            "module_path": "web/ai/db/weaviate",
        },
    }


def test_weaviate_connection(
    url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Tuple[bool, str]:
    """Verify Weaviate server is reachable via /v1/.well-known/ready and /v1/meta."""
    cfg = get_vector_db_config()["weaviate"]
    target = (url or "").strip().rstrip("/") or str(cfg.get("url") or "http://localhost:8080").strip().rstrip("/")
    key = (api_key or "").strip() or str(cfg.get("api_key") or "").strip()

    if not target.startswith(("http://", "https://")):
        return False, "Weaviate URL must start with http:// or https://"

    headers = {"Accept": "application/json", "User-Agent": "Telua-AI-Agent"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    ready_url = f"{target}/v1/.well-known/ready"
    try:
        req = urllib.request.Request(ready_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=6) as resp:
            code = getattr(resp, "status", 200)
            if code < 200 or code >= 300:
                return False, f"Weaviate readiness check returned HTTP {code}"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return False, f"Weaviate auth failed (HTTP {exc.code}): check Weaviate API Key."
        return False, f"Weaviate HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return False, f"Cannot connect to Weaviate at {target}: {exc}"

    version_info = ""
    try:
        meta_req = urllib.request.Request(f"{target}/v1/meta", headers=headers, method="GET")
        with urllib.request.urlopen(meta_req, timeout=6) as mresp:
            meta = json.loads(mresp.read().decode("utf-8", errors="replace"))
            if isinstance(meta, dict) and meta.get("version"):
                version_info = f" (v{meta['version']})"
    except Exception:
        pass

    return True, f"Weaviate reachable & ready{version_info} at {target}"


def test_vector_db_connection(
    backend: str = "chroma",
    url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Tuple[bool, str]:
    b = (backend or "chroma").strip().lower()
    if b == "weaviate":
        return test_weaviate_connection(url=url, api_key=api_key)
    if b == "chroma":
        ok, err = ChromaVectorDB().is_available()
        return (True, "Local sharded ChromaDB is available & ready.") if ok else (False, err)
    return False, f"Unknown VectorDB backend '{b}'."


def save_vector_db_config(updates: dict, verify_weaviate: bool = True) -> Tuple[bool, dict, str]:
    """Save VectorDB selection. Switching to Weaviate requires live connection verification."""
    if not isinstance(updates, dict):
        return False, get_vector_db_public_config(), "Invalid payload."

    cur = get_vector_db_config()
    target_backend = str(updates.get("backend") or cur["backend"]).strip().lower()
    if target_backend not in _BACKENDS:
        return False, get_vector_db_public_config(), f"Unsupported VectorDB backend '{target_backend}'."

    w_in = updates.get("weaviate") if isinstance(updates.get("weaviate"), dict) else {}
    new_w = dict(cur["weaviate"])
    if "url" in w_in and str(w_in["url"] or "").strip():
        new_w["url"] = str(w_in["url"]).strip().rstrip("/")
    if "grpc_port" in w_in and w_in["grpc_port"]:
        try:
            new_w["grpc_port"] = max(1, min(int(w_in["grpc_port"]), 65535))
        except (TypeError, ValueError):
            pass
    if w_in.get("clear_api_key"):
        new_w["api_key"] = ""
    elif "api_key" in w_in and str(w_in["api_key"] or "").strip():
        new_w["api_key"] = str(w_in["api_key"]).strip()

    verify_msg = "Switched to local ChromaDB (default)."
    if target_backend == "weaviate" and verify_weaviate:
        ok, msg = test_weaviate_connection(url=new_w["url"], api_key=new_w["api_key"])
        if not ok:
            return False, get_vector_db_public_config(), f"Cannot switch to Weaviate — connection verification failed: {msg}"
        verify_msg = msg

    new_cfg = {"backend": target_backend, "weaviate": new_w}
    with _CFG_LOCK:
        p = _vectordb_cfg_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(new_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Reset cached instances so active backend switches immediately
    with _INSTANCE_LOCK:
        _INSTANCES.clear()

    return True, get_vector_db_public_config(), verify_msg


def register_vector_db(name: str, cls: Type[VectorDB]) -> None:
    """Register a custom VectorDB backend class."""
    _BACKENDS[name.strip().lower()] = cls


def get_vector_db(
    backend: Optional[str] = None,
    base_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
) -> VectorDB:
    """Return a cached VectorDB instance for the configured backend."""
    saved_cfg = get_vector_db_config()
    name = (backend or saved_cfg.get("backend") or os.environ.get("TELUA_VECTOR_DB") or "chroma").strip().lower()
    cls = _BACKENDS.get(name)
    if cls is None:
        raise ValueError(f"Unknown VectorDB backend '{name}'. Available: {sorted(_BACKENDS.keys())}")
    resolved_dir = Path(base_dir).resolve() if base_dir is not None else DEFAULT_DATA_DIR.resolve()
    eff_config = config if config is not None else (saved_cfg.get("weaviate") if name == "weaviate" else None)
    cache_key = (name, str(resolved_dir))
    with _INSTANCE_LOCK:
        inst = _INSTANCES.get(cache_key)
        if inst is None:
            inst = cls(base_dir=resolved_dir, config=eff_config)
            _INSTANCES[cache_key] = inst
        return inst


__all__ = [
    "VectorDB",
    "ChromaVectorDB",
    "WeaviateVectorDB",
    "DEFAULT_COLLECTION_NAME",
    "DEFAULT_DATA_DIR",
    "clean_tag",
    "shard_key",
    "parse_shard_key",
    "register_vector_db",
    "get_vector_db",
    "get_vector_db_config",
    "get_vector_db_public_config",
    "save_vector_db_config",
    "test_weaviate_connection",
    "test_vector_db_connection",
]
