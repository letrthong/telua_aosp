"""BM25s warmup thread pool and post-sync Code Graph coordinator for ChromaVectorDB."""

from __future__ import annotations

import atexit
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..base import DEFAULT_COLLECTION_NAME
from .health import _log

_BM25_POOL_LOCK = threading.Lock()
_BM25_POOL: Optional[ThreadPoolExecutor] = None
_BM25_WARMUP_LOCK = threading.Lock()
_BM25_WARMUP_STATE: Dict[str, bool] = {"running": False}


def _get_bm25_pool() -> ThreadPoolExecutor:
    """Return a dedicated, bounded ThreadPoolExecutor exclusively for BM25 snapshot rebuilds."""
    global _BM25_POOL
    with _BM25_POOL_LOCK:
        if _BM25_POOL is None:
            _BM25_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="telua-bm25")
            atexit.register(_shutdown_bm25_pool)
        return _BM25_POOL


def _shutdown_bm25_pool() -> None:
    global _BM25_POOL
    with _BM25_POOL_LOCK:
        pool = _BM25_POOL
        _BM25_POOL = None
    if pool is not None:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            pool.shutdown(wait=False)
        except Exception as _exc:
            _log.debug("_shutdown_bm25_pool ignored error: %s", _exc, exc_info=True)


def emit_bm25_ui_event(msg: str, running: Optional[bool] = None) -> None:
    """Push a concise BM25s progress line into the Web UI live BM25s & sync activity feed."""
    try:
        from ...telua_mcp_skill import _prog_bm25_event
        _prog_bm25_event(msg, running=running)
    except Exception as _exc:
        _log.debug("emit_bm25_ui_event ignored error: %s", _exc, exc_info=True)


def warmup_single_shard(store: Any, key: str, path: Path, collection_name: str) -> Tuple[str, int]:
    col = store._open_collection(path, collection_name)
    cnt = int(col.count())
    if cnt <= 0:
        store._get_bm25_index(path, key).ensure_synced_with_collection(col)
        return "skipped", 0
    store._emit_bm25_ui_event(f"⚡ BM25s building [{key}] ({cnt:,} docs)…", running=True)
    idx = store._get_bm25_index(path, key)
    idx.ensure_synced_with_collection(col)
    store._emit_bm25_ui_event(f"⚡ BM25s READY [{key}] ({cnt:,} docs)")
    return "rebuilt", cnt


def warmup_bm25_snapshots(
    store: Any,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    per_shard_timeout_s: float = 120.0,
    shard_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Rebuild/verify the BM25 sidecar snapshot of existing shards on a dedicated bounded thread pool."""
    summary: Dict[str, Any] = {"rebuilt": 0, "skipped": 0, "failed": 0, "timed_out": 0, "shards": []}
    key_filter = {str(k).strip() for k in (shard_keys or []) if str(k).strip()}
    pool = _get_bm25_pool()
    futures = [
        (key, pool.submit(store._warmup_single_shard, key, path, collection_name))
        for key, path, _is_legacy in store._iter_existing_shards()
        if not key_filter or key in key_filter
    ]
    for key, fut in futures:
        try:
            status, cnt = fut.result(timeout=max(5.0, float(per_shard_timeout_s)))
            if status == "skipped":
                summary["skipped"] += 1
            else:
                summary["rebuilt"] += 1
                summary["shards"].append({"shard": key, "docs": cnt})
        except FutureTimeoutError:
            summary["failed"] += 1
            summary["timed_out"] += 1
            msg = f"{key}: TimeoutError: exceeded {int(per_shard_timeout_s)}s per-shard BM25 warmup limit"
            summary.setdefault("errors", []).append(msg)
            store._emit_bm25_ui_event(f"⚠️ BM25s timeout [{key}] (>{int(per_shard_timeout_s)}s)")
        except Exception as exc:
            summary["failed"] += 1
            summary.setdefault("errors", []).append(f"{key}: {type(exc).__name__}: {exc}")
            store._emit_bm25_ui_event(f"❌ BM25s failed [{key}]: {str(exc)[:120]}")
    return summary


def warmup_bm25_snapshots_async(
    store: Any,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    per_shard_timeout_s: float = 120.0,
    shard_keys: Optional[List[str]] = None,
    is_final: Optional[bool] = None,
) -> bool:
    """Schedule BM25 warmup asynchronously on the dedicated BM25 thread pool, followed by Code Graph sync."""
    targeted = bool(shard_keys)
    final_run = (not targeted) if is_final is None else bool(is_final)
    if final_run:
        with _BM25_WARMUP_LOCK:
            if _BM25_WARMUP_STATE["running"]:
                return False
            _BM25_WARMUP_STATE["running"] = True

    tag_start = f"({','.join(shard_keys[:3])})" if targeted else "(all shards)"
    store._emit_bm25_ui_event(f"⚡ BM25s warmup queued {tag_start}…", running=True)
    try:
        from ...ai_log import get_logger as _get_ai_logger
        _bm25_log = _get_ai_logger("bm25s")
    except Exception:
        _bm25_log = None
    if _bm25_log is not None:
        _bm25_log.info("[Telua BM25s] START %s final=%s", tag_start, final_run)

    def _bg() -> None:
        t0 = time.monotonic()
        try:
            res = store.warmup_bm25_snapshots(
                collection_name=collection_name,
                per_shard_timeout_s=per_shard_timeout_s,
                shard_keys=shard_keys,
            )
            elapsed_s = round(time.monotonic() - t0, 1)
            tag = f"post-sync({','.join(shard_keys[:3])})" if (targeted and final_run) else (
                f"per-source({','.join(shard_keys[:3])})" if targeted else "post-sync"
            )
            print(f"[Telua BM25s] {tag} warmup done ({elapsed_s}s): {res}", flush=True)
            if _bm25_log is not None:
                _bm25_log.info("[Telua BM25s] DONE %s elapsed=%.1fs res=%s", tag, elapsed_s, res)
            try:
                from ...telua_mcp_skill import get_vectordb_disk_usage
                get_vectordb_disk_usage(refresh=True)
            except Exception as _exc:
                _log.debug("_bg ignored error: %s", _exc, exc_info=True)
            store._emit_bm25_ui_event(
                f"✅ BM25s {tag} done: {res.get('rebuilt', 0)} rebuilt, {res.get('skipped', 0)} skipped"
                + (f", {res.get('failed', 0)} failed" if res.get("failed") else ""),
                running=None,
            )
            if final_run:
                try:
                    from ..code_graph import sync_code_graph_after_bm25
                    sync_code_graph_after_bm25(vdb=store, shard_keys=shard_keys)
                except Exception as _cg_exc:
                    _log.error("[Telua CodeGraph] post-bm25 hook error: %s", _cg_exc, exc_info=True)
                    if _bm25_log is not None:
                        _bm25_log.error("[Telua CodeGraph] post-bm25 hook error: %s", _cg_exc, exc_info=True)
                    store._emit_bm25_ui_event(
                        f"❌ Code Graph hook error: {type(_cg_exc).__name__}: {str(_cg_exc)[:120]}",
                        running=None,
                    )
                finally:
                    store._emit_bm25_ui_event("🏁 Post-sync indexing finished.", running=False)
        except Exception as exc:
            print(f"[Telua BM25s] warmup error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            if _bm25_log is not None:
                _bm25_log.error("[Telua BM25s] ERROR %s: %s", type(exc).__name__, exc)
            store._emit_bm25_ui_event(f"❌ BM25s warmup error: {str(exc)[:140]}", running=False if final_run else None)
        finally:
            if final_run:
                with _BM25_WARMUP_LOCK:
                    _BM25_WARMUP_STATE["running"] = False

    threading.Thread(target=_bg, name="telua-bm25-coord", daemon=True).start()
    return True
