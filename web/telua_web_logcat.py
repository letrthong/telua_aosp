#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
#
# telua_web_logcat.py — Android ADB Logcat live streaming, circular buffer & filter rules
# ==============================================================================

from collections import deque
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, Response, abort, jsonify, request, stream_with_context
try:
    from .telua_web_core import adb_devices
    from .telua_web_terminal import _kill_term_proc
except ImportError:
    from telua_web_core import adb_devices
    from telua_web_terminal import _kill_term_proc

logcat_bp = Blueprint("logcat", __name__)

_ACTIVE_LOGCAT_PROCS = set()
_ACTIVE_LOGCAT_LOCK = threading.Lock()

# Shared ring-buffer & event watches for AI Agent <-> Tab Logcat 2-way sync
_LOGCAT_SYNC_LOCK = threading.Lock()
_LOGCAT_RING: deque = deque(maxlen=4000)
_LOGCAT_META: Dict[str, Any] = {"device": "", "buffer": "default", "total_lines": 0}
_LOGCAT_WATCHES: Dict[str, Dict[str, Any]] = {}
_LOGCAT_SUB_LOCK = threading.Lock()
_LOGCAT_SUBSCRIBERS: List[queue.Queue] = []

_LEVEL_RANK = {"V": 0, "D": 1, "I": 2, "W": 3, "E": 4, "F": 5, "A": 5}
_THREADTIME_RE = re.compile(
    r"^\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+\d+\s+([VDIWEFA])\s+([^:]+):\s*(.*)$"
)
_CRITICAL_LOGCAT_RE = re.compile(
    r"(?:FATAL EXCEPTION|ANR in |Caused by:|Tombstone|SIGSEGV|SIGABRT)",
    re.IGNORECASE,
)


def _broadcast_logcat_event(event_type: str, payload: Dict[str, Any]) -> None:
    msg = {"event": event_type, "data": payload}
    with _LOGCAT_SUB_LOCK:
        dead = []
        for q in _LOGCAT_SUBSCRIBERS:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except Exception:
                    dead.append(q)
        for q in dead:
            if q in _LOGCAT_SUBSCRIBERS:
                _LOGCAT_SUBSCRIBERS.remove(q)


def _record_logcat_line(line: str, device: str = "", buffer: str = "default") -> None:
    """Append a live logcat line into the shared ring-buffer and evaluate active AI watches."""
    clean = str(line or "").rstrip("\r\n")
    if not clean:
        return
    now = time.monotonic()
    triggered_payloads: List[Dict[str, Any]] = []
    with _LOGCAT_SYNC_LOCK:
        _LOGCAT_RING.append(clean)
        _LOGCAT_META["device"] = device or _LOGCAT_META.get("device", "")
        _LOGCAT_META["buffer"] = buffer or _LOGCAT_META.get("buffer", "default")
        _LOGCAT_META["total_lines"] = int(_LOGCAT_META.get("total_lines", 0)) + 1

        for wid, w in list(_LOGCAT_WATCHES.items()):
            if w["status"] != "watching":
                continue
            if now >= w["expires_at"]:
                continue  # _on_watch_timeout() reports and removes it
            if w["regex"].search(clean):
                ctx_n = int(w.get("context_lines", 25))
                ctx = list(_LOGCAT_RING)[-max(1, ctx_n):]
                w["status"] = "triggered"
                w["matched_line"] = clean
                w["context"] = ctx
                triggered_payloads.append({
                    "watch_id": wid,
                    "pattern": w["pattern"],
                    "note": w["note"],
                    "device": device or _LOGCAT_META.get("device", ""),
                    "matched_line": clean,
                    "context_lines": ctx,
                })

    for payload in triggered_payloads:
        _broadcast_logcat_event("watch_triggered", payload)


def _collapse_repeated_lines(lines: List[str]) -> List[str]:
    """Collapse consecutive logcat lines with the same (level, tag, message) ignoring timestamps."""
    def _sig(ln: str) -> str:
        m = _THREADTIME_RE.match(ln)
        if m:
            return f"{m.group(1)}|{m.group(2).strip()}|{m.group(3).strip()}"
        return ln

    out: List[str] = []
    prev_sig = None
    repeat_cnt = 0
    for ln in lines:
        sig = _sig(ln)
        if sig == prev_sig:
            repeat_cnt += 1
            continue
        if repeat_cnt > 0:
            out.append(f"  ... (previous line repeated {repeat_cnt} more time(s))")
            repeat_cnt = 0
        out.append(ln)
        prev_sig = sig
    if repeat_cnt > 0:
        out.append(f"  ... (previous line repeated {repeat_cnt} more time(s))")
    return out


def read_logcat_snapshot(
    tags: str = "",
    level: str = "",
    grep: str = "",
    max_lines: int = 150,
    device: str = "",
    fallback_adb: bool = True,
) -> Dict[str, Any]:
    """Read filtered logcat lines from the live Tab Logcat ring-buffer (0ms) or fallback to `adb logcat -d`."""
    max_lines = max(10, min(int(max_lines or 150), 400))
    with _LOGCAT_SYNC_LOCK:
        ring_lines = list(_LOGCAT_RING)
        meta = dict(_LOGCAT_META)
    with _ACTIVE_LOGCAT_LOCK:
        streaming = len(_ACTIVE_LOGCAT_PROCS) > 0

    source = "tab_logcat_buffer"
    raw_lines = ring_lines

    if not raw_lines and fallback_adb:
        adb = _resolve_adb_binary()
        if not adb:
            return {
                "ok": False,
                "error": "Tab Logcat buffer is empty and ADB binary was not found.",
                "lines": [],
                "source": "none",
                "streaming": streaming,
            }
        dump_n = min(max_lines * 4, 800)
        cmd = [adb]
        eff_dev = str(device or "").strip() or meta.get("device", "")
        if eff_dev:
            cmd.extend(["-s", eff_dev])
        cmd.extend(["logcat", "-d", "-v", "threadtime", "-t", str(dump_n)])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            if proc.returncode != 0:
                return {
                    "ok": False,
                    "error": (proc.stderr or proc.stdout or f"adb logcat -d failed (exit {proc.returncode})").strip()[:240],
                    "lines": [],
                    "source": "adb_dump",
                    "streaming": streaming,
                }
            raw_lines = [ln.rstrip("\r\n") for ln in proc.stdout.splitlines() if ln.strip()]
            source = "adb_dump"
        except Exception as exc:
            return {"ok": False, "error": str(exc), "lines": [], "source": "adb_dump", "streaming": streaming}

    tag_set = {t.strip().lower() for t in re.split(r"[,;\s]+", str(tags or "")) if t.strip()}
    min_rank = _LEVEL_RANK.get(str(level or "").strip().upper()[:1], -1)
    grep_pat = None
    grep_clean = str(grep or "").strip()
    if grep_clean:
        try:
            grep_pat = re.compile(grep_clean, re.IGNORECASE)
        except re.error:
            grep_pat = re.compile(re.escape(grep_clean), re.IGNORECASE)

    filtered: List[str] = []
    critical_hits: List[str] = []
    for ln in raw_lines:
        is_crit = bool(_CRITICAL_LOGCAT_RE.search(ln))
        if is_crit:
            critical_hits.append(ln)
        m = _THREADTIME_RE.match(ln)
        ln_lvl = m.group(1) if m else ""
        ln_tag = m.group(2).strip().lower() if m else ""

        if min_rank >= 0 and ln_lvl and _LEVEL_RANK.get(ln_lvl, 0) < min_rank and not is_crit:
            continue
        if tag_set and not is_crit:
            if not any(t in ln_tag or t in ln.lower() for t in tag_set):
                continue
        if grep_pat is not None and not grep_pat.search(ln):
            continue
        filtered.append(ln)

    collapsed = _collapse_repeated_lines(filtered)
    return {
        "ok": True,
        "source": source,
        "streaming": streaming,
        "device": device or meta.get("device", ""),
        "buffer_total": len(raw_lines),
        "matched_count": len(filtered),
        "critical_lines": critical_hits[-25:],
        "lines": collapsed[-max_lines:],
    }


def _on_watch_timeout(watch_id: str) -> None:
    """Report a watch that reached its timeout without matching, then remove it."""
    with _LOGCAT_SYNC_LOCK:
        w = _LOGCAT_WATCHES.get(watch_id)
        if not w or w["status"] != "watching":
            return  # already matched or cancelled
        _LOGCAT_WATCHES.pop(watch_id, None)
        payload = {
            "watch_id": watch_id,
            "pattern": w["pattern"],
            "note": w["note"],
            "device": _LOGCAT_META.get("device", ""),
            "matched_line": f"(TIMEOUT after {w['timeout_s']}s: no match)",
            "context_lines": list(_LOGCAT_RING)[-w["context_lines"]:],
            "timed_out": True,
        }
    _broadcast_logcat_event("watch_triggered", payload)


def register_logcat_watch(
    pattern: str,
    context_lines: int = 25,
    timeout_s: float = 300.0,
    note: str = "",
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Register a regex watch on the live Tab Logcat stream; triggers SSE callback on first match."""
    pat_str = str(pattern or "").strip()
    if not pat_str:
        return None, "Watch 'pattern' cannot be empty (e.g. 'FATAL EXCEPTION|onAudioFocusChange')."
    try:
        compiled = re.compile(pat_str, re.IGNORECASE)
    except re.error as exc:
        return None, f"Invalid regex pattern: {exc}"

    wid = f"lcw_{uuid.uuid4().hex[:8]}"
    ctx_n = max(5, min(int(context_lines or 25), 80))
    ttl = max(10.0, min(float(timeout_s or 300.0), 1800.0))
    entry = {
        "watch_id": wid,
        "pattern": pat_str,
        "regex": compiled,
        "context_lines": ctx_n,
        "note": str(note or "").strip()[:300],
        "status": "watching",
        "expires_at": time.monotonic() + ttl,
        "timeout_s": int(ttl),
    }
    with _LOGCAT_SYNC_LOCK:
        _LOGCAT_WATCHES[wid] = entry
    timer = threading.Timer(ttl, _on_watch_timeout, args=(wid,))
    timer.daemon = True
    timer.start()
    with _ACTIVE_LOGCAT_LOCK:
        streaming = len(_ACTIVE_LOGCAT_PROCS) > 0

    pub = {
        "watch_id": wid,
        "pattern": pat_str,
        "context_lines": ctx_n,
        "note": entry["note"],
        "timeout_s": int(ttl),
        "status": "watching",
        "streaming": streaming,
    }
    _broadcast_logcat_event("watch_started", pub)
    return pub, ""


def cancel_logcat_watch(watch_id: str) -> bool:
    with _LOGCAT_SYNC_LOCK:
        if watch_id == "all":
            had = bool(_LOGCAT_WATCHES)
            _LOGCAT_WATCHES.clear()
            return had
        return _LOGCAT_WATCHES.pop(watch_id, None) is not None


def control_logcat(
    action: str,
    device: str = "",
    buffer: str = "",
    tags: str = "",
    level: str = "",
    text: str = "",
    watch_id: str = "",
) -> Dict[str, Any]:
    """Programmatic Logcat control (status/start/stop/clear/set_filter/cancel_watch) synced with Tab Logcat."""
    act = str(action or "").strip().lower()
    if act not in ("status", "start", "stop", "clear", "set_filter", "cancel_watch"):
        return {
            "ok": False,
            "error": f"Unknown logcat action '{act}'. Use: status, start, stop, clear, set_filter, cancel_watch.",
        }

    if act == "status":
        adb = _resolve_adb_binary()
        with _ACTIVE_LOGCAT_LOCK:
            streaming = len(_ACTIVE_LOGCAT_PROCS) > 0
        with _LOGCAT_SYNC_LOCK:
            buf_cnt = len(_LOGCAT_RING)
            meta = dict(_LOGCAT_META)
            watches = [
                {"watch_id": w["watch_id"], "pattern": w["pattern"], "status": w["status"]}
                for w in _LOGCAT_WATCHES.values()
            ]
        return {
            "ok": True,
            "action": "status",
            "adb_available": bool(adb),
            "devices": adb_devices() if adb else [],
            "streaming": streaming,
            "buffer_lines": buf_cnt,
            "device": meta.get("device", ""),
            "buffer": meta.get("buffer", "default"),
            "watches": watches,
        }

    if act == "start":
        adb = _resolve_adb_binary()
        devs = adb_devices() if adb else []
        payload = {
            "device": str(device or "").strip(),
            "buffer": str(buffer or "").strip(),
            "tags": str(tags or "").strip(),
            "level": str(level or "").strip().upper(),
            "text": str(text or "").strip(),
        }
        _broadcast_logcat_event("control_start", payload)
        msg = (
            "Sent start signal to Tab Logcat."
            if devs
            else "Sent start signal to Tab Logcat (warning: no ADB device currently attached — plug in/connect device)."
        )
        return {
            "ok": True,
            "action": "start",
            "adb_available": bool(adb),
            "devices": devs,
            "message": msg,
            **payload,
        }

    if act == "stop":
        stopped_procs = 0
        with _ACTIVE_LOGCAT_LOCK:
            procs = list(_ACTIVE_LOGCAT_PROCS)
            _ACTIVE_LOGCAT_PROCS.clear()
        for p in procs:
            _kill_term_proc(p)
            stopped_procs += 1
        _broadcast_logcat_event("control_stop", {"stopped_procs": stopped_procs})
        return {"ok": True, "action": "stop", "stopped_procs": stopped_procs, "message": "Stopped Logcat stream."}

    if act == "clear":
        with _LOGCAT_SYNC_LOCK:
            cleared_lines = len(_LOGCAT_RING)
            _LOGCAT_RING.clear()
        adb_cleared = False
        adb = _resolve_adb_binary()
        if adb:
            cmd = [adb]
            if str(device or "").strip():
                cmd.extend(["-s", str(device).strip()])
            cmd.extend(["logcat", "-c"])
            try:
                p = subprocess.run(cmd, capture_output=True, timeout=5)
                adb_cleared = p.returncode == 0
            except Exception:
                adb_cleared = False
        _broadcast_logcat_event("control_clear", {"cleared_lines": cleared_lines, "adb_cleared": adb_cleared})
        return {
            "ok": True,
            "action": "clear",
            "cleared_lines": cleared_lines,
            "adb_cleared": adb_cleared,
            "message": f"Cleared {cleared_lines} buffered lines (adb -c: {adb_cleared}).",
        }

    if act == "set_filter":
        payload = {
            "tags": str(tags or "").strip(),
            "level": str(level or "").strip().upper(),
            "text": str(text or "").strip(),
        }
        _broadcast_logcat_event("control_filter", payload)
        return {"ok": True, "action": "set_filter", "message": "Updated Tab Logcat toolbar filters.", **payload}

    # cancel_watch
    wid = str(watch_id or "").strip() or "all"
    cancelled = cancel_logcat_watch(wid)
    _broadcast_logcat_event("control_cancel_watch", {"watch_id": wid, "cancelled": cancelled})
    return {"ok": True, "action": "cancel_watch", "watch_id": wid, "cancelled": cancelled}


def _logcat_logger() -> logging.Logger:
    """Return central rotating debug logger (`logs/telua_ai_debug.log`) for Logcat diagnostics."""
    try:
        try:
            from ai.ai_log import get_logger as _get_ai_logger
        except ImportError:
            from web.ai.ai_log import get_logger as _get_ai_logger
        return _get_ai_logger("logcat")
    except Exception:
        return logging.getLogger("telua.logcat")

DEFAULT_LOGCAT_FILTERS = [
    {
        "id": "rule-fatal",
        "name": "Fatal & Crashes",
        "enabled": True,
        "level": "E",
        "tag": "AndroidRuntime|DEBUG",
        "text": "FATAL|CRASH|Exception",
        "pid": "",
        "locked": True,
    },
    {
        "id": "rule-mediaservice",
        "name": "Media Service",
        "enabled": False,
        "level": "D",
        "tag": "MediaSession.*|MediaService",
        "text": "",
        "pid": "",
        "locked": True,
    },
    {
        "id": "rule-carservice",
        "name": "Car Service",
        "enabled": False,
        "level": "I",
        "tag": "CarService|CarProperty.*",
        "text": "",
        "pid": "",
        "locked": True,
    },
    {
        "id": "rule-oem",
        "name": "OEM Service",
        "enabled": False,
        "level": "D",
        "tag": "Oem.*",
        "text": "",
        "pid": "",
        "locked": True,
    },
    {
        "id": "rule-am",
        "name": "Activity Manager",
        "enabled": False,
        "level": "I",
        "tag": "ActivityManager|ActivityTaskManager",
        "text": "",
        "pid": "",
        "locked": True,
    },
]


def get_root() -> Path:
    """Dynamically get ROOT from telua_web if loaded, else fallback to toolkit root."""
    import sys
    if "telua_web" in sys.modules:
        tw = sys.modules["telua_web"]
        if hasattr(tw, "ROOT"):
            return tw.ROOT
    return Path(__file__).resolve().parent.parent


def get_filters_file() -> Path:
    """Resolve the ACTIVE logcat filter file based on current ROOT.

    Priority:
      1. config/overlay/logcat_filters.json — personal & private (git-ignored,
         backed up/restored by 'telua update' via PERSONAL_CONFIG_FILES).
      2. config/logcat_filters.json — shared template tracked in Git.
    """
    overlay = get_overlay_filters_file()
    if overlay.is_file():
        return overlay
    legacy_ov = get_root() / "config" / "overlay" / "logcat_filters.json"
    if legacy_ov.is_file():
        return legacy_ov
    return get_shared_filters_file()


def get_shared_filters_file() -> Path:
    """Shared (Git-tracked) template path: config/json/logcat_filters.json (legacy fallback: config/)."""
    new_p = get_root() / "config" / "json" / "logcat_filters.json"
    if new_p.is_file() or not (get_root() / "config" / "logcat_filters.json").is_file():
        return new_p
    return get_root() / "config" / "logcat_filters.json"


def get_overlay_filters_file() -> Path:
    """Personal (git-ignored) overlay path: config/overlay/json/logcat_filters.json."""
    return get_root() / "config" / "overlay" / "json" / "logcat_filters.json"


def _apply_shared_locked_defaults(rules):
    """Shared template rules default to locked=True (Web UI allows enable/disable
    only — no edit/delete) unless the rule explicitly sets locked=false."""
    out = []
    for rule in rules:
        if isinstance(rule, dict) and "locked" not in rule:
            rule = dict(rule, locked=True)
        out.append(rule)
    return out


def _migrate_shared_filters_to_overlay() -> None:
    """One-time migration: if the shared file has been customized (differs from
    DEFAULT_LOGCAT_FILTERS) and no personal overlay exists yet, copy it into
    config/overlay/ so user rules survive 'telua update' and never leak to Git."""
    overlay = get_overlay_filters_file()
    if overlay.is_file():
        return
    shared = get_shared_filters_file()
    if not shared.is_file():
        return
    try:
        with open(shared, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and data and data != DEFAULT_LOGCAT_FILTERS:
            data = _apply_shared_locked_defaults(data)
            overlay.parent.mkdir(parents=True, exist_ok=True)
            with open(overlay, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _resolve_adb_binary() -> Optional[str]:
    """Find the adb executable in PATH or standard Android SDK locations."""
    adb = shutil.which("adb")
    if adb:
        return adb
    candidates = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.append(os.path.join(local_app, "Android", "Sdk", "platform-tools", "adb.exe"))
        user_profile = os.environ.get("USERPROFILE", "")
        if user_profile:
            candidates.append(os.path.join(user_profile, "AppData", "Local", "Android", "Sdk", "platform-tools", "adb.exe"))
        candidates.extend([
            r"C:\Program Files (x86)\Android\android-sdk\platform-tools\adb.exe",
            r"C:\Android\platform-tools\adb.exe",
        ])
    else:
        home = os.path.expanduser("~")
        candidates.extend([
            os.path.join(home, "Android/Sdk/platform-tools/adb"),
            "/usr/bin/adb",
            "/usr/local/bin/adb",
        ])
    for cand in candidates:
        if os.path.isfile(cand) and (os.access(cand, os.X_OK) or os.name == "nt"):
            return cand
    return None


@logcat_bp.get("/api/logcat/status")
def api_logcat_status():
    """Return status of ADB binary, connected devices, and streaming state."""
    adb = _resolve_adb_binary()
    devices = adb_devices()
    with _ACTIVE_LOGCAT_LOCK:
        streaming = len(_ACTIVE_LOGCAT_PROCS) > 0
    return jsonify({
        "ok": True,
        "adb_available": bool(adb),
        "adb_path": adb or "",
        "devices": devices,
        "streaming": streaming,
    })


@logcat_bp.post("/api/logcat/stream")
def api_logcat_stream():
    """Stream live Android adb logcat output line-by-line."""
    adb = _resolve_adb_binary()
    if not adb:
        return jsonify({"ok": False, "error": "ADB executable not found in PATH or Android SDK locations."}), 400

    data = request.get_json(silent=True) or {}
    device = str(data.get("device", "")).strip()
    buffer = str(data.get("buffer", "")).strip()

    exec_args = [adb]
    if device:
        exec_args.extend(["-s", device])
    exec_args.extend(["logcat", "-v", "threadtime"])
    if buffer and buffer not in ("all", "default"):
        exec_args.extend(["-b", buffer])

    root = get_root()

    def generate():
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        proc = None
        log = _logcat_logger()
        t0 = time.monotonic()
        line_count = 0
        tail_lines: deque = deque(maxlen=5)
        stopped_by_client = False
        code = 0
        log.info(
            "[Logcat] START device=%s buffer=%s cmd=%s",
            device or "(default)",
            buffer or "default",
            " ".join(exec_args),
        )
        try:
            proc = subprocess.Popen(
                exec_args,
                shell=False,
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
                env=env,
                start_new_session=(os.name != "nt"),
            )
            with _ACTIVE_LOGCAT_LOCK:
                _ACTIVE_LOGCAT_PROCS.add(proc)
            if proc.stdout is not None:
                for line in iter(proc.stdout.readline, ""):
                    line_count += 1
                    stripped = line.strip()
                    if stripped:
                        tail_lines.append(stripped[:200])
                    _record_logcat_line(line, device=device, buffer=buffer or "default")
                    yield line
                proc.stdout.close()
            code = proc.wait()
            elapsed = time.monotonic() - t0
            if code != 0:
                log.error(
                    "[Logcat] EXITED_ABNORMAL pid=%s exit_code=%s elapsed=%.1fs lines=%d device=%s tail=%s",
                    proc.pid,
                    code,
                    elapsed,
                    line_count,
                    device or "(default)",
                    " | ".join(tail_lines) if tail_lines else "(empty)",
                )
            else:
                log.info(
                    "[Logcat] EXITED_OK pid=%s exit_code=0 elapsed=%.1fs lines=%d device=%s",
                    proc.pid,
                    elapsed,
                    line_count,
                    device or "(default)",
                )
        except GeneratorExit:
            stopped_by_client = True
            elapsed = time.monotonic() - t0
            log.info(
                "[Logcat] CLIENT_DISCONNECTED pid=%s elapsed=%.1fs lines=%d device=%s",
                proc.pid if proc is not None else "-",
                elapsed,
                line_count,
                device or "(default)",
            )
            raise
        except Exception as exc:
            elapsed = time.monotonic() - t0
            log.error(
                "[Logcat] CRASH elapsed=%.1fs lines=%d device=%s err=%s tail=%s",
                elapsed,
                line_count,
                device or "(default)",
                exc,
                " | ".join(tail_lines) if tail_lines else "(empty)",
                exc_info=True,
            )
            yield "\n[ERROR] Logcat streaming failed: %s\n" % exc
            code = 1
        finally:
            if proc is not None:
                with _ACTIVE_LOGCAT_LOCK:
                    _ACTIVE_LOGCAT_PROCS.discard(proc)
                if proc.poll() is None:
                    log.info("[Logcat] KILL_CLEANUP pid=%s client_closed=%s", proc.pid, stopped_by_client)
                    _kill_term_proc(proc)
        yield "\n__TELUA_LOGCAT_DONE__:%d\n" % (code or 0)

    return Response(
        stream_with_context(generate()),
        mimetype="text/plain; charset=utf-8",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


@logcat_bp.post("/api/logcat/stop")
def api_logcat_stop():
    """Stop active logcat streaming process and record stop/crash reason to debug log."""
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "user_stop").strip()[:80]
    err_msg = str(data.get("error") or "").strip()[:300]
    with _ACTIVE_LOGCAT_LOCK:
        procs = list(_ACTIVE_LOGCAT_PROCS)
        _ACTIVE_LOGCAT_PROCS.clear()
    pids = [getattr(p, "pid", None) for p in procs]
    for p in procs:
        _kill_term_proc(p)
    log = _logcat_logger()
    if err_msg:
        log.error("[Logcat] STOP_ON_ERROR reason=%s stopped=%d pids=%s error=%s", reason, len(procs), pids, err_msg)
    else:
        log.info("[Logcat] STOP reason=%s stopped=%d pids=%s", reason, len(procs), pids)
    return jsonify({"ok": True, "stopped": len(procs)})


@logcat_bp.post("/api/logcat/clear")
def api_logcat_clear():
    """Clear device circular logcat buffer via `adb logcat -c`."""
    adb = _resolve_adb_binary()
    if not adb:
        return jsonify({"ok": False, "error": "ADB binary not found."}), 400
    data = request.get_json(silent=True) or {}
    device = str(data.get("device", "")).strip()
    cmd = [adb]
    if device:
        cmd.extend(["-s", device])
    cmd.extend(["logcat", "-c"])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return jsonify({
            "ok": res.returncode == 0,
            "exit_code": res.returncode,
            "output": (res.stdout or "") + (res.stderr or ""),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@logcat_bp.get("/api/logcat/filters")
def api_logcat_filters_get():
    """Retrieve Logcat filter rules.

    Reads the personal overlay file (config/overlay/logcat_filters.json) when it
    exists; otherwise falls back to the shared template (config/logcat_filters.json)
    or built-in defaults. The response reports which source was used.
    """
    _migrate_shared_filters_to_overlay()
    filters_file = get_filters_file()
    rel_path = filters_file.relative_to(get_root()).as_posix() if filters_file.is_relative_to(get_root()) else str(filters_file)
    if filters_file.is_file():
        try:
            with open(filters_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                is_personal = filters_file == get_overlay_filters_file()
                if not is_personal:
                    data = _apply_shared_locked_defaults(data)
                return jsonify({"ok": True, "filters": data, "path": rel_path,
                                "personal": is_personal})
        except Exception:
            pass
    return jsonify({"ok": True, "filters": DEFAULT_LOGCAT_FILTERS, "path": rel_path,
                    "personal": False, "default": True})


@logcat_bp.post("/api/logcat/filters")
def api_logcat_filters_post():
    """Save Logcat filter rule array to the personal overlay file
    config/overlay/logcat_filters.json (git-ignored, preserved by 'telua update').

    Optional body flag {"shared": true} writes the shared template
    config/logcat_filters.json instead (for maintainers publishing defaults).
    """
    data = request.get_json(silent=True)
    if data is None:
        return jsonify({"ok": False, "error": "Invalid JSON body"}), 400
    filters = data if isinstance(data, list) else data.get("filters")
    if not isinstance(filters, list):
        return jsonify({"ok": False, "error": "'filters' must be a JSON array"}), 400

    use_shared = bool(isinstance(data, dict) and data.get("shared"))
    filters_file = get_shared_filters_file() if use_shared else get_overlay_filters_file()
    filters_file.parent.mkdir(parents=True, exist_ok=True)
    rel_path = filters_file.relative_to(get_root()).as_posix() if filters_file.is_relative_to(get_root()) else str(filters_file)
    try:
        with open(filters_file, "w", encoding="utf-8") as f:
            json.dump(filters, f, indent=2, ensure_ascii=False)
        return jsonify({"ok": True, "count": len(filters), "path": rel_path,
                        "personal": not use_shared})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@logcat_bp.get("/api/logcat/snapshot")
def api_logcat_snapshot():
    """Return filtered snapshot from the live Tab Logcat ring-buffer (or adb logcat -d fallback)."""
    tags = str(request.args.get("tags") or "").strip()
    level = str(request.args.get("level") or "").strip()
    grep = str(request.args.get("grep") or "").strip()
    device = str(request.args.get("device") or "").strip()
    try:
        max_lines = int(request.args.get("max_lines") or 150)
    except (TypeError, ValueError):
        max_lines = 150
    res = read_logcat_snapshot(tags=tags, level=level, grep=grep, max_lines=max_lines, device=device)
    return jsonify(res), (200 if res.get("ok") else 400)


@logcat_bp.get("/api/logcat/watches")
def api_logcat_watches_list():
    with _LOGCAT_SYNC_LOCK:
        items = [
            {
                "watch_id": w["watch_id"],
                "pattern": w["pattern"],
                "note": w["note"],
                "status": w["status"],
                "context_lines": w["context_lines"],
                "timeout_s": w["timeout_s"],
            }
            for w in _LOGCAT_WATCHES.values()
        ]
    return jsonify({"ok": True, "watches": items})


@logcat_bp.post("/api/logcat/watches")
def api_logcat_watches_create():
    data = request.get_json(silent=True) or {}
    watch, err = register_logcat_watch(
        pattern=str(data.get("pattern") or ""),
        context_lines=data.get("context_lines", 25),
        timeout_s=data.get("timeout_s", 300),
        note=str(data.get("note") or ""),
    )
    if err or not watch:
        return jsonify({"ok": False, "error": err or "Invalid watch"}), 400
    return jsonify({"ok": True, "watch": watch})


@logcat_bp.delete("/api/logcat/watches/<watch_id>")
def api_logcat_watches_delete(watch_id: str):
    ok = cancel_logcat_watch(watch_id)
    return jsonify({"ok": ok}), (200 if ok else 404)


@logcat_bp.post("/api/logcat/control")
def api_logcat_control():
    """Control Tab Logcat (status / start / stop / clear / set_filter / cancel_watch)."""
    data = request.get_json(silent=True) or {}
    res = control_logcat(
        action=str(data.get("action") or ""),
        device=str(data.get("device") or ""),
        buffer=str(data.get("buffer") or ""),
        tags=str(data.get("tags") or ""),
        level=str(data.get("level") or ""),
        text=str(data.get("text") or ""),
        watch_id=str(data.get("watch_id") or ""),
    )
    return jsonify(res), (200 if res.get("ok") else 400)


@logcat_bp.get("/api/logcat/events")
def api_logcat_events():
    """SSE stream for Logcat AI watches (auto-start Tab Logcat & trigger AI callbacks on pattern match)."""
    sub_q: queue.Queue = queue.Queue(maxsize=200)
    with _LOGCAT_SUB_LOCK:
        _LOGCAT_SUBSCRIBERS.append(sub_q)

    def generate():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    msg = sub_q.get(timeout=20.0)
                    yield f"event: {msg['event']}\ndata: {json.dumps(msg['data'], ensure_ascii=False)}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            with _LOGCAT_SUB_LOCK:
                if sub_q in _LOGCAT_SUBSCRIBERS:
                    _LOGCAT_SUBSCRIBERS.remove(sub_q)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
