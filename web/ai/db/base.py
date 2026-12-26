#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# web/ai/db/base.py — Backend-agnostic VectorDB interface & shard helpers.
#
# All application code (telua_web_ai.py, telua_mcp_skill.py) talks ONLY to this
# interface. Swapping ChromaDB for Weaviate / Qdrant / LanceDB / Milvus later
# requires ONLY implementing a subclass under web/ai/db/<backend>/store.py.
# ==============================================================================

import re
import zlib
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..ai_defaults import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_DATA_DIR,
    DEFAULT_PROJECT_ID,
    REPO_ROOT,
)


def clean_tag(val, default: str = "") -> str:
    s = str(val or "").strip().lower()
    if s in ("", "all", "auto", "any", "*", "none", "unknown", "generic"):
        return default
    s = re.sub(r"[^a-z0-9_\-]", "_", s).strip("_")
    return s or default


def shard_key(project: str = "", aosp_version: str = "", part: int = 0) -> str:
    """Canonical shard / tenant identifier: '<project>__<aosp_version|shared>[__p<N>]'."""
    p = clean_tag(project, DEFAULT_PROJECT_ID)
    v = clean_tag(aosp_version, "shared")
    p_num = int(part or 0)
    return f"{p}__{v}__p{p_num}" if p_num > 0 else f"{p}__{v}"


def strip_shard_part(key: str) -> str:
    """Remove optional '__p<N>' suffix from a shard key."""
    return re.sub(r"__p\d+$", "", str(key or ""))


def parse_shard_key(key: str) -> Tuple[str, str]:
    base = strip_shard_part(key)
    if "__" in base:
        p, v = base.split("__", 1)
        return p, ("" if v == "shared" else v)
    return base, ""


def parse_shard_part(key: str) -> int:
    """Extract optional 1-based shard part index from '<project>__<ver>__p<N>' (0 if unsplit)."""
    m = re.search(r"__p(\d+)$", str(key or ""))
    return int(m.group(1)) if m else 0


def shard_part_for_path(rel_path: str, n_parts: int) -> int:
    """Deterministically map a relative file path to a 1-based shard part index (0 if unsplit)."""
    parts = int(n_parts or 0)
    if parts <= 1:
        return 0
    return (zlib.crc32(str(rel_path or "").encode("utf-8")) % parts) + 1


class VectorDB(ABC):
    """Backend-agnostic Vector Database interface with (project, aosp_version) sharding."""

    backend_name: str = "base"

    def __init__(self, base_dir: Optional[Path] = None, config: Optional[Dict[str, Any]] = None):
        self.base_dir: Path = Path(base_dir) if base_dir is not None else DEFAULT_DATA_DIR
        self.config: Dict[str, Any] = dict(config or {})

    @abstractmethod
    def is_available(self) -> Tuple[bool, str]:
        """Return (available, reason_if_unavailable)."""

    @abstractmethod
    def upsert(
        self,
        ids: List[str],
        documents: List[str],
        metadatas: List[Dict],
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        embeddings: Optional[List[List[float]]] = None,
    ) -> None:
        """Insert or update a batch of documents in the (project, aosp_version) shard/tenant."""

    @abstractmethod
    def add(
        self,
        doc_id: str,
        document: str,
        metadata: Dict,
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        embedding: Optional[List[float]] = None,
    ) -> str:
        """Add a single document and return the shard/tenant key where it was stored."""

    @abstractmethod
    def query(
        self,
        query_text: str,
        n_results: int = 4,
        project: str = "",
        aosp_version: str = "",
        source_id: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        search_mode: str = "hybrid",
        alpha: float = 0.5,
        query_embedding: Optional[List[float]] = None,
    ) -> Tuple[List[dict], List[str]]:
        """Query matching shard(s) and return (records, queried_shard_keys).

        search_mode: 'hybrid' (BM25 + vector when supported, else vector), 'vector', or 'keyword'.
        alpha: hybrid weighting (0.0 = pure keyword, 1.0 = pure vector).
        Each record has shape: {"text": str, "meta": dict, "distance": float, "shard": str}
        """

    @abstractmethod
    def delete_ids(
        self,
        ids: List[str],
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> int:
        """Delete specific document/chunk IDs from the (project, aosp_version) shard."""

    @abstractmethod
    def delete_by_source(
        self,
        source_id: str,
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> int:
        """Delete all documents belonging to source_id from matching shard(s)."""

    @abstractmethod
    def drop_shard(
        self,
        project: str,
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> bool:
        """Delete/drop an entire (project, aosp_version) shard or tenant."""

    @abstractmethod
    def status(self, collection_name: str = DEFAULT_COLLECTION_NAME) -> dict:
        """Return aggregated status & per-shard stats."""

    def close(self) -> None:
        """Release any open connections / sockets (override for networked DBs like Weaviate)."""
        return None
