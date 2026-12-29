#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
# web/ai/mcp_git_sync.py — GitHub PAT management and secure git clone / pull
# for Knowledge Sources (extracted from telua_mcp_skill.py; re-exported there).
# ==============================================================================

import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple

try:
    from .ai_defaults import REPO_ROOT as _DEFAULT_REPO_ROOT
    from .ai_utils import mask_secret
except ImportError:
    from ai_defaults import REPO_ROOT as _DEFAULT_REPO_ROOT
    from ai_utils import mask_secret


def _parent_skill_mod():
    """Return telua_mcp_skill module if loaded so unit-test patches on it take effect."""
    for mod_name in ("web.ai.telua_mcp_skill", "ai.telua_mcp_skill", "telua_mcp_skill"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            return mod
    return None


def _resolve_repo_root() -> Path:
    parent = _parent_skill_mod()
    fn = getattr(parent, "_repo_root", None) if parent is not None else None
    if callable(fn):
        return Path(fn())
    return _DEFAULT_REPO_ROOT


def _github_token_file() -> Path:
    return _resolve_repo_root() / "config" / "overlay" / "github_token.json"


def _mask_gh_token(tok: str) -> str:
    return mask_secret(tok, show_prefix=4, show_suffix=4)


def get_github_token() -> Tuple[str, str]:
    """Return (token, source) where source is 'env', 'file', or 'none'."""
    env_tok = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if env_tok:
        return env_tok, "env"
    p = _github_token_file()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                tok = str(data.get("token") or data.get("github_token") or "").strip()
                if tok:
                    return tok, "file"
        except (OSError, ValueError):
            pass
    return "", "none"


def get_github_token_public_status() -> dict:
    tok, src = get_github_token()
    return {
        "has_token": bool(tok),
        "token_masked": _mask_gh_token(tok),
        "source": src,
    }


def save_github_token(token: str = "", clear: bool = False) -> dict:
    """Save or clear GitHub PAT in git-ignored config/overlay/github_token.json."""
    p = _github_token_file()
    if clear:
        try:
            if p.is_file():
                p.unlink()
        except OSError:
            pass
        return get_github_token_public_status()

    tok = str(token or "").strip()
    if not tok:
        raise ValueError("GitHub token must not be empty.")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"token": tok}, indent=2) + "\n", encoding="utf-8")
    return get_github_token_public_status()


def test_github_token(token: Optional[str] = None) -> Tuple[bool, str]:
    """Verify a GitHub PAT via GET https://api.github.com/user."""
    tok = str(token or "").strip()
    if not tok:
        tok, _ = get_github_token()
    if not tok:
        return False, "Missing GitHub Personal Access Token (PAT)."

    req = urllib.request.Request(
        "https://api.github.com/user",
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "Telua-AI-Agent",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            scopes = resp.headers.get("X-OAuth-Scopes") or "fine-grained"
            login = data.get("login") or "unknown"
            return True, f"Authenticated as @{login} (scopes: {scopes})"
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False, "HTTP 401 Unauthorized: GitHub token is invalid or expired."
        return False, f"GitHub API HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return False, f"GitHub API error: {exc}"


def _normalize_git_clone_url(raw_url: str, default_branch: str = "") -> Tuple[str, str]:
    """Normalize GitHub browser tree URLs into a clean clone URL + optional branch."""
    url = str(raw_url or "").strip()
    branch = str(default_branch or "").strip()
    m = re.match(r"^(https?://[^/]+/[^/]+/[^/]+?)(?:\.git)?/tree/([^/]+)(?:/.*)?$", url)
    if m:
        url = m.group(1) + ".git"
        if not branch:
            branch = m.group(2)
    return url, branch


def _build_git_auth_args(repo_url: str, token: str) -> List[str]:
    """Pass PAT via http.extraHeader (never persisted in .git/config or URL)."""
    if not token or not repo_url.lower().startswith("https://"):
        return []
    b64 = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    return ["-c", f"http.extraHeader=Authorization: Basic {b64}"]


def sync_git_source(
    source_id: str = "",
    repo_url: str = "",
    local_path: str = "",
    branch: str = "",
    timeout_s: int = 120,
) -> Tuple[bool, str, dict]:
    """Clone or pull a Knowledge source Git repository (supports Public & Private GitHub/Gerrit repos).

    For HTTPS private repos, injects PAT via `git -c http.extraHeader=...` so the
    token is never written to `.git/config` or logged. SSH URLs (`git@...`) work natively.
    """
    parent = _parent_skill_mod()
    src_entry = None
    if source_id:
        get_all = getattr(parent, "get_all_configured_sources", None) if parent is not None else None
        if not callable(get_all):
            from .telua_mcp_skill import get_all_configured_sources as get_all
        for s in get_all():
            if str(s.get("id") or "").strip().lower() == source_id.strip().lower():
                src_entry = s
                break
        if not src_entry:
            return False, f"Knowledge source '{source_id}' not found.", {}

    raw_url = str(repo_url or (src_entry.get("repo_url") if src_entry else "") or "").strip()
    raw_local = str(local_path or (src_entry.get("local_path") if src_entry else "") or "").strip()
    raw_branch = str(branch or (src_entry.get("branch") if src_entry else "") or "").strip()

    if not raw_url:
        return False, "Source has no 'repo_url' configured to clone/pull.", {}
    if not raw_local:
        return False, "Source has no 'local_path' configured.", {}

    clone_url, eff_branch = _normalize_git_clone_url(raw_url, raw_branch)
    root = _resolve_repo_root()
    target_dir = Path(raw_local)
    if not target_dir.is_absolute():
        target_dir = (root / raw_local).resolve()

    token, _ = get_github_token()
    auth_args = _build_git_auth_args(clone_url, token)
    redact_secrets = [token] if token else []
    # If the URL matches the configured corporate Gerrit HTTPS host, prefer Gerrit HTTP Credentials
    try:
        from .ai_gerrit import get_gerrit_git_auth_args
        gerrit_args, gerrit_pw = get_gerrit_git_auth_args(clone_url)
        if gerrit_args:
            auth_args = gerrit_args
            if gerrit_pw:
                redact_secrets.append(gerrit_pw)
    except Exception:
        pass
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"

    # Walk up to find if target_dir is already inside a git repo (e.g. repos/telua_skill/Java_Android)
    git_root = None
    if target_dir.is_dir():
        cur = target_dir
        for _ in range(4):
            if (cur / ".git").exists():
                git_root = cur
                break
            if cur.parent == cur:
                break
            cur = cur.parent

    if git_root is not None:
        action = "pull"
        pull_branch = eff_branch
        if not pull_branch:
            # Check if repo is on detached HEAD (common in AOSP / `repo` checkouts).
            # If detached, try to resolve origin's default branch (main / master / release / dev).
            try:
                head_chk = subprocess.run(
                    ["git", "-C", str(git_root), "symbolic-ref", "-q", "HEAD"],
                    capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace",
                )
                if head_chk.returncode != 0:
                    ref_chk = subprocess.run(
                        ["git", "-C", str(git_root), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                        capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace",
                    )
                    if ref_chk.returncode == 0 and ref_chk.stdout.strip():
                        pull_branch = ref_chk.stdout.strip().split("/", 1)[-1]
            except Exception:
                pass
        # Always disable pull.rebase (overrides user's global pull.rebase=true which fails
        # on unstaged changes) and ignore filemode bits (VMware /mnt/hgfs & WSL mark files 0777).
        cmd = (
            ["git", "-c", "core.fileMode=false", "-c", "pull.rebase=false"]
            + auth_args
            + ["-C", str(git_root), "pull", "--no-rebase", "--ff-only"]
        )
        if pull_branch:
            cmd.extend(["origin", pull_branch])
    else:
        action = "clone"
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["git"] + auth_args + ["clone", "--depth", "1"]
        if eff_branch:
            cmd.extend(["-b", eff_branch])
        cmd.extend([clone_url, str(target_dir)])

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        return False, "'git' command not found on this machine.", {}
    except subprocess.TimeoutExpired:
        return False, f"git {action} timed out after {timeout_s}s.", {}
    except Exception as exc:
        return False, f"git {action} failed: {exc}", {}

    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    for sec in redact_secrets:
        if sec:
            combined = combined.replace(sec, "***")

    if proc.returncode != 0:
        hint = ""
        if ("Authentication failed" in combined or "could not read Username" in combined or "Repository not found" in combined) and not token and clone_url.lower().startswith("https://"):
            hint = " (Hint: Save a GitHub PAT above for private HTTPS repos, or use an SSH URL git@github.com:...)"
        return False, f"git {action} failed: {combined[:400]}{hint}", {"action": action, "path": str(target_dir)}

    inv_fn = getattr(parent, "invalidate_skill_scan_cache", None) if parent is not None else None
    if callable(inv_fn):
        inv_fn()
    short_out = combined.splitlines()[-1] if combined else f"git {action} completed."
    return True, f"git {action} OK: {short_out[:200]}", {"action": action, "path": str(target_dir)}
