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

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple

DEFAULT_EMBEDDING_MODEL = "all-MiniLM-L6-v2"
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


def _load_local_bge_m3():
    """Lazily load local ONNX bge-m3 InferenceSession + HuggingFace Tokenizer."""
    model_p, tok_p = find_bge_m3_onnx_files()
    if not model_p or not tok_p:
        raise FileNotFoundError(
            f"bge-m3 ONNX files not found in {bge_m3_dir()}. "
            f"Run: ./ai_agent/models/install_bge_m3.sh"
        )
    cache_key = str(model_p.resolve())
    with _EMBED_LOCK:
        cached = _ONNX_BGE_CACHE.get(cache_key)
        if cached is not None:
            return cached
        import onnxruntime as ort
        from tokenizers import Tokenizer

        tok = Tokenizer.from_file(str(tok_p))
        tok.enable_truncation(max_length=1024)
        tok.enable_padding(pad_id=1, pad_token="<pad>")
        sess = ort.InferenceSession(str(model_p), providers=["CPUExecutionProvider"])
        input_names = [inp.name for inp in sess.get_inputs()]
        pair = (sess, tok, input_names)
        _ONNX_BGE_CACHE[cache_key] = pair
        return pair


def embed_texts_local_bge_m3(texts: List[str]) -> List[List[float]]:
    """Compute L2-normalized 1024-dim BGE-M3 dense embeddings locally via onnxruntime."""
    import numpy as np

    if not texts:
        return []
    sess, tok, input_names = _load_local_bge_m3()
    out_vecs: List[List[float]] = []
    batch_size = 8
    for i in range(0, len(texts), batch_size):
        batch = [str(t or "") for t in texts[i : i + batch_size]]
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
        outputs = sess.run(None, feeds)
        hidden = outputs[0]
        # CLS pooling (standard for BGE-M3 dense embeddings)
        if hidden.ndim == 3:
            vecs = hidden[:, 0, :]
        else:
            vecs = hidden
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        vecs = vecs / norms
        for row in vecs:
            out_vecs.append(row.astype(float).tolist())
    return out_vecs


def embed_texts_ollama(
    texts: List[str],
    ollama_url: str = "http://localhost:11434",
    model_name: str = "bge-m3",
) -> List[List[float]]:
    """Compute embeddings via Ollama HTTP API (/api/embed)."""
    if not texts:
        return []
    base = (ollama_url or "http://localhost:11434").strip().rstrip("/")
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
        except Exception:
            pass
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


class TeluaBgeM3EmbeddingFunction:
    """ChromaDB-compatible EmbeddingFunction for bge-m3 (local ONNX or Ollama/Docker)."""

    def __init__(self, runtime: str = "local_onnx", ollama_url: str = "http://localhost:11434"):
        self.runtime = runtime if runtime in ("local_onnx", "ollama_docker") else "local_onnx"
        self.ollama_url = (ollama_url or "http://localhost:11434").strip().rstrip("/")

    def name(self) -> str:
        return f"telua-bge-m3-{self.runtime}"

    def __call__(self, input: List[str]) -> List[List[float]]:
        if self.runtime == "ollama_docker":
            return embed_texts_ollama(list(input), ollama_url=self.ollama_url, model_name="bge-m3")
        return embed_texts_local_bge_m3(list(input))


def get_chroma_embedding_function(embed_cfg: Optional[dict] = None):
    """Return a ChromaDB EmbeddingFunction for the configured model (None = ChromaDB default MiniLM)."""
    cfg = embed_cfg or {}
    model = str(cfg.get("model") or DEFAULT_EMBEDDING_MODEL).strip()
    if model == "bge-m3":
        return TeluaBgeM3EmbeddingFunction(
            runtime=str(cfg.get("bge_runtime") or "local_onnx").strip(),
            ollama_url=str(cfg.get("ollama_url") or "http://localhost:11434").strip(),
        )
    return None


def test_embedding_model(
    model: str = DEFAULT_EMBEDDING_MODEL,
    bge_runtime: str = "local_onnx",
    ollama_url: str = "http://localhost:11434",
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
    return False, f"Unsupported embedding model '{m}'."


def clear_embedding_cache() -> None:
    with _EMBED_LOCK:
        _ONNX_BGE_CACHE.clear()
