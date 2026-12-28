"""Git history, commit diff, GitHub issue, and fix-branch tools extracted from agent_tools.py."""

from datetime import datetime
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _tools_facade():
    """Late import of agent_tools so unittest mock.patch on agent_tools always applies."""
    try:
        from .. import agent_tools as at
    except ImportError:
        import agent_tools as at
    return at


def _tool_get_file_git_history(args: dict) -> str:
    """Inspect git commit history (commit, author, date, message) of a specific file."""
    _at = _tools_facade()
    _repo_root = _at._repo_root
    root = _repo_root()
    rel = str(args.get("filepath", "") or args.get("path", "")).strip().lstrip("/")
    if not rel:
        return "[ERROR] missing 'filepath'"
    try:
        limit = max(1, min(int(args.get("limit", 10)), 30))
    except (ValueError, TypeError):
        limit = 10

    path = (root / rel).resolve()
    if not str(path).startswith(str(root.resolve())):
        return "[ERROR] path outside toolkit root is not allowed"

    cmd = [
        "git", "-C", str(root),
        "log", f"-n{limit}",
        "--pretty=format:%h | %ad | %an | %s",
        "--date=short",
        "--", rel,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        out = proc.stdout.strip()
        if not out:
            return f"Không có lịch sử commit cho file '{rel}' (hoặc file mới chưa commit)."
        return f"=== Git History: {rel} (Top {limit} commits) ===\n{out}"
    except Exception as exc:
        return f"[ERROR reading git history] {exc}"


def _tool_get_commit_diff(args: dict) -> str:
    """Inspect diff and stat of a specific git commit to see lines added/removed."""
    _at = _tools_facade()
    _repo_root = _at._repo_root
    get_ai_guardrails = _at.get_ai_guardrails
    root = _repo_root()
    commit = str(args.get("commit_hash", "") or args.get("commit", "")).strip()
    if not commit:
        return "[ERROR] missing 'commit_hash'"

    if not re.match(r"^[a-zA-Z0-9_\-\.\^~]+$", commit):
        return "[ERROR] invalid commit hash format"

    filepath = str(args.get("filepath", "") or args.get("path", "")).strip().lstrip("/")

    cmd = ["git", "-C", str(root), "show", "--stat", "-p", commit]
    if filepath:
        path = (root / filepath).resolve()
        if not str(path).startswith(str(root.resolve())):
            return "[ERROR] filepath outside toolkit root is not allowed"
        cmd.extend(["--", filepath])

    guardrails = get_ai_guardrails()
    max_output = max(1000, min(int(guardrails.get("max_tool_output_chars", 6000)), 20000))

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        out = proc.stdout
        if proc.returncode != 0:
            err = proc.stderr.strip() or f"git show exited with code {proc.returncode}"
            return f"[ERROR] {err}"
        if len(out) > max_output:
            out = out[:max_output] + f"\n... [Diff truncated at {max_output} chars to protect token budget] ..."
        return out or "(empty diff)"
    except Exception as exc:
        return f"[ERROR reading commit diff] {exc}"


def _get_github_token() -> str:
    """Resolve GitHub token from environment or config/overlay/github_token.json."""
    _at = _tools_facade()
    _repo_root = _at._repo_root
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token.strip()
    root = _repo_root()
    overlay_path = root / "config" / "overlay" / "github_token.json"
    if overlay_path.is_file():
        try:
            data = json.loads(overlay_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return str(data.get("token") or data.get("github_token") or "").strip()
        except Exception:
            pass
    return ""


def _detect_github_repo() -> str:
    """Infer 'owner/repo' from git remote origin url."""
    _at = _tools_facade()
    _repo_root = _at._repo_root
    root = _repo_root()
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5
        )
        url = proc.stdout.strip()
        m = re.search(r"github\.com[:/]([a-zA-Z0-9_\-\.]+)/([a-zA-Z0-9_\-\.]+?)(?:\.git)?$", url)
        if m:
            return f"{m.group(1)}/{m.group(2)}"
    except Exception:
        pass
    return ""


def _tool_create_github_issue(args: dict) -> str:
    """Create an Issue on GitHub repository (e.g. when bugs or regressions are detected)."""
    _at = _tools_facade()
    _detect_github_repo = _at._detect_github_repo
    _get_github_token = _at._get_github_token
    title = str(args.get("title", "")).strip()
    body = str(args.get("body", "")).strip()
    if not title:
        return "[ERROR] missing 'title' parameter"
    if not body:
        return "[ERROR] missing 'body' parameter"

    token = _get_github_token()
    if not token:
        return (
            "[ERROR] GitHub token not found. Please set GITHUB_TOKEN environment variable "
            "or save {\"token\": \"ghp_...\"} into config/overlay/github_token.json (Git-ignored)."
        )

    repo = str(args.get("repo", "")).strip() or _detect_github_repo()
    if not repo:
        return "[ERROR] cannot infer repository name. Please provide 'repo' parameter (e.g. 'owner/repo')."

    labels = args.get("labels")
    if labels and not isinstance(labels, list):
        labels = [str(labels)]

    payload = {"title": title, "body": body}
    if labels:
        payload["labels"] = [str(l).strip() for l in labels if str(l).strip()]

    import urllib.request
    import urllib.error
    url = f"https://api.github.com/repos/{repo}/issues"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "Telua-AI-Agent",
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            issue_num = data.get("number")
            issue_url = data.get("html_url")
            return f"✓ [SUCCESS] GitHub Issue #{issue_num} created: {issue_url}"
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        return f"[ERROR creating GitHub Issue] HTTP {err.code}: {err.reason} - {err_body[:300]}"
    except Exception as exc:
        return f"[ERROR creating GitHub Issue] {exc}"


def _tool_create_git_fix_branch(args: dict) -> str:
    """Create a new git fix/feature branch, commit staged/modified changes, and optionally push to remote."""
    _at = _tools_facade()
    _repo_root = _at._repo_root
    root = _repo_root()
    branch = str(args.get("branch_name", "") or args.get("branch", "")).strip()
    commit_msg = str(args.get("commit_msg", "") or args.get("message", "")).strip()
    should_push = bool(args.get("push", True))
    remote = str(args.get("remote", "origin")).strip() or "origin"

    if not branch:
        return "[ERROR] missing 'branch_name' parameter"
    if not commit_msg:
        return "[ERROR] missing 'commit_msg' parameter"

    # Security check: never allow committing/pushing directly to main or master
    cleaned_branch = branch.lstrip("/")
    if cleaned_branch.lower() in ("main", "master", "head", "origin/main", "origin/master"):
        return f"[BLOCKED] Direct commits to '{cleaned_branch}' are blocked for safety. Please use a fix branch (e.g. 'fix/...', 'patch/...')."

    if not re.match(r"^[a-zA-Z0-9_\-\./]+$", cleaned_branch):
        return f"[ERROR] invalid branch name format: '{cleaned_branch}'"

    # Step 1: Check status
    try:
        st_proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True, text=True, timeout=10
        )
        status_out = st_proc.stdout.strip()
        if not status_out:
            return "[ERROR] Working tree is clean. No modified or untracked files to commit."
    except Exception as exc:
        return f"[ERROR checking git status] {exc}"

    # Step 2: Checkout / create branch
    try:
        curr_b_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=5
        )
        curr_branch = curr_b_proc.stdout.strip()

        if curr_branch != cleaned_branch:
            co_proc = subprocess.run(
                ["git", "-C", str(root), "checkout", "-b", cleaned_branch],
                capture_output=True, text=True, timeout=10
            )
            if co_proc.returncode != 0:
                co_exist = subprocess.run(
                    ["git", "-C", str(root), "checkout", cleaned_branch],
                    capture_output=True, text=True, timeout=10
                )
                if co_exist.returncode != 0:
                    return f"[ERROR checkout branch {cleaned_branch}] {co_proc.stderr or co_exist.stderr}"

        # Step 3: Git add modified files
        subprocess.run(["git", "-C", str(root), "add", "-u"], capture_output=True, timeout=15)
        files = args.get("files")
        if files and isinstance(files, list):
            for f in files:
                subprocess.run(["git", "-C", str(root), "add", str(f)], capture_output=True, timeout=10)

        # Step 4: Commit
        commit_proc = subprocess.run(
            ["git", "-C", str(root), "commit", "-m", commit_msg],
            capture_output=True, text=True, timeout=20
        )
        if commit_proc.returncode != 0:
            return f"[ERROR git commit] {commit_proc.stderr.strip() or commit_proc.stdout.strip()}"

        # Step 5: Get commit hash
        hash_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5
        )
        commit_hash = hash_proc.stdout.strip()

        push_msg = ""
        if should_push:
            push_proc = subprocess.run(
                ["git", "-C", str(root), "push", "-u", remote, cleaned_branch],
                capture_output=True, text=True, timeout=30
            )
            if push_proc.returncode == 0:
                push_msg = f"\n✓ Pushed to {remote}/{cleaned_branch}"
            else:
                push_msg = f"\n⚠️ Commit created ({commit_hash}) but push failed: {push_proc.stderr.strip()[:200]}"

        return (
            f"✓ [SUCCESS] Created branch '{cleaned_branch}' with commit {commit_hash}: '{commit_msg}'.{push_msg}"
        )
    except Exception as exc:
        return f"[ERROR creating git fix branch] {exc}"

