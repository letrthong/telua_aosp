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
#
# telua_web_code.py — Visual Code tab backend (AOSP Source Explorer & Editor)
#   - Lists folder trees from active AOSP Project source, AOSP Root, or Toolkit
#   - Reads & saves text source files safely with path-traversal protection
# ==============================================================================

import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from flask import Blueprint, jsonify, request

from telua_web_aosp import _parse_aosp_info, _project_source_dir, get_root

code_bp = Blueprint("code", __name__)

MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB safe cap for in-browser editing
SKIP_DIRS = {".git", ".repo", "__pycache__", "node_modules", ".gradle", ".idea", "out"}

EXT_LANG_MAP = {
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".py": "python",
    ".c": "cpp",
    ".h": "cpp",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".aidl": "java",
    ".hal": "cpp",
    ".xml": "xml",
    ".html": "xml",
    ".htm": "xml",
    ".svg": "xml",
    ".json": "json",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".mk": "makefile",
    ".bp": "bp",
    ".js": "javascript",
    ".mjs": "javascript",
    ".ts": "javascript",
    ".css": "css",
    ".md": "markdown",
    ".rst": "markdown",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".config": "bash",
    ".prop": "bash",
    ".rc": "bash",
    ".txt": "plaintext",
}


def detect_language(filename: str) -> str:
    lower = (filename or "").lower()
    if lower in ("android.bp", "soong.bp"):
        return "bp"
    if lower in ("android.mk", "makefile", "gnumakefile"):
        return "makefile"
    ext = Path(lower).suffix
    return EXT_LANG_MAP.get(ext, "plaintext")


def _build_roots() -> Tuple[Dict[str, dict], str, dict]:
    """Return (roots_map, default_root_id, aosp_info)."""
    info = {}
    try:
        info = _parse_aosp_info() or {}
    except Exception:
        info = {}

    toolkit_root = get_root().resolve()
    aosp_root_str = (info.get("aosp_root_dir") or "").strip()
    proj_src = None
    try:
        proj_src = _project_source_dir(info)
    except Exception:
        proj_src = None

    roots: Dict[str, dict] = {}
    if proj_src:
        p = Path(proj_src)
        roots["project"] = {
            "id": "project",
            "label": f"📦 Project Source ({info.get('project') or p.name})",
            "path": str(p),
            "exists": p.is_dir(),
        }
    if aosp_root_str:
        p = Path(aosp_root_str)
        roots["aosp"] = {
            "id": "aosp",
            "label": f"🤖 AOSP Root ({p.name or aosp_root_str})",
            "path": str(p),
            "exists": p.is_dir(),
        }
    roots["toolkit"] = {
        "id": "toolkit",
        "label": f"⚙️ Telua Toolkit ({toolkit_root.name})",
        "path": str(toolkit_root),
        "exists": toolkit_root.is_dir(),
    }

    default_id = "toolkit"
    if "project" in roots and roots["project"]["exists"]:
        default_id = "project"
    elif "aosp" in roots and roots["aosp"]["exists"]:
        default_id = "aosp"

    return roots, default_id, info


def _resolve_safe_path(root_id: str, rel_path: str) -> Tuple[Optional[Path], Optional[Path], Optional[str]]:
    """Resolve rel_path strictly inside the chosen root. Returns (base_dir, target_path, error)."""
    roots, default_id, _ = _build_roots()
    rid = (root_id or default_id).strip()
    entry = roots.get(rid) or roots.get(default_id)
    if not entry:
        return None, None, "Unknown workspace root."
    base = Path(entry["path"])
    if not base.is_dir():
        return base, None, f"Root directory does not exist on this machine: {base}"
    base_resolved = base.resolve()
    clean_rel = (rel_path or "").replace("\\", "/").strip().lstrip("/")
    if not clean_rel:
        return base_resolved, base_resolved, None
    try:
        target = (base_resolved / clean_rel).resolve()
        target.relative_to(base_resolved)
    except Exception:
        return base_resolved, None, "Access denied: path escapes workspace root."
    return base_resolved, target, None


def _is_probably_binary(raw: bytes) -> bool:
    if not raw:
        return False
    sample = raw[:4096]
    if b"\x00" in sample:
        return True
    return False


@code_bp.route("/api/code/info", methods=["GET"])
def api_code_info():
    roots, default_id, info = _build_roots()
    return jsonify({
        "ok": True,
        "default_root": default_id,
        "roots": list(roots.values()),
        "project": info.get("project") or "",
        "aosp_root_dir": info.get("aosp_root_dir") or "",
        "source_path": info.get("source_path") or "",
    })


@code_bp.route("/api/code/tree", methods=["GET"])
def api_code_tree():
    root_id = request.args.get("root", "")
    rel_path = request.args.get("path", "")
    query = (request.args.get("q") or "").strip().lower()

    base, target, err = _resolve_safe_path(root_id, rel_path)
    if err:
        return jsonify({"ok": False, "error": err, "items": []}), 400
    if not target or not target.is_dir():
        return jsonify({"ok": False, "error": f"Not a directory: {rel_path}", "items": []}), 404

    items: List[dict] = []
    if query:
        # Fast depth-limited filename search inside target (max 80 matches)
        max_depth = 5
        base_parts = len(target.parts)
        for cur_root, dirs, files in os.walk(target):
            cur_p = Path(cur_root)
            depth = len(cur_p.parts) - base_parts
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            if depth >= max_depth:
                dirs[:] = []
            for fname in sorted(files):
                if query in fname.lower():
                    fp = cur_p / fname
                    rel = fp.relative_to(base).as_posix()
                    items.append({
                        "name": fname,
                        "path": rel,
                        "is_dir": False,
                        "lang": detect_language(fname),
                    })
                    if len(items) >= 80:
                        break
            if len(items) >= 80:
                break
        return jsonify({"ok": True, "path": target.relative_to(base).as_posix() if target != base else "", "items": items, "search": query})

    try:
        entries = list(target.iterdir())
    except PermissionError:
        return jsonify({"ok": False, "error": "Permission denied reading directory.", "items": []}), 403

    dirs_out = []
    files_out = []
    for ent in entries:
        name = ent.name
        try:
            is_dir = ent.is_dir()
        except OSError:
            continue
        if is_dir and name in SKIP_DIRS:
            continue
        rel = ent.relative_to(base).as_posix()
        if is_dir:
            dirs_out.append({"name": name, "path": rel, "is_dir": True})
        else:
            try:
                sz = ent.stat().st_size
            except OSError:
                sz = 0
            files_out.append({
                "name": name,
                "path": rel,
                "is_dir": False,
                "size": sz,
                "lang": detect_language(name),
            })

    dirs_out.sort(key=lambda x: x["name"].lower())
    files_out.sort(key=lambda x: x["name"].lower())
    items = dirs_out + files_out
    cur_rel = "" if target == base else target.relative_to(base).as_posix()
    return jsonify({"ok": True, "path": cur_rel, "items": items})


@code_bp.route("/api/code/file", methods=["GET", "POST"])
def api_code_file():
    if request.method == "GET":
        root_id = request.args.get("root", "")
        rel_path = request.args.get("path", "")
        if not rel_path:
            return jsonify({"ok": False, "error": "Missing file path."}), 400
        _, target, err = _resolve_safe_path(root_id, rel_path)
        if err:
            return jsonify({"ok": False, "error": err}), 400
        if not target or not target.is_file():
            return jsonify({"ok": False, "error": f"File not found: {rel_path}"}), 404
        try:
            st = target.stat()
            if st.st_size > MAX_FILE_BYTES:
                return jsonify({
                    "ok": False,
                    "error": f"File is too large ({st.st_size // 1024} KB > 2048 KB limit) for browser editing.",
                }), 413
            raw = target.read_bytes()
            if _is_probably_binary(raw):
                return jsonify({"ok": False, "error": "Binary file cannot be edited as text."}), 415
            text = raw.decode("utf-8", errors="replace")
            return jsonify({
                "ok": True,
                "path": rel_path.replace("\\", "/").lstrip("/"),
                "name": target.name,
                "content": text,
                "language": detect_language(target.name),
                "size": st.st_size,
                "lines": text.count("\n") + (1 if text else 0),
                "mtime": st.st_mtime,
                "readonly": not os.access(target, os.W_OK),
            })
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    # POST: save file content
    body = request.get_json(silent=True) or {}
    root_id = str(body.get("root") or "")
    rel_path = str(body.get("path") or "").strip()
    content = body.get("content")
    if not rel_path or content is None:
        return jsonify({"ok": False, "error": "Missing 'path' or 'content'."}), 400

    _, target, err = _resolve_safe_path(root_id, rel_path)
    if err or not target:
        return jsonify({"ok": False, "error": err or "Invalid path."}), 400
    if target.is_dir():
        return jsonify({"ok": False, "error": "Cannot overwrite a directory."}), 400

    try:
        text = str(content)
        raw = text.encode("utf-8")
        if len(raw) > MAX_FILE_BYTES:
            return jsonify({"ok": False, "error": "Content exceeds 2 MB save limit."}), 413
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        st = target.stat()
        return jsonify({
            "ok": True,
            "path": rel_path.replace("\\", "/").lstrip("/"),
            "name": target.name,
            "size": st.st_size,
            "lines": text.count("\n") + (1 if text else 0),
            "mtime": st.st_mtime,
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@code_bp.route("/api/code/create", methods=["POST"])
def api_code_create():
    """Create a new file or folder inside the selected workspace root."""
    body = request.get_json(silent=True) or {}
    root_id = str(body.get("root") or "")
    parent_rel = str(body.get("parent") or "").replace("\\", "/").strip().strip("/")
    name = str(body.get("name") or "").replace("\\", "/").strip().strip("/")
    is_dir = bool(body.get("is_dir"))

    if not name:
        return jsonify({"ok": False, "error": "Missing file or folder name."}), 400
    if ".." in name.split("/") or any(c in name for c in (":", "*", "?", '"', "<", ">", "|")):
        return jsonify({"ok": False, "error": f"Invalid name: {name}"}), 400

    rel_path = f"{parent_rel}/{name}" if parent_rel else name
    base, target, err = _resolve_safe_path(root_id, rel_path)
    if err or not target or not base:
        return jsonify({"ok": False, "error": err or "Invalid path."}), 400
    if target.exists():
        return jsonify({"ok": False, "error": f"Already exists: {rel_path}"}), 409

    try:
        if is_dir:
            target.mkdir(parents=True, exist_ok=False)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"")
        norm_rel = target.relative_to(base).as_posix()
        return jsonify({
            "ok": True,
            "path": norm_rel,
            "name": target.name,
            "is_dir": is_dir,
            "lang": "" if is_dir else detect_language(target.name),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

