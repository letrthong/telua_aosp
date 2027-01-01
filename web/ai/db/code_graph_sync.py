"""Status reporting and post-BM25 incremental sync orchestration for Code Graph."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .code_graph_common import _GRAPH_SYNC_LOCK, _GRAPH_SYNC_STATE, _cg_logger
from .code_graph_indexer import index_directory_to_code_graph
from .code_graph_query import _resolve_shard_dbs


def get_code_graph_status(base_dir: Optional[Path] = None) -> Dict[str, Any]:
    shards = []
    tot_f = tot_n = tot_e = tot_b = 0
    for key, dbp in _resolve_shard_dbs(base_dir=base_dir):
        conn = sqlite3.connect(str(dbp), timeout=5.0)
        try:
            f_cnt = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            n_cnt = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            e_cnt = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        except Exception as exc:
            _cg_logger().error("[Telua CodeGraph] STATUS_ERROR db=%s err=%s", dbp, exc, exc_info=True)
            f_cnt = n_cnt = e_cnt = 0
        finally:
            conn.close()
        sz = dbp.stat().st_size if dbp.is_file() else 0
        shards.append({"shard": key, "files": f_cnt, "nodes": n_cnt, "edges": e_cnt, "size_bytes": sz})
        tot_f += f_cnt
        tot_n += n_cnt
        tot_e += e_cnt
        tot_b += sz
    with _GRAPH_SYNC_LOCK:
        running = bool(_GRAPH_SYNC_STATE.get("running"))
        last_run = _GRAPH_SYNC_STATE.get("last_run", "")
    return {
        "ok": True,
        "running": running,
        "last_run": last_run,
        "shards": shards,
        "total_files": tot_f,
        "total_nodes": tot_n,
        "total_edges": tot_e,
        "total_size_bytes": tot_b,
    }


def sync_code_graph_after_bm25(
    vdb: Any = None,
    *,
    shard_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Incrementally sync `code_graph.db` for enabled MCP sources matching `shard_keys`.

    Designed to run right after BM25s post-sync warmup completes. Never raises.
    """
    with _GRAPH_SYNC_LOCK:
        if _GRAPH_SYNC_STATE.get("running"):
            return {"ok": True, "skipped": True, "reason": "already_running"}
        _GRAPH_SYNC_STATE["running"] = True

    def _emit_ui(msg: str) -> None:
        print(msg, flush=True)
        try:
            emit_fn = getattr(vdb, "_emit_bm25_ui_event", None)
            if callable(emit_fn):
                emit_fn(msg, running=None)
        except Exception:
            pass

    try:
        from ..ai_log import get_logger as _get_ai_logger
        _cg_log = _get_ai_logger("code_graph")
    except Exception:
        _cg_log = None

    results: List[Dict[str, Any]] = []
    try:
        from . import get_vector_db, shard_key as _shard_key
        from ..telua_mcp_skill import get_all_configured_sources
        sources = [s for s in get_all_configured_sources() if s.get("enabled", True) and s.get("dir")]
        base_dir = Path(getattr(vdb, "base_dir", Path("ai_agent/vectordb"))) if vdb is not None else None
        if base_dir is None:
            base_dir = Path(getattr(get_vector_db(), "base_dir", Path("ai_agent/vectordb")))

        key_filter = {str(k).strip() for k in (shard_keys or []) if str(k).strip()}
        tag = ",".join(sorted(key_filter)[:3]) if key_filter else "all shards"
        _emit_ui(f"🕸️ Code Graph syncing ({tag})…")
        if _cg_log is not None:
            _cg_log.info("[Telua CodeGraph] START (%s)", tag)

        for s in sources:
            sdir = Path(str(s.get("dir") or ""))
            if not sdir.is_dir():
                continue
            sk = _shard_key(s.get("project"), s.get("aosp_version"))
            if key_filter and sk not in key_filter:
                continue
            db_path = base_dir / "shards" / sk / "code_graph.db"
            sid = str(s.get("id") or s.get("uuid") or "")
            res = index_directory_to_code_graph(sdir, db_path, source_id=sid)
            res["shard"] = sk
            res["source_id"] = sid
            results.append(res)
            if _cg_log is not None:
                _cg_log.info(
                    "[Telua CodeGraph] shard=%s src=%s indexed=%s skipped=%s deleted=%s nodes=%s edges=%s (%sms)",
                    sk, res["source_id"], res.get("indexed"), res.get("skipped"),
                    res.get("deleted"), res.get("nodes"), res.get("edges"), res.get("elapsed_ms"),
                )

        tot_idx = sum(int(r.get("indexed") or 0) for r in results)
        tot_del = sum(int(r.get("deleted") or 0) for r in results)
        tot_n = sum(int(r.get("nodes") or 0) for r in results)
        tot_e = sum(int(r.get("edges") or 0) for r in results)
        tot_ms = sum(int(r.get("elapsed_ms") or 0) for r in results)
        if tot_idx > 0 or tot_del > 0:
            try:
                from ..agent_tools import invalidate_search_knowledge_cache
                invalidate_search_knowledge_cache()
            except Exception:
                pass
        _emit_ui(
            f"✅ Code Graph ({tag}) done: {len(results)} source(s), {tot_idx} updated · {tot_n} nodes · {tot_e} edges ({tot_ms / 1000.0:.1f}s)"
        )

        with _GRAPH_SYNC_LOCK:
            _GRAPH_SYNC_STATE["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _GRAPH_SYNC_STATE["last_summary"] = {"shards": len(results)}
        return {"ok": True, "shards": results}
    except Exception as exc:
        if _cg_log is not None:
            _cg_log.error("[Telua CodeGraph] ERROR %s: %s", type(exc).__name__, exc, exc_info=True)
        _emit_ui(f"❌ Code Graph error: {type(exc).__name__}: {str(exc)[:140]}")
        return {"ok": False, "error": str(exc), "shards": results}
    finally:
        with _GRAPH_SYNC_LOCK:
            _GRAPH_SYNC_STATE["running"] = False
