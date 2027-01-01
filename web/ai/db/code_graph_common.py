"""Shared constants, sync state, and logger for Telua Code Graph."""

from __future__ import annotations

import threading
from typing import Any, Dict, Set

CODE_GRAPH_EXTENSIONS: Set[str] = {
    ".py",
    ".java",
    ".kt",
    ".kts",
    ".aidl",
    ".cpp",
    ".cc",
    ".cxx",
    ".c",
    ".h",
    ".hpp",
    ".js",
    ".ts",
    ".mjs",
}

_SKIP_DIR_NAMES: Set[str] = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "_build",
    "build",
    "dist",
    ".gradle",
    ".idea",
    "out",
}

_CONTROL_KEYWORDS: Set[str] = {
    "if", "for", "while", "switch", "catch", "synchronized", "return", "throw",
    "new", "sizeof", "typeof", "super", "this", "else", "try", "when", "assert",
    "print", "len", "range", "str", "int", "float", "bool", "list", "dict", "set",
}

_GENERIC_METHOD_NAMES: Set[str] = {
    "init", "start", "stop", "run", "release", "close", "reset", "clear",
    "build", "create", "update", "setup", "teardown", "dispose", "destroy",
    "oncreate", "ondestroy", "onresume", "onpause", "tostring", "equals",
    "hashcode", "getinstance", "log", "d", "i", "w", "e", "v",
}

_PRIMITIVE_TYPES: Set[str] = {
    "int", "long", "float", "double", "boolean", "byte", "short", "char", "void",
    "String", "Object", "List", "Map", "Set", "Optional", "Handler", "Context", "Intent",
    "var", "return", "throw", "package", "import",
}

_GRAPH_SYNC_LOCK = threading.Lock()
_GRAPH_SYNC_STATE: Dict[str, Any] = {"running": False, "last_run": "", "last_summary": {}}


def _cg_logger():
    """Return central rotating logger (`logs/telua_ai_debug.log`) for Code Graph."""
    try:
        from ..ai_log import get_logger as _get_ai_logger
        return _get_ai_logger("code_graph")
    except Exception:
        import logging
        return logging.getLogger("telua.ai.code_graph")
