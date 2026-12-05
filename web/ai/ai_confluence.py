#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# ai_confluence.py — Internal Confluence Wiki Integration for Telua AI Agent
#   - Authenticates via Personal Access Token (PAT) Bearer header
#     (Confluence Data Center / Server — typical for internal corporate wikis)
#   - Live search via REST API: /rest/api/content/search?cql=...
#   - Full-page fetch: /rest/api/content/{id}?expand=body.storage,version,space
#   - Local cache mirror: ai_agent/data/confluence_cache/<source_id>/*.md
#     (indexed into ChromaDB by the standard MCP sync pipeline — zero pipeline changes)
#   - Optional verify_ssl: false for internal corporate CAs
#
# Config stored privately in: config/overlay/ai_agent/ai_confluence.json (git-ignored)
# Uses Python stdlib only (urllib.request, ssl, json, html.parser) — zero extra deps.
# ==============================================================================

import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Optional, Tuple

from .ai_config_paths import overlay_file as _ai_overlay_file
from .ai_notify import _mask_secret

_CONFLUENCE_LOCK = threading.Lock()

_DEFAULT_CONFLUENCE_CFG = {
    "enabled": False,
    "base_url": "",          # e.g. https://wiki.company.com (no trailing slash)
    "pat_token": "",         # Personal Access Token (Bearer)
    "verify_ssl": True,
    "cql": "",               # Optional global CQL filter, e.g. 'space=DOC AND label=platform'
    "project_filters": [],   # List of multi-project filter rules combined with OR
    "max_pages": 2000,       # Safety limit for full-site cache sync
    "max_page_kb": 512,      # Skip pages larger than this (KB) when caching
    "cache_ttl_hours": 168,  # 7 days (1 week): re-fetch & prune expired pages older than this
}

# Safety limits (lesson learned from the 3.1M-file AOSP tree freeze)
MAX_PAGES_HARD_LIMIT = 5000
MAX_RESULTS_PER_SEARCH = 25
FETCH_TIMEOUT_S = 20
CACHE_SLEEP_BETWEEN_PAGES_S = 0.05  # be gentle with the internal wiki


def _confluence_cfg_file() -> Path:
    return _ai_overlay_file("ai_confluence.json")


def get_ai_confluence_config() -> dict:
    """Load private Confluence config from config/overlay/ai_agent/ai_confluence.json."""
    with _CONFLUENCE_LOCK:
        p = _confluence_cfg_file()
        cfg = dict(_DEFAULT_CONFLUENCE_CFG)
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass
        return cfg


def _extract_confluence_page_id(raw: str) -> str:
    """Extract numeric Confluence page ID from either a raw ID or a pasted Confluence page URL."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return s
    for pat in (r"[?&]pageId=(\d+)", r"/pages/(\d+)\b", r"\b(\d{5,12})\b"):
        m = re.search(pat, s, flags=re.IGNORECASE)
        if m:
            return m.group(1)
    return ""


def _cql_quote(val: str) -> str:
    return str(val or "").replace("\\", "\\\\").replace('"', '\\"')


def _normalize_project_filters(raw_list) -> List[dict]:
    if not isinstance(raw_list, list):
        return []
    out: List[dict] = []
    seen_ids = set()
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            continue
        fid = str(item.get("id") or f"pf_{idx + 1}").strip()[:48]
        if not fid or fid in seen_ids:
            fid = f"pf_{idx + 1}_{len(out)}"
        seen_ids.add(fid)
        name = str(item.get("name") or "").strip()[:80]
        space = str(item.get("space") or "").strip()[:64]
        ancestor_id = _extract_confluence_page_id(item.get("ancestor_id") or "")
        title_contains = str(item.get("title_contains") or "").strip()[:120]
        label = str(item.get("label") or "").strip()[:64]
        custom_cql = str(item.get("custom_cql") or "").strip()[:300]
        if not any((space, ancestor_id, title_contains, label, custom_cql)):
            continue
        out.append({
            "id": fid,
            "name": name or space or title_contains or (f"Page #{ancestor_id}" if ancestor_id else label or "Project Filter"),
            "enabled": bool(item.get("enabled", True)),
            "space": space,
            "ancestor_id": ancestor_id,
            "title_contains": title_contains,
            "label": label,
            "custom_cql": custom_cql,
        })
    return out[:50]


def build_confluence_filter_cql(cfg: dict) -> str:
    """Build combined CQL from enabled multi-project filters (OR) + optional global `cql` (AND)."""
    filters = _normalize_project_filters((cfg or {}).get("project_filters") or [])
    project_clauses: List[str] = []
    for pf in filters:
        if not pf.get("enabled", True):
            continue
        parts: List[str] = []
        if pf.get("space"):
            parts.append(f'space = "{_cql_quote(pf["space"])}"')
        if pf.get("ancestor_id"):
            parts.append(f'ancestor = {pf["ancestor_id"]}')
        if pf.get("title_contains"):
            parts.append(f'title ~ "{_cql_quote(pf["title_contains"])}"')
        if pf.get("label"):
            parts.append(f'label = "{_cql_quote(pf["label"])}"')
        if pf.get("custom_cql"):
            parts.append(f'({pf["custom_cql"]})')
        if parts:
            clause = " AND ".join(parts)
            project_clauses.append(f"({clause})" if len(parts) > 1 else clause)

    global_cql = str((cfg or {}).get("cql") or "").strip()
    combined_parts: List[str] = []
    if project_clauses:
        proj_expr = " OR ".join(project_clauses)
        combined_parts.append(f"({proj_expr})" if len(project_clauses) > 1 else proj_expr)
    if global_cql:
        combined_parts.append(f"({global_cql})")
    return " AND ".join(combined_parts)


def get_ai_confluence_public_config() -> dict:
    """Return Confluence config safe for UI display (PAT masked)."""
    cfg = get_ai_confluence_config()
    tok = str(cfg.get("pat_token") or "")
    pfilters = _normalize_project_filters(cfg.get("project_filters") or [])
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "base_url": str(cfg.get("base_url") or ""),
        "has_token": bool(tok),
        "pat_token_masked": _mask_secret(tok),
        "verify_ssl": bool(cfg.get("verify_ssl", True)),
        "cql": str(cfg.get("cql") or ""),
        "project_filters": pfilters,
        "effective_cql": build_confluence_filter_cql({**cfg, "project_filters": pfilters}),
        "max_pages": int(cfg.get("max_pages") or _DEFAULT_CONFLUENCE_CFG["max_pages"]),
        "cache_ttl_hours": float(cfg.get("cache_ttl_hours") or _DEFAULT_CONFLUENCE_CFG["cache_ttl_hours"]),
        "cache_stats": get_confluence_cache_stats(float(cfg.get("cache_ttl_hours") or _DEFAULT_CONFLUENCE_CFG["cache_ttl_hours"])),
    }


def save_ai_confluence_config(updates: dict) -> dict:
    """Persist Confluence configuration into config/overlay/ai_agent/ai_confluence.json."""
    if not isinstance(updates, dict):
        return get_ai_confluence_config()
    with _CONFLUENCE_LOCK:
        p = _confluence_cfg_file()
        cfg = dict(_DEFAULT_CONFLUENCE_CFG)
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass

        if "enabled" in updates:
            cfg["enabled"] = bool(updates["enabled"])
        if "verify_ssl" in updates:
            cfg["verify_ssl"] = bool(updates["verify_ssl"])
        if "base_url" in updates:
            cfg["base_url"] = str(updates["base_url"] or "").strip().rstrip("/")
        if "cql" in updates:
            cfg["cql"] = str(updates["cql"] or "").strip()
        if "project_filters" in updates and isinstance(updates["project_filters"], list):
            cfg["project_filters"] = _normalize_project_filters(updates["project_filters"])
        if "max_pages" in updates:
            try:
                cfg["max_pages"] = max(1, min(int(updates["max_pages"]), MAX_PAGES_HARD_LIMIT))
            except (TypeError, ValueError):
                pass
        if "cache_ttl_hours" in updates:
            try:
                cfg["cache_ttl_hours"] = max(0.5, min(float(updates["cache_ttl_hours"]), 720.0))
            except (TypeError, ValueError):
                pass
        if updates.get("clear_token"):
            cfg["pat_token"] = ""
        elif "pat_token" in updates and str(updates["pat_token"] or "").strip():
            cfg["pat_token"] = str(updates["pat_token"]).strip()

        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return cfg


def _resolve_confluence_creds(
    base_url: Optional[str] = None,
    pat_token: Optional[str] = None,
    verify_ssl: Optional[bool] = None,
) -> Tuple[dict, str]:
    cfg = get_ai_confluence_config()
    url = (base_url or "").strip().rstrip("/") or str(cfg.get("base_url") or "").strip().rstrip("/")
    tok = (pat_token or "").strip() or str(cfg.get("pat_token") or "").strip()
    vssl = bool(cfg.get("verify_ssl", True)) if verify_ssl is None else bool(verify_ssl)
    if not url:
        return {}, "Missing Confluence Server URL (e.g. https://wiki.company.com)."
    if not url.startswith(("https://", "http://")):
        return {}, "Confluence URL must start with https:// (or http://)."
    if not tok:
        return {}, "Missing Personal Access Token (generate in Confluence -> Settings -> Personal Access Tokens)."
    return {"base_url": url, "pat_token": tok, "verify_ssl": vssl}, ""


def _confluence_request(
    path: str,
    creds: dict,
    method: str = "GET",
    payload: Optional[dict] = None,
) -> Tuple[bool, object, str]:
    """Call Confluence REST API with Bearer PAT auth."""
    base = creds["base_url"].rstrip("/")
    rel = path if path.startswith("/") else f"/{path}"
    url = f"{base}{rel}"

    headers = {
        "Authorization": f"Bearer {creds['pat_token']}",
        "Accept": "application/json",
        "User-Agent": "Telua-AI-Agent",
    }
    body_bytes = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=UTF-8"
        body_bytes = json.dumps(payload).encode("utf-8")

    ctx = ssl.create_default_context()
    if not creds.get("verify_ssl", True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=FETCH_TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, (json.loads(raw) if raw.strip() else {}), ""
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False, {}, "HTTP 401 Unauthorized: check Personal Access Token (PAT)."
        if exc.code == 403:
            return False, {}, f"HTTP 403 Forbidden: account lacks permission for this space/page."
        return False, {}, f"Confluence HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        hint = " (Hint: if using an internal corporate CA, uncheck 'Verify SSL'.)" if "CERTIFICATE_VERIFY_FAILED" in str(exc) else ""
        return False, {}, f"{exc}{hint}"


def test_confluence_connection(
    base_url: Optional[str] = None,
    pat_token: Optional[str] = None,
    verify_ssl: Optional[bool] = None,
) -> Tuple[bool, str]:
    """Verify Confluence PAT via GET /rest/api/currentuser (Data Center) with /status fallback."""
    creds, err = _resolve_confluence_creds(base_url, pat_token, verify_ssl)
    if err:
        return False, err
    ok, data, err = _confluence_request("/rest/api/currentuser", creds)
    if not ok:
        # Older Confluence Server versions: fall back to /rest/api/user/current
        ok, data, err = _confluence_request("/rest/api/user/current", creds)
        if not ok:
            return False, err
    if not isinstance(data, dict):
        return False, "Unexpected response from Confluence user endpoint."
    name = data.get("displayName") or data.get("username") or data.get("userKey") or "unknown user"
    return True, f"Authenticated on Confluence as {name}"


# ==============================================================================
# HTML -> Markdown conversion (stdlib only, for body.storage XHTML)
# ==============================================================================

class _HTML2Text(HTMLParser):
    """Minimal Confluence storage XHTML -> readable plain text/markdown converter."""

    _BLOCK_TAGS = {"p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
                   "table", "pre", "blockquote", "ul", "ol", "br", "hr"}
    _HEADINGS = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ", "h5": "##### ", "h6": "###### "}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip_depth = 0          # inside <script>/<style>
        self._list_stack: List[str] = []
        self._li_counter = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self._HEADINGS:
            self.parts.append("\n" + self._HEADINGS[tag])
        elif tag == "li":
            marker = "- " if (self._list_stack and self._list_stack[-1] == "ul") else f"{self._li_counter + 1}. "
            self.parts.append("\n" + marker)
        elif tag == "ul":
            self._list_stack.append("ul")
        elif tag == "ol":
            self._list_stack.append("ol")
            self._li_counter = 0
        elif tag == "code":
            self.parts.append("`")
        elif tag == "pre":
            self.parts.append("\n```\n")
        elif tag == "strong" or tag == "b":
            self.parts.append("**")
        elif tag == "em" or tag == "i":
            self.parts.append("*")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self.parts.append(f"[")
            if href:
                self.parts.append(f"]({href}) -> [")
        elif tag == "td" or tag == "th":
            self.parts.append(" | ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "hr":
            self.parts.append("\n---\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style"):
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag in self._HEADINGS:
            self.parts.append("\n")
        elif tag == "ul" or tag == "ol":
            if self._list_stack:
                self._list_stack.pop()
            self.parts.append("\n")
        elif tag == "code":
            self.parts.append("`")
        elif tag == "pre":
            self.parts.append("\n```\n")
        elif tag == "strong" or tag == "b":
            self.parts.append("**")
        elif tag == "em" or tag == "i":
            self.parts.append("*")
        elif tag == "p" or tag == "div" or tag == "tr" or tag == "table":
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if data:
            if self._list_stack and self._list_stack[-1] == "ol" and self.parts and self.parts[-1].endswith(". "):
                pass
            self.parts.append(data)

    def text(self) -> str:
        out = "".join(self.parts)
        out = re.sub(r"[ \t]+\n", "\n", out)
        out = re.sub(r"\n{3,}", "\n\n", out)
        return out.strip()


def _storage_to_markdown(storage_html: str) -> str:
    """Convert Confluence storage-format XHTML to readable markdown-ish text."""
    if not storage_html:
        return ""
    try:
        parser = _HTML2Text()
        parser.feed(storage_html)
        return parser.text()
    except Exception:
        # Fallback: crude tag strip
        return re.sub(r"<[^>]+>", " ", storage_html).strip()


# ==============================================================================
# Live search (agent tool backend)
# ==============================================================================

def search_confluence_pages(query: str, limit: int = 10, cql_extra: str = "") -> Tuple[bool, List[dict], str]:
    """Live CQL search against Confluence. Returns list of page summaries."""
    creds, err = _resolve_confluence_creds()
    if err:
        return False, [], err

    limit = max(1, min(int(limit or 10), MAX_RESULTS_PER_SEARCH))
    q = (query or "").strip()
    if not q:
        return False, [], "Missing search query."

    # Build CQL: text search with optional multi-project & global CQL filters from config
    cfg = get_ai_confluence_config()
    base_cql = build_confluence_filter_cql(cfg)
    extra = (cql_extra or "").strip()
    cql_parts = [f'text ~ "{q.replace(chr(34), chr(39) * 2)}"']
    if base_cql:
        cql_parts.append(f"({base_cql})")
    if extra:
        cql_parts.append(f"({extra})")
    cql = " AND ".join(cql_parts)

    qs = urllib.parse.urlencode([
        ("cql", cql),
        ("limit", str(limit)),
        ("expand", "space,version"),
    ])
    ok, data, err = _confluence_request(f"/rest/api/content/search?{qs}", creds)
    if not ok:
        return False, [], err
    if not isinstance(data, dict):
        return False, [], "Unexpected response format from Confluence search."

    base = creds["base_url"].rstrip("/")
    results = []
    for pg in (data.get("results") or []):
        if not isinstance(pg, dict):
            continue
        space_key = (pg.get("space") or {}).get("key") or ""
        ver = pg.get("version") or {}
        results.append({
            "id": str(pg.get("id") or ""),
            "title": str(pg.get("title") or ""),
            "space": space_key,
            "type": str(pg.get("type") or "page"),
            "updated": str((ver.get("when") or ""))[:10],
            "url": f"{base}/pages/viewpage.action?pageId={pg.get('id')}",
        })
    return True, results, ""


def get_confluence_page(page_id: str) -> Tuple[bool, dict, str]:
    """Fetch one Confluence page with storage body, converted to markdown."""
    creds, err = _resolve_confluence_creds()
    if err:
        return False, {}, err
    pid = str(page_id or "").strip()
    if not pid:
        return False, {}, "Missing Confluence page ID."
    ok, data, err = _confluence_request(
        f"/rest/api/content/{urllib.parse.quote(pid, safe='')}?expand=body.storage,version,space", creds)
    if not ok or not isinstance(data, dict):
        return False, {}, err or "Failed to load Confluence page."
    body_html = ((data.get("body") or {}).get("storage") or {}).get("value") or ""
    ver = data.get("version") or {}
    return True, {
        "id": str(data.get("id") or pid),
        "title": str(data.get("title") or ""),
        "space": (data.get("space") or {}).get("key") or "",
        "version": ver.get("number"),
        "updated": str(ver.get("when") or "")[:10],
        "markdown": _storage_to_markdown(body_html),
    }, ""


# ==============================================================================
# Local cache mirror (indexed into ChromaDB by the standard MCP sync pipeline)
# ==============================================================================

def confluence_cache_dir() -> Path:
    from .llm_providers import _repo_root
    d = _repo_root() / "ai_agent" / "data" / "confluence_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _page_cache_path(page_id: str) -> Path:
    return confluence_cache_dir() / f"page_{page_id}.md"


def _page_cache_fresh(p: Path, ttl_hours: float) -> bool:
    if not p.is_file():
        return False
    try:
        age_h = (time.time() - p.stat().st_mtime) / 3600.0
        return age_h < ttl_hours
    except OSError:
        return False


def get_confluence_cache_stats(ttl_hours: Optional[float] = None) -> dict:
    """Return local Confluence markdown cache counts and total size."""
    d = confluence_cache_dir()
    ttl = float(ttl_hours if ttl_hours is not None else _DEFAULT_CONFLUENCE_CFG["cache_ttl_hours"])
    now = time.time()
    total_pages = 0
    expired_pages = 0
    total_bytes = 0
    try:
        for p in d.glob("page_*.md"):
            if not p.is_file():
                continue
            total_pages += 1
            try:
                st = p.stat()
                total_bytes += st.st_size
                if (now - st.st_mtime) / 3600.0 >= ttl:
                    expired_pages += 1
            except OSError:
                pass
    except OSError:
        pass
    return {
        "cached_pages": total_pages,
        "expired_pages": expired_pages,
        "size_kb": round(total_bytes / 1024.0, 1),
    }


def prune_expired_confluence_cache(ttl_hours: Optional[float] = None) -> int:
    """Delete cached Confluence markdown files older than ttl_hours."""
    d = confluence_cache_dir()
    ttl = float(ttl_hours if ttl_hours is not None else get_ai_confluence_config().get("cache_ttl_hours") or 168)
    now = time.time()
    pruned = 0
    try:
        for p in d.glob("page_*.md"):
            if not p.is_file():
                continue
            try:
                if (now - p.stat().st_mtime) / 3600.0 >= ttl:
                    p.unlink()
                    pruned += 1
            except OSError:
                pass
    except OSError:
        pass
    return pruned


def clear_confluence_cache() -> dict:
    """Delete all local Confluence markdown cache files."""
    d = confluence_cache_dir()
    deleted = 0
    try:
        for p in d.glob("page_*.md"):
            if p.is_file():
                try:
                    p.unlink()
                    deleted += 1
                except OSError:
                    pass
    except OSError:
        pass
    return {
        "ok": True,
        "deleted": deleted,
        "cache_dir": str(d),
        "cache_stats": get_confluence_cache_stats(),
    }


def sync_confluence_cache(progress_cb=None, should_stop=None) -> dict:
    """Mirror Confluence pages (matching configured CQL, or all accessible pages)
    into ai_agent/data/confluence_cache/ as markdown files.

    The standard MCP ChromaDB sync pipeline picks these up automatically
    (they are .md files inside a configured knowledge source directory).
    Safety limits: max_pages cap, per-page size cap, TTL-based incremental refresh,
    gentle pacing between requests.
    """
    cfg = get_ai_confluence_config()
    if not cfg.get("enabled"):
        return {"ok": False, "error": "Confluence integration is disabled.", "fetched": 0, "skipped": 0, "failed": 0}

    creds, err = _resolve_confluence_creds()
    if err:
        return {"ok": False, "error": err, "fetched": 0, "skipped": 0, "failed": 0}

    max_pages = max(1, min(int(cfg.get("max_pages") or 2000), MAX_PAGES_HARD_LIMIT))
    max_page_bytes = int(cfg.get("max_page_kb") or 512) * 1024
    ttl_hours = float(cfg.get("cache_ttl_hours") or 168)

    # Remove expired cache files (> TTL, e.g. > 7 days) before refreshing
    pruned = prune_expired_confluence_cache(ttl_hours)

    # CQL: multi-project + global filter from config, else all pages (type=page)
    base_cql = build_confluence_filter_cql(cfg)
    cql = f"type=page AND ({base_cql})" if base_cql else "type=page"

    fetched, skipped, failed = 0, 0, 0
    start = 0
    batch = 50
    errors: List[str] = []

    while fetched + skipped < max_pages:
        if should_stop is not None and should_stop():
            break
        qs = urllib.parse.urlencode([
            ("cql", cql),
            ("limit", str(batch)),
            ("start", str(start)),
            ("expand", "body.storage,version,space"),
        ])
        ok, data, err = _confluence_request(f"/rest/api/content/search?{qs}", creds)
        if not ok:
            errors.append(err)
            break
        results = (data or {}).get("results") or []
        if not results:
            break
        for pg in results:
            if should_stop is not None and should_stop():
                break
            if not isinstance(pg, dict):
                continue
            pid = str(pg.get("id") or "")
            if not pid:
                continue
            cache_p = _page_cache_path(pid)
            if _page_cache_fresh(cache_p, ttl_hours):
                skipped += 1
                continue
            body_html = ((pg.get("body") or {}).get("storage") or {}).get("value") or ""
            if not body_html:
                skipped += 1
                continue
            if len(body_html.encode("utf-8", errors="replace")) > max_page_bytes:
                skipped += 1
                continue
            md = _storage_to_markdown(body_html)
            if not md.strip():
                skipped += 1
                continue
            ver = pg.get("version") or {}
            space_key = (pg.get("space") or {}).get("key") or ""
            title = str(pg.get("title") or f"Page {pid}")
            header = (
                f"# {title}\n\n"
                f"> SOURCE: Confluence | SPACE: {space_key} | PAGE_ID: {pid} | "
                f"VERSION: {ver.get('number', '')} | UPDATED: {str(ver.get('when') or '')[:10]}\n"
                f"> URL: page_{pid}\n\n"
            )
            try:
                cache_p.write_text(header + md, encoding="utf-8")
                fetched += 1
            except OSError as e:
                failed += 1
                errors.append(f"write page_{pid}: {e}")
            if progress_cb is not None:
                try:
                    progress_cb(fetched, skipped, failed, title)
                except Exception:
                    pass
            time.sleep(CACHE_SLEEP_BETWEEN_PAGES_S)
        start += len(results)
        if len(results) < batch:
            break

    return {
        "ok": not errors or fetched > 0,
        "fetched": fetched,
        "skipped": skipped,
        "pruned": pruned,
        "failed": failed,
        "errors": errors[:10],
        "cache_dir": str(confluence_cache_dir()),
        "cache_stats": get_confluence_cache_stats(ttl_hours),
    }


# ==============================================================================
# AI Agent Tools (search_confluence / get_confluence_page)
# ==============================================================================

def _tool_search_confluence(args: dict) -> str:
    """Live search internal Confluence wiki via CQL."""
    cfg = get_ai_confluence_config()
    if not cfg.get("enabled"):
        return "[ERROR] Confluence integration is disabled. Enable and configure it in AI Config -> MCP & Knowledge -> Confluence."
    query = str(args.get("query") or "").strip()
    if not query:
        return "[ERROR] missing 'query'"
    limit = max(1, min(int(args.get("limit") or 10), MAX_RESULTS_PER_SEARCH))
    cql_extra = str(args.get("cql") or "").strip()
    ok, items, err = search_confluence_pages(query=query, limit=limit, cql_extra=cql_extra)
    if not ok:
        return f"[ERROR] Confluence search failed: {err}"
    if not items:
        return f"(No Confluence pages found for query: {query})"
    lines = [f"Found {len(items)} Confluence page(s) for `{query}`:"]
    for pg in items:
        lines.append(f"- [{pg['space']}] {pg['title']} (id={pg['id']}, updated {pg['updated']})")
    lines.append("Use get_confluence_page with a page id to read the full content.")
    return "\n".join(lines)


def _tool_get_confluence_page(args: dict) -> str:
    """Read full content of one internal Confluence page (markdown)."""
    cfg = get_ai_confluence_config()
    if not cfg.get("enabled"):
        return "[ERROR] Confluence integration is disabled. Enable and configure it in AI Config -> MCP & Knowledge -> Confluence."
    pid = str(args.get("page_id") or args.get("id") or "").strip()
    if not pid:
        return "[ERROR] missing 'page_id'"
    ok, page, err = get_confluence_page(pid)
    if not ok:
        return f"[ERROR] Failed to get Confluence page: {err}"
    from .llm_providers import DEFAULT_MAX_TOOL_OUTPUT
    md = page["markdown"]
    body = md[:DEFAULT_MAX_TOOL_OUTPUT] if md else "(empty page body)"
    header = (
        f"Confluence page [{page['space']}] {page['title']} "
        f"(id={page['id']}, v{page['version']}, updated {page['updated']})\n"
        + "=" * 60 + "\n"
    )
    return header + body
