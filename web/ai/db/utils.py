#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-12: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-12: Antigravity AI - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# web/ai/db/utils.py — Shared helpers for VectorDB, BM25s, Visual Code & Inline AI.
#
# Centralizes common logic that was previously duplicated across:
#   - web/ai/db/bm25_index.py
#   - web/ai/db/chroma/store.py
#   - web/telua_web_code.py
#   - web/ai/llm_providers.py
# ==============================================================================

import re
import time
from typing import Any, Dict, Generator, List, Optional, Tuple

# ------------------------------------------------------------------------------
# Shared VectorDB bulk-operation defines (single source of truth for all backends)
# ------------------------------------------------------------------------------
# ChromaDB binds one SQL variable per returned/deleted row. On large shards
# (100K+ chunks) a single collection.get()/delete() overflows SQLite's
# SQLITE_MAX_VARIABLE_NUMBER limit and fails with:
#   "InternalError: ... (code: 1) too many SQL variables"
# which silently broke BM25 snapshot persistence (full rebuild on every query).
# All bulk ChromaDB operations MUST page/chunk through VDB_SQL_BATCH_SIZE.
VDB_SQL_BATCH_SIZE = 5000  # rows per collection.get() page / delete() chunk
VDB_SQL_RETRIES = 2        # retries per chunk on transient SQLite errors


def iter_collection_documents(
    collection: Any,
    batch_size: int = VDB_SQL_BATCH_SIZE,
    retries: int = VDB_SQL_RETRIES,
) -> Generator[Tuple[List[str], List[str], List[Dict[str, Any]]], None, None]:
    """Yield ``(ids, documents, metadatas)`` batches from a ChromaDB collection.

    Pages with limit/offset instead of one giant get() so SQLite never sees
    more bind variables than ``batch_size`` (prevents 'too many SQL variables'
    on 100K+ chunk shards). Each page is retried ``retries`` times on transient
    SQLite errors before giving up (re-raises the last exception).
    """
    offset = 0
    while True:
        batch: Optional[Dict[str, Any]] = None
        last_exc: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            try:
                batch = collection.get(
                    include=["documents", "metadatas"],
                    limit=batch_size,
                    offset=offset,
                )
                last_exc = None
                break
            except Exception as exc:  # transient SQLite lock/plan errors
                last_exc = exc
                time.sleep(0.2 * (attempt + 1))
        if batch is None:
            if last_exc is not None:
                raise last_exc
            return
        b_ids = list(batch.get("ids") or [])
        if not b_ids:
            return
        yield b_ids, list(batch.get("documents") or []), list(batch.get("metadatas") or [])
        if len(b_ids) < batch_size:
            return
        offset += len(b_ids)


CHUNK_HEADER_PREFIXES: Tuple[str, ...] = (
    "PROJECT:",
    "SOURCE:",
    "FILE:",
    "CLASS:",
    "METHOD:",
    "CATEGORY:",
    "TITLE:",
    "SUMMARY:",
)

_SYMBOL_LIKE_RE = re.compile(r"^[A-Za-z0-9_./:-]+$")


def is_symbol_like_query(query: str) -> bool:
    """Return True when a query looks like an exact code identifier/symbol (e.g. SynthesizeTTSAbortStatusUpdate)."""
    q = str(query or "").strip()
    if not q or " " in q:
        return False
    if not _SYMBOL_LIKE_RE.match(q):
        return False
    has_camel = any(c.isupper() for c in q) and any(c.islower() for c in q)
    has_sep = ("_" in q) or ("." in q) or ("::" in q)
    return has_camel or has_sep


def resolve_search_params(
    search_mode: str = "hybrid",
    alpha: float = 0.5,
    query_text: str = "",
) -> Tuple[str, float, bool, bool]:
    """Normalize search_mode & alpha for hybrid/vector/keyword execution.

    Returns (normalized_mode, effective_alpha, use_vector, use_bm25).
    Automatically tilts default hybrid alpha (0.5 -> 0.3) toward BM25s for exact symbol queries.
    """
    mode = str(search_mode or "hybrid").strip().lower()
    if mode not in ("hybrid", "vector", "keyword"):
        mode = "hybrid"
    eff_alpha = max(0.0, min(1.0, float(alpha)))
    if mode == "keyword":
        eff_alpha = 0.0
    elif mode == "vector":
        eff_alpha = 1.0
    elif abs(eff_alpha - 0.5) < 1e-6 and is_symbol_like_query(query_text):
        eff_alpha = 0.3
    return mode, eff_alpha, (eff_alpha > 0.0), (eff_alpha < 1.0)


def matches_meta_filters(
    meta: Optional[Dict],
    source_id: str = "",
    project: str = "",
    aosp_version: str = "",
) -> bool:
    """Return True if a chunk's metadata matches optional (source_id, project, aosp_version) filters."""
    m = meta or {}
    sid_f = str(source_id or "").strip().lower()
    if sid_f and str(m.get("source_id") or "").strip().lower() != sid_f:
        return False
    proj_f = str(project or "").strip().lower()
    if proj_f and str(m.get("project") or "").strip().lower() != proj_f:
        return False
    ver_f = str(aosp_version or "").strip().lower()
    if ver_f and str(m.get("aosp_version") or "").strip().lower() != ver_f:
        return False
    return True


def strip_chunk_header(text: str) -> List[str]:
    """Strip leading metadata header lines (PROJECT:/SOURCE:/FILE:/...) from an indexed chunk."""
    body_lines = str(text or "").splitlines()
    skip = 0
    for idx, ln in enumerate(body_lines[:8]):
        if ln.startswith(CHUNK_HEADER_PREFIXES):
            skip = idx + 1
        elif not ln.strip() and skip > 0:
            skip = idx + 1
            break
    return body_lines[skip:]


def find_matching_line_in_chunk(
    text: str,
    query: str,
    start_line: int = 1,
    symbol_only: bool = False,
    fallback_name: str = "",
) -> Optional[Tuple[int, int, str]]:
    """Locate the exact (line_number, col_number, preview_text) of `query` inside an indexed code chunk.

    Returns None when `symbol_only=True` and the exact symbol word is not present in the chunk.
    """
    q = str(query or "").strip()
    q_low = q.lower()
    sym_re = re.compile(rf"\b{re.escape(q)}\b") if (symbol_only and re.match(r"^[A-Za-z_]\w*$", q)) else None
    code_lines = strip_chunk_header(text)

    for idx_c, ln in enumerate(code_lines):
        if sym_re is not None:
            m = sym_re.search(ln)
            if m:
                return start_line + idx_c, m.start() + 1, ln.strip()[:160]
        elif q_low and q_low in ln.lower():
            return start_line + idx_c, ln.lower().find(q_low) + 1, ln.strip()[:160]

    if symbol_only and sym_re is not None and not sym_re.search(str(text or "")):
        return None

    first_non_empty = next((ln.strip() for ln in code_lines if ln.strip()), "")
    return start_line, 1, (first_non_empty[:160] or fallback_name)
