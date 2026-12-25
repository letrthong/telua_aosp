#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
# web/ai/mcp_sync_snapshot.py — 3-Layer Folder Snapshot & Git Fast-Path helpers
# for incremental VectorDB sync.
#
#   Layer 1 (Git Fast-Path): if a READY source is a clean Git checkout whose
#     HEAD matches the last synced commit (and model/parts/chunker match), skip
#     the entire source in ~50 ms without walking thousands of files.
#   Layer 2 (Subfolder Snapshot): compute a lightweight MD5 fingerprint per
#     subfolder from (filename, mtime, size) via os.scandir (zero file opens).
#     Unchanged subfolders are skipped at walker level; only modified subfolders
#     enter the reader/embedder/writer pipeline.
#   Layer 3 (Safety Gate): only skip when source is READY, has no pending retry
#     entries, and matches (embedding_model, shard_parts, chunker_version).
# ==============================================================================

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple


def get_git_repo_fingerprint(dir_path: Path, timeout_s: int = 4) -> Optional[dict]:
    """Return {'head': sha, 'clean': bool, 'git_root': str} for a Git-backed source dir, or None."""
    try:
        target = Path(dir_path).resolve()
        if not target.is_dir():
            return None
        git_root = None
        cur = target
        for _ in range(4):
            if (cur / ".git").exists():
                git_root = cur
                break
            if cur.parent == cur:
                break
            cur = cur.parent
        if git_root is None:
            return None

        head_p = subprocess.run(
            ["git", "-C", str(git_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            encoding="utf-8",
            errors="replace",
        )
        if head_p.returncode != 0:
            return None
        head_sha = head_p.stdout.strip()
        if not head_sha:
            return None

        # Scope status check to the source's subpath inside git_root
        try:
            rel_sub = target.relative_to(git_root).as_posix()
        except ValueError:
            rel_sub = "."
        status_cmd = ["git", "-C", str(git_root), "status", "--porcelain"]
        if rel_sub and rel_sub != ".":
            status_cmd.extend(["--", rel_sub])
        st_p = subprocess.run(
            status_cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            encoding="utf-8",
            errors="replace",
        )
        if st_p.returncode != 0:
            return None
        is_clean = not bool(st_p.stdout.strip())
        return {"head": head_sha, "clean": is_clean, "git_root": str(git_root)}
    except Exception:
        return None


def compute_subfolder_snapshots(
    base_dir: Path,
    valid_exts: Set[str],
    ignore_dirs: Set[str],
    should_stop: Optional[Callable[[], bool]] = None,
) -> Tuple[Dict[str, str], Dict[str, List[Tuple[str, str, str, int, float]]], int, int, List[str]]:
    """Walk `base_dir` once via os.scandir and compute per-subfolder (mtime, size) fingerprints.

    Returns ``(dir_hashes, files_by_dir, total_bytes, total_files, errors)`` where:
      - ``dir_hashes[rel_dir]`` is a 16-char MD5 hex digest of sorted ``(name, round(mtime, 3), size)``
      - ``files_by_dir[rel_dir]`` is a list of ``(full_path, rel_path, ext, size, mtime)``
    """
    base_str = str(base_dir)
    dir_hashes: Dict[str, str] = {}
    files_by_dir: Dict[str, List[Tuple[str, str, str, int, float]]] = {}
    errors: List[str] = []
    total_bytes = 0
    total_files = 0
    stack: List[Tuple[str, str]] = [(base_str, "")]

    while stack:
        if should_stop is not None and should_stop():
            break
        cur_dir, rel_dir = stack.pop()
        try:
            it = os.scandir(cur_dir)
        except OSError as exc:
            errors.append(f"{cur_dir}: {exc}")
            continue

        dir_files: List[Tuple[str, str, str, int, float]] = []
        sig_parts: List[str] = []
        with it:
            for entry in it:
                if should_stop is not None and should_stop():
                    break
                name = entry.name
                if name.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if name not in ignore_dirs:
                        sub_rel = f"{rel_dir}/{name}" if rel_dir else name
                        stack.append((entry.path, sub_rel))
                    continue
                dot = name.rfind(".")
                if dot <= 0:
                    continue
                ext = name[dot:].lower()
                if ext not in valid_exts:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                rel_path = f"{rel_dir}/{name}" if rel_dir else name
                dir_files.append((entry.path, rel_path, ext, st.st_size, st.st_mtime))
                sig_parts.append(f"{name}|{round(st.st_mtime, 3)}|{st.st_size}")
                total_bytes += st.st_size
                total_files += 1

        if dir_files:
            sig_parts.sort()
            digest = hashlib.md5("\n".join(sig_parts).encode("utf-8")).hexdigest()[:16]
            dir_hashes[rel_dir] = digest
            files_by_dir[rel_dir] = dir_files

    return dir_hashes, files_by_dir, total_bytes, total_files, errors


def can_use_source_snapshot(
    prev_snap: Optional[dict],
    *,
    cur_model: str,
    cur_parts: int,
    cur_chunker_v: int,
    has_retry_entries: bool,
    source_is_ready: bool,
    cur_exts_sig: str = "",
) -> bool:
    """Safety gate: allow fast-skipping unchanged sources/subfolders only when state is consistent."""
    if not source_is_ready or has_retry_entries or not isinstance(prev_snap, dict):
        return False
    if str(prev_snap.get("model") or "") != str(cur_model or ""):
        return False
    if int(prev_snap.get("parts") or 1) != int(cur_parts or 1):
        return False
    if int(prev_snap.get("cv") or 0) != int(cur_chunker_v or 0):
        return False
    if cur_exts_sig and str(prev_snap.get("exts_sig") or "") != cur_exts_sig:
        return False
    return bool(prev_snap.get("git_head") or isinstance(prev_snap.get("dirs"), dict))
