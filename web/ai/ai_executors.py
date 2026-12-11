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
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict

_LOCK = threading.Lock()
_POOLS: Dict[str, ThreadPoolExecutor] = {}

_POOL_SPECS = {
    "search": (2, "telua-vdb-search"),   # VectorDB search_knowledge queries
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


def shutdown_all_pools(wait: bool = False) -> None:
    """Gracefully shut down all initialized pools on process exit."""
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


atexit.register(shutdown_all_pools, False)
