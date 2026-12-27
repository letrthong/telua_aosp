"""Background periodic scheduler for ChromaDB skills training (startup + interval)."""

import logging
import threading
from typing import List, Optional

_log = logging.getLogger("telua.ai.mcp.scheduler")

_SCHEDULER_THREAD = None
_STOP_EVENT = threading.Event()


def _mcp_facade():
    try:
        from .. import telua_mcp_skill as ms
    except ImportError:
        import telua_mcp_skill as ms
    return ms


def start_mcp_background_scheduler():
    """Start background scheduler for ChromaDB skills training.

    1. Triggers an initial sync after startup_delay_hours (or 3s if 0).
    2. Runs an incremental sync check every N hours (default 3h or 6h).
    """
    global _SCHEDULER_THREAD
    if _SCHEDULER_THREAD is not None and _SCHEDULER_THREAD.is_alive():
        return

    _STOP_EVENT.clear()

    def _worker():
        ms = _mcp_facade()
        cfg = ms.get_mcp_skill_config()
        try:
            delay_h = float(cfg.get("startup_delay_hours", 1) or 0)
        except (ValueError, TypeError):
            delay_h = 1.0
        if delay_h > 0:
            delay_sec = max(30, int(delay_h * 3600))
            for _ in range(delay_sec // 30):
                if _STOP_EVENT.wait(30.0):
                    return
            rem = delay_sec % 30
            if rem and _STOP_EVENT.wait(float(rem)):
                return
        else:
            if _STOP_EVENT.wait(3.0):
                return

        cfg = ms.get_mcp_skill_config()
        if cfg.get("auto_sync_enabled", True) and cfg.get("sync_on_startup", True):
            try:
                resume_ids: Optional[List[str]] = None
                try:
                    raw_interrupted = ms.get_mcp_skill_state().get("interrupted_sync_sources")
                    if isinstance(raw_interrupted, list) and raw_interrupted:
                        resume_ids = [str(x).strip() for x in raw_interrupted if str(x).strip()]
                except Exception:
                    resume_ids = None
                if resume_ids:
                    _log.info(
                        "[Telua MCP Sync] Startup sync resuming %d interrupted source(s): %s",
                        len(resume_ids),
                        ", ".join(resume_ids),
                    )
                res = ms.sync_skills_to_chroma(incremental=True, trigger="startup", source_ids=resume_ids)
                _log.info(
                    "[Telua MCP Sync] Startup sync completed (delay=%g h): %s updated, %s cached "
                    "(total %s skills across %s sources).",
                    delay_h,
                    res.get("indexed", 0),
                    res.get("skipped", 0),
                    res.get("total_files", 0),
                    res.get("sources_count", 0),
                )
            except Exception as e:
                _log.warning("[Telua MCP Sync] Startup sync warning: %s", e)

        while not _STOP_EVENT.is_set():
            cfg = ms.get_mcp_skill_config()
            interval_val = cfg.get("sync_interval_hours", 3)
            try:
                interval_hours = float(interval_val)
            except (ValueError, TypeError):
                interval_hours = 3.0
            if interval_hours <= 0:
                return

            sleep_total = max(180, int(interval_hours * 3600))
            for _ in range(sleep_total // 30):
                if _STOP_EVENT.wait(30.0):
                    return

            cfg = ms.get_mcp_skill_config()
            if cfg.get("auto_sync_enabled", True):
                try:
                    res = ms.sync_skills_to_chroma(incremental=True, trigger="scheduled")
                    if res.get("indexed", 0) > 0:
                        _log.info(
                            "[Telua MCP Sync] Periodic (%sh) sync: %s updated.",
                            interval_hours,
                            res.get("indexed"),
                        )
                except Exception as e:
                    _log.warning("[Telua MCP Sync] Periodic sync error: %s", e)

    _SCHEDULER_THREAD = threading.Thread(target=_worker, name="TeluaMcpSyncScheduler", daemon=True)
    _SCHEDULER_THREAD.start()


def stop_mcp_background_scheduler():
    """Stop the background scheduler thread."""
    _STOP_EVENT.set()
