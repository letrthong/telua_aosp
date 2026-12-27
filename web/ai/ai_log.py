#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
# web/ai/ai_log.py — Central rotating logger for Telua Web AI & MCP modules.
#
# - Writes structured logs to `<repo>/logs/telua_ai_debug.log` (or TELUA_AI_LOG_FILE)
#   using RotatingFileHandler (5 MB x 3 backups) so long-running servers and
#   large AOSP VectorDB syncs never grow log files unboundedly.
# - Controlled via TELUA_LOG_LEVEL (DEBUG | INFO | WARNING | ERROR, default INFO).
# - Safe under unittest/pytest (skips touching repo log file when TELUA_AI_LOG_FILE
#   is not explicitly set during tests unless requested).
# ==============================================================================

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

try:
    from .ai_defaults import REPO_ROOT
except ImportError:
    from ai_defaults import REPO_ROOT

DEFAULT_LOG_DIR = REPO_ROOT / "logs"
DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_LOG_BACKUP_COUNT = 3
_LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_SETUP_LOCK = threading.Lock()
_ROOT_LOGGER_NAME = "telua.ai"
_INITIALIZED = False
_ACTIVE_LOG_PATH: Optional[Path] = None


class _AutoReopenRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that transparently reopens the file if deleted or replaced mid-run."""

    def __init__(self, filename, **kwargs):
        self._cur_dev_ino = None
        super().__init__(filename, **kwargs)
        self._refresh_stat()

    def _refresh_stat(self) -> None:
        if self.stream is not None:
            try:
                st = os.fstat(self.stream.fileno())
                self._cur_dev_ino = (st.st_dev, st.st_ino)
                return
            except OSError:
                pass
        self._cur_dev_ino = None

    def _reopen_if_missing_or_replaced(self) -> None:
        if self.stream is None:
            return
        need_reopen = False
        try:
            st = os.stat(self.baseFilename)
            if self._cur_dev_ino is not None and (st.st_dev, st.st_ino) != self._cur_dev_ino:
                need_reopen = True
        except FileNotFoundError:
            need_reopen = True
        except OSError:
            return
        if need_reopen:
            try:
                self.stream.flush()
            except OSError:
                pass
            try:
                self.stream.close()
            except OSError:
                pass
            self.stream = None
            try:
                Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
                self.stream = self._open()
                self._refresh_stat()
            except OSError:
                self._cur_dev_ino = None

    def doRollover(self) -> None:
        super().doRollover()
        self._refresh_stat()

    def emit(self, record: logging.LogRecord) -> None:
        self._reopen_if_missing_or_replaced()
        super().emit(record)


def _resolve_log_level() -> int:
    raw = str(os.environ.get("TELUA_LOG_LEVEL") or "INFO").strip().upper()
    return getattr(logging, raw, logging.INFO)


def resolve_log_dir() -> Path:
    """Return the debug logs directory (`<repo>/logs`, created on demand)."""
    env_d = str(os.environ.get("TELUA_LOG_DIR") or "").strip()
    if env_d:
        return Path(env_d).expanduser()
    return DEFAULT_LOG_DIR


def resolve_log_file(explicit_path: Optional[Path] = None) -> Path:
    """Return the target rotating log file path (`<repo>/logs/telua_ai_debug.log`)."""
    if explicit_path is not None:
        return Path(explicit_path)
    env_p = str(os.environ.get("TELUA_AI_LOG_FILE") or "").strip()
    if env_p:
        return Path(env_p).expanduser()
    return resolve_log_dir() / "telua_ai_debug.log"


def configure_ai_logging(
    log_file: Optional[Path] = None,
    *,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
    force: bool = False,
) -> logging.Logger:
    """Initialize the root `telua.ai` logger with RotatingFileHandler (idempotent)."""
    global _INITIALIZED, _ACTIVE_LOG_PATH
    with _SETUP_LOCK:
        root = logging.getLogger(_ROOT_LOGGER_NAME)
        if _INITIALIZED and not force:
            return root

        if force:
            for h in list(root.handlers):
                try:
                    h.close()
                except Exception:
                    pass
                root.removeHandler(h)

        level = _resolve_log_level()
        root.setLevel(level)
        root.propagate = False
        fmt = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

        target = resolve_log_file(log_file)
        file_attached = False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fh = _AutoReopenRotatingFileHandler(
                str(target),
                maxBytes=max(1024, int(max_bytes)),
                backupCount=max(1, int(backup_count)),
                encoding="utf-8",
            )
            fh.setLevel(level)
            fh.setFormatter(fmt)
            root.addHandler(fh)
            _ACTIVE_LOG_PATH = target
            file_attached = True
        except OSError:
            _ACTIVE_LOG_PATH = None

        # Always keep a lightweight stderr handler for warnings/errors (or if file handler failed)
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(level if not file_attached else logging.WARNING)
        sh.setFormatter(fmt)
        root.addHandler(sh)

        _INITIALIZED = True
        return root


def get_logger(name: str = "") -> logging.Logger:
    """Return a child logger under `telua.ai` (auto-configures rotating handler once)."""
    configure_ai_logging()
    clean = str(name or "").strip()
    if not clean or clean == _ROOT_LOGGER_NAME:
        return logging.getLogger(_ROOT_LOGGER_NAME)
    if clean.startswith(_ROOT_LOGGER_NAME + "."):
        return logging.getLogger(clean)
    short = clean.rsplit(".", 1)[-1]
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{short}")


def get_active_log_path() -> Optional[Path]:
    return _ACTIVE_LOG_PATH
