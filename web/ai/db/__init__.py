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
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Type

from ..ai_config_paths import overlay_file as _ai_overlay_file
from ..ai_defaults import (
    DEFAULT_BGE_RUNTIME,
    DEFAULT_GEMINI_EMBED_DIMS,
    DEFAULT_GEMINI_EMBED_MODEL,
    DEFAULT_OLLAMA_URL,
    DEFAULT_VECTOR_BACKEND,
    DEFAULT_WEAVIATE_GRPC_PORT,
    DEFAULT_WEAVIATE_URL,
)
from ..ai_notify import _mask_secret
from .base import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_DATA_DIR,
    VectorDB,
    clean_tag,
    parse_shard_key,
    parse_shard_part,
    shard_key,
    shard_part_for_path,
    strip_shard_part,
)
from .chroma import ChromaVectorDB
from .embeddings import (
    DEFAULT_EMBEDDING_MODEL,
    SUPPORTED_EMBEDDING_MODELS,
    bge_m3_dir,
    clear_embedding_cache,
    find_bge_m3_onnx_files,
    minilm_onnx_path,
    test_embedding_model,
)
from .utils import (
    VDB_SQL_BATCH_SIZE,
    VDB_SQL_RETRIES,
    iter_collection_documents,
)
from .weaviate import WeaviateVectorDB

import logging
_log = logging.getLogger("telua.ai.db")

_BACKENDS: Dict[str, Type[VectorDB]] = {
    "chroma": ChromaVectorDB,
    "weaviate": WeaviateVectorDB,
}

_INSTANCE_LOCK = threading.Lock()
_INSTANCES: Dict[Tuple[str, str], VectorDB] = {}
_CFG_LOCK = threading.Lock()

_DEFAULT_VDB_CFG = {
    "backend": DEFAULT_VECTOR_BACKEND,
    "chroma": {
        "storage_dir": "",  # empty = repo default (ai_agent/data)
    },
    "weaviate": {
        "url": DEFAULT_WEAVIATE_URL,
        "grpc_port": DEFAULT_WEAVIATE_GRPC_PORT,
        "api_key": "",
    },
    "embedding": {
        "model": DEFAULT_EMBEDDING_MODEL,  # "all-MiniLM-L6-v2" | "bge-m3" | "gemini-embedding-2"
        "bge_runtime": DEFAULT_BGE_RUNTIME,  # "local_onnx" | "ollama_docker"
        "ollama_url": DEFAULT_OLLAMA_URL,
        "gemini_api_key": "",
        "gemini_model_id": DEFAULT_GEMINI_EMBED_MODEL,
        "gemini_dims": DEFAULT_GEMINI_EMBED_DIMS,
    },
    "reranker": {
        "enabled": False,  # disabled by default; opt-in via UI or TELUA_RERANK env
        "mode": "heuristic",  # "heuristic" | "cross_encoder"
        "model": "BAAI/bge-reranker-v2-m3",
        "pool_multiplier": 3,
    },
    "code_graph": {
        "parser": "ast",  # "ast" (built-in AST/scanner) | "tree_sitter" (optional py-tree-sitter)
    },
}


def _vectordb_cfg_file() -> Path:
    return _ai_overlay_file("ai_vectordb.json")


def _validate_and_prepare_chroma_dir(raw_path: str, *, create: bool = True) -> Tuple[bool, str, str]:
    """Validate optional custom ChromaDB storage directory.

    - Empty string -> repo default (`ai_agent/data/shards/`).
    - Non-empty string -> must be an absolute path; if its root is valid and the
      directory does not exist yet, auto-creates it (and `shards/`) when `create=True`.

    Returns ``(ok, normalized_storage_dir, message)``.
    """
    raw = str(raw_path or "").strip()
    if not raw:
        default_shards = DEFAULT_DATA_DIR.resolve() / "shards"
        return True, "", f"Using repo default ({default_shards})"

    p = Path(raw).expanduser()
    if not p.is_absolute():
        return (
            False,
            "",
            "ChromaDB Storage Directory must be an absolute path (e.g. /home/user/vectordb) or empty for repo default.",
        )

    anchor = Path(p.anchor) if p.anchor else None
    if anchor is not None and not anchor.exists():
        return False, "", f"Root path '{anchor}' does not exist."

    if p.exists() and not p.is_dir():
        return False, "", f"Path '{p}' already exists and is a file, not a directory."

    if create:
        try:
            existed = p.exists()
            p.mkdir(parents=True, exist_ok=True)
            (p / "shards").mkdir(parents=True, exist_ok=True)
            probe = p / f".telua_write_probe_{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            resolved = str(p.resolve())
            verb = "Verified" if existed else "Created & verified"
            return True, resolved, f"{verb} ChromaDB directory: {resolved}"
        except OSError as exc:
            return False, "", f"Cannot create/write ChromaDB Storage Directory '{p}': {exc}"

    # Non-destructive check (Verify Connection)
    if p.is_dir():
        if not os.access(str(p), os.W_OK):
            return False, "", f"Directory '{p}' is not writable."
        resolved = str(p.resolve())
        return True, resolved, f"Directory exists & writable: {resolved}"

    parent = p.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir() or not os.access(str(parent), os.W_OK):
        return False, "", f"Parent directory '{parent}' is not writable — cannot create '{p}'."
    return True, str(p), f"Valid path (will be auto-created on Save): {p}"


def get_chroma_storage_dir(cfg: Optional[dict] = None) -> Path:
    """Return resolved ChromaDB base storage directory (custom path or repo default `ai_agent/data`)."""
    effective_cfg = cfg if isinstance(cfg, dict) else get_vector_db_config()
    chroma_cfg = effective_cfg.get("chroma") if isinstance(effective_cfg.get("chroma"), dict) else {}
    raw = str(chroma_cfg.get("storage_dir") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        if p.is_absolute():
            return p.resolve()
    return DEFAULT_DATA_DIR.resolve()


def _read_vector_db_config_unlocked() -> dict:
    """Internal helper: read VectorDB config from disk. Caller must hold _CFG_LOCK."""
    p = _vectordb_cfg_file()
    cfg = {
        "backend": str(os.environ.get("TELUA_VECTOR_DB") or "chroma").strip().lower(),
        "chroma": {
            "storage_dir": str(os.environ.get("TELUA_CHROMA_DIR") or "").strip(),
        },
        "weaviate": dict(_DEFAULT_VDB_CFG["weaviate"]),
        "embedding": dict(_DEFAULT_VDB_CFG["embedding"]),
        "reranker": dict(_DEFAULT_VDB_CFG["reranker"]),
        "code_graph": dict(_DEFAULT_VDB_CFG["code_graph"]),
    }
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, dict):
                b = str(loaded.get("backend") or "").strip().lower()
                if b in _BACKENDS:
                    cfg["backend"] = b
                if isinstance(loaded.get("chroma"), dict):
                    cfg["chroma"].update(loaded["chroma"])
                if isinstance(loaded.get("weaviate"), dict):
                    cfg["weaviate"].update(loaded["weaviate"])
                if isinstance(loaded.get("embedding"), dict):
                    cfg["embedding"].update(loaded["embedding"])
                if isinstance(loaded.get("reranker"), dict):
                    cfg["reranker"].update(loaded["reranker"])
                if isinstance(loaded.get("code_graph"), dict):
                    cfg["code_graph"].update(loaded["code_graph"])
        except (OSError, ValueError) as _exc:
            _log.warning("Failed to parse %s (%s) — falling back to defaults.", p, _exc)
    if cfg["backend"] not in _BACKENDS:
        cfg["backend"] = "chroma"
    cfg["chroma"]["storage_dir"] = str(cfg["chroma"].get("storage_dir") or "").strip()
    if cfg["embedding"].get("model") not in SUPPORTED_EMBEDDING_MODELS:
        cfg["embedding"]["model"] = DEFAULT_EMBEDDING_MODEL
    if cfg["embedding"].get("bge_runtime") not in ("local_onnx", "ollama_docker"):
        cfg["embedding"]["bge_runtime"] = "local_onnx"
    rr = cfg["reranker"]
    rr["enabled"] = bool(rr.get("enabled", False))
    if str(rr.get("mode") or "").strip().lower() not in ("heuristic", "cross_encoder"):
        rr["mode"] = "heuristic"
    else:
        rr["mode"] = str(rr["mode"]).strip().lower()
    rr["model"] = str(rr.get("model") or "BAAI/bge-reranker-v2-m3").strip() or "BAAI/bge-reranker-v2-m3"
    try:
        rr["pool_multiplier"] = max(1, min(int(rr.get("pool_multiplier", 3)), 10))
    except (TypeError, ValueError):
        rr["pool_multiplier"] = 3
    cg_cfg = cfg["code_graph"]
    if str(cg_cfg.get("parser") or "").strip().lower() not in ("ast", "tree_sitter"):
        cg_cfg["parser"] = "ast"
    else:
        cg_cfg["parser"] = str(cg_cfg["parser"]).strip().lower()
    return cfg


def _write_vector_db_config_atomic_locked(new_cfg: dict) -> None:
    """Atomically write ai_vectordb.json via temp file + os.replace. Caller must hold _CFG_LOCK."""
    p = _vectordb_cfg_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    payload = json.dumps(new_cfg, indent=2, ensure_ascii=False) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, p)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def get_vector_db_config() -> dict:
    """Load private VectorDB selection & connection config from config/overlay/ai_agent/ai_vectordb.json."""
    with _CFG_LOCK:
        return _read_vector_db_config_unlocked()


def get_vector_db_public_config() -> dict:
    """Return VectorDB config safe for UI display (Weaviate API key masked)."""
    cfg = get_vector_db_config()
    c = cfg.get("chroma") or {}
    w = cfg["weaviate"]
    e = cfg["embedding"]
    w_key = str(w.get("api_key") or "")
    configured_dir = str(c.get("storage_dir") or "").strip()
    effective_dir = get_chroma_storage_dir(cfg)
    shards_dir = effective_dir / "shards"
    chroma_ok, chroma_msg = ChromaVectorDB(base_dir=effective_dir).is_available()
    bge_model_p, bge_tok_p = find_bge_m3_onnx_files()
    minilm_p = minilm_onnx_path()
    default_display = str(shards_dir) if configured_dir else "ai_agent/data/shards/"
    return {
        "backend": cfg["backend"],
        "available_backends": sorted(_BACKENDS.keys()),
        "chroma": {
            "available": chroma_ok,
            "message": chroma_msg or f"Local sharded ChromaDB ready ({default_display})",
            "module_path": "web/ai/db/chroma",
            "storage_dir": configured_dir,
            "effective_dir": str(effective_dir),
            "shards_dir": str(shards_dir),
            "is_custom_dir": bool(configured_dir),
        },
        "weaviate": {
            "url": str(w.get("url") or "http://localhost:8080"),
            "grpc_port": int(w.get("grpc_port") or 50051),
            "has_api_key": bool(w_key),
            "api_key_masked": _mask_secret(w_key),
            "module_path": "web/ai/db/weaviate",
        },
        "embedding": {
            "model": str(e.get("model") or DEFAULT_EMBEDDING_MODEL),
            "bge_runtime": str(e.get("bge_runtime") or "local_onnx"),
            "ollama_url": str(e.get("ollama_url") or "http://localhost:11434"),
            "gemini_model_id": str(e.get("gemini_model_id") or "gemini-embedding-2"),
            "gemini_dims": int(e.get("gemini_dims") or 1536),
            "has_gemini_api_key": bool(str(e.get("gemini_api_key") or "").strip() or os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")),
            "gemini_api_key_masked": _mask_secret(str(e.get("gemini_api_key") or "")) if str(e.get("gemini_api_key") or "").strip() else ("env" if (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")) else ""),
            "minilm_local_installed": minilm_p.is_file(),
            "bge_onnx_installed": bool(bge_model_p and bge_tok_p),
            "bge_onnx_dir": str(bge_m3_dir()),
            "bge_onnx_file": bge_model_p.name if bge_model_p else "",
            "supported_models": SUPPORTED_EMBEDDING_MODELS,
        },
        "reranker": _build_reranker_public(cfg.get("reranker") or {}),
        "code_graph": _build_code_graph_public(cfg.get("code_graph") or {}),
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
    except Exception as _exc:
        _log.debug("test_weaviate_connection ignored error: %s", _exc, exc_info=True)

    return True, f"Weaviate reachable & ready{version_info} at {target}"


def test_vector_db_connection(
    backend: str = "chroma",
    url: Optional[str] = None,
    api_key: Optional[str] = None,
    storage_dir: Optional[str] = None,
) -> Tuple[bool, str]:
    b = (backend or "chroma").strip().lower()
    if b == "weaviate":
        return test_weaviate_connection(url=url, api_key=api_key)
    if b == "chroma":
        ok, err = ChromaVectorDB().is_available()
        if not ok:
            return False, err
        if storage_dir is not None:
            dir_ok, _norm, dir_msg = _validate_and_prepare_chroma_dir(storage_dir, create=False)
            if not dir_ok:
                return False, dir_msg
            return True, f"Local sharded ChromaDB ready. {dir_msg}"
        return True, "Local sharded ChromaDB is available & ready."
    return False, f"Unknown VectorDB backend '{b}'."


def save_vector_db_config(updates: dict, verify_weaviate: bool = True) -> Tuple[bool, dict, str]:
    """Save VectorDB selection. Switching to Weaviate requires live connection verification."""
    if not isinstance(updates, dict):
        return False, get_vector_db_public_config(), "Invalid payload."

    cur = get_vector_db_config()
    target_backend = str(updates.get("backend") or cur["backend"]).strip().lower()
    if target_backend not in _BACKENDS:
        return False, get_vector_db_public_config(), f"Unsupported VectorDB backend '{target_backend}'."

    c_in = updates.get("chroma") if isinstance(updates.get("chroma"), dict) else {}
    new_c = dict(cur.get("chroma") or {"storage_dir": ""})
    dir_note = ""
    if "storage_dir" in c_in:
        dir_ok, norm_dir, dir_msg = _validate_and_prepare_chroma_dir(
            str(c_in.get("storage_dir") or ""),
            create=True,
        )
        if not dir_ok:
            return False, get_vector_db_public_config(), dir_msg
        new_c["storage_dir"] = norm_dir
        dir_note = dir_msg

    w_in = updates.get("weaviate") if isinstance(updates.get("weaviate"), dict) else {}
    new_w = dict(cur["weaviate"])
    if "url" in w_in and str(w_in["url"] or "").strip():
        new_w["url"] = str(w_in["url"]).strip().rstrip("/")
    if "grpc_port" in w_in and w_in["grpc_port"]:
        try:
            new_w["grpc_port"] = max(1, min(int(w_in["grpc_port"]), 65535))
        except (TypeError, ValueError) as _exc:
            _log.debug("save_vector_db_config ignored error: %s", _exc, exc_info=True)
    if w_in.get("clear_api_key"):
        new_w["api_key"] = ""
    elif "api_key" in w_in and str(w_in["api_key"] or "").strip():
        new_w["api_key"] = str(w_in["api_key"]).strip()

    if target_backend == "chroma":
        verify_msg = (
            f"Saved local ChromaDB config. {dir_note}"
            if dir_note
            else "Switched to local ChromaDB (default)."
        )
    else:
        verify_msg = "Switched to Weaviate."
    if target_backend == "weaviate" and verify_weaviate:
        ok, msg = test_weaviate_connection(url=new_w["url"], api_key=new_w["api_key"])
        if not ok:
            return False, get_vector_db_public_config(), f"Cannot switch to Weaviate — connection verification failed: {msg}"
        verify_msg = msg

    old_storage_dir = str((cur.get("chroma") or {}).get("storage_dir") or "")
    with _CFG_LOCK:
        latest = _read_vector_db_config_unlocked()
        new_cfg = {
            "backend": target_backend,
            "chroma": new_c,
            "weaviate": new_w,
            "embedding": latest["embedding"],
            "reranker": latest.get("reranker", dict(_DEFAULT_VDB_CFG["reranker"])),
            "code_graph": latest.get("code_graph", dict(_DEFAULT_VDB_CFG["code_graph"])),
        }
        _write_vector_db_config_atomic_locked(new_cfg)

    # Reset cached instances so active backend / storage_dir switches immediately
    _clear_cached_instances()
    if new_c["storage_dir"] != old_storage_dir:
        try:
            from ..agent_tools import invalidate_search_knowledge_cache
            invalidate_search_knowledge_cache()
        except Exception as _exc:
            _log.debug("save_vector_db_config ignored error: %s", _exc, exc_info=True)
        try:
            from ..telua_mcp_skill import get_vectordb_disk_usage
            get_vectordb_disk_usage(refresh=True)
        except Exception as _exc:
            _log.debug("save_vector_db_config ignored error: %s", _exc, exc_info=True)

    return True, get_vector_db_public_config(), verify_msg


def _clear_cached_instances() -> None:
    """Close and evict all cached VectorDB instances (releases ChromaDB SQLite/Rust handles)."""
    with _INSTANCE_LOCK:
        insts = list(_INSTANCES.values())
        _INSTANCES.clear()
    for inst in insts:
        try:
            inst.close()
        except Exception as _exc:
            _log.debug("_clear_cached_instances ignored error: %s", _exc, exc_info=True)


def wipe_vector_db_data(base_dir: Optional[Path] = None) -> dict:
    """Delete all local VectorDB shards, legacy sqlite DB, and incremental hash caches."""
    root_data = Path(base_dir).resolve() if base_dir is not None else get_chroma_storage_dir()
    _clear_cached_instances()
    clear_embedding_cache()

    deleted_shards = 0
    shards_dir = root_data / "shards"
    if shards_dir.is_dir():
        for child in list(shards_dir.iterdir()):
            try:
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                    deleted_shards += 1
                else:
                    child.unlink(missing_ok=True)
            except OSError as _exc:
                _log.debug("wipe_vector_db_data ignored error: %s", _exc, exc_info=True)
    legacy_db = root_data / "chroma.sqlite3"
    if legacy_db.is_file():
        try:
            legacy_db.unlink()
            deleted_shards += 1
        except OSError as _exc:
            _log.debug("wipe_vector_db_data ignored error: %s", _exc, exc_info=True)

    deleted_hashes = 0
    try:
        # Storage folder (ChromaDB hashes) and config overlay (other backends)
        for folder in (root_data, _vectordb_cfg_file().parent):
            for hf in list(folder.glob("mcp_skills_hashes*.json")):
                try:
                    hf.unlink()
                    deleted_hashes += 1
                except OSError as _exc:
                    _log.debug("wipe_vector_db_data ignored error: %s", _exc, exc_info=True)
    except Exception as _exc:
        _log.debug("wipe_vector_db_data ignored error: %s", _exc, exc_info=True)
    return {"deleted_shards": deleted_shards, "deleted_hashes": deleted_hashes}


def save_embedding_model_config(
    updates: dict,
    confirm_wipe: bool = False,
) -> Tuple[bool, dict, str, bool]:
    """Save embedding model config. Switching between models requires confirm_wipe=True
    and wipes all existing VectorDB shards + hash caches to prevent DimensionMismatchError.

    Returns (ok, public_cfg, message, needs_confirm).
    """
    if not isinstance(updates, dict):
        return False, get_vector_db_public_config(), "Invalid payload.", False

    cur = get_vector_db_config()
    cur_emb = dict(cur["embedding"])
    target_model = str(updates.get("model") or cur_emb["model"]).strip()
    if target_model not in SUPPORTED_EMBEDDING_MODELS:
        return False, get_vector_db_public_config(), f"Unsupported embedding model '{target_model}'.", False

    target_rt = str(updates.get("bge_runtime") or cur_emb.get("bge_runtime") or "local_onnx").strip()
    if target_rt not in ("local_onnx", "ollama_docker"):
        target_rt = "local_onnx"
    target_ollama = str(updates.get("ollama_url") or cur_emb.get("ollama_url") or "http://localhost:11434").strip().rstrip("/")
    target_gemini_mid = str(updates.get("gemini_model_id") or cur_emb.get("gemini_model_id") or "gemini-embedding-2").strip() or "gemini-embedding-2"
    try:
        target_gemini_dims = max(128, min(int(updates.get("gemini_dims") or cur_emb.get("gemini_dims") or 1536), 3072))
    except (TypeError, ValueError):
        target_gemini_dims = 1536
    new_gemini_key = str(cur_emb.get("gemini_api_key") or "").strip()
    if updates.get("clear_gemini_api_key"):
        new_gemini_key = ""
    elif "gemini_api_key" in updates and str(updates["gemini_api_key"] or "").strip():
        new_gemini_key = str(updates["gemini_api_key"]).strip()

    gemini_cfg_changed = (
        target_model == "gemini-embedding-2"
        and cur_emb["model"] == "gemini-embedding-2"
        and (
            target_gemini_dims != int(cur_emb.get("gemini_dims") or 1536)
            or target_gemini_mid != str(cur_emb.get("gemini_model_id") or "gemini-embedding-2").strip()
        )
    )
    model_changed = (target_model != cur_emb["model"]) or gemini_cfg_changed
    if model_changed and not confirm_wipe:
        return (
            False,
            get_vector_db_public_config(),
            f"Switching embedding model/dimensions from '{cur_emb['model']}' to '{target_model}' requires wiping all existing VectorDB data.",
            True,
        )

    # Verify target model is usable BEFORE wiping data
    if target_model == "bge-m3":
        ok_t, msg_t = test_embedding_model(model="bge-m3", bge_runtime=target_rt, ollama_url=target_ollama)
        if not ok_t:
            return False, get_vector_db_public_config(), f"Cannot switch to bge-m3: {msg_t}", False
    elif target_model == "gemini-embedding-2":
        ok_t, msg_t = test_embedding_model(
            model="gemini-embedding-2",
            gemini_api_key=new_gemini_key,
            gemini_model_id=target_gemini_mid,
            gemini_dims=target_gemini_dims,
        )
        if not ok_t:
            return False, get_vector_db_public_config(), f"Cannot switch to gemini-embedding-2: {msg_t}", False

    wipe_info = ""
    if model_changed:
        wres = wipe_vector_db_data()
        wipe_info = f" Wiped {wres['deleted_shards']} shard(s) & {wres['deleted_hashes']} hash cache(s) — please run '🔄 Sync to ChromaDB'."

    with _CFG_LOCK:
        latest = _read_vector_db_config_unlocked()
        new_cfg = {
            "backend": latest["backend"],
            "chroma": latest.get("chroma", {"storage_dir": ""}),
            "weaviate": latest["weaviate"],
            "embedding": {
                "model": target_model,
                "bge_runtime": target_rt,
                "ollama_url": target_ollama,
                "gemini_api_key": new_gemini_key,
                "gemini_model_id": target_gemini_mid,
                "gemini_dims": target_gemini_dims,
            },
            "reranker": latest.get("reranker", dict(_DEFAULT_VDB_CFG["reranker"])),
            "code_graph": latest.get("code_graph", dict(_DEFAULT_VDB_CFG["code_graph"])),
        }
        _write_vector_db_config_atomic_locked(new_cfg)

    _clear_cached_instances()
    clear_embedding_cache()

    return True, get_vector_db_public_config(), f"Active embedding model: {target_model}.{wipe_info}", False


def _build_reranker_public(rr: dict) -> dict:
    from .reranker import get_rerank_mode
    env_val = str(os.environ.get("TELUA_RERANK") or "").strip()
    return {
        "enabled": bool(rr.get("enabled", False)),
        "mode": str(rr.get("mode") or "heuristic"),
        "model": str(rr.get("model") or "BAAI/bge-reranker-v2-m3"),
        "pool_multiplier": int(rr.get("pool_multiplier") or 3),
        "effective_mode": get_rerank_mode(),
        "env_override": env_val,
    }


def save_reranker_config(payload: dict) -> Tuple[bool, dict, str]:
    """Save second-stage reranker config into ai_vectordb.json (no DB wipe required)."""
    cur = get_vector_db_config()
    cur_rr = dict(cur.get("reranker") or _DEFAULT_VDB_CFG["reranker"])
    enabled = bool(payload.get("enabled", cur_rr.get("enabled", False)))
    mode = str(payload.get("mode") or cur_rr.get("mode") or "heuristic").strip().lower()
    if mode not in ("heuristic", "cross_encoder"):
        return False, get_vector_db_public_config(), f"Unsupported reranker mode '{mode}'."
    model = str(payload.get("model") or cur_rr.get("model") or "BAAI/bge-reranker-v2-m3").strip() or "BAAI/bge-reranker-v2-m3"
    try:
        pool_mult = max(1, min(int(payload.get("pool_multiplier", cur_rr.get("pool_multiplier", 3))), 10))
    except (TypeError, ValueError):
        pool_mult = 3

    with _CFG_LOCK:
        latest = _read_vector_db_config_unlocked()
        new_cfg = {
            "backend": latest["backend"],
            "chroma": latest.get("chroma", {"storage_dir": ""}),
            "weaviate": latest["weaviate"],
            "embedding": latest["embedding"],
            "reranker": {
                "enabled": enabled,
                "mode": mode,
                "model": model,
                "pool_multiplier": pool_mult,
            },
            "code_graph": latest.get("code_graph", dict(_DEFAULT_VDB_CFG["code_graph"])),
        }
        _write_vector_db_config_atomic_locked(new_cfg)

    try:
        from ..agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("save_reranker_config ignored error: %s", _exc, exc_info=True)

    status_lbl = f"Enabled ({mode})" if enabled else "Disabled (pure RRF)"
    return True, get_vector_db_public_config(), f"Reranker saved: {status_lbl}."


_CG_PARSER_CACHE: Optional[str] = None


def _build_code_graph_public(cg_cfg: dict) -> dict:
    from .code_graph_treesitter import get_treesitter_status
    parser = str(cg_cfg.get("parser") or "ast").strip().lower()
    if parser not in ("ast", "tree_sitter"):
        parser = "ast"
    return {
        "parser": parser,
        "supported_parsers": ["ast", "tree_sitter"],
        "treesitter": get_treesitter_status(),
    }


def get_code_graph_parser_mode() -> str:
    """Return active Code Graph parser mode ('ast' or 'tree_sitter') with fast in-memory cache."""
    global _CG_PARSER_CACHE
    env_mode = str(os.environ.get("TELUA_CODE_GRAPH_PARSER") or "").strip().lower()
    if env_mode in ("ast", "tree_sitter"):
        return env_mode
    if _CG_PARSER_CACHE in ("ast", "tree_sitter"):
        return _CG_PARSER_CACHE
    cfg = get_vector_db_config()
    mode = str((cfg.get("code_graph") or {}).get("parser") or "ast").strip().lower()
    if mode not in ("ast", "tree_sitter"):
        mode = "ast"
    _CG_PARSER_CACHE = mode
    return mode


def save_code_graph_parser_config(parser: str) -> Tuple[bool, dict, str]:
    """Save Code Graph parser engine ('ast' or 'tree_sitter') into ai_vectordb.json."""
    global _CG_PARSER_CACHE
    mode = str(parser or "ast").strip().lower()
    if mode not in ("ast", "tree_sitter"):
        return False, get_vector_db_public_config(), f"Unsupported Code Graph parser '{mode}'. Use 'ast' or 'tree_sitter'."

    with _CFG_LOCK:
        latest = _read_vector_db_config_unlocked()
        new_cfg = {
            "backend": latest["backend"],
            "chroma": latest.get("chroma", {"storage_dir": ""}),
            "weaviate": latest["weaviate"],
            "embedding": latest["embedding"],
            "reranker": latest.get("reranker", dict(_DEFAULT_VDB_CFG["reranker"])),
            "code_graph": {"parser": mode},
        }
        _write_vector_db_config_atomic_locked(new_cfg)
    _CG_PARSER_CACHE = mode

    pub = get_vector_db_public_config()
    ts_info = (pub.get("code_graph") or {}).get("treesitter") or {}
    if mode == "tree_sitter" and not ts_info.get("installed"):
        msg = (
            "Saved parser = tree_sitter (note: tree-sitter grammar packages not installed yet — "
            "will fall back to Built-in AST/Scanner until installed)."
        )
    else:
        lbl = "py-tree-sitter (AST)" if mode == "tree_sitter" else "Built-in (AST / Scanner)"
        msg = f"Code Graph parser saved: {lbl}."
    return True, pub, msg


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
    resolved_dir = Path(base_dir).resolve() if base_dir is not None else get_chroma_storage_dir(saved_cfg)
    if config is not None:
        eff_config = config
    elif name == "weaviate":
        eff_config = {**saved_cfg.get("weaviate", {}), "embedding": saved_cfg.get("embedding", {})}
    else:
        eff_config = {"embedding": saved_cfg.get("embedding", {})}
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
    "VDB_SQL_BATCH_SIZE",
    "VDB_SQL_RETRIES",
    "iter_collection_documents",
    "clean_tag",
    "shard_key",
    "parse_shard_key",
    "parse_shard_part",
    "shard_part_for_path",
    "strip_shard_part",
    "register_vector_db",
    "get_vector_db",
    "get_chroma_storage_dir",
    "get_vector_db_config",
    "get_vector_db_public_config",
    "save_vector_db_config",
    "test_weaviate_connection",
    "test_vector_db_connection",
]
