# Telua AI — Knowledge Base Training & RAG Tuning Guide

This guide documents how to curate clean knowledge sources, train the local VectorDB (**ChromaDB** / **Weaviate**), and directly tune retrieval parameters (**chunk size**, **top-K**, **similarity score threshold**, and **sharding**) for high-accuracy answers across AOSP and multi-project repositories.

---

## 1. Data Hygiene & Source Preparation (Highest Impact)

RAG accuracy depends primarily on input data quality ("garbage in, garbage out"):

1. **Index Only High-Signal Directories:**
   - Point knowledge sources to `src/`, `docs/`, `skills/`, or specific AOSP sub-modules (e.g., `packages/services/Car/service/src/com/android/car/audio`).
   - Avoid indexing entire build trees containing `out/`, `build/`, `prebuilts/`, generated code, or raw log dumps.
2. **Use Strict Project + Version Sharding:**
   - Assign every source an accurate **Project** and **Version** (`a12–a16` for AOSP, `v1–v5` or custom targets for other repositories).
   - Each `(project, version)` pair is stored in its own isolated shard (`ai_agent/data/shards/<project>__<version>/`), preventing cross-version API hallucination.
   - Always select the matching Project & Version in the AI Agent chat header when querying.
3. **Filter Internal Wiki Data (Confluence / Docupedia):**
   - Configure a CQL filter in **⚙ Config → 📦 MCP & Knowledge → 📚 Confluence** (e.g., `space in (AUDIO, IVI) AND type=page`) to exclude outdated drafts or unrelated spaces.
   - Keep **Cache TTL** at **7 days (`168h`)** so expired pages are automatically pruned and refreshed on sync.
4. **Structure Markdown Skills for Semantic Retrieval:**
   - Organize `.md` / `.rst` skill files with clear `##` section headings and explicit technical identifiers (class names, AIDL interfaces, HAL names, error codes, and concrete **Good vs. Bad** code snippets).

---

## 2. Direct RAG Tuning Parameters in Code

When testing on real project data, you can directly tune **chunk size**, **top-K**, and **similarity score thresholds** at the exact locations below:

### 2.1 Chunk Size (`web/ai/telua_mcp_skill.py` & `web/ai/code_structure_engine.py`)

| Parameter | File & Location | Current Default | Tuning Guidance |
|---|---|---|---|
| **AST Code Chunk Size** | `web/ai/telua_mcp_skill.py` (`build_records`, ~line 1218) | `max_chunk_chars=4000` | Decrease to `2000–2500` for sharper precision on small methods; increase to `5000–6000` if long methods/classes lose surrounding context. |
| **Fallback Line Chunk Step** | `web/ai/code_structure_engine.py` (`chunk_code_for_vector_db`, ~line 617) | `step = 100` lines | Decrease to `60–80` lines for dense config/header files; add overlap (e.g., 15–20 lines) if answers split across boundaries. |
| **Markdown / Skill Doc Cap** | `web/ai/telua_mcp_skill.py` (`build_records`, ~line 1249) | `full_doc[:15000]` | For very long `.md` / Confluence pages, split by `## ` headings (similar to the `AI.md` section-chunking block right above line 1240) so each heading becomes a focused ~2,000–4,000 char chunk. |
| **Default AST Engine Cap** | `web/ai/code_structure_engine.py` (~line 597) | `max_chunk_chars: int = 3500` | Default fallback cap when `chunk_code_for_vector_db` is called without an explicit `max_chunk_chars`. |

> **Note:** After changing chunking parameters, trigger a full re-index (or delete the relevant `config/overlay/ai_agent/mcp_skills_hashes_<backend>.json` cache and run **🔄 Sync to ChromaDB**) so existing files are re-chunked.

### 2.2 Top-K (`n_results`) (`web/ai/agent_tools.py`)

| Parameter | File & Location | Current Default | Tuning Guidance |
|---|---|---|---|
| **Default `n_results`** | `web/ai/agent_tools.py` (`_tool_search_knowledge`, ~line 794) | `default=4`, `max=10` | Increase default to `6–8` for broad architectural questions across large codebases; keep `3–4` to save tokens on focused lookups. |
| **Private-Filtered Over-Fetch** | `web/ai/agent_tools.py` (~line 795) | `min(n_results * 3, 25)` | Fetches extra candidates when Private RAG Shield is active so enough public results remain after filtering. |
| **Cross-Version Compare Cap** | `web/ai/agent_tools.py` (~line 802) | `per_ver = max(1, min(n_results, 5))` | Controls how many chunks per AOSP version are returned when comparing multiple versions (e.g., A14 vs. A16). |

### 2.3 Similarity / Score Threshold (`web/ai/agent_tools.py` & `web/ai/db/`)

By default, ChromaDB returns the top-K nearest chunks by cosine/L2 distance even if the best match is weak. To filter out low-relevance noise:

1. Inspect `rec.get("distance")` (ChromaDB: **lower is better**, typically `0.0` = identical, `< 0.45` = strong match, `> 0.75` = weak/noisy) or `rec.get("score")` (Weaviate hybrid score: **higher is better**).
2. Add a relevance threshold inside `_filter_rag_records()` in `web/ai/agent_tools.py` (or inside `web/ai/db/chroma/` / `web/ai/db/weaviate/`):
   ```python
   # Example: drop weak ChromaDB matches with distance > 0.75
   MAX_DISTANCE = 0.75
   if rec.get("distance") is not None and rec["distance"] > MAX_DISTANCE:
       continue
   ```
3. Tune `MAX_DISTANCE` empirically using your Golden Set (start at `0.75`, tighten to `0.60–0.65` if noisy, or relax to `0.85` if valid technical matches are being dropped).

---

## 3. VectorDB Backend Selection: ChromaDB vs. Weaviate

| Scenario | Recommended Backend | Why |
|---|---|---|
| Single workstation, offline, < 50k chunks | **🟣 ChromaDB** (default) | Zero external server, fast local SQLite shards (`ai_agent/data/shards/`), `all-MiniLM-L6-v2` ONNX embeddings (~5 ms/query). |
| Large multi-project codebase, exact symbol/macro + semantic queries | **🟢 Weaviate** | Supports **Hybrid Search (BM25 keyword + Vector semantic)** and native multi-tenancy — significantly improves recall for exact C++/Java class names, macros, and error codes. |

Switch backends in **⚙ Config → 🗄️ VectorDB** (Weaviate requires a passing live **🔌 Verify Connection** check before switching).

---

## 4. Continuous Training Workflow (`save_training_knowledge` & Golden Set)

### 4.1 Persist Verified Knowledge via Chat (`save_training_knowledge`)
`save_training_knowledge` is a built-in **AI Agent tool** (not a CLI command) in `web/ai/agent_tools.py`. Whenever you solve a tricky bug, verify a build workaround, or finalize a team rule, simply tell the AI in chat:
> *"Save this root cause and fix to VectorDB under topic `audio_hal` so you remember it next time."*

The agent persists the note directly into the active `(project, version)` shard for immediate future recall via `search_knowledge`.

### 4.2 2–3 Week Real-World Calibration Loop
1. **Build a 10-Question Golden Set:** Pick 10 real engineering questions from your project where you already know the exact right answer (file, method, or Confluence spec).
2. **Test After Every Major Sync:**
   - **Missing answer:** Check **📑 Indexed Skills** in **MCP & Knowledge → Sources & Sync** to verify the source file was indexed and not skipped.
   - **Wrong version / noisy answer:** Verify the source's `Project` + `Version` tags, tighten CQL filters, or enable a `MAX_DISTANCE` score threshold.
   - **Truncated code context:** Adjust `max_chunk_chars` in `web/ai/telua_mcp_skill.py` or increase **Max Tool Turns** in **🛡 Token Shield**.
3. **Refresh Stale Wiki Data:** Rely on Confluence's **7-day auto-prune TTL** (or click **🗑 Clear Cache** → **⬇ Sync Cache** → **🔄 Sync to ChromaDB**) whenever major design docs change.
