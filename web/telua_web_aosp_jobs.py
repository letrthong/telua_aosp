#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
#
# telua_web_aosp_jobs.py — Shared async AOSP Job Runner (tel b / tel t / ...)
#   - Lets AI Agent (or UI) trigger AOSP commands in the background
#   - Streams live stdout/stderr to the AOSP tab via SSE (/api/aosp/jobs/events)
#   - Persists full logs to logs/aosp_jobs/<job_id>.log
#   - Emits `job_done` callback event with exit_code, error lines, and tail log
#     so the AI Agent is automatically notified when build/test completes.
# ==============================================================================

import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, Response, jsonify, request, stream_with_context

aosp_jobs_bp = Blueprint("aosp_jobs", __name__)

_JOBS_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOB_ORDER: deque = deque(maxlen=40)
_JOB_PROCS: Dict[str, Any] = {}
_JOB_EVENTS: Dict[str, threading.Event] = {}

_SUB_LOCK = threading.Lock()
_SUBSCRIBERS: List[queue.Queue] = []

_MAX_MEM_LINES = 4000
_UNSAFE_SHELL_RE = re.compile(r"[;&|`$><\r\n]")
_ERROR_LINE_RE = re.compile(
    r"(?:\berror:|\bFAILED\b|\bFAILURE\b|\bException\b|\bAssertionError\b|"
    r"\bTraceback\b|ninja: build stopped|BUILD FAILED|FAILURES!!!|\bERROR:\b)",
    re.IGNORECASE,
)


def _get_root() -> Path:
    import sys
    if "telua_web" in sys.modules:
        tw = sys.modules["telua_web"]
        if hasattr(tw, "ROOT"):
            return Path(tw.ROOT)
    return Path(__file__).resolve().parent.parent


def _resolve_default_aosp_cwd() -> str:
    """Resolve active AOSP project source dir (same logic as tab_aosp.js)."""
    try:
        try:
            from .telua_web_aosp import _parse_aosp_info
        except ImportError:
            from telua_web_aosp import _parse_aosp_info
        info = _parse_aosp_info() or {}
        if info.get("source_dir_exists") and info.get("source_dir"):
            return str(info["source_dir"])
        if info.get("aosp_exists") and info.get("aosp_root_dir"):
            return str(info["aosp_root_dir"])
    except Exception:
        pass
    return str(_get_root())


def validate_aosp_job_command(cmd: str) -> Tuple[str, str]:
    """Validate that *cmd* is a safe tel/telua CLI command (e.g. `tel b`, `tel t`)."""
    clean = str(cmd or "").strip()
    if not clean:
        return "", "Command cannot be empty (e.g. 'tel b' or 'tel t')."
    if _UNSAFE_SHELL_RE.search(clean):
        return "", "Shell metacharacters (;, &, |, `, $, >, <) are not allowed in AOSP job commands."
    parts = clean.split()
    if parts[0] not in ("tel", "telua"):
        return "", "Only 'tel ...' / 'telua ...' commands are allowed (e.g. 'tel b', 'tel t')."
    return clean, ""


def _broadcast_event(event_type: str, payload: Dict[str, Any]) -> None:
    msg = {"event": event_type, "data": payload}
    with _SUB_LOCK:
        dead = []
        for q in _SUBSCRIBERS:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except Exception:
                    dead.append(q)
        for q in dead:
            if q in _SUBSCRIBERS:
                _SUBSCRIBERS.remove(q)


def _public_job_dict(job: Dict[str, Any], include_summary: bool = False) -> Dict[str, Any]:
    out = {
        "job_id": job["job_id"],
        "command": job["command"],
        "cwd": job["cwd"],
        "status": job["status"],
        "exit_code": job["exit_code"],
        "triggered_by": job["triggered_by"],
        "callback_requested": job["callback_requested"],
        "callback_note": job["callback_note"],
        "started_at": job["started_at"],
        "finished_at": job["finished_at"],
        "elapsed_s": round(
            (job["end_mono"] - job["start_mono"])
            if job.get("end_mono")
            else (time.monotonic() - job["start_mono"]),
            1,
        ),
        "line_count": job["line_count"],
        "log_file": job["log_file"],
    }
    if include_summary:
        summary = extract_job_log_summary(job["job_id"], tail=80)
        out["error_lines"] = summary["error_lines"]
        out["tail_lines"] = summary["tail_lines"]
    return out


def extract_job_log_summary(
    job_id: str,
    tail: int = 120,
    grep: str = "",
) -> Dict[str, Any]:
    """Return status, extracted error lines, and tail (or grep-matched) lines for *job_id*."""
    tail = max(10, min(int(tail or 120), 400))
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return {"ok": False, "error": f"Job '{job_id}' not found.", "error_lines": [], "tail_lines": []}
        lines = list(job["lines"])
        meta = _public_job_dict(job, include_summary=False)

    err_lines: List[str] = []
    for ln in lines:
        if _ERROR_LINE_RE.search(ln):
            err_lines.append(ln)
    if len(err_lines) > 40:
        err_lines = err_lines[-40:]

    matched_lines: List[str] = []
    grep_clean = str(grep or "").strip()
    if grep_clean:
        try:
            pat = re.compile(grep_clean, re.IGNORECASE)
            matched_lines = [ln for ln in lines if pat.search(ln)][-tail:]
        except re.error:
            low = grep_clean.lower()
            matched_lines = [ln for ln in lines if low in ln.lower()][-tail:]

    return {
        "ok": True,
        **meta,
        "error_lines": err_lines,
        "tail_lines": lines[-tail:],
        "matched_lines": matched_lines if grep_clean else [],
    }


def get_latest_job_id() -> Optional[str]:
    with _JOBS_LOCK:
        return _JOB_ORDER[-1] if _JOB_ORDER else None


def start_aosp_job(
    command: str,
    cwd: str = "",
    triggered_by: str = "ai_agent",
    callback_requested: bool = True,
    callback_note: str = "",
    exec_override: Optional[List[str]] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Launch an AOSP command in a background thread, streaming to SSE & log file."""
    clean_cmd, err = validate_aosp_job_command(command)
    if err and exec_override is None:
        return None, err
    if exec_override is not None and not clean_cmd:
        clean_cmd = str(command or "tel b").strip()

    eff_cwd = str(cwd or "").strip() or _resolve_default_aosp_cwd()
    if not Path(eff_cwd).is_dir():
        eff_cwd = str(_get_root())

    job_id = f"aosp_{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"
    log_dir = _get_root() / "logs" / "aosp_jobs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = str((log_dir / f"{job_id}.log").resolve())
    except OSError:
        log_path = ""

    now_mono = time.monotonic()
    job: Dict[str, Any] = {
        "job_id": job_id,
        "command": clean_cmd,
        "cwd": eff_cwd,
        "status": "running",
        "exit_code": None,
        "triggered_by": triggered_by,
        "callback_requested": bool(callback_requested),
        "callback_note": str(callback_note or "").strip()[:300],
        "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": "",
        "start_mono": now_mono,
        "end_mono": None,
        "line_count": 0,
        "lines": deque(maxlen=_MAX_MEM_LINES),
        "log_file": log_path,
    }
    done_ev = threading.Event()
    with _JOBS_LOCK:
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        _JOB_EVENTS[job_id] = done_ev
        # Evict oldest jobs beyond 40
        while len(_JOBS) > 40:
            oldest = next(iter(_JOBS))
            if oldest != job_id and _JOBS[oldest]["status"] != "running":
                _JOBS.pop(oldest, None)
                _JOB_EVENTS.pop(oldest, None)
            else:
                break

    _broadcast_event("job_started", _public_job_dict(job))

    def _runner():
        try:
            from .telua_web_terminal import (
                _ACTIVE_TERM_LOCK,
                _ACTIVE_TERM_PROCS,
                _resolve_terminal_exec,
            )
        except ImportError:
            from telua_web_terminal import (
                _ACTIVE_TERM_LOCK,
                _ACTIVE_TERM_PROCS,
                _resolve_terminal_exec,
            )

        proc = None
        log_fh = None
        exit_code = 1
        try:
            if log_path:
                try:
                    log_fh = open(log_path, "w", encoding="utf-8", errors="replace")
                    log_fh.write(f"$ {clean_cmd}  (cwd={eff_cwd})\n")
                    log_fh.flush()
                except OSError:
                    log_fh = None

            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            if exec_override is not None:
                exec_args, use_shell = exec_override, False
            else:
                exec_args, use_shell = _resolve_terminal_exec(clean_cmd, eff_cwd)

            proc = subprocess.Popen(
                exec_args,
                shell=use_shell,
                cwd=eff_cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
                env=env,
                start_new_session=(os.name != "nt"),
            )
            with _JOBS_LOCK:
                _JOB_PROCS[job_id] = proc
            with _ACTIVE_TERM_LOCK:
                _ACTIVE_TERM_PROCS.add(proc)

            if proc.stdout is not None:
                for raw_line in iter(proc.stdout.readline, ""):
                    line = raw_line.rstrip("\r\n")
                    if line.startswith("__TELUA_PWD__:"):
                        continue
                    with _JOBS_LOCK:
                        job["lines"].append(line)
                        job["line_count"] += 1
                    if log_fh is not None:
                        try:
                            log_fh.write(line + "\n")
                            log_fh.flush()
                        except OSError:
                            pass
                    _broadcast_event("job_log", {"job_id": job_id, "line": line})
                proc.stdout.close()

            exit_code = proc.wait()
        except Exception as exc:
            err_ln = f"[ERROR] AOSP job failed to run: {exc}"
            with _JOBS_LOCK:
                job["lines"].append(err_ln)
                job["line_count"] += 1
            _broadcast_event("job_log", {"job_id": job_id, "line": err_ln})
            exit_code = 1
        finally:
            if log_fh is not None:
                try:
                    log_fh.close()
                except OSError:
                    pass
            if proc is not None:
                with _ACTIVE_TERM_LOCK:
                    _ACTIVE_TERM_PROCS.discard(proc)
            with _JOBS_LOCK:
                _JOB_PROCS.pop(job_id, None)
                if job["status"] != "stopped":
                    job["status"] = "done" if exit_code == 0 else "failed"
                job["exit_code"] = exit_code
                job["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                job["end_mono"] = time.monotonic()
            done_ev.set()
            _broadcast_event("job_done", _public_job_dict(job, include_summary=True))

    threading.Thread(target=_runner, name=f"aosp-job-{job_id}", daemon=True).start()
    return _public_job_dict(job), ""


def wait_for_aosp_job(job_id: str, timeout_s: float = 120.0) -> Tuple[bool, Dict[str, Any]]:
    """Wait up to *timeout_s* for *job_id* to complete. Returns (completed, summary)."""
    with _JOBS_LOCK:
        ev = _JOB_EVENTS.get(job_id)
    if ev is None:
        return False, {"ok": False, "error": f"Job '{job_id}' not found."}
    completed = ev.wait(timeout=max(1.0, min(float(timeout_s), 600.0)))
    return completed, extract_job_log_summary(job_id, tail=120)


def stop_aosp_job(job_id: str) -> Tuple[bool, str]:
    """Terminate a running AOSP job by *job_id*."""
    try:
        from .telua_web_terminal import _kill_term_proc
    except ImportError:
        from telua_web_terminal import _kill_term_proc

    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        proc = _JOB_PROCS.get(job_id)
        if not job:
            return False, f"Job '{job_id}' not found."
        if job["status"] != "running":
            return True, f"Job '{job_id}' already finished ({job['status']})."
        job["status"] = "stopped"

    if proc is not None:
        _kill_term_proc(proc)
    return True, f"Stopped job '{job_id}'."


# ==============================================================================
# Flask REST + SSE Routes
# ==============================================================================

@aosp_jobs_bp.get("/api/aosp/jobs")
def api_aosp_jobs_list():
    with _JOBS_LOCK:
        items = [_public_job_dict(_JOBS[jid]) for jid in reversed(_JOB_ORDER) if jid in _JOBS]
    return jsonify({"ok": True, "jobs": items})


@aosp_jobs_bp.post("/api/aosp/jobs/start")
def api_aosp_jobs_start():
    data = request.get_json(silent=True) or {}
    cmd = str(data.get("command") or "").strip()
    cwd = str(data.get("cwd") or "").strip()
    triggered_by = str(data.get("triggered_by") or "ui").strip()
    callback_requested = bool(data.get("callback_requested", False))
    callback_note = str(data.get("callback_note") or "").strip()
    job, err = start_aosp_job(
        cmd,
        cwd=cwd,
        triggered_by=triggered_by,
        callback_requested=callback_requested,
        callback_note=callback_note,
    )
    if err or not job:
        return jsonify({"ok": False, "error": err or "Failed to start job"}), 400
    return jsonify({"ok": True, "job": job})


@aosp_jobs_bp.post("/api/aosp/jobs/<job_id>/stop")
def api_aosp_jobs_stop(job_id: str):
    ok, msg = stop_aosp_job(job_id)
    return jsonify({"ok": ok, "message": msg}), (200 if ok else 404)


@aosp_jobs_bp.get("/api/aosp/jobs/<job_id>/log")
def api_aosp_jobs_log(job_id: str):
    try:
        tail = int(request.args.get("tail") or 120)
    except (TypeError, ValueError):
        tail = 120
    grep = str(request.args.get("grep") or "").strip()
    summary = extract_job_log_summary(job_id, tail=tail, grep=grep)
    return jsonify(summary), (200 if summary.get("ok") else 404)


@aosp_jobs_bp.get("/api/aosp/jobs/events")
def api_aosp_jobs_events():
    """Server-Sent Events stream for live AOSP tab output & AI Agent completion callbacks."""
    sub_q: queue.Queue = queue.Queue(maxsize=500)
    with _SUB_LOCK:
        _SUBSCRIBERS.append(sub_q)

    def generate():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    msg = sub_q.get(timeout=20.0)
                    ev = msg["event"]
                    data_str = json.dumps(msg["data"], ensure_ascii=False)
                    yield f"event: {ev}\ndata: {data_str}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            with _SUB_LOCK:
                if sub_q in _SUBSCRIBERS:
                    _SUBSCRIBERS.remove(sub_q)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
