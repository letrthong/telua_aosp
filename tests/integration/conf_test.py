#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# tests/integration/conf_test.py — Shared config for Telua Integration Tests.
#
# Priority order:
#   1. Environment variables: TELUA_TEST_BASE_URL / TELUA_MCP_URL / TELUA_MCP_TOKEN
#   2. Local git-ignored override file: tests/integration/conf_test.local.py
#      (put your LAN IP there, e.g. BASE_URL = "http://192.168.x.x:8788")
#   3. Default: http://127.0.0.1:8788
# ==============================================================================

import os
import sys

LINUX_BASE_URL = "http://127.0.0.1:8788"
WINDOWS_BASE_URL = "http://127.0.0.1:8788"  # Override in git-ignored conf_test.local.py
BASE_URL = WINDOWS_BASE_URL if sys.platform.startswith("win") else LINUX_BASE_URL
MCP_TOKEN = ""
HTTP_TIMEOUT_S = 10

_LOCAL_TEMPLATE = """# Local git-ignored integration test target (auto-generated, never committed to Git)
# Automatically picks LINUX_BASE_URL on Linux and WINDOWS_BASE_URL on Windows.
LINUX_BASE_URL = "http://127.0.0.1:8788"
WINDOWS_BASE_URL = "http://127.0.0.1:8788"  # Change to your Linux server LAN IP, e.g. http://192.168.x.x:8788
MCP_TOKEN = ""
HTTP_TIMEOUT_S = 10
"""

# Load optional git-ignored personal override (conf_test.local.py); auto-generate template if missing
try:
    import importlib.util
    from pathlib import Path

    _local_cfg = Path(__file__).resolve().parent / "conf_test.local.py"
    if not _local_cfg.is_file():
        try:
            _local_cfg.write_text(_LOCAL_TEMPLATE, encoding="utf-8")
        except OSError:
            pass
    if _local_cfg.is_file():
        _spec = importlib.util.spec_from_file_location("_telua_conf_test_local", str(_local_cfg))
        if _spec and _spec.loader:
            _mod = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
            if getattr(_mod, "LINUX_BASE_URL", None):
                LINUX_BASE_URL = str(_mod.LINUX_BASE_URL).strip().rstrip("/")
            if getattr(_mod, "WINDOWS_BASE_URL", None):
                WINDOWS_BASE_URL = str(_mod.WINDOWS_BASE_URL).strip().rstrip("/")
            if getattr(_mod, "BASE_URL", None):
                BASE_URL = str(_mod.BASE_URL).strip().rstrip("/")
            else:
                BASE_URL = WINDOWS_BASE_URL if sys.platform.startswith("win") else LINUX_BASE_URL
            if getattr(_mod, "MCP_TOKEN", None) is not None:
                MCP_TOKEN = str(_mod.MCP_TOKEN).strip()
            if getattr(_mod, "HTTP_TIMEOUT_S", None):
                HTTP_TIMEOUT_S = int(_mod.HTTP_TIMEOUT_S)
except Exception:
    pass

# Environment variables always win if explicitly provided
if os.environ.get("TELUA_TEST_BASE_URL"):
    BASE_URL = str(os.environ["TELUA_TEST_BASE_URL"]).strip().rstrip("/")
if os.environ.get("TELUA_MCP_TOKEN"):
    MCP_TOKEN = str(os.environ["TELUA_MCP_TOKEN"]).strip()


def get_base_url() -> str:
    return BASE_URL.rstrip("/")


def get_mcp_url() -> str:
    env_mcp = str(os.environ.get("TELUA_MCP_URL") or "").strip()
    if env_mcp:
        return env_mcp
    return f"{get_base_url()}/mcp"


def get_auth_headers() -> dict:
    return {"Authorization": f"Bearer {MCP_TOKEN}"} if MCP_TOKEN else {}
