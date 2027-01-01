# Telua AI Knowledge & Code Intelligence DB — Design Document

> **Module:** `web/ai/db/`  
> **Scope:** Sharded VectorDB (`ChromaDB` / `Weaviate`), `BM25s` Lexical Sidecar, Per-Shard SQLite **Code Graph** (`Schema v7`), Embeddings (`MiniLM` / `BGE-M3` / `Gemini`), and Second-Stage Reranker.

---

## 1. High-Level Architecture

Telua AI uses a **3-pillar hybrid knowledge engine** so the AI Agent, HTTP MCP clients, and Visual Code UI get semantic recall, exact identifier matching, and structural call/dependency graphs with low latency:

```mermaid
flowchart LR
    Q["Query (AI Agent / MCP / Visual Code)"] --> R{"Query Type"}
    R -->|"Concept / Symptom / Docs"| HYB["Hybrid Search (Parallel)"]
    R -->|"Exact Symbol / Callers / Callees / AIDL"| CG["Code Graph (SQLite v7)"]

    HYB --> VEC["VectorDB (ChromaDB / Weaviate)"]
    HYB --> BM["BM25s Sidecar (Per-Shard)"]
    BM -->|"Multi-Shard RRF"| MERGE["Weighted RRF (merge_hybrid_rrf)"]
    VEC --> MERGE
    MERGE --> RR["2nd-Stage Reranker"]
    RR --> OUT["Top-N Ranked Chunks + Warnings"]

    CG --> OUT2["Definitions · Callers · Callees · AIDL · Markdown"]
```

### Sync & Post-Sync Pipeline
1. **Sync Engine (`web/ai/mcp/sync_engine.py`)** computes embeddings off-lock (`embeddings.py`) and writes batches to the active VectorDB backend (`ChromaVectorDB` or `WeaviateVectorDB`).
2. **BM25s Warmup (`bm25_index.py`)** runs asynchronously after sync (`warmup_bm25_snapshots_async`) to build per-shard lexical snapshots.
3. **Code Graph Sync (`code_graph_sync.py`)** runs automatically right after BM25s completes (`sync_code_graph_after_bm25`) and incrementally updates `code_graph.db` per shard.

---

## 2. On-Disk Storage Layout & Sharding

Every knowledge source is partitioned by `(project, aosp_version)` using `shard_key()` (`base.py`):

```text
<storage_dir>/                         # Default: ai_agent/data/ (configurable via ai_vectordb.json)
└── shards/
    ├── aosp_aaos__shared/             # Cross-version project docs/skills
    │   ├── chroma.sqlite3             # ChromaDB SQLite + HNSW segment folder(s)
    │   ├── bm25s/                     # BM25s lexical snapshot + meta.json
    │   └── code_graph.db              # Per-shard SQLite Code Graph (WAL mode, schema v7)
    ├── aosp_aaos__a15/                # AOSP 15 specific shard
    │   ├── chroma.sqlite3
    │   ├── bm25s/
    │   └── code_graph.db
    ├── work_experience__shared/       # Hand-entered lessons learned (protected from auto-quarantine)
    └── <shard>.corrupt-<timestamp>/   # Quarantined backup if HNSW corruption occurs (never queried)
```

> **Operational Note (VMware / Network Mounts):** ChromaDB's Rust HNSW segment writer uses `mmap` and SQLite WAL, which are prone to compaction corruption on VMware HGFS (`/mnt/hgfs/...`) or CIFS/NFS shares. For production VM setups, configure `chroma.storage_dir` on a native local Linux filesystem (e.g., `/home/<user>/.telua_vectordb`).

---

## 3. Module Map (`web/ai/db/`)

| File | Responsibility |
|---|---|
| `__init__.py` | Backend registry (`chroma`, `weaviate`), `get_vector_db()`, atomic config persistence (`ai_vectordb.json` via `_CFG_LOCK` + temp file + `os.replace`), embedding/reranker config validation & wipe guards. |
| `base.py` | Abstract `VectorDB` interface, `shard_key()`, `parse_shard_key()`, `clean_tag()`, `DEFAULT_COLLECTION_NAME`. |
| `utils.py` | Shared SQL batching (`VDB_SQL_BATCH_SIZE`), `iter_collection_documents()` paged reader, `resolve_search_params()`, `strip_chunk_header()`. |
| `embeddings.py` | Local ONNX (`all-MiniLM-L6-v2`, `bge-m3`), Ollama HTTP, and Gemini API embeddings; RAM-bounded ONNX worker pool with generation guard (`_BGE_POOL_GEN`) for cancel safety. |
| `bm25_index.py` | Per-shard `ShardBM25Index` (BM25s + pure-Python fallback), off-lock disk snapshot loading, async background rebuild on queries, `merge_bm25_shard_hits()` (cross-shard RRF), and `merge_hybrid_rrf()`. |
| `reranker.py` | Second-stage heuristic / cross-encoder reranking (`candidate_pool_size`, `rerank_hits`). |
| `chroma/health.py` | HNSW health check (`_inspect_shard_health`), corruption detection (`is_hnsw_corruption_error`), read-only SQLite count, retry, client teardown & reader-priority guard (`wait_for_active_queries`). |
| `chroma/warmup.py` | Dedicated BM25s warmup thread pool (`_get_bm25_pool`), per-source/post-sync warmup & Code Graph post-BM25 hook. |
| `chroma/query.py` | Parallel Hybrid Vector + BM25s query pipeline (`execute_chroma_query`), busy-part skip, cross-shard BM25 RRF & reranking. |
| `chroma/store.py` | Sharded `ChromaVectorDB` CRUD, off-lock embedding, safe HNSW `.corrupt-*` quarantine recovery, strict `delete_by_source()`, `status()` & backward-compatible re-exports. |
| `weaviate/store.py` | Multi-tenant `WeaviateVectorDB`: deterministic UUIDv5 batch upsert with HTTP 200 per-object `result.errors` inspection, GraphQL `errors` warning capture, tenant `status()` with `"key"`, strict `delete_by_source()`. |
| `code_graph.py` | Thin backward-compatible facade re-exporting the Code Graph public API. |
| `code_graph_common.py` | Shared extensions, skip dirs, keyword/type sets, sync lock/state, and `_cg_logger()`. |
| `code_graph_schema.py` | SQLite schema definition (`files`, `nodes`, `edges`, indexes) and `_SCHEMA_VERSION = 7` auto-migration. |
| `code_graph_scanner.py` | Text-only masker (`mask_source`) and single-pass declaration/brace scanner (`scan_declarations`) preserving exact line/offset spans (`start`, `stop`, `line`, `end_line`). |
| `code_graph_extract.py` | Python AST extractor + scanner-backed brace-language extractor (Java, Kotlin, AIDL, C/C++, JS/TS). |
| `code_graph_indexer.py` | Incremental file walker (`_iter_code_files`) and `index_directory_to_code_graph()` with `max_files` truncation protection. |
| `code_graph_query.py` | Shard resolver (`_resolve_shard_dbs`) and `query_code_graph()` (qualified lookup isolation, `file_hint` filtering, multi-hop callers/callees, inheritance/AIDL/type usage, per-shard error isolation). |
| `code_graph_render.py` | `format_code_graph_markdown()` including explicit shard failure warnings. |
| `code_graph_sync.py` | `get_code_graph_status()` and `sync_code_graph_after_bm25()`. |

---

## 4. Search, Ranking & Concurrency Design

### 4.1 Hybrid Search & Cross-Shard BM25 Fusion
1. **Off-lock Embeddings:** Both `upsert()` and `query()` compute embeddings **outside** the per-shard lock so heavy ONNX/API inference never blocks concurrent readers.
2. **Non-Blocking BM25s Queries:**
   - Disk snapshot loading (`_read_snapshot_from_disk_off_lock`) runs completely outside `self._lock`; `self._lock` is only acquired briefly to publish pointers if `_drop_generation` has not changed.
   - On the query path (`allow_async_rebuild=True`), if a live snapshot (or stale disk snapshot) is available while the shard is dirty, the query serves the snapshot **immediately** and launches `_rebuild_and_publish()` on a background thread (`telua-bm25-bg-*`).
3. **Scale-Invariant Multi-Shard BM25 Merge (`merge_bm25_shard_hits`):**
   - Raw BM25 IDF scores depend on each shard's corpus size and `avgdl` and cannot be compared across shards.
   - Multi-shard BM25 results are fused using per-shard **Reciprocal Rank Fusion** (`1 / (60 + rank)`) with a small per-shard normalized-score tie-breaker (`score / max_shard_score`).
4. **Hybrid Fusion & Reranking:** Vector hits and fused BM25 hits are merged via `merge_hybrid_rrf(alpha)` into a wider candidate pool, then optionally refined by `rerank_hits()`.

---

## 5. Code Graph Design (`Schema v7`)

- **Source-Scoped Multi-Source Shards:** `files`, `nodes`, and `edges` are keyed/scoped by `source_id` so multiple configured sources sharing one shard (e.g., `aosp_aaos__shared`) never wipe each other.
- **Scanner-Backed Extraction (`code_graph_scanner.py` + `code_graph_extract.py`):**
  - `mask_source()` blanks string literals, single/multi-line comments, C++ raw strings, JS templates, and C++ `#directives` without shifting offsets or line numbers (eliminating false calls inside logs/comments).
  - `scan_declarations()` joins multi-line signatures and tracks exact closing `end_line` for every class and method, allowing `code_graph_indexer.py` to attach every call inside overloaded Java/Kotlin/C++ methods to the **exact overload `node_id`**.
  - Calls are extracted from the raw masked slice `masked[decl.start:decl.stop]` so chained calls (`builder.setName()\n.setAge()\n.build()`), multi-line `if` conditions, Kotlin expression-body functions, and Python chains report the **exact line of each call** (and preserve receiver types across newline breaks like `mBuilder\n.commit()`).
  - Detects AIDL implementations on both `extends ICarAudio.Stub` (standard AOSP Java) and `implements ...Stub` (`AIDL_IMPL`), plus field dependencies (`USES_TYPE`).
- **Query Precision (`code_graph_query.py`):**
  - **Qualified lookup isolation:** Querying `A.init` matches only `A.init` (never `B.init` definitions, callers, or callees).
  - **`file_hint` filtering:** Scopes definitions, member roll-up, and generic-name caller resolution to matching file paths.
  - **Strict version filtering:** Explicit `aosp_version` queries fall back at most to `<project>__shared`, never silently mixing unrelated AOSP versions.
  - **Error visibility:** Per-shard SQLite errors are caught without aborting other shards and surfaced in both `warnings` and the rendered Markdown (`code_graph_render.py`).

---

## 6. Reliability & Data-Safety Guarantees

| Risk | Safeguard Implemented |
|---|---|
| **ChromaDB HNSW compaction corruption** (`Failed to apply logs to the hnsw segment writer`) | `ChromaVectorDB.upsert()` quarantines re-syncable shards by **renaming** to `<shard>.corrupt-<timestamp>` (never `rmtree`), preserves `code_graph.db`, recreates a clean shard, retries once, and `sync_engine.py` clears all hashes for that shard (including earlier batches in the same group). Manual/non-resyncable shards (`work_experience`) and `add()` are **never** auto-quarantined. |
| **Orphan chunks on source purge** | `delete_by_source()` (both ChromaDB and Weaviate) raises `RuntimeError` if any shard/tenant fails; `disk_and_purge.py` only purges hashes for sources whose DB delete succeeded and reports `failed_sources`. |
| **Weaviate silent HTTP 200 failures** | `WeaviateVectorDB.upsert()` inspects per-object `result.errors` / `status == "FAILED"`; `query()` records GraphQL `errors` into thread-local query warnings; `status()` exposes `"key"` for empty-shard cleanup. |
| **Concurrent config corruption** | `save_vector_db_config`, `save_embedding_config`, and `save_reranker_config` perform read-merge-write under `_CFG_LOCK` via temp file + `fsync` + `os.replace`. Changing `gemini_model_id` (even with the same dimensions) enforces a DB wipe confirmation. |
| **ONNX RAM bloat after Cancel** | `release_sync_bge_sessions()` increments `_BGE_POOL_GEN`; workers finishing mid-batch after cancel drop stale sessions instead of returning them to the cleared pool. |
| **`max_files` truncation wiping existing graph** | When `index_directory_to_code_graph` hits `max_files` (default `15,000`), it logs & returns `truncated=True` + `warning`, and only deletes unseen DB entries whose files no longer exist on disk. |

---

## 7. Verification & Unit Test Suites

Run all DB & Code Graph verification tests with:

```bash
python -m unittest \
  tests.test_chroma_auto_recover \
  tests.test_db_medium_fixes \
  tests.test_code_graph \
  tests.test_mcp_code_tools \
  tests.test_config_paths_sync -v
```

- `tests/test_chroma_auto_recover.py` — HNSW quarantine recovery, `code_graph.db` preservation, `work_experience`/`add()` protection, `delete_by_source` error propagation, `purge_removed_sources` hash safety, Weaviate HTTP 200 object/GraphQL/delete error detection.
- `tests/test_db_medium_fixes.py` — Atomic config save, ONNX pool generation guard, BM25 off-lock disk load & async background rebuild, cross-shard BM25 RRF fusion, Code Graph strict version filtering & `max_files` truncation safety.
- `tests/test_code_graph.py` — Python/Java/Kotlin/C++/AIDL extraction, `extends ICarAudio.Stub`, Java/Kotlin/C++ overloads & multi-line signatures, chained-call exact line numbers, qualified `A.init` isolation & `file_hint`, corrupt-shard Markdown warnings, workspace sync route, and real AAOS template accuracy.
