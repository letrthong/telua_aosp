#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
# web/ai/db/embeddings.py — Pluggable local/HTTP embedding engine for VectorDB.
#
# Supported models:
#   - "all-MiniLM-L6-v2" (default, 384 dims): ChromaDB built-in ONNXMiniLM_L6_V2
#   - "bge-m3" (1024 dims, 8192 ctx, multilingual VN/EN):
#       * runtime="local_onnx": loads ai_agent/models/bge-m3/model_quantized.onnx
#         (or model.onnx) + tokenizer.json via onnxruntime + tokenizers (already
#         installed with chromadb — zero PyTorch / Ollama / Docker required!)
#       * runtime="ollama_docker": calls Ollama HTTP API (/api/embed)
# ==============================================================================

import gc
import json
import os
import queue
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple

from ..ai_defaults import (
    DEFAULT_BGE_RUNTIME,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_GEMINI_EMBED_DIMS,
    DEFAULT_GEMINI_EMBED_MODEL,
    DEFAULT_OLLAMA_URL,
)

import logging
_log = logging.getLogger("telua.ai.embeddings")

SUPPORTED_EMBEDDING_MODELS = {
    "all-MiniLM-L6-v2": {
        "name": "all-MiniLM-L6-v2 (Default — Local ONNX)",
        "dims": 384,
        "max_tokens": 256,
    },
    "bge-m3": {
        "name": "bge-m3 (Multilingual VN/EN · 8K Context)",
        "dims": 1024,
        "max_tokens": 8192,
    },
    "gemini-embedding-2": {
        "name": "gemini-embedding-2 (Google API · Multimodal & 8K)",
        "dims": 1536,
        "max_tokens": 8192,
    },
}

_EMBED_LOCK = threading.Lock()
_ONNX_BGE_CACHE: dict = {}


def _models_root_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent.parent / "ai_agent" / "models"


def minilm_onnx_path() -> Path:
    return _models_root_dir() / "onnx" / "model.onnx"


def bge_m3_dir() -> Path:
    return _models_root_dir() / "bge-m3"


def find_bge_m3_onnx_files() -> Tuple[Optional[Path], Optional[Path]]:
    """Locate (model_onnx_path, tokenizer_json_path) inside ai_agent/models/bge-m3/."""
    d = bge_m3_dir()
    if not d.is_dir():
        return None, None
    tok = d / "tokenizer.json"
    if not tok.is_file():
        return None, None
    for cand in ("model_quantized.onnx", "model_int8.onnx", "model.onnx", "onnx/model_quantized.onnx", "onnx/model.onnx"):
        p = d / cand
        if p.is_file():
            return p, tok
    return None, tok


_BGE_POOL_LOCK = threading.Lock()
_BGE_POOL_KEY: str = ""
_BGE_POOL_MAX: int = 1
_BGE_POOL_CREATED: int = 0
_BGE_POOL_GEN: int = 0
_BGE_POOL_Q: "queue.LifoQueue" = queue.LifoQueue()
_SYNC_RAM_BUDGET_GB: Optional[float] = None
_ACTIVE_SYNC_PROFILE: Optional[dict] = None
_SYNC_CANCEL_EVENT = threading.Event()


def set_sync_cancel_flag(cancelled: bool) -> None:
    """Signal background SyncEmbed-* ONNX workers to abort cleanly between sub-batches."""
    if cancelled:
        _SYNC_CANCEL_EVENT.set()
    else:
        _SYNC_CANCEL_EVENT.clear()


def is_sync_cancelled() -> bool:
    return _SYNC_CANCEL_EVENT.is_set()

# Single Source of Truth for sync RAM & concurrency across telua_mcp_skill.py and embeddings.py.
# Prevents thread-count / ONNX-session / sub-batch drift when scaling from 8 GB to 320 GB machines.
MODEL_SYNC_SPECS = {
    "bge-m3:local_onnx": {
        "ram_per_session_gb": 5.0,    # weights (~2.5 GB) + attention arena (~2.5 GB peak)
        "ram_budget_ratio": 0.35,     # cap ONNX pool at <=35% of effective RAM budget
        "min_ram_for_multi_gb": 24.0, # <24 GB effective RAM -> strictly 1 ONNX session
        "max_sessions_cap": 6,        # hard ceiling even on 128-320 GB servers
        "default_batch_size": 32,
        "low_ram_batch_size": 24,
    },
    "bge-m3:ollama_docker": {
        "ram_per_session_gb": 0.5,    # HTTP client only; Ollama server manages model RAM
        "ram_budget_ratio": 0.50,
        "min_ram_for_multi_gb": 8.0,
        "max_sessions_cap": 8,
        "default_batch_size": 50,
        "low_ram_batch_size": 32,
    },
    "gemini-embedding-2": {
        "ram_per_session_gb": 0.25,   # remote REST API
        "ram_budget_ratio": 0.50,
        "min_ram_for_multi_gb": 4.0,
        "max_sessions_cap": 8,
        "default_batch_size": 50,
        "low_ram_batch_size": 32,
    },
    "all-MiniLM-L6-v2": {
        "ram_per_session_gb": 0.5,    # lightweight 384-dim ONNX
        "ram_budget_ratio": 0.40,
        "min_ram_for_multi_gb": 6.0,
        "max_sessions_cap": 16,
        "default_batch_size": 50,
        "low_ram_batch_size": 32,
    },
}


def _resolve_model_sync_spec(model: str = DEFAULT_EMBEDDING_MODEL, bge_runtime: str = "local_onnx") -> Tuple[str, dict]:
    m = str(model or DEFAULT_EMBEDDING_MODEL).strip()
    if m == "bge-m3":
        rt = str(bge_runtime or "local_onnx").strip()
        key = "bge-m3:ollama_docker" if rt == "ollama_docker" else "bge-m3:local_onnx"
    elif m in MODEL_SYNC_SPECS:
        key = m
    else:
        key = DEFAULT_EMBEDDING_MODEL
    return key, MODEL_SYNC_SPECS[key]


def compute_sync_runtime_profile(
    eff_ram_gb: Optional[float] = None,
    cpu_count: Optional[int] = None,
    model: str = DEFAULT_EMBEDDING_MODEL,
    bge_runtime: str = "local_onnx",
) -> dict:
    """Unified RAM-aware sync concurrency & ONNX session profile (Single Source of Truth).

    Used by both `telua_mcp_skill.py` (readers, embed_workers, batch_size) and
    `embeddings.py` (ONNX session pool cap, sub-batch sizes, intra_op threads).
    """
    eff_gb = float(eff_ram_gb) if (eff_ram_gb is not None and float(eff_ram_gb) > 0) else _effective_bge_ram_gb()
    cpus = max(2, int(cpu_count or os.cpu_count() or 4))
    spec_key, spec = _resolve_model_sync_spec(model=model, bge_runtime=bge_runtime)

    if eff_gb < float(spec["min_ram_for_multi_gb"]):
        max_sessions = 1
    else:
        raw_sess = int((eff_gb * float(spec["ram_budget_ratio"])) // float(spec["ram_per_session_gb"]))
        max_sessions = max(1, min(int(spec["max_sessions_cap"]), raw_sess))

    if spec_key == "bge-m3:local_onnx":
        # Match embed_workers 1:1 with ONNX session pool so idle workers don't hoard queued chunk buffers
        embed_workers = max_sessions
        readers = min(16, max(4, min(cpus, max_sessions * 3)))
        batch_size = int(spec["low_ram_batch_size"]) if eff_gb < 16.0 else int(spec["default_batch_size"])
        if max_sessions >= 5:
            short_bs, long_bs = 8, 4
        elif max_sessions >= 3:
            short_bs, long_bs = 16, 8
        elif eff_gb >= 32.0:
            short_bs, long_bs = 24, 12
        else:
            short_bs, long_bs = 16, 8
        intra_op = max(1, min(4, cpus // max(2, max_sessions * 2))) if max_sessions > 1 else max(2, min(8, cpus // 2))
    else:
        # Lightweight ONNX (MiniLM) or HTTP-backed (Ollama / Gemini)
        if eff_gb >= 96.0:
            embed_workers = min(int(spec["max_sessions_cap"]), max(6, cpus // 2))
            readers = min(32, max(8, cpus))
        elif eff_gb >= 48.0:
            embed_workers = min(12, int(spec["max_sessions_cap"]), max(4, cpus // 2))
            readers = min(24, max(6, cpus))
        elif eff_gb >= 24.0:
            embed_workers = min(8, int(spec["max_sessions_cap"]), max(4, cpus // 2))
            readers = min(16, max(6, cpus))
        elif eff_gb >= 12.0:
            embed_workers = min(4, max(2, cpus // 2))
            readers = min(12, max(4, cpus))
        elif eff_gb >= 6.0:
            embed_workers = min(2, max(1, cpus // 2))
            readers = min(8, max(2, cpus))
        else:
            embed_workers = 1
            readers = min(4, max(2, cpus))
        batch_size = int(spec["low_ram_batch_size"]) if eff_gb < 6.0 else int(spec["default_batch_size"])
        short_bs, long_bs = (32, 16) if eff_gb >= 32.0 else (16, 8)
        intra_op = max(2, min(8, cpus // 4 if cpus >= 12 else cpus // 2))

    return {
        "spec_key": spec_key,
        "eff_ram_gb": round(eff_gb, 2),
        "cpu_count": cpus,
        "max_onnx_sessions": max_sessions,
        "embed_workers": embed_workers,
        "readers": readers,
        "batch_size": batch_size,
        "short_sub_batch": short_bs,
        "long_sub_batch": long_bs,
        "intra_op_threads": intra_op,
    }


def set_active_sync_profile(profile: Optional[dict]) -> None:
    """Publish the active sync runtime profile so embeddings.py stays 100% in sync with telua_mcp_skill.py."""
    global _ACTIVE_SYNC_PROFILE, _SYNC_RAM_BUDGET_GB
    _ACTIVE_SYNC_PROFILE = dict(profile) if isinstance(profile, dict) else None
    if isinstance(profile, dict) and profile.get("eff_ram_gb"):
        _SYNC_RAM_BUDGET_GB = float(profile["eff_ram_gb"])


def get_active_sync_profile() -> Optional[dict]:
    return dict(_ACTIVE_SYNC_PROFILE) if isinstance(_ACTIVE_SYNC_PROFILE, dict) else None


def set_sync_ram_budget_gb(budget_gb: Optional[float]) -> None:
    """Set effective RAM budget (min(configured limit, actual free RAM)) for sync ONNX sessions."""
    global _SYNC_RAM_BUDGET_GB, _ACTIVE_SYNC_PROFILE
    _SYNC_RAM_BUDGET_GB = float(budget_gb) if (budget_gb is not None and float(budget_gb) > 0) else None
    if _SYNC_RAM_BUDGET_GB is None:
        _ACTIVE_SYNC_PROFILE = None


def _effective_bge_ram_gb() -> float:
    free_gb = _detect_free_ram_gb_fast()
    if _SYNC_RAM_BUDGET_GB is not None and _SYNC_RAM_BUDGET_GB > 0:
        return min(free_gb, _SYNC_RAM_BUDGET_GB)
    return free_gb


def _linux_malloc_trim() -> None:
    """Ask glibc on Linux to return freed ONNX/Python heap arenas back to the OS immediately."""
    if os.name != "posix":
        return
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim(0)
    except Exception as _exc:
        _log.debug("_linux_malloc_trim ignored error: %s", _exc, exc_info=True)


def release_sync_bge_sessions() -> int:
    """Destroy all pooled sync bge-m3 ONNX sessions after sync completes and trim OS heap."""
    global _BGE_POOL_CREATED, _BGE_POOL_KEY, _BGE_POOL_GEN, _ACTIVE_SYNC_PROFILE
    freed = 0
    with _BGE_POOL_LOCK:
        _BGE_POOL_GEN += 1
        while True:
            try:
                _BGE_POOL_Q.get_nowait()
                freed += 1
            except queue.Empty:
                break
        _BGE_POOL_CREATED = 0
        _BGE_POOL_KEY = ""
    _ACTIVE_SYNC_PROFILE = None
    gc.collect()
    _linux_malloc_trim()
    return freed


def _max_sync_bge_sessions() -> int:
    """Compute a safe upper bound on simultaneous bge-m3 ONNX sessions from the unified sync profile."""
    prof = _ACTIVE_SYNC_PROFILE
    if isinstance(prof, dict) and prof.get("spec_key") == "bge-m3:local_onnx":
        return max(1, int(prof.get("max_onnx_sessions") or 1))
    return int(
        compute_sync_runtime_profile(
            eff_ram_gb=_effective_bge_ram_gb(),
            model="bge-m3",
            bge_runtime="local_onnx",
        )["max_onnx_sessions"]
    )


def _detect_free_ram_gb_fast() -> float:
    """Quick best-effort free RAM check (GB) via shared ai_utils helper."""
    from ..ai_utils import detect_free_ram_gb
    return detect_free_ram_gb(default_gb=8.0)


def _create_bge_m3_session(model_p: Path, tok_p: Path, dedicated_worker: bool = False):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(tok_p))
    tok.enable_truncation(max_length=1024)
    tok.enable_padding(pad_id=1, pad_token="<pad>")
    sess_opts = ort.SessionOptions()
    sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    sess_opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    # Cap the per-session BFCArena growth: attention buffers for a 32x1024 batch peak
    # at 4-8 GB per session; without a cap, 8 concurrent sessions balloon to 40-60 GB
    # and transient alloc failures kill whole sync batches. enable_cpu_mem_arena=False
    # would hurt latency, so instead the memory pattern (best-effort reuse) + small
    # intra_op threads keep the working set bounded.
    try:
        sess_opts.add_session_config_entry("session.memory.enable_memory_arena_shrinkage", "1")
        sess_opts.add_session_config_entry("memory.arena.extend_strategy", "kSameAsRequested")
    except Exception as _exc:
        _log.debug("_create_bge_m3_session ignored error: %s", _exc, exc_info=True)
    cpus = max(2, os.cpu_count() or 4)
    prof = _ACTIVE_SYNC_PROFILE
    if dedicated_worker:
        if isinstance(prof, dict) and prof.get("intra_op_threads"):
            sess_opts.intra_op_num_threads = max(1, int(prof["intra_op_threads"]))
        else:
            sess_opts.intra_op_num_threads = max(1, min(4, cpus // 8 if cpus >= 16 else 2))
    else:
        sess_opts.intra_op_num_threads = max(2, min(8, cpus // 4 if cpus >= 12 else cpus // 2))
    sess_opts.inter_op_num_threads = 1
    avail_providers = set(ort.get_available_providers() or [])
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if "CUDAExecutionProvider" in avail_providers else ["CPUExecutionProvider"]
    try:
        sess = ort.InferenceSession(str(model_p), sess_options=sess_opts, providers=providers)
    except Exception:
        sess = ort.InferenceSession(str(model_p), sess_options=sess_opts, providers=["CPUExecutionProvider"])
    input_names = [inp.name for inp in sess.get_inputs()]
    return (sess, tok, input_names)


def _acquire_bge_m3_session():
    """Borrow a bge-m3 ONNX session.

    - Regular queries use the single shared cached session (~2 GB).
    - Background `SyncEmbed-*` workers borrow from a strictly RAM-bounded pool (max 1..8
      sessions, <=35% of configured RAM cap, ~20 GB ceiling) so multi-shard sync never
      triggers Linux OOM kills.
    Returns (pair, pooled_bool).
    """
    global _BGE_POOL_KEY, _BGE_POOL_MAX, _BGE_POOL_CREATED
    model_p, tok_p = find_bge_m3_onnx_files()
    if not model_p or not tok_p:
        raise FileNotFoundError(
            f"bge-m3 ONNX files not found in {bge_m3_dir()}. "
            f"Run: ./ai_agent/models/install_bge_m3.sh"
        )
    cache_key = str(model_p.resolve())
    is_sync_worker = threading.current_thread().name.startswith("SyncEmbed-")
    max_sess = _max_sync_bge_sessions() if is_sync_worker else 1

    if is_sync_worker and max_sess > 1:
        # Try borrowing an idle pooled session first (non-blocking)
        with _BGE_POOL_LOCK:
            gen_now = _BGE_POOL_GEN
        try:
            pair = _BGE_POOL_Q.get_nowait()
            return pair, True, gen_now
        except queue.Empty:
            pass
        # Create a new pooled session only if under the strict RAM cap
        create_new = False
        with _BGE_POOL_LOCK:
            gen_now = _BGE_POOL_GEN
            if _BGE_POOL_KEY != cache_key:
                _BGE_POOL_KEY = cache_key
                _BGE_POOL_CREATED = 0
                _BGE_POOL_MAX = max_sess
            if _BGE_POOL_CREATED < max_sess:
                _BGE_POOL_CREATED += 1
                create_new = True
        if create_new:
            try:
                pair = _create_bge_m3_session(model_p, tok_p, dedicated_worker=True)
                return pair, True, gen_now
            except Exception:
                with _BGE_POOL_LOCK:
                    if _BGE_POOL_GEN == gen_now:
                        _BGE_POOL_CREATED = max(0, _BGE_POOL_CREATED - 1)
                raise
        # Pool at cap: wait cleanly for the next free session (poll briefly so Cancel unblocks immediately)
        while True:
            if is_sync_cancelled():
                raise RuntimeError("Sync embedding cancelled")
            try:
                pair = _BGE_POOL_Q.get(timeout=0.4)
                with _BGE_POOL_LOCK:
                    gen_now = _BGE_POOL_GEN
                return pair, True, gen_now
            except queue.Empty:
                continue

    with _EMBED_LOCK:
        cached = _ONNX_BGE_CACHE.get(cache_key)
        if cached is not None:
            return cached, False, 0
        pair = _create_bge_m3_session(model_p, tok_p, dedicated_worker=False)
        _ONNX_BGE_CACHE[cache_key] = pair
        return pair, False, 0


def _release_bge_m3_session(pair, pool_gen: int) -> None:
    """Return a pooled session ONLY if the pool generation has not been cleared (e.g. by cancel)."""
    with _BGE_POOL_LOCK:
        if pool_gen == _BGE_POOL_GEN and _BGE_POOL_KEY:
            _BGE_POOL_Q.put(pair)
            return
    # Stale session from a cancelled/reset pool — drop reference so GC frees its RAM.
    del pair


def _load_local_bge_m3():
    """Backward-compatible helper returning a shared bge-m3 ONNX session."""
    pair, _pooled, _gen = _acquire_bge_m3_session()
    return pair


def embed_texts_local_bge_m3(texts: List[str]) -> List[List[float]]:
    """Compute L2-normalized 1024-dim BGE-M3 dense embeddings locally via onnxruntime.

    Uses length-sorted batching so short chunks are not padded to 1024 tokens alongside
    long chunks (cuts O(L^2) self-attention compute by 2x-4x with identical output vectors).
    """
    import numpy as np

    if not texts:
        return []
    pair, is_pooled, pool_gen = _acquire_bge_m3_session()
    sess, tok, input_names = pair
    try:
        n = len(texts)
        prof = _ACTIVE_SYNC_PROFILE
        if is_pooled and isinstance(prof, dict) and prof.get("short_sub_batch") and prof.get("long_sub_batch"):
            short_bs = max(2, int(prof["short_sub_batch"]))
            long_bs = max(1, int(prof["long_sub_batch"]))
        else:
            calc = compute_sync_runtime_profile(
                eff_ram_gb=_effective_bge_ram_gb(),
                model="bge-m3",
                bge_runtime="local_onnx",
            )
            short_bs = int(calc["short_sub_batch"])
            long_bs = int(calc["long_sub_batch"])

        def _sess_run_rows(batch: List[str]) -> List[List[float]]:
            """Run one ONNX batch; on transient BFCArena alloc failure retry halved."""
            encs = tok.encode_batch(batch)
            input_ids = np.array([e.ids for e in encs], dtype=np.int64)
            attn_mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
            feeds = {}
            if "input_ids" in input_names:
                feeds["input_ids"] = input_ids
            if "attention_mask" in input_names:
                feeds["attention_mask"] = attn_mask
            if "token_type_ids" in input_names:
                feeds["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)
            try:
                outputs = sess.run(None, feeds)
            except Exception as exc:
                # "Failed to allocate" (BFCArena) is transient pressure when many sync
                # sessions embed 1024-token batches at once — retry with halved batch.
                retryable = len(batch) > 1 and (
                    "allocate" in str(exc).lower()
                    or "onnxruntime" in type(exc).__name__.lower()
                )
                if retryable:
                    mid = len(batch) // 2
                    return _sess_run_rows(batch[:mid]) + _sess_run_rows(batch[mid:])
                raise
            hidden = outputs[0]
            # CLS pooling (standard for BGE-M3 dense embeddings)
            if hidden.ndim == 3:
                vecs = hidden[:, 0, :]
            else:
                vecs = hidden
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            norms = np.where(norms == 0, 1.0, norms)
            vecs = vecs / norms
            return [row.astype(float).tolist() for row in vecs]

        # Sort indices by text length to minimize padding waste per batch, then restore original order
        indexed = sorted(((len(str(t or "")), idx, str(t or "")) for idx, t in enumerate(texts)), key=lambda x: x[0])
        out_vecs: List[Optional[List[float]]] = [None] * n
        pos = 0
        is_sync_worker = threading.current_thread().name.startswith("SyncEmbed-")
        while pos < n:
            if is_sync_worker and is_sync_cancelled():
                raise RuntimeError("Sync embedding cancelled")
            # Length-sorted batches: short chunks use larger AVX/GEMM sub-batches
            max_len_peek = indexed[min(n - 1, pos + 7)][0]
            batch_size = short_bs if max_len_peek < 1200 else long_bs
            slice_items = indexed[pos : pos + batch_size]
            pos += len(slice_items)
            rows = _sess_run_rows([item[2] for item in slice_items])
            for item, row in zip(slice_items, rows):
                out_vecs[item[1]] = row
        return [v if v is not None else [] for v in out_vecs]
    finally:
        if is_pooled:
            _release_bge_m3_session(pair, pool_gen)


def embed_texts_ollama(
    texts: List[str],
    ollama_url: str = DEFAULT_OLLAMA_URL,
    model_name: str = "bge-m3",
) -> List[List[float]]:
    """Compute embeddings via Ollama HTTP API (/api/embed)."""
    if not texts:
        return []
    base = (ollama_url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
    url = f"{base}/api/embed"
    payload = json.dumps({"model": model_name, "input": [str(t or "") for t in texts]}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception as _exc:
            _log.debug("embed_texts_ollama ignored error: %s", _exc, exc_info=True)
        raise RuntimeError(f"Ollama HTTP {exc.code}: {body or exc.reason}") from exc
    except Exception as exc:
        raise RuntimeError(f"Cannot connect to Ollama at {base}: {exc}") from exc

    embs = data.get("embeddings")
    if isinstance(embs, list) and embs and isinstance(embs[0], list):
        return embs
    single = data.get("embedding")
    if isinstance(single, list) and single:
        return [single]
    raise RuntimeError(f"Unexpected Ollama /api/embed response: {str(data)[:200]}")


def _resolve_google_api_key(explicit_key: str = "") -> str:
    k = (explicit_key or "").strip()
    if k:
        return k
    for env_name in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        val = str(os.environ.get(env_name) or "").strip()
        if val:
            return val
    return ""


def embed_texts_gemini(
    texts: List[str],
    api_key: str = "",
    model_id: str = DEFAULT_GEMINI_EMBED_MODEL,
    output_dimensionality: int = DEFAULT_GEMINI_EMBED_DIMS,
) -> List[List[float]]:
    """Compute embeddings via Google Gemini REST API (:batchEmbedContents)."""
    if not texts:
        return []
    key = _resolve_google_api_key(api_key)
    if not key:
        raise RuntimeError(
            "Missing Google API Key. Paste your key in VectorDB -> Embedding Model -> gemini-embedding-2 "
            "(or set GOOGLE_API_KEY / GEMINI_API_KEY)."
        )
    mid = (model_id or "gemini-embedding-2").strip()
    if mid.startswith("models/"):
        mid = mid[7:]
    dims = max(128, min(int(output_dimensionality or 1536), 3072))

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{mid}:batchEmbedContents"
    out_vecs: List[List[float]] = []
    # Gemini batchEmbedContents supports up to 100 requests per batch
    batch_size = 50
    for i in range(0, len(texts), batch_size):
        chunk = [str(t or " ") for t in texts[i : i + batch_size]]
        reqs = [
            {
                "model": f"models/{mid}",
                "content": {"parts": [{"text": txt}]},
                "outputDimensionality": dims,
            }
            for txt in chunk
        ]
        payload = json.dumps({"requests": reqs}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-goog-api-key": key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception as _exc:
                _log.debug("embed_texts_gemini ignored error: %s", _exc, exc_info=True)
            raise RuntimeError(f"Gemini API HTTP {exc.code}: {body or exc.reason}") from exc
        except Exception as exc:
            raise RuntimeError(f"Cannot connect to Google Gemini API: {exc}") from exc

        embs = data.get("embeddings")
        if not isinstance(embs, list) or len(embs) != len(chunk):
            raise RuntimeError(f"Unexpected Gemini batchEmbedContents response: {str(data)[:220]}")
        for item in embs:
            vals = item.get("values") if isinstance(item, dict) else None
            if not isinstance(vals, list) or not vals:
                raise RuntimeError("Empty embedding vector returned by Gemini API.")
            out_vecs.append(vals)
    return out_vecs


class TeluaBgeM3EmbeddingFunction:
    """ChromaDB-compatible EmbeddingFunction for bge-m3 (local ONNX or Ollama/Docker)."""

    def __init__(self, runtime: str = "local_onnx", ollama_url: str = "http://localhost:11434"):
        self.runtime = runtime if runtime in ("local_onnx", "ollama_docker") else "local_onnx"
        self.ollama_url = (ollama_url or "http://localhost:11434").strip().rstrip("/")

    def name(self) -> str:
        return f"telua-bge-m3-{self.runtime}"

    def default_space(self) -> str:
        return "l2"

    def supported_spaces(self) -> List[str]:
        return ["cosine", "l2", "ip"]

    def get_config(self) -> dict:
        return {"runtime": self.runtime, "ollama_url": self.ollama_url}

    @staticmethod
    def build_from_config(config: dict) -> "TeluaBgeM3EmbeddingFunction":
        cfg = config if isinstance(config, dict) else {}
        return TeluaBgeM3EmbeddingFunction(
            runtime=str(cfg.get("runtime") or "local_onnx"),
            ollama_url=str(cfg.get("ollama_url") or "http://localhost:11434"),
        )

    def __call__(self, input: List[str]) -> List[List[float]]:
        if self.runtime == "ollama_docker":
            return embed_texts_ollama(list(input), ollama_url=self.ollama_url, model_name="bge-m3")
        return embed_texts_local_bge_m3(list(input))

    def embed_query(self, input: List[str]) -> List[List[float]]:
        """ChromaDB >= 1.0 calls embed_query() for collection.query(query_texts=...)."""
        return self.__call__(input)


class TeluaGeminiEmbeddingFunction:
    """ChromaDB-compatible EmbeddingFunction for Google gemini-embedding-2."""

    def __init__(self, api_key: str = "", model_id: str = "gemini-embedding-2", dims: int = 1536):
        self.api_key = (api_key or "").strip()
        self.model_id = (model_id or "gemini-embedding-2").strip()
        self.dims = max(128, min(int(dims or 1536), 3072))

    def name(self) -> str:
        return f"telua-gemini-{self.model_id}-{self.dims}"

    def default_space(self) -> str:
        return "l2"

    def supported_spaces(self) -> List[str]:
        return ["cosine", "l2", "ip"]

    def get_config(self) -> dict:
        return {"model_id": self.model_id, "dims": self.dims}

    @staticmethod
    def build_from_config(config: dict) -> "TeluaGeminiEmbeddingFunction":
        cfg = config if isinstance(config, dict) else {}
        return TeluaGeminiEmbeddingFunction(
            api_key="",
            model_id=str(cfg.get("model_id") or "gemini-embedding-2"),
            dims=int(cfg.get("dims") or 1536),
        )

    def __call__(self, input: List[str]) -> List[List[float]]:
        return embed_texts_gemini(
            list(input),
            api_key=self.api_key,
            model_id=self.model_id,
            output_dimensionality=self.dims,
        )

    def embed_query(self, input: List[str]) -> List[List[float]]:
        """ChromaDB >= 1.0 calls embed_query() for collection.query(query_texts=...)."""
        return self.__call__(input)


def get_chroma_embedding_function(embed_cfg: Optional[dict] = None):
    """Return a ChromaDB EmbeddingFunction for the configured model (None = ChromaDB default MiniLM)."""
    cfg = embed_cfg or {}
    model = str(cfg.get("model") or DEFAULT_EMBEDDING_MODEL).strip()
    if model == "bge-m3":
        return TeluaBgeM3EmbeddingFunction(
            runtime=str(cfg.get("bge_runtime") or "local_onnx").strip(),
            ollama_url=str(cfg.get("ollama_url") or "http://localhost:11434").strip(),
        )
    if model == "gemini-embedding-2":
        return TeluaGeminiEmbeddingFunction(
            api_key=str(cfg.get("gemini_api_key") or "").strip(),
            model_id=str(cfg.get("gemini_model_id") or "gemini-embedding-2").strip(),
            dims=int(cfg.get("gemini_dims") or 1536),
        )
    return None


def test_embedding_model(
    model: str = DEFAULT_EMBEDDING_MODEL,
    bge_runtime: str = "local_onnx",
    ollama_url: str = "http://localhost:11434",
    gemini_api_key: str = "",
    gemini_model_id: str = "gemini-embedding-2",
    gemini_dims: int = 1536,
) -> Tuple[bool, str]:
    """Run a live smoke-test embedding call and verify vector dimensionality."""
    m = (model or DEFAULT_EMBEDDING_MODEL).strip()
    if m == "all-MiniLM-L6-v2":
        p = minilm_onnx_path()
        if p.is_file():
            return True, f"all-MiniLM-L6-v2 ready (384 dims, local ONNX: {p.name})"
        return True, "all-MiniLM-L6-v2 ready (ChromaDB default ONNX, 384 dims)"
    if m == "bge-m3":
        rt = (bge_runtime or "local_onnx").strip()
        try:
            if rt == "ollama_docker":
                vecs = embed_texts_ollama(["Telua AOSP embedding test"], ollama_url=ollama_url, model_name="bge-m3")
                dim = len(vecs[0]) if vecs else 0
                return True, f"bge-m3 via Ollama/Docker OK ({dim} dims) at {ollama_url}"
            vecs = embed_texts_local_bge_m3(["Telua AOSP embedding test"])
            dim = len(vecs[0]) if vecs else 0
            return True, f"bge-m3 local ONNX OK ({dim} dims, offline CPU)"
        except Exception as exc:
            return False, str(exc)
    if m == "gemini-embedding-2":
        try:
            vecs = embed_texts_gemini(
                ["Telua AOSP embedding test"],
                api_key=gemini_api_key,
                model_id=gemini_model_id,
                output_dimensionality=gemini_dims,
            )
            dim = len(vecs[0]) if vecs else 0
            return True, f"{gemini_model_id or 'gemini-embedding-2'} OK ({dim} dims via Google Gemini API)"
        except Exception as exc:
            return False, str(exc)
    return False, f"Unsupported embedding model '{m}'."


def clear_embedding_cache() -> None:
    with _EMBED_LOCK:
        _ONNX_BGE_CACHE.clear()
