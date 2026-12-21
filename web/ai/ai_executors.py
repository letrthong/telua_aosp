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
# ai_executors.py — Isolated, lazy, bounded ThreadPoolExecutor registry.
#
# Separating pools by workload prevents head-of-line blocking / starvation
# (e.g. a long `tel b` build never blocks VectorDB `search_knowledge` or
# Telegram notifications) while capping max concurrent threads for stability.
# ==============================================================================

import atexit
import os
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Set

_LOCK = threading.Lock()
_POOLS: Dict[str, ThreadPoolExecutor] = {}
_PROC_LOCK = threading.Lock()
_ACTIVE_PROCS: Set[subprocess.Popen] = set()
_SHUTTING_DOWN = threading.Event()

_POOL_SPECS = {
    "search": (2, "telua-vdb-search"),         # VectorDB search_knowledge queries (AI tab)
    "bm25_fallback": (2, "telua-bm25-fb"),     # Isolated fast BM25s fallback (never blocked by embedding pool)
    "vscode": (2, "telua-vscode-bm25"),        # Dedicated Visual Code BM25s search / F12 / Quick Open
    "sync": (2, "telua-vectordb-sync"),  # Isolated background VectorDB/BM25s indexing for large 100GB+ trees
    "run_tel": (2, "telua-run-tel"),     # tel b / tel t / streaming shell commands
    "notify": (2, "telua-notify"),       # Async Telegram / outbound alerts
    "schedule": (2, "telua-sched"),      # Scheduled AI/sync jobs
}


def get_pool(name: str) -> ThreadPoolExecutor:
    """Lazily create and return the named bounded ThreadPoolExecutor."""
    with _LOCK:
        pool = _POOLS.get(name)
        if pool is not None:
            return pool
        max_workers, prefix = _POOL_SPECS.get(name, (2, f"telua-{name}"))
        pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=prefix)
        _POOLS[name] = pool
        return pool


def get_search_pool() -> ThreadPoolExecutor:
    return get_pool("search")


def get_bm25_fallback_pool() -> ThreadPoolExecutor:
    return get_pool("bm25_fallback")


def get_vscode_pool() -> ThreadPoolExecutor:
    return get_pool("vscode")


def get_sync_pool() -> ThreadPoolExecutor:
    return get_pool("sync")


def get_run_tel_pool() -> ThreadPoolExecutor:
    return get_pool("run_tel")


def get_notify_pool() -> ThreadPoolExecutor:
    return get_pool("notify")


def get_schedule_pool() -> ThreadPoolExecutor:
    return get_pool("schedule")


def get_pool_stats() -> Dict[str, dict]:
    """Return active pool configuration & status for diagnostics/tests."""
    with _LOCK:
        out: Dict[str, dict] = {}
        for name, (max_w, prefix) in _POOL_SPECS.items():
            pool = _POOLS.get(name)
            out[name] = {
                "initialized": pool is not None,
                "max_workers": max_w,
                "prefix": prefix,
                "active_threads": len(getattr(pool, "_threads", ())) if pool is not None else 0,
            }
        return out


def register_subprocess(proc: subprocess.Popen) -> None:
    """Track an active child subprocess so SIGTERM/shutdown kills its whole process group."""
    if proc is None:
        return
    with _PROC_LOCK:
        _ACTIVE_PROCS.add(proc)


def unregister_subprocess(proc: subprocess.Popen) -> None:
    """Stop tracking a finished child subprocess."""
    if proc is None:
        return
    with _PROC_LOCK:
        _ACTIVE_PROCS.discard(proc)


def _kill_subprocess_tree(proc: subprocess.Popen) -> None:
    """Kill a subprocess and its entire process group (POSIX) or process (Windows)."""
    try:
        if proc.poll() is not None:
            return
        if os.name != "nt" and hasattr(os, "killpg"):
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            except Exception:
                pass
            try:
                proc.wait(timeout=0.3)
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    proc.kill()
        else:
            proc.terminate()
            try:
                proc.wait(timeout=0.3)
            except Exception:
                proc.kill()
    except Exception:
        pass


def terminate_all_subprocesses() -> int:
    """Terminate all tracked running child subprocesses. Returns count killed."""
    with _PROC_LOCK:
        procs = list(_ACTIVE_PROCS)
        _ACTIVE_PROCS.clear()
    killed = 0
    for proc in procs:
        try:
            if proc.poll() is None:
                _kill_subprocess_tree(proc)
                killed += 1
        except Exception:
            pass
    return killed


def shutdown_all_pools(wait: bool = False) -> None:
    """Gracefully shut down all initialized pools and tracked subprocesses on process exit."""
    terminate_all_subprocesses()
    with _LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        try:
            pool.shutdown(wait=wait, cancel_futures=True)
        except TypeError:
            pool.shutdown(wait=wait)
        except Exception:
            pass


def drain_vectordb_sync(timeout_s: float = 8.0) -> dict:
    """Gracefully cancel & wait for any active VectorDB sync batch before process exit."""
    try:
        try:
            from .telua_mcp_skill import drain_sync_on_shutdown
        except ImportError:
            from telua_mcp_skill import drain_sync_on_shutdown
        return drain_sync_on_shutdown(timeout_s=timeout_s)
    except Exception:
        return {"was_running": False, "drained": True, "elapsed_s": 0.0}


def install_signal_handlers(sync_drain_timeout_s: float = 8.0) -> None:
    """Install SIGTERM / SIGINT handlers in main thread to drain VectorDB sync, kill child subprocesses & exit cleanly."""
    if threading.current_thread() is not threading.main_thread():
        return

    def _on_signal(signum, _frame):
        # Second signal forces immediate exit (e.g., double Ctrl+C)
        if _SHUTTING_DOWN.is_set():
            os._exit(0)
        _SHUTTING_DOWN.set()
        try:
            res = drain_vectordb_sync(timeout_s=sync_drain_timeout_s)
            if res.get("was_running"):
                status = "cleanly drained" if res.get("drained") else f"timed out after {sync_drain_timeout_s:.0f}s"
                try:
                    sys.stderr.write(
                        f"[telua_web] Signal {signum} during VectorDB sync — {status} ({res.get('elapsed_s', 0)}s).\n"
                    )
                    sys.stderr.flush()
                except Exception:
                    pass
            shutdown_all_pools(wait=False)
        finally:
            os._exit(0)

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass


atexit.register(shutdown_all_pools, False)
