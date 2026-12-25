#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
# web/ai/ai_defaults.py — Single Source of Truth for shared AI / VectorDB / MCP
# defaults and constants across web/ai/**/*.py.
#
# Keep this module pure (stdlib only, zero imports from sibling web/ai modules)
# so every submodule can safely import from it without circular dependencies.
# ==============================================================================

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

# --- VectorDB & Project Sharding Defaults ---
DEFAULT_PROJECT_ID = "aosp_aaos"
DEFAULT_COLLECTION_NAME = "telua_knowledge"
DEFAULT_DATA_REL_DIR = "ai_agent/data"
DEFAULT_DATA_DIR = REPO_ROOT / "ai_agent" / "data"
DEFAULT_SHARDS_SUBDIR = "shards"

# --- VectorDB Backend & Embedding Defaults ---
DEFAULT_VECTOR_BACKEND = "chroma"
DEFAULT_EMBEDDING_MODEL = "all-MiniLM-L6-v2"
DEFAULT_BGE_RUNTIME = "local_onnx"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_WEAVIATE_URL = "http://localhost:8080"
DEFAULT_WEAVIATE_GRPC_PORT = 50051
DEFAULT_GEMINI_EMBED_MODEL = "gemini-embedding-2"
DEFAULT_GEMINI_EMBED_DIMS = 1536

# --- Sync & Auto-Split Defaults ---
DEFAULT_SYNC_MAX_RAM_GB = 64
DEFAULT_SYNC_AUTO_SPLIT_MB = 30
DEFAULT_SYNC_INTERVAL_HOURS = 3
DEFAULT_STARTUP_DELAY_HOURS = 1
DEFAULT_SYNC_MAX_FILE_KB = 2048

# --- Per-Source Sync Status Constants ---
SOURCE_SYNC_NOT_SYNCED = "NOT_SYNCED"
SOURCE_SYNC_IS_SYNC = "IS_SYNC"
SOURCE_SYNC_READY = "READY"
SOURCE_SYNC_ERROR = "ERROR"

# --- Search Timeouts, Degraded Cooldown & Cache ---
SEARCH_TIMEOUT_WARM_S = 12.0
SEARCH_TIMEOUT_COLD_S = 20.0
SEARCH_DEGRADED_COOLDOWN_S = 15.0
QUERY_EMBEDDING_CACHE_MAX = 256
