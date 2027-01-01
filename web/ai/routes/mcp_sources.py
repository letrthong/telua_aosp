"""MCP config, knowledge sources CRUD/folders/git-sync, GitHub token, Chroma status, and VectorDB config routes extracted from telua_web_ai.py."""

from datetime import datetime
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import Response, jsonify, request, send_file, stream_with_context

from ..telua_web_ai import ai_bp


def _web_ai_facade():
    """Late import of telua_web_ai so unittest mock.patch on telua_web_ai always applies."""
    from .. import telua_web_ai as tw
    return tw


@ai_bp.get("/api/ai/chroma/status")
def api_ai_chroma_status():
    """Return aggregated status across all sharded VectorDB databases."""
    _tw = _web_ai_facade()
    CHROMA_COLLECTION_NAME = _tw.CHROMA_COLLECTION_NAME
    try:
        from ..db import get_vector_db
        vdb = get_vector_db()
        return jsonify(vdb.status(collection_name=CHROMA_COLLECTION_NAME))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@ai_bp.get("/api/ai/mcp/config")
def api_ai_mcp_config_get():
    """Return MCP skill configuration and local status.

    Pass `?lite=1` during initial page bootstrap to skip recursive directory scanning
    (`scan_skills`), returning config/projects/versions/sources in <5ms even over HGFS.
    """
    from ..telua_mcp_skill import (
        get_mcp_skill_config, scan_skills, get_all_configured_sources,
        serialize_mcp_source, get_vectordb_disk_usage, get_cached_skill_counts_by_source,
        DEFAULT_AOSP_VERSIONS, DEFAULT_PROJECTS, SKILL_VALID_EXTS, SKILL_CODE_EXTS, SKILL_IGNORE_DIRS,
    )
    cfg = get_mcp_skill_config()
    lite = str(request.args.get("lite") or "").strip().lower() in ("1", "true", "yes")
    skills = [] if lite else scan_skills(with_meta=False)  # cached listing; no file reads
    categories = sorted(set(s["category"] for s in skills)) if skills else []
    sources = get_all_configured_sources()
    if lite:
        by_src = get_cached_skill_counts_by_source()
        skills_count = sum(by_src.values()) or int(cfg.get("indexed_count") or 0)
    else:
        by_src = {}
        for s in skills:
            by_src[s["source_id"]] = by_src.get(s["source_id"], 0) + 1
        skills_count = len(skills)
    db_usage = get_vectordb_disk_usage(refresh=False, allow_scan=not lite)
    return jsonify({
        "ok": True,
        "config": cfg,
        "skills_count": skills_count,
        "categories": categories,
        "aosp_versions": cfg.get("aosp_versions") or [dict(v) for v in DEFAULT_AOSP_VERSIONS],
        "projects": cfg.get("projects") or [dict(p) for p in DEFAULT_PROJECTS],
        "supported_exts": sorted(SKILL_VALID_EXTS),
        "code_exts": sorted(SKILL_CODE_EXTS & SKILL_VALID_EXTS),
        "ignored_dirs": sorted(SKILL_IGNORE_DIRS),
        "db_usage": db_usage,
        "sources": [serialize_mcp_source(s, by_src, disk_usage=db_usage) for s in sources],
    })


@ai_bp.post("/api/ai/mcp/config")
def api_ai_mcp_config_post():
    """Save updated MCP skill configuration."""
    from ..telua_mcp_skill import save_mcp_skill_config, invalidate_skill_scan_cache
    data = request.get_json(silent=True) or {}
    updated = save_mcp_skill_config(data)
    invalidate_skill_scan_cache()
    return jsonify({"ok": True, "config": updated})


@ai_bp.get("/api/ai/mcp/sources")
def api_ai_mcp_sources_list():
    """List all configured Knowledge Sources directly from backend storage."""
    from ..telua_mcp_skill import (
        get_all_configured_sources, scan_skills, serialize_mcp_source,
        get_vectordb_disk_usage, get_cached_skill_counts_by_source,
    )
    lite = str(request.args.get("lite") or "").strip().lower() in ("1", "true", "yes")
    refresh_usage = str(request.args.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    if lite:
        by_src = get_cached_skill_counts_by_source()
    else:
        skills = scan_skills(with_meta=False)
        by_src = {}
        for s in skills:
            by_src[s["source_id"]] = by_src.get(s["source_id"], 0) + 1
    db_usage = get_vectordb_disk_usage(refresh=refresh_usage, allow_scan=(refresh_usage or not lite))
    sources = [serialize_mcp_source(s, by_src, disk_usage=db_usage) for s in get_all_configured_sources()]
    return jsonify({"ok": True, "sources": sources, "count": len(sources), "db_usage": db_usage})


@ai_bp.post("/api/ai/mcp/sources")
def api_ai_mcp_sources_add():
    """Add a single Configured Knowledge Source on the backend."""
    from ..telua_mcp_skill import add_mcp_source
    data = request.get_json(silent=True) or {}
    created, sources, err = add_mcp_source(data)
    if err or not created:
        return jsonify({"ok": False, "error": err or "Failed to add source."}), 400
    return jsonify({"ok": True, "source": created, "sources": sources})


@ai_bp.route("/api/ai/mcp/sources/<source_id>", methods=["PUT", "PATCH"])
def api_ai_mcp_sources_update(source_id: str):
    """Edit / update a single Configured Knowledge Source by ID on the backend."""
    from ..telua_mcp_skill import update_mcp_source
    data = request.get_json(silent=True) or {}
    updated, sources, err = update_mcp_source(source_id, data)
    if err or not updated:
        status = 404 if "not found" in str(err).lower() else 400
        return jsonify({"ok": False, "error": err or "Failed to update source."}), status
    return jsonify({"ok": True, "source": updated, "sources": sources})


@ai_bp.delete("/api/ai/mcp/sources/<source_id>")
def api_ai_mcp_sources_delete(source_id: str):
    """Delete a single Configured Knowledge Source by ID on the backend (and clean VectorDB chunks)."""
    from ..telua_mcp_skill import delete_mcp_source
    removed, sources, err = delete_mcp_source(source_id)
    if err or not removed:
        status = 404 if "not found" in str(err).lower() else 400
        return jsonify({"ok": False, "error": err or "Failed to delete source."}), status
    return jsonify({"ok": True, "deleted": removed, "sources": sources})


@ai_bp.post("/api/ai/mcp/sources/prune-db")
def api_ai_mcp_sources_prune_db():
    """Delete renamed or unused VectorDB & BM25s shard folders that no longer match any configured source."""
    from ..telua_mcp_skill import drain_sync_on_shutdown, prune_unused_vectordb_shards

    drain = drain_sync_on_shutdown(timeout_s=5.0)
    if drain.get("was_running") and not drain.get("drained"):
        return jsonify({"ok": False, "error": "A VectorDB sync is currently running. Cancel it first and retry."}), 409

    res = prune_unused_vectordb_shards()
    dropped = res.get("dropped_shards", [])
    purged = res.get("purged_hashes", 0)
    msg = (
        f"Removed {len(dropped)} unused shard(s) ({', '.join(dropped)}) and {purged} orphan hash entry(ies)."
        if dropped or purged
        else "All VectorDB & BM25s shards are already in sync with configured sources (nothing unused)."
    )
    return jsonify({"ok": True, "message": msg, **res})


@ai_bp.post("/api/ai/mcp/sources/<source_key>/reindex")
def api_ai_mcp_sources_reindex(source_key: str):
    """Purge & regenerate VectorDB shards for ONE configured Knowledge Source."""
    from ..telua_mcp_skill import reindex_mcp_source
    res, code = reindex_mcp_source(source_key)
    return jsonify(res), code


@ai_bp.get("/api/ai/mcp/sources/<source_key>/folders")
def api_ai_mcp_sources_folders(source_key: str):
    """List balanced subfolders of a configured Knowledge Source for the GUI Folders drawer."""
    from ..telua_mcp_skill import list_source_subfolders
    raw_t = request.args.get("target_mb")
    target_mb = int(raw_t) if (raw_t is not None and str(raw_t).lstrip("-").isdigit()) else None
    res, code = list_source_subfolders(source_key, target_mb=target_mb)
    return jsonify(res), code


@ai_bp.post("/api/ai/mcp/sources/scan-subfolders")
def api_ai_mcp_sources_scan_subfolders():
    """Scan a large local folder (e.g. 100-200 GB AOSP tree) into recommended subfolder candidates."""
    from ..telua_mcp_skill import discover_aosp_subfolders, get_mcp_skill_config
    data = request.get_json(silent=True) or {}
    default_mb = int(get_mcp_skill_config().get("sync_auto_split_mb", 30) or 0)
    raw_mb = data.get("max_size_mb")
    eff_mb = default_mb if raw_mb is None else int(raw_mb)
    res, err = discover_aosp_subfolders(
        root_path=str(data.get("root_path") or ""),
        base_project=str(data.get("project") or "aosp_aaos"),
        base_version=str(data.get("aosp_version") or ""),
        max_size_mb=eff_mb,
        max_depth=int(data.get("max_depth") or 3),
    )
    if err or not res:
        return jsonify({"ok": False, "error": err or "Failed to scan subfolders."}), 400
    return jsonify({"ok": True, **res})


@ai_bp.post("/api/ai/mcp/sources/bulk-add")
def api_ai_mcp_sources_bulk_add():
    """Add multiple subfolder Knowledge Sources at once (skipping duplicates) on the backend."""
    _tw = _web_ai_facade()
    lite = _tw.lite
    from ..telua_mcp_skill import add_mcp_source, get_all_configured_sources, serialize_mcp_source, get_vectordb_disk_usage
    data = request.get_json(silent=True) or {}
    items = data.get("sources")
    if not isinstance(items, list) or not items:
        return jsonify({"ok": False, "error": "Provide a non-empty 'sources' list."}), 400

    added = []
    skipped = []
    for item in items:
        if not isinstance(item, dict):
            continue
        created, _all, err = add_mcp_source(item)
        if created and not err:
            added.append(created)
        else:
            skipped.append({"name": item.get("name") or item.get("local_path"), "reason": err or "skipped"})

    db_usage = get_vectordb_disk_usage(refresh=False, allow_scan=not lite)
    sources = [serialize_mcp_source(s, disk_usage=db_usage) for s in get_all_configured_sources()]
    return jsonify({
        "ok": True,
        "added_count": len(added),
        "skipped_count": len(skipped),
        "added": added,
        "skipped": skipped,
        "sources": sources,
        "db_usage": db_usage,
    })


@ai_bp.get("/api/ai/mcp/github-token")
def api_ai_mcp_github_token_get():
    """Get GitHub PAT status (masked) for private repository cloning/pulling."""
    from ..telua_mcp_skill import get_github_token_public_status
    return jsonify({"ok": True, "github": get_github_token_public_status()})


@ai_bp.post("/api/ai/mcp/github-token")
def api_ai_mcp_github_token_post():
    """Save or clear GitHub PAT in git-ignored config/overlay/github_token.json."""
    from ..telua_mcp_skill import save_github_token
    data = request.get_json(silent=True) or {}
    clear = bool(data.get("clear", False))
    token = str(data.get("token") or "").strip()
    try:
        st = save_github_token(token=token, clear=clear)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to save GitHub token: {exc}"}), 500
    return jsonify({"ok": True, "github": st})


@ai_bp.post("/api/ai/mcp/github-token/test")
def api_ai_mcp_github_token_test():
    """Verify GitHub PAT against https://api.github.com/user."""
    from ..telua_mcp_skill import test_github_token
    data = request.get_json(silent=True) or {}
    token = str(data.get("token") or "").strip() or None
    ok, info = test_github_token(token=token)
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.post("/api/ai/mcp/source/git-sync")
def api_ai_mcp_source_git_sync():
    """Clone or pull a Knowledge source Git repo (supports Public & Private GitHub repos)."""
    from ..telua_mcp_skill import sync_git_source, get_all_configured_sources
    data = request.get_json(silent=True) or {}
    ok, msg, meta = sync_git_source(
        source_id=str(data.get("source_id") or "").strip(),
        repo_url=str(data.get("repo_url") or "").strip(),
        local_path=str(data.get("local_path") or "").strip(),
        branch=str(data.get("branch") or "").strip(),
    )
    if not ok:
        return jsonify({"ok": False, "error": msg, "meta": meta}), 400
    return jsonify({"ok": True, "message": msg, "meta": meta, "sources": get_all_configured_sources()})


@ai_bp.get("/api/ai/vectordb")
def api_ai_vectordb_get():
    """Get active VectorDB backend config (chroma default, weaviate optional)."""
    from ..db import get_vector_db_public_config
    return jsonify({"ok": True, "vectordb": get_vector_db_public_config()})


@ai_bp.post("/api/ai/vectordb/test")
def api_ai_vectordb_test():
    """Verify connection to ChromaDB or Weaviate without switching backend."""
    from ..db import test_vector_db_connection
    data = request.get_json(silent=True) or {}
    backend = str(data.get("backend") or "weaviate").strip().lower()
    url = str(data.get("url") or "").strip() or None
    api_key = str(data.get("api_key") or "").strip() or None
    storage_dir = data.get("storage_dir") if "storage_dir" in data else None
    ok, info = test_vector_db_connection(
        backend=backend,
        url=url,
        api_key=api_key,
        storage_dir=storage_dir,
    )
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.post("/api/ai/vectordb")
def api_ai_vectordb_post():
    """Save and switch active VectorDB backend (enforces Weaviate connection check before switching)."""
    from ..db import save_vector_db_config
    data = request.get_json(silent=True) or {}
    ok, pub_cfg, msg = save_vector_db_config(data, verify_weaviate=True)
    if not ok:
        return jsonify({"ok": False, "error": msg, "vectordb": pub_cfg}), 400
    return jsonify({"ok": True, "message": msg, "vectordb": pub_cfg})


@ai_bp.post("/api/ai/vectordb/embedding/test")
def api_ai_vectordb_embedding_test():
    """Test active or candidate embedding model (all-MiniLM-L6-v2, bge-m3, or gemini-embedding-2)."""
    from ..db import get_vector_db_config
    from ..db.embeddings import test_embedding_model
    data = request.get_json(silent=True) or {}
    saved_emb = get_vector_db_config().get("embedding") or {}
    g_key = str(data.get("gemini_api_key") or "").strip() or str(saved_emb.get("gemini_api_key") or "").strip()
    ok, info = test_embedding_model(
        model=str(data.get("model") or "all-MiniLM-L6-v2").strip(),
        bge_runtime=str(data.get("bge_runtime") or "local_onnx").strip(),
        ollama_url=str(data.get("ollama_url") or "http://localhost:11434").strip(),
        gemini_api_key=g_key,
        gemini_model_id=str(data.get("gemini_model_id") or saved_emb.get("gemini_model_id") or "gemini-embedding-2").strip(),
        gemini_dims=int(data.get("gemini_dims") or saved_emb.get("gemini_dims") or 1536),
    )
    if not ok:
        return jsonify({"ok": False, "error": info}), 400
    return jsonify({"ok": True, "message": info})


@ai_bp.post("/api/ai/vectordb/embedding")
def api_ai_vectordb_embedding_post():
    """Save embedding model config; wipes existing VectorDB shards when switching models (requires confirm_wipe)."""
    from ..db import save_embedding_model_config
    data = request.get_json(silent=True) or {}
    confirm_wipe = bool(data.get("confirm_wipe", False))
    ok, pub_cfg, msg, needs_confirm = save_embedding_model_config(data, confirm_wipe=confirm_wipe)
    if not ok:
        status = 409 if needs_confirm else 400
        return jsonify({"ok": False, "error": msg, "needs_confirm": needs_confirm, "vectordb": pub_cfg}), status
    return jsonify({"ok": True, "message": msg, "vectordb": pub_cfg})


@ai_bp.post("/api/ai/vectordb/reranker")
def api_ai_vectordb_reranker_post():
    """Save second-stage Reranker configuration (disabled by default; no DB wipe required)."""
    from ..db import save_reranker_config
    data = request.get_json(silent=True) or {}
    ok, pub_cfg, msg = save_reranker_config(data)
    if not ok:
        return jsonify({"ok": False, "error": msg, "vectordb": pub_cfg}), 400
    return jsonify({"ok": True, "message": msg, "vectordb": pub_cfg})


@ai_bp.post("/api/ai/vectordb/code-graph-parser")
def api_ai_vectordb_code_graph_parser_post():
    """Save Code Graph parser engine ('ast' or 'tree_sitter') without wiping VectorDB."""
    from ..db import save_code_graph_parser_config
    data = request.get_json(silent=True) or {}
    ok, pub_cfg, msg = save_code_graph_parser_config(str(data.get("parser") or "ast"))
    if not ok:
        return jsonify({"ok": False, "error": msg, "vectordb": pub_cfg}), 400
    return jsonify({"ok": True, "message": msg, "vectordb": pub_cfg})


@ai_bp.post("/api/ai/vectordb/reranker/test")
def api_ai_vectordb_reranker_test():
    """Run an A/B comparison (Pure RRF vs RRF+Rerank) on the live VectorDB for a sample query."""
    from ..db import get_vector_db, get_vector_db_config
    from ..db.reranker import MAX_POOL, override_rerank_mode, rerank_hits

    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()
    if not query:
        return jsonify({"ok": False, "error": "Please enter a test query."}), 400

    n_results = max(1, min(int(data.get("n_results") or 5), 15))
    rr_cfg = get_vector_db_config().get("reranker") or {}
    mode = str(data.get("mode") or rr_cfg.get("mode") or "heuristic").strip().lower()
    if mode not in ("heuristic", "cross_encoder"):
        mode = "heuristic"
    try:
        pool_mult = max(1, min(int(data.get("pool_multiplier") or rr_cfg.get("pool_multiplier") or 3), 10))
    except (TypeError, ValueError):
        pool_mult = 3
    pool_n = min(MAX_POOL, max(n_results, n_results * pool_mult))

    t0 = time.monotonic()
    try:
        vdb = get_vector_db()
        with override_rerank_mode("off"):
            pool_hits, shards = vdb.query(
                query_text=query,
                n_results=pool_n,
                search_mode="hybrid",
                collection_name="telua_knowledge",
            )
    except Exception as exc:
        return jsonify({"ok": False, "error": f"VectorDB query failed: {exc}"}), 500
    t_query_ms = round((time.monotonic() - t0) * 1000.0, 1)

    baseline = list(pool_hits[:n_results])
    t1 = time.monotonic()
    reranked = rerank_hits(query, [dict(h) for h in pool_hits], n_results, mode=mode)
    t_rerank_ms = round((time.monotonic() - t1) * 1000.0, 2)

    pool_rank_by_key = {}
    for idx, h in enumerate(pool_hits, 1):
        k = (str(h.get("shard") or ""), str(h.get("id") or ""))
        pool_rank_by_key.setdefault(k, idx)

    def _fmt(h: dict, rank: int, include_delta: bool = False) -> dict:
        m = h.get("meta") or {}
        k = (str(h.get("shard") or ""), str(h.get("id") or ""))
        prev_r = pool_rank_by_key.get(k, 0)
        item = {
            "rank": rank,
            "id": str(h.get("id") or ""),
            "shard": str(h.get("shard") or ""),
            "rel_path": str(m.get("rel_path") or m.get("source") or ""),
            "symbol_name": str(m.get("symbol_name") or ""),
            "chunk_type": str(m.get("chunk_type") or ""),
            "rrf_score": float(h.get("rrf_score") or 0.0),
            "rerank_score": float(h.get("rerank_score") or 0.0),
            "reranker": str(h.get("reranker") or ""),
        }
        if include_delta:
            item["prev_rank"] = prev_r
            item["rank_delta"] = (prev_r - rank) if prev_r else 0
        return item

    base_out = [_fmt(h, i) for i, h in enumerate(baseline, 1)]
    rr_out = [_fmt(h, i, include_delta=True) for i, h in enumerate(reranked, 1)]
    changed = sum(1 for a, b in zip(base_out, rr_out) if a["id"] != b["id"])
    effective_used = rr_out[0]["reranker"] if rr_out else mode

    return jsonify({
        "ok": True,
        "query": query,
        "requested_mode": mode,
        "used_mode": effective_used,
        "n_results": n_results,
        "pool_size": len(pool_hits),
        "shards_queried": shards,
        "query_ms": t_query_ms,
        "rerank_ms": t_rerank_ms,
        "changed_positions": changed,
        "baseline": base_out,
        "reranked": rr_out,
    })


@ai_bp.post("/api/ai/vectordb/wipe")
def api_ai_vectordb_wipe():
    """Permanently delete all local VectorDB shards, BM25 sidecars, and incremental sync hash caches.

    Requires explicit `confirm: true`. Gracefully drains any running sync before wiping.
    """
    from ..db import wipe_vector_db_data
    from ..telua_mcp_skill import drain_sync_on_shutdown, invalidate_skill_scan_cache, get_vectordb_disk_usage

    data = request.get_json(silent=True) or {}
    if not bool(data.get("confirm", False)):
        return jsonify({"ok": False, "error": "Explicit confirmation ('confirm': true) is required to delete all VectorDB data."}), 400

    drain = drain_sync_on_shutdown(timeout_s=5.0)
    if drain.get("was_running") and not drain.get("drained"):
        return jsonify({"ok": False, "error": "A VectorDB sync is still running and could not be stopped in time. Cancel it first and retry."}), 409

    res = wipe_vector_db_data()
    invalidate_skill_scan_cache()
    try:
        get_vectordb_disk_usage(refresh=True)
    except Exception:
        pass
    n_shards = res.get("deleted_shards", 0)
    n_hashes = res.get("deleted_hashes", 0)
    return jsonify({
        "ok": True,
        "deleted_shards": n_shards,
        "deleted_hashes": n_hashes,
        "message": f"Deleted {n_shards} VectorDB shard(s) and {n_hashes} hash cache file(s). Run Sync to re-index.",
    })


@ai_bp.route("/api/ai/code-graph/query", methods=["GET", "POST"])
def api_ai_code_graph_query():
    """Query pre-built SQLite Code Graph (used by Visual Code Graph panel and AI tools)."""
    from ..db.code_graph import query_code_graph
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
    else:
        data = request.args
    symbol = str(data.get("symbol") or "").strip()
    if not symbol:
        return jsonify({"ok": False, "error": "symbol is required."}), 400
    direction = str(data.get("direction") or "both").strip().lower()
    try:
        depth = max(1, min(3, int(data.get("depth") or 2)))
    except (TypeError, ValueError):
        depth = 2
    project = str(data.get("project") or "").strip()
    aosp_version = str(data.get("aosp_version") or "").strip()
    file_hint = str(data.get("file_hint") or "").strip()
    res = query_code_graph(
        symbol,
        direction=direction,
        depth=depth,
        project=project,
        aosp_version=aosp_version,
        file_hint=file_hint,
    )
    return jsonify(res), (200 if res.get("ok") else 400)


@ai_bp.get("/api/ai/code-graph/status")
def api_ai_code_graph_status():
    """Return Code Graph shard statistics (files, nodes, edges)."""
    from ..db.code_graph import get_code_graph_status
    return jsonify(get_code_graph_status())


@ai_bp.post("/api/ai/code-graph/sync")
def api_ai_code_graph_sync():
    """Trigger incremental Code Graph sync (for configured sources or a Visual Code workspace root)."""
    from pathlib import Path
    from ..db import get_vector_db
    from ..db.code_graph import index_directory_to_code_graph, sync_code_graph_after_bm25

    data = request.get_json(silent=True) or {}
    root_dir = str(data.get("root_dir") or "").strip()
    if root_dir:
        p = Path(root_dir)
        if not p.is_dir():
            # Resolve Visual Code root IDs (e.g. 'toolkit', 'project', 'aosp_root')
            try:
                try:
                    from ...telua_web_code import _resolve_safe_path
                except ImportError:
                    from telua_web_code import _resolve_safe_path
                resolved_base, _, _ = _resolve_safe_path(root_dir, "")
                if resolved_base and resolved_base.is_dir():
                    p = resolved_base
            except Exception:
                pass
        if not p.is_dir():
            return jsonify({"ok": False, "error": f"Directory not found: {root_dir}"}), 400
        vdb = get_vector_db()
        base_dir = Path(getattr(vdb, "base_dir", Path("ai_agent/vectordb")))
        from ..db import shard_key as _shard_key

        # Map `p` to its configured MCP source shard if it matches or is a subfolder of one;
        # otherwise index into a queryable workspace shard (NOT `ws__*`, which queries skip).
        shard_name = ""
        matched_sid = ""
        index_root = p
        scan_sub = None
        try:
            from ..telua_mcp_skill import get_all_configured_sources
            p_res = p.resolve()
            for s in get_all_configured_sources():
                sdir = str(s.get("dir") or "").strip()
                if not sdir:
                    continue
                sp = Path(sdir).resolve()
                if p_res == sp or sp in p_res.parents:
                    shard_name = _shard_key(s.get("project"), s.get("aosp_version"))
                    matched_sid = str(s.get("id") or s.get("uuid") or "")
                    index_root = sp
                    scan_sub = p_res if p_res != sp else None
                    break
        except Exception:
            pass
        if not shard_name:
            proj = str(data.get("project") or "workspace").strip()
            ver = str(data.get("aosp_version") or p.name.lower()).strip()
            shard_name = _shard_key(proj, ver)

        db_path = base_dir / "shards" / shard_name / "code_graph.db"
        res = index_directory_to_code_graph(
            index_root, db_path, source_id=matched_sid, scan_dir=scan_sub, lock_timeout_s=5.0
        )
        # If a schema version bump recreated the shard DB, backfill sibling configured
        # sources in the same shard and record any errors instead of discarding them.
        if res.get("ok") and res.get("schema_migrated"):
            from ..db.code_graph_common import _cg_logger
            backfill_errs = []
            try:
                from ..telua_mcp_skill import get_all_configured_sources
                for s in get_all_configured_sources():
                    if not s.get("enabled", True):
                        continue
                    sdir = str(s.get("dir") or "").strip()
                    sid_other = str(s.get("id") or s.get("uuid") or "")
                    if not sdir or sid_other == matched_sid:
                        continue
                    if _shard_key(s.get("project"), s.get("aosp_version")) == shard_name and Path(sdir).is_dir():
                        bres = index_directory_to_code_graph(
                            Path(sdir), db_path, source_id=sid_other, lock_timeout_s=5.0
                        )
                        if not bres.get("ok"):
                            backfill_errs.append(f"{sid_other}: {bres.get('error')}")
            except Exception as exc:
                _cg_logger().warning("[Telua CodeGraph] sibling backfill error: %s", exc)
                backfill_errs.append(str(exc))
            if backfill_errs:
                res["backfill_errors"] = backfill_errs
        res["shard"] = shard_name
        status_code = 200 if res.get("ok") else (409 if res.get("busy") else 400)
        return jsonify(res), status_code

    res = sync_code_graph_after_bm25(vdb=get_vector_db())
    # Partial success (some shards succeeded, some failed) still returns 200 with ok=False/failed=N
    # so the UI displays the per-shard summary cleanly instead of a generic HTTP 400 error.
    has_any_ok = any(r.get("ok") for r in (res.get("shards") or []))
    status_code = 200 if (res.get("ok") or has_any_ok) else 400
    return jsonify(res), status_code


