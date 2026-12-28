# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0 (the "License").
# ==============================================================================
"""Second-stage reranker for Telua VectorDB hybrid search.

Pipeline position::

    Vector hits ─┐
                 ├─► merge_hybrid_rrf (wide pool) ─► rerank_hits ─► top-N
    BM25s hits  ─┘

Two backends (configured via **Web UI → ⚙ Config → 🗄️ VectorDB → 🎯 Reranker**
in ``config/overlay/ai_agent/ai_vectordb.json``, **disabled by default**, or
overridden by env ``TELUA_RERANK``):

* ``off`` (default): disabled (pure RRF order preserved).
* ``heuristic`` (zero dependencies, <1 ms for ~50 hits): code-aware
  signals — query-token coverage, exact / partial symbol-name match, file-path
  match, chunk-type prior — blended with the normalized RRF score.
* ``cross_encoder`` (optional): ``sentence_transformers.CrossEncoder`` with the
  model in ``reranker.model`` / ``TELUA_RERANK_MODEL`` (default ``BAAI/bge-reranker-v2-m3``).
  Lazy loaded; on any failure it silently falls back to ``heuristic``.

``rerank_hits`` never drops or mutates the input hits' identity: it returns the
same dict objects (with an added ``rerank_score``), reordered and truncated.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
import re
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_CROSS_ENCODER_MODEL = "BAAI/bge-reranker-v2-m3"
# How many candidates to fetch before reranking, relative to the requested top-N.
POOL_MULTIPLIER = 3
MAX_POOL = 60
_CE_TEXT_CHARS = 1800

_OFF_VALUES = {"0", "off", "false", "no", "none", "disabled"}
_STOPWORDS = frozenset(
    "a an the of to in on for and or is are how what where which why does do "
    "with from by be this that it as at into use used using".split()
)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

_CE_LOCK = threading.Lock()
_CE_MODEL: Any = None
_CE_MODEL_NAME = ""
_CE_FAILED: set = set()
_THREAD_OVERRIDE = threading.local()


@contextmanager
def override_rerank_mode(mode: Optional[str]):
    """Temporarily override rerank mode for the current thread only (used by A/B compare test)."""
    prev = getattr(_THREAD_OVERRIDE, "mode", None)
    _THREAD_OVERRIDE.mode = mode
    try:
        yield
    finally:
        _THREAD_OVERRIDE.mode = prev


def _load_reranker_cfg() -> dict:
    try:
        from . import get_vector_db_config
        rr = get_vector_db_config().get("reranker")
        if isinstance(rr, dict):
            return rr
    except Exception:
        pass
    return {}


def get_rerank_mode() -> str:
    """Return ``off`` | ``heuristic`` | ``cross_encoder``.

    Priority: thread-local override -> ``TELUA_RERANK`` env var (if set) ->
    ``ai_vectordb.json`` reranker config (default ``enabled=False`` -> ``off``).
    """
    tls_raw = getattr(_THREAD_OVERRIDE, "mode", None)
    if tls_raw is not None and str(tls_raw).strip() != "":
        raw = str(tls_raw).strip().lower()
        if raw in _OFF_VALUES:
            return "off"
        if raw in ("cross_encoder", "cross-encoder", "ce", "model"):
            return "cross_encoder"
        return "heuristic"

    env_raw = os.environ.get("TELUA_RERANK")
    if env_raw is not None and str(env_raw).strip() != "":
        raw = str(env_raw).strip().lower()
        if raw in _OFF_VALUES:
            return "off"
        if raw in ("cross_encoder", "cross-encoder", "ce", "model"):
            return "cross_encoder"
        return "heuristic"

    rr = _load_reranker_cfg()
    if not bool(rr.get("enabled", False)):
        return "off"
    mode = str(rr.get("mode") or "heuristic").strip().lower()
    if mode in ("cross_encoder", "cross-encoder", "ce", "model"):
        return "cross_encoder"
    return "heuristic"


def candidate_pool_size(n_results: int, mode: Optional[str] = None) -> int:
    """Pool size to fetch/merge before reranking down to ``n_results``."""
    n = max(1, int(n_results))
    eff = mode or get_rerank_mode()
    if eff == "off":
        return n
    rr = _load_reranker_cfg()
    try:
        mult = max(1, min(int(rr.get("pool_multiplier", POOL_MULTIPLIER)), 10))
    except (TypeError, ValueError):
        mult = POOL_MULTIPLIER
    return min(MAX_POOL, max(n, n * mult))


def split_identifier(token: str) -> List[str]:
    """``getVolumeLevel`` / ``get_volume_level`` -> ``['get', 'volume', 'level']`` (lowercase)."""
    parts: List[str] = []
    for piece in re.split(r"[_\W]+", token or ""):
        if not piece:
            continue
        parts.extend(m.group(0).lower() for m in _CAMEL_RE.finditer(piece))
    return parts


def tokenize_query(query: str) -> Tuple[List[str], List[str]]:
    """Return ``(raw_identifiers_lower, sub_words)`` for a query, stopwords removed."""
    raw: List[str] = []
    words: List[str] = []
    for tok in _TOKEN_RE.findall(query or ""):
        low = tok.lower()
        if low in _STOPWORDS or len(low) < 2:
            continue
        if low not in raw:
            raw.append(low)
        for w in split_identifier(tok):
            if w not in _STOPWORDS and len(w) >= 2 and w not in words:
                words.append(w)
    return raw, words


def _hit_text(hit: dict) -> str:
    return str(hit.get("text") or hit.get("document") or "")


def _hit_meta(hit: dict) -> dict:
    m = hit.get("meta")
    if m is None:
        m = hit.get("metadata")
    return m if isinstance(m, dict) else {}


def heuristic_features(query: str, hit: dict) -> Dict[str, float]:
    """Code-aware relevance features, each in ``[0, 1]``."""
    raw, words = tokenize_query(query)
    text_low = _hit_text(hit).lower()
    meta = _hit_meta(hit)
    symbol = str(meta.get("symbol_name") or "").lower()
    rel_path = str(meta.get("rel_path") or meta.get("source") or "").lower()
    ctype = str(meta.get("chunk_type") or "")

    coverage = 0.0
    if words:
        coverage = sum(1 for w in words if w in text_low) / float(len(words))

    symbol_match = 0.0
    if symbol and symbol != "__class_context__":
        sym_words = set(split_identifier(symbol))
        if symbol in raw:
            symbol_match = 1.0
        elif any(r in symbol for r in raw if len(r) >= 4):
            symbol_match = 0.6
        elif words and sym_words:
            symbol_match = 0.5 * (len(sym_words & set(words)) / float(len(sym_words)))

    path_match = 0.0
    if rel_path and (raw or words):
        # Exact file-stem / directory-segment equality beats substring (so the query
        # "CarAudioFocusManager" prefers CarAudioFocusManager.java over ...ManagerCompat0.java).
        segs = [s for s in re.split(r"[\\/]+", rel_path) if s]
        stem = segs[-1].rsplit(".", 1)[0] if segs else ""
        dir_segs = set(segs[:-1])
        if any(r == stem for r in raw if len(r) >= 3):
            path_match = 1.0
        elif any(r in dir_segs for r in raw if len(r) >= 3):
            path_match = 0.6
        else:
            cand = set(raw) | set(words)
            path_match = min(0.5, 0.25 * sum(1 for c in cand if len(c) >= 3 and c in rel_path))

    # Prior: whole-method chunks are the most precise answer when they actually match
    # the query; when there is no lexical/symbol/path match, keep method_symbol & text_range
    # neutral (0.5) so unrelated methods never outrank higher-RRF docs/notes.
    has_lex_match = (coverage > 0.0 or symbol_match > 0.0 or path_match > 0.0)
    type_prior = 0.5
    if ctype == "method_symbol":
        type_prior = 1.0 if has_lex_match else 0.5
    elif ctype == "class_context":
        type_prior = 0.2 if not symbol_match else 0.5
    elif ctype == "text_range":
        type_prior = 0.4 if has_lex_match else 0.5

    return {
        "coverage": coverage,
        "symbol": symbol_match,
        "path": path_match,
        "type_prior": type_prior,
    }


_WEIGHTS = {"coverage": 0.35, "symbol": 0.35, "path": 0.15, "type_prior": 0.15}


def heuristic_scores(query: str, hits: List[dict]) -> List[float]:
    """Blend normalized RRF/rank prior (35%) with code-aware features (65%)."""
    n = len(hits)
    if n == 0:
        return []
    rrf = [float(h.get("rrf_score") or 0.0) for h in hits]
    top = max(rrf) if rrf else 0.0
    out: List[float] = []
    for i, h in enumerate(hits):
        # Fall back to rank-based prior when no RRF score (e.g. single-engine hits)
        prior = (rrf[i] / top) if top > 0 else 1.0 - (i / float(max(1, n)))
        feats = heuristic_features(query, h)
        lex = sum(_WEIGHTS[k] * feats[k] for k in _WEIGHTS)
        out.append(0.35 * prior + 0.65 * lex)
    return out


def _load_cross_encoder(model_name: str) -> Optional[Any]:
    global _CE_MODEL, _CE_MODEL_NAME
    with _CE_LOCK:
        if _CE_MODEL is not None and _CE_MODEL_NAME == model_name:
            return _CE_MODEL
        if model_name in _CE_FAILED:
            return None
        try:
            from sentence_transformers import CrossEncoder  # type: ignore

            _CE_MODEL = CrossEncoder(model_name, max_length=512)
            _CE_MODEL_NAME = model_name
            return _CE_MODEL
        except Exception as exc:  # optional dependency / offline model
            _CE_FAILED.add(model_name)
            print(
                f"[Telua Rerank] cross-encoder '{model_name}' unavailable "
                f"({type(exc).__name__}: {exc}); using heuristic reranker",
                file=sys.stderr,
                flush=True,
            )
            return None


def cross_encoder_scores(query: str, hits: List[dict]) -> Optional[List[float]]:
    """Return cross-encoder scores aligned with ``hits`` or ``None`` if unavailable."""
    cfg_model = str(_load_reranker_cfg().get("model") or "").strip()
    name = str(os.environ.get("TELUA_RERANK_MODEL", "") or cfg_model or DEFAULT_CROSS_ENCODER_MODEL).strip()
    model = _load_cross_encoder(name)
    if model is None:
        return None
    try:
        pairs = [(query, _hit_text(h)[:_CE_TEXT_CHARS]) for h in hits]
        return [float(s) for s in model.predict(pairs)]
    except Exception as exc:
        print(f"[Telua Rerank] cross-encoder predict failed: {type(exc).__name__}: {exc}",
              file=sys.stderr, flush=True)
        return None


def rerank_hits(query: str, hits: List[dict], top_n: int, mode: Optional[str] = None) -> List[dict]:
    """Rerank ``hits`` for ``query`` and return the best ``top_n``.

    Safe by construction: empty input, disabled mode, or any internal error
    returns ``hits[:top_n]`` in the original order.
    """
    top_n = max(1, int(top_n))
    if not hits:
        return []
    eff = mode or get_rerank_mode()
    if eff == "off" or len(hits) <= 1:
        return list(hits[:top_n])
    try:
        scores: Optional[List[float]] = None
        used = "heuristic"
        if eff == "cross_encoder":
            scores = cross_encoder_scores(query, hits)
            if scores is not None:
                used = "cross_encoder"
        if scores is None:
            scores = heuristic_scores(query, hits)
        order = sorted(range(len(hits)), key=lambda i: (-scores[i], i))  # stable
        out: List[dict] = []
        for i in order[:top_n]:
            h = hits[i]
            h["rerank_score"] = round(float(scores[i]), 6)
            h["reranker"] = used
            out.append(h)
        return out
    except Exception as exc:
        print(f"[Telua Rerank] failed ({type(exc).__name__}: {exc}); keeping RRF order",
              file=sys.stderr, flush=True)
        return list(hits[:top_n])
