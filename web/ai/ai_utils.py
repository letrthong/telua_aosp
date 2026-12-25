#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
# web/ai/ai_utils.py — Shared pure-stdlib helper utilities for web/ai/**/*.py.
#
# Consolidates helpers previously duplicated across multiple modules:
#   - detect_available_ram_gb() / detect_free_ram_gb()
#   - now_iso()
#   - mask_secret()
#   - strip_html()
#   - slugify()
# ==============================================================================

import html
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Tuple


def detect_available_ram_gb(default_avail_gb: float = 8.0, default_total_gb: float = 16.0) -> Tuple[float, float]:
    """Return (available_gb, total_gb) without requiring psutil (Linux /proc/meminfo & Windows)."""
    # 1. Linux /proc/meminfo (fast, zero deps)
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            vals: Dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].rstrip(":") in ("MemTotal", "MemAvailable", "MemFree"):
                    vals[parts[0].rstrip(":")] = int(parts[1])  # kB
            tot_kb = vals.get("MemTotal", 0)
            avail_kb = vals.get("MemAvailable") or vals.get("MemFree", 0)
            if tot_kb > 0:
                return round(avail_kb / (1024.0 * 1024.0), 1), round(tot_kb / (1024.0 * 1024.0), 1)
    except Exception:
        pass
    # 2. Windows GlobalMemoryStatusEx
    if os.name == "nt":
        try:
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            ms = _MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                gb = 1024.0 ** 3
                return round(ms.ullAvailPhys / gb, 1), round(ms.ullTotalPhys / gb, 1)
        except Exception:
            pass
    return float(default_avail_gb), float(default_total_gb)


def detect_free_ram_gb(default_gb: float = 8.0) -> float:
    """Return available RAM in GB (convenience wrapper over detect_available_ram_gb)."""
    avail, _total = detect_available_ram_gb(default_avail_gb=default_gb)
    return avail


def now_iso(*, utc: bool = False) -> str:
    """Return current timestamp in ISO-8601 format (local by default, or UTC 'Z' when utc=True)."""
    if utc:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.now().isoformat(timespec="seconds")


def mask_secret(token: str, *, show_prefix: int = 6, show_suffix: int = 4) -> str:
    """Mask an API key / token for safe display in UI and API responses."""
    t = str(token or "").strip()
    if not t:
        return ""
    if show_prefix <= 0:
        return ("*" * min(len(t), 8) + t[-show_suffix:]) if len(t) > (show_suffix + 2) else "****"
    if len(t) <= (show_prefix + show_suffix):
        return "*" * len(t)
    return t[:show_prefix] + "..." + t[-show_suffix:]


def strip_html(raw_html: str, *, preserve_newlines: bool = False) -> str:
    """Strip HTML tags/scripts/styles and unescape entities."""
    txt = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", str(raw_html or ""))
    if preserve_newlines:
        txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.IGNORECASE)
        txt = re.sub(r"</p\s*>", "\n", txt, flags=re.IGNORECASE)
        txt = re.sub(r"(?s)<[^>]+>", " ", txt)
        txt = html.unescape(txt)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
        return "\n".join(ln for ln in lines if ln).strip()
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def slugify(raw: str, *, sep: str = "_", fallback_prefix: str = "item", max_len: int = 64) -> str:
    """Normalize arbitrary text into a safe filesystem/URL slug."""
    if sep == "-":
        s = re.sub(r"[^a-zA-Z0-9]+", "-", str(raw or "").strip().lower()).strip("-")
        if not s:
            s = f"{fallback_prefix}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        return s[:max_len].strip("-") or fallback_prefix
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or "").strip().lower()).strip("_-")
    if not s:
        s = f"{fallback_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    return s[:max_len]
