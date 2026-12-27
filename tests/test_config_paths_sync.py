#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
"""Contract unit tests verifying Backend (Python) <-> Frontend (JS/HTML) sync:
  1. Private & overlay config paths stay consistent across Python, JS, HTML & .gitignore.
  2. Every `/api/...` endpoint called by frontend JS exists in Python Flask routes.
  3. Every AI Agent tool in TOOL_SCHEMAS has a matching executor in TOOL_EXECUTORS.
"""

import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
STATIC_DIR = WEB_DIR / "static"
JS_DIR = STATIC_DIR / "js"

if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))


def _read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="ignore")


def _extract_backend_api_routes() -> set:
    """Extract all `/api/...` route patterns declared across web/*.py and web/ai/*.py."""
    route_re = re.compile(
        r'@\w+\.(?:route|get|post|put|patch|delete)\(\s*["\'](/api/[^"\']+)["\']'
    )
    routes = set()
    py_files = list(WEB_DIR.glob("*.py")) + list((WEB_DIR / "ai").rglob("*.py"))
    for pf in py_files:
        for m in route_re.finditer(_read_text(pf)):
            routes.add(m.group(1))
    return routes


def _route_to_regex(route: str) -> re.Pattern:
    """Convert Flask route `/api/tasks/<task_id>/comments` into a regex matcher."""
    escaped = re.escape(route)
    # Replace escaped `<...>` placeholders with a single path-segment wildcard
    pattern = re.sub(r"<[^>]+>", r"[^/]+", escaped)
    return re.compile(r"^" + pattern + r"$")


def _extract_frontend_api_calls() -> list:
    """Extract `(filename, lineno, normalized_api_path, raw)` for all `/api/...` calls in web/static/js/*.js."""
    # Matches `/api/...` inside single, double, or backtick strings (including `${encodeURIComponent(x)}`)
    url_re = re.compile(r'["\'`](/api/(?:[^"\'`\s?])+)["\'`?]')
    calls = []
    for jf in sorted(JS_DIR.rglob("*.js")):
        rel_name = jf.relative_to(JS_DIR).as_posix()
        for lineno, line in enumerate(_read_text(jf).splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            for m in url_re.finditer(line):
                raw_url = m.group(1)
                path = raw_url.split("?", 1)[0].rstrip("/")
                # Normalize JS template expressions `${...}` to a placeholder segment
                # A trailing `${q}` / `${qs}` glued to a path segment is a query-string suffix
                # (e.g. `/folders${q}`), not a path segment: drop it before normalizing.
                path = re.sub(r"(?<=[A-Za-z0-9_\-])\$\{[^}]+\}$", "", path)
                norm = re.sub(r"\$\{[^}]+\}", "VAR", path)
                # Skip prefix-only fragments like `/api/tasks/` concatenated via `+`
                if raw_url.endswith("/") and ("+" in line[m.end():m.end() + 10]):
                    continue
                calls.append((rel_name, lineno, norm, raw_url))
    return calls


class TestConfigPathsSync(unittest.TestCase):
    """Ensure config file paths in Python backend match HTML/JS frontend & .gitignore."""

    def test_private_ai_config_paths_match_backend_and_frontend(self):
        from ai.ai_notify import _notify_cfg_file
        from ai.ai_email import _email_cfg_file
        from ai.ai_teams import _teams_cfg_file
        from ai.ai_gerrit import _gerrit_cfg_file
        from ai.telua_mcp_skill import _github_token_file
        from ai.db import _vectordb_cfg_file

        index_html = _read_text(STATIC_DIR / "index.html")
        ai_js_combined = "\n".join(_read_text(p) for p in sorted((JS_DIR / "ai").glob("*.js")))
        combined_ui = index_html + "\n" + ai_js_combined

        checks = [
            ("ai_notify.json", _notify_cfg_file()),
            ("ai_email.json", _email_cfg_file()),
            ("ai_teams.json", _teams_cfg_file()),
            ("ai_gerrit.json", _gerrit_cfg_file()),
            ("github_token.json", _github_token_file()),
            ("ai_vectordb.json", _vectordb_cfg_file()),
        ]
        for label, abs_path in checks:
            rel_path = abs_path.resolve().relative_to(ROOT.resolve()).as_posix()
            self.assertTrue(
                rel_path.startswith("config/overlay/"),
                f"{label} must live under config/overlay/ (got {rel_path})",
            )
            self.assertIn(
                rel_path,
                combined_ui,
                f"Frontend UI (index.html / tab_ai.js) does not reference backend path '{rel_path}'",
            )

    def test_overlay_upload_paths_match_index_html_and_backend(self):
        aosp_py = _read_text(WEB_DIR / "telua_web_aosp.py")
        index_html = _read_text(STATIC_DIR / "index.html")
        tab_aosp_js = _read_text(JS_DIR / "tab_aosp.js")

        # Backend must route const_my_cli.config -> config/overlay/cli/
        self.assertIn('config/overlay/cli/{target_name}', aosp_py)
        # Frontend tooltip must reflect config/overlay/cli/
        self.assertIn("Upload const_my_cli.config to config/overlay/cli/", index_html)
        self.assertIn("Upload apk_overlays.config to config/overlay/", index_html)
        # Frontend toast must use backend-returned data.path
        self.assertIn("data.path", tab_aosp_js)

    def test_gitignore_protects_all_private_overlay_configs(self):
        gitignore = _read_text(ROOT / ".gitignore")
        required_patterns = [
            "config/overlay/*.config",
            "config/overlay/*.json",
            "config/overlay/cli/*.config",
            "config/overlay/json/*.json",
            "config/overlay/ai_agent/*",
        ]
        for pat in required_patterns:
            self.assertIn(
                pat,
                gitignore,
                f".gitignore is missing required privacy rule: {pat}",
            )

    def test_frontend_api_endpoints_exist_in_backend(self):
        backend_routes = _extract_backend_api_routes()
        self.assertGreater(len(backend_routes), 20, "Failed to extract backend /api/ routes")
        compiled = [_route_to_regex(r.rstrip("/")) for r in backend_routes]

        missing = []
        for fname, lineno, norm, raw_url in _extract_frontend_api_calls():
            if not any(rx.match(norm) for rx in compiled):
                missing.append(f"{fname}:{lineno} -> {raw_url} (normalized: {norm})")

        self.assertEqual(
            missing,
            [],
            "Frontend JS calls /api/ endpoints not found in Python backend:\n  "
            + "\n  ".join(missing),
        )

    def test_ai_agent_tool_schemas_match_executors(self):
        from ai.agent_tools import TOOL_EXECUTORS, TOOL_SCHEMAS

        schema_names = {t["function"]["name"] for t in TOOL_SCHEMAS}
        executor_names = set(TOOL_EXECUTORS.keys())
        self.assertEqual(
            schema_names,
            executor_names,
            f"Mismatch between TOOL_SCHEMAS and TOOL_EXECUTORS: "
            f"only_in_schema={schema_names - executor_names}, "
            f"only_in_executors={executor_names - schema_names}",
        )


if __name__ == "__main__":
    unittest.main()
