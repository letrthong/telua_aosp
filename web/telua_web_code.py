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

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from flask import Blueprint, jsonify, request

from telua_web_aosp import _parse_aosp_info, _project_source_dir, get_root

code_bp = Blueprint("code", __name__)


def _safe_int(val, default: int, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    """Parse an int query/JSON param safely without raising ValueError (HTTP 500)."""
    try:
        n = int(val) if val not in (None, "") else default
    except (TypeError, ValueError):
        n = default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n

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


def _custom_workspaces_file() -> Path:
    return get_root() / "config" / "overlay" / "vscode_workspaces.json"


def _load_custom_workspaces() -> List[dict]:
    fp = _custom_workspaces_file()
    if not fp.is_file():
        return []
    try:
        raw = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(raw, list):
            return []
        out: List[dict] = []
        seen_ids = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            wid = str(item.get("id") or "").strip()
            wpath = str(item.get("path") or "").strip()
            wlabel = str(item.get("label") or "").strip()
            if not wid.startswith("custom_") or not wpath or wid in seen_ids:
                continue
            seen_ids.add(wid)
            p = Path(wpath)
            out.append({
                "id": wid,
                "label": wlabel or f"📁 {p.name or wpath}",
                "path": wpath,
                "custom": True,
            })
        return out
    except Exception:
        return []


def _save_custom_workspaces(items: List[dict]) -> None:
    fp = _custom_workspaces_file()
    fp.parent.mkdir(parents=True, exist_ok=True)
    clean = [
        {
            "id": str(x["id"]),
            "label": str(x["label"]),
            "path": str(x["path"]),
        }
        for x in items
        if isinstance(x, dict) and x.get("id") and x.get("path")
    ]
    fp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")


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
            "label": f"📦 Project Source ({info.get('active_project') or p.name})",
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

    for cw in _load_custom_workspaces():
        p = Path(cw["path"])
        roots[cw["id"]] = {
            "id": cw["id"],
            "label": cw["label"],
            "path": cw["path"],
            "exists": p.is_dir(),
            "custom": True,
        }

    default_id = "toolkit"
    if "project" in roots and roots["project"]["exists"]:
        default_id = "project"
    elif "aosp" in roots and roots["aosp"]["exists"]:
        default_id = "aosp"

    return roots, default_id, info


def _resolve_safe_path(root_id: str, rel_path: str) -> Tuple[Optional[Path], Optional[Path], Optional[str]]:
    """Resolve rel_path strictly inside the chosen root (or an allowed indexed source when root_id=='indexed')."""
    rid_raw = (root_id or "").strip()
    if rid_raw == "indexed":
        p_str = (rel_path or "").strip()
        if not p_str:
            return None, None, "Missing indexed file path."
        try:
            target = Path(p_str).resolve()
            from ai.ai_path import collect_allowed_roots, is_path_allowed
            from ai.telua_mcp_skill import get_all_configured_sources
            extra_dirs = [str(s["dir"]) for s in get_all_configured_sources() if s.get("dir")]
            aosp_info = _parse_aosp_info() or {}
            allowed = collect_allowed_roots(
                get_root().resolve(),
                aosp_info=aosp_info,
                extra_dirs=extra_dirs,
                allow_docs=True,
                allow_aosp_root=True,
            )
            if not is_path_allowed(target, allowed):
                return None, None, "Access denied: indexed path outside allowed workspace/source roots."
            return target.parent, target, None
        except Exception as exc:
            return None, None, f"Invalid indexed path: {exc}"

    roots, default_id, _ = _build_roots()
    rid = rid_raw or default_id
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


@code_bp.route("/api/code/browse-dirs", methods=["GET"])
def api_code_browse_dirs():
    """Browse directories on the server (e.g. /home/user/...) so users can open any project folder."""
    raw_path = (request.args.get("path") or "").strip()
    show_hidden = request.args.get("hidden", "0") in ("1", "true", "True")
    home_dir = Path.home().resolve()
    if not raw_path:
        target = home_dir
    else:
        try:
            target = Path(raw_path).expanduser().resolve()
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Invalid path: {exc}"}), 400
    if not target.exists():
        return jsonify({"ok": False, "error": f"Thư mục không tồn tại: {target}"}), 404
    if not target.is_dir():
        target = target.parent

    dirs_out: List[dict] = []
    try:
        for ent in target.iterdir():
            name = ent.name
            if not show_hidden and name.startswith("."):
                continue
            try:
                if not ent.is_dir():
                    continue
            except OSError:
                continue
            has_git = False
            try:
                has_git = (ent / ".git").exists()
            except OSError:
                has_git = False
            dirs_out.append({
                "name": name,
                "path": ent.as_posix() if os.name != "nt" else str(ent),
                "has_git": has_git,
            })
    except PermissionError:
        return jsonify({"ok": False, "error": f"Không có quyền đọc thư mục: {target}"}), 403

    dirs_out.sort(key=lambda d: (0 if d["has_git"] else 1, d["name"].lower()))
    parent_str = ""
    if target.parent != target:
        parent_str = target.parent.as_posix() if os.name != "nt" else str(target.parent)
    cur_str = target.as_posix() if os.name != "nt" else str(target)
    home_str = home_dir.as_posix() if os.name != "nt" else str(home_dir)

    return jsonify({
        "ok": True,
        "current": cur_str,
        "parent": parent_str,
        "home": home_str,
        "dirs": dirs_out[:200],
    })


@code_bp.route("/api/code/workspaces", methods=["POST"])
def api_code_workspaces_add():
    """Add (or reuse) a custom project folder in Visual Code workspaces."""
    data = request.get_json(silent=True) or {}
    raw_path = str(data.get("path") or "").strip()
    custom_label = str(data.get("label") or "").strip()
    if not raw_path:
        return jsonify({"ok": False, "error": "Vui lòng nhập hoặc chọn đường dẫn thư mục."}), 400
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Đường dẫn không hợp lệ: {exc}"}), 400
    if not resolved.is_dir():
        return jsonify({"ok": False, "error": f"Thư mục không tồn tại trên máy: {resolved}"}), 404

    norm_path = resolved.as_posix() if os.name != "nt" else str(resolved)
    items = _load_custom_workspaces()

    # Reuse if this exact path is already added
    for item in items:
        try:
            if Path(item["path"]).resolve() == resolved:
                if custom_label:
                    item["label"] = custom_label if custom_label.startswith("📁") else f"📁 {custom_label}"
                    _save_custom_workspaces(items)
                roots, _, _ = _build_roots()
                return jsonify({"ok": True, "workspace": item, "roots": list(roots.values())})
        except Exception:
            continue

    slug = re.sub(r"[^a-z0-9]+", "_", (resolved.name or "dir").lower()).strip("_")[:28] or "dir"
    existing_ids = {x["id"] for x in items}
    wid = f"custom_{slug}"
    idx = 2
    while wid in existing_ids:
        wid = f"custom_{slug}_{idx}"
        idx += 1

    label_text = custom_label or resolved.name or norm_path
    if not label_text.startswith("📁"):
        label_text = f"📁 {label_text}"
    entry = {"id": wid, "label": label_text, "path": norm_path, "custom": True}
    items.append(entry)
    _save_custom_workspaces(items)
    roots, _, _ = _build_roots()
    return jsonify({"ok": True, "workspace": entry, "roots": list(roots.values())})


@code_bp.route("/api/code/workspaces/<ws_id>", methods=["DELETE"])
def api_code_workspaces_delete(ws_id: str):
    """Remove a custom project folder from Visual Code workspaces."""
    wid = str(ws_id or "").strip()
    if not wid.startswith("custom_"):
        return jsonify({"ok": False, "error": "Chỉ có thể xóa các workspace tùy chỉnh (custom_*)."}), 400
    items = _load_custom_workspaces()
    next_items = [x for x in items if x.get("id") != wid]
    if len(next_items) == len(items):
        return jsonify({"ok": False, "error": f"Không tìm thấy workspace '{wid}'."}), 404
    _save_custom_workspaces(next_items)
    roots, default_id, _ = _build_roots()
    return jsonify({"ok": True, "deleted": wid, "default_root": default_id, "roots": list(roots.values())})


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
            non_utf8 = False
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", errors="replace")
                non_utf8 = True
            return jsonify({
                "ok": True,
                "path": rel_path.replace("\\", "/").lstrip("/"),
                "name": target.name,
                "content": text,
                "language": detect_language(target.name),
                "size": st.st_size,
                "lines": text.count("\n") + (1 if text else 0),
                "mtime": st.st_mtime,
                "non_utf8": non_utf8,
                "readonly": non_utf8 or (not os.access(target, os.W_OK)),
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

    force = bool(body.get("force", False))
    expected_mtime = body.get("expected_mtime")
    if target.is_file() and expected_mtime is not None and not force:
        try:
            exp_val = float(expected_mtime)
            disk_mtime = target.stat().st_mtime
            if abs(disk_mtime - exp_val) > 0.01:
                return jsonify({
                    "ok": False,
                    "conflict": True,
                    "disk_mtime": disk_mtime,
                    "error": "File changed on disk since it was opened. Reload or force overwrite.",
                }), 409
        except (TypeError, ValueError):
            pass

    try:
        text = str(content)
        raw = text.encode("utf-8")
        if len(raw) > MAX_FILE_BYTES:
            return jsonify({"ok": False, "error": "Content exceeds 2 MB save limit."}), 413
        target.parent.mkdir(parents=True, exist_ok=True)
        # Atomic write: write to temp file in same directory, fsync, then os.replace
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp", delete=False
            ) as tf:
                tmp_path = tf.name
                tf.write(raw)
                tf.flush()
                os.fsync(tf.fileno())
            if target.exists():
                try:
                    shutil.copymode(str(target), tmp_path)
                except OSError:
                    pass
            elif os.name != "nt":
                try:
                    umask = os.umask(0)
                    os.umask(umask)
                    os.chmod(tmp_path, 0o666 & ~umask)
                except OSError:
                    pass
            os.replace(tmp_path, str(target))
            tmp_path = None
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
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


@code_bp.route("/api/code/rename", methods=["POST"])
def api_code_rename():
    """Rename a file or folder inside the selected workspace root."""
    body = request.get_json(silent=True) or {}
    root_id = str(body.get("root") or "")
    rel_path = str(body.get("path") or "").replace("\\", "/").strip().strip("/")
    new_name = str(body.get("new_name") or "").strip()

    if not rel_path:
        return jsonify({"ok": False, "error": "Cannot rename workspace root."}), 400
    if not new_name or "/" in new_name or "\\" in new_name or new_name in (".", "..") or any(
        c in new_name for c in (":", "*", "?", '"', "<", ">", "|")
    ):
        return jsonify({"ok": False, "error": f"Invalid new name: {new_name}"}), 400

    base, src, err = _resolve_safe_path(root_id, rel_path)
    if err or not src or not base:
        return jsonify({"ok": False, "error": err or "Invalid path."}), 400
    if src == base:
        return jsonify({"ok": False, "error": "Cannot rename workspace root."}), 400
    if not src.exists():
        return jsonify({"ok": False, "error": f"Not found: {rel_path}"}), 404

    parent_rel = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    new_rel = f"{parent_rel}/{new_name}" if parent_rel else new_name
    _, dst, err2 = _resolve_safe_path(root_id, new_rel)
    if err2 or not dst:
        return jsonify({"ok": False, "error": err2 or "Invalid target path."}), 400
    if dst.exists() and src.resolve() != dst.resolve():
        return jsonify({"ok": False, "error": f"Already exists: {new_rel}"}), 409

    try:
        is_dir = src.is_dir()
        src.rename(dst)
        norm_new = dst.relative_to(base).as_posix()
        return jsonify({
            "ok": True,
            "old_path": rel_path,
            "path": norm_new,
            "name": dst.name,
            "is_dir": is_dir,
            "lang": "" if is_dir else detect_language(dst.name),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@code_bp.route("/api/code/delete", methods=["POST"])
def api_code_delete():
    """Delete a file or folder inside the selected workspace root."""
    body = request.get_json(silent=True) or {}
    root_id = str(body.get("root") or "")
    rel_path = str(body.get("path") or "").replace("\\", "/").strip().strip("/")

    if not rel_path:
        return jsonify({"ok": False, "error": "Cannot delete workspace root."}), 400

    base, target, err = _resolve_safe_path(root_id, rel_path)
    if err or not target or not base:
        return jsonify({"ok": False, "error": err or "Invalid path."}), 400
    if target == base:
        return jsonify({"ok": False, "error": "Cannot delete workspace root."}), 400
    if not target.exists():
        return jsonify({"ok": False, "error": f"Not found: {rel_path}"}), 404

    try:
        is_dir = target.is_dir()
        if is_dir:
            shutil.rmtree(target)
        else:
            target.unlink()
        return jsonify({
            "ok": True,
            "path": rel_path,
            "is_dir": is_dir,
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@code_bp.route("/api/code/paste", methods=["POST"])
def api_code_paste():
    """Copy or move (cut) a file or folder into a target directory within the workspace root."""
    body = request.get_json(silent=True) or {}
    root_id = str(body.get("root") or "")
    src_rel = str(body.get("src_path") or "").replace("\\", "/").strip().strip("/")
    dst_dir_rel = str(body.get("dst_dir") or "").replace("\\", "/").strip().strip("/")
    action = str(body.get("action") or "copy").strip().lower()
    if action not in ("copy", "cut"):
        return jsonify({"ok": False, "error": f"Invalid action: {action}"}), 400
    if not src_rel:
        return jsonify({"ok": False, "error": "Missing source path."}), 400

    base, src, err = _resolve_safe_path(root_id, src_rel)
    if err or not src or not base:
        return jsonify({"ok": False, "error": err or "Invalid source path."}), 400
    if src == base:
        return jsonify({"ok": False, "error": "Cannot cut or copy workspace root."}), 400
    if not src.exists():
        return jsonify({"ok": False, "error": f"Source not found: {src_rel}"}), 404

    _, dst_dir, err2 = _resolve_safe_path(root_id, dst_dir_rel)
    if err2 or not dst_dir:
        return jsonify({"ok": False, "error": err2 or "Invalid target directory."}), 400
    if not dst_dir.is_dir():
        return jsonify({"ok": False, "error": f"Target is not a directory: {dst_dir_rel or '/'}"}), 400

    src_resolved = src.resolve()
    dst_dir_resolved = dst_dir.resolve()
    is_dir = src.is_dir()

    # Prevent copying/moving a folder into itself or its own descendant
    if is_dir and (dst_dir_resolved == src_resolved or src_resolved in dst_dir_resolved.parents):
        return jsonify({"ok": False, "error": "Không thể dán thư mục vào chính nó hoặc thư mục con của nó."}), 400

    dst = dst_dir / src.name
    if action == "cut":
        if dst.resolve() == src_resolved:
            return jsonify({"ok": False, "error": "File/thư mục đã nằm sẵn trong thư mục này."}), 400
        if dst.exists():
            return jsonify({"ok": False, "error": f"Đã tồn tại trong thư mục đích: {dst.name}"}), 409
    else:
        # Auto-suffix on copy if name already exists (e.g. Foo_copy.java, Foo_copy2.java)
        if dst.exists():
            stem = src.stem if not is_dir else src.name
            suffix = src.suffix if not is_dir else ""
            idx = 1
            while True:
                cand_name = f"{stem}_copy{'' if idx == 1 else idx}{suffix}"
                cand = dst_dir / cand_name
                if not cand.exists():
                    dst = cand
                    break
                idx += 1

    try:
        if action == "cut":
            shutil.move(str(src), str(dst))
        elif is_dir:
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        norm_new = dst.relative_to(base).as_posix()
        return jsonify({
            "ok": True,
            "action": action,
            "old_path": src_rel,
            "path": norm_new,
            "name": dst.name,
            "is_dir": is_dir,
            "lang": "" if is_dir else detect_language(dst.name),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@code_bp.route("/api/code/git-diff", methods=["GET"])
def api_code_git_diff():
    """Return git diff (working tree, HEAD~1..HEAD, or staged) for a file or folder."""
    root_id = str(request.args.get("root") or "")
    rel_path = str(request.args.get("path") or "").replace("\\", "/").strip().strip("/")
    mode = str(request.args.get("mode") or "working").strip().lower()
    if mode not in ("working", "head1", "staged"):
        mode = "working"

    base, target, err = _resolve_safe_path(root_id, rel_path)
    if err or not target or not base:
        return jsonify({"ok": False, "error": err or "Invalid path."}), 400
    if not target.exists():
        return jsonify({"ok": False, "error": f"Not found: {rel_path}"}), 404

    cwd = str(target if target.is_dir() else target.parent)
    try:
        top_proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        )
        if top_proc.returncode != 0:
            return jsonify({"ok": False, "error": "Thư mục này không nằm trong Git repository."}), 400
        repo_root = Path(top_proc.stdout.strip())
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "Không tìm thấy lệnh 'git' trong PATH."}), 500
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    try:
        git_rel = target.resolve().relative_to(repo_root.resolve()).as_posix()
    except Exception:
        git_rel = "."

    commit_info = ""
    if mode == "head1":
        cmd = ["git", "diff", "HEAD~1", "HEAD", "--", git_rel]
        try:
            log_p = subprocess.run(
                ["git", "log", "-1", "--pretty=format:%h %s (%an, %ar)", "HEAD", "--", git_rel],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            if log_p.returncode == 0:
                commit_info = log_p.stdout.strip()
        except Exception:
            pass
    elif mode == "staged":
        cmd = ["git", "diff", "--cached", "--", git_rel]
    else:
        cmd = ["git", "diff", "--", git_rel]

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "git diff failed").strip()
            if mode == "head1" and ("unknown revision" in err_msg.lower() or "bad revision" in err_msg.lower()):
                return jsonify({
                    "ok": True,
                    "mode": mode,
                    "path": rel_path or "/",
                    "repo_root": str(repo_root),
                    "commit_info": commit_info,
                    "diff": "",
                    "additions": 0,
                    "deletions": 0,
                    "empty_reason": "Repository mới chỉ có 1 commit (chưa có HEAD~1).",
                })
            return jsonify({"ok": False, "error": err_msg}), 400

        diff_text = proc.stdout or ""
        truncated = False
        max_chars = 220000
        if len(diff_text) > max_chars:
            diff_text = diff_text[:max_chars] + "\n... [Diff truncated — quá lớn để hiển thị toàn bộ]"
            truncated = True

        additions = 0
        deletions = 0
        for ln in diff_text.splitlines():
            if ln.startswith("+") and not ln.startswith("+++"):
                additions += 1
            elif ln.startswith("-") and not ln.startswith("---"):
                deletions += 1

        empty_reason = ""
        if not diff_text.strip():
            if mode == "working":
                empty_reason = "Không có thay đổi chưa commit (Working tree sạch). Thử chuyển sang tab 'Last Commit (HEAD~1)' nếu code đã commit."
            elif mode == "head1":
                empty_reason = "Không có thay đổi nào cho file/thư mục này trong commit gần nhất (HEAD~1..HEAD)."
            else:
                empty_reason = "Không có thay đổi nào đang staged (git diff --cached)."

        return jsonify({
            "ok": True,
            "mode": mode,
            "path": rel_path or "/",
            "repo_root": str(repo_root),
            "commit_info": commit_info,
            "diff": diff_text,
            "additions": additions,
            "deletions": deletions,
            "truncated": truncated,
            "empty_reason": empty_reason,
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


# ==============================================================================
# Code Intelligence: Go-to-Definition & Autocomplete Symbol Indexer
# ==============================================================================

_SOURCE_EXTS_BY_LANG = {
    "java": {".java", ".kt", ".aidl"},
    "kotlin": {".kt", ".kts", ".java"},
    "cpp": {".h", ".hpp", ".hh", ".c", ".cc", ".cpp", ".cxx", ".hal"},
    "python": {".py"},
    "javascript": {".js", ".mjs", ".ts"},
    "bash": {".sh", ".bash"},
}

_ALL_CODE_EXTS = {".java", ".kt", ".h", ".hpp", ".c", ".cc", ".cpp", ".py", ".js", ".ts", ".aidl", ".hal", ".sh"}


def _mask_comments_and_strings(text: str, lang: str) -> str:
    """Replace comment and string bodies with spaces while keeping newlines & offsets intact."""
    def _blank(m: re.Match) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in m.group(0))

    if lang in ("python", "bash"):
        pat = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|#[^\n]*')
    else:
        pat = re.compile(r'/\*[\s\S]*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'')
    return pat.sub(_blank, text)


def _build_def_patterns(symbol: str, lang: str) -> List[Tuple[str, re.Pattern]]:
    esc = re.escape(symbol)
    pats: List[Tuple[str, re.Pattern]] = []
    if lang in ("java", "kotlin", ""):
        pats.extend([
            ("class", re.compile(rf"\b(?:class|interface|enum|record|object)\s+{esc}\b")),
            ("method", re.compile(
                rf"^\s*(?:(?:public|private|protected|static|final|synchronized|abstract|native|default|override|suspend|open|inline|internal)\s+)+(?:fun\s+|[\w<>\[\],.?]+\s+)?{esc}\s*\("
                rf"|^\s*(?:fun\s+|(?!return\b|new\b|throw\b|else\b|case\b|if\b|for\b|while\b|switch\b|catch\b)[A-Za-z_][\w<>\[\],.?]*\s+){esc}\s*\("
            )),
            ("field", re.compile(
                rf"^\s*(?:(?:public|private|protected|static|final|volatile|transient|val|var|const)\s+)+(?:[A-Za-z_][\w<>\[\],.?]*\s+)?{esc}\s*(?:=|;)"
            )),
        ])
    if lang in ("cpp", ""):
        pats.extend([
            ("class", re.compile(rf"\b(?:class|struct|enum(?:\s+class)?|union|namespace)\s+{esc}\b")),
            ("macro", re.compile(rf"^\s*#\s*define\s+{esc}\b")),
            ("type", re.compile(rf"\b(?:typedef\b[^;]*\b{esc}\s*;|using\s+{esc}\s*=)")),
            ("function", re.compile(rf"^\s*(?:template\s*<[^>]*>\s*)?(?:(?:virtual|static|inline|explicit|constexpr|extern|friend|const)\s+)*(?:[\w:*&<>]+\s+)+(?:[\w:]+::)?{esc}\s*\(")),
            ("field", re.compile(
                rf"^\s*(?:(?:static|const|constexpr|mutable|extern|inline)\s+)*(?!return\b|new\b|delete\b|throw\b|case\b|typedef\b|using\b)[A-Za-z_][\w:*&<>]*\s+{esc}\s*(?:=|;|\[)"
            )),
        ])
    if lang in ("python", ""):
        pats.extend([
            ("class", re.compile(rf"^\s*class\s+{esc}\b")),
            ("function", re.compile(rf"^\s*(?:async\s+)?def\s+{esc}\s*\(")),
            ("field", re.compile(rf"^\s*{esc}\s*(?::[^=]+)?=")),
        ])
    if lang in ("javascript", ""):
        pats.extend([
            ("class", re.compile(rf"\bclass\s+{esc}\b")),
            ("function", re.compile(rf"\b(?:async\s+)?function\s+{esc}\s*\(|\b(?:const|let|var)\s+{esc}\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>")),
            ("field", re.compile(rf"^\s*(?:export\s+)?(?:const|let|var)\s+{esc}\s*=")),
        ])
    if lang in ("bash", ""):
        pats.append(("function", re.compile(rf"^\s*(?:function\s+{esc}\b|{esc}\s*\(\s*\))")))
    return pats


def _scan_file_for_definition(fp: Path, base: Path, symbol: str, pats: List[Tuple[str, re.Pattern]], is_current: bool) -> List[dict]:
    found: List[dict] = []
    try:
        if fp.stat().st_size > MAX_FILE_BYTES:
            return found
        raw = fp.read_bytes()
        if _is_probably_binary(raw):
            return found
        lines = raw.decode("utf-8", errors="replace").splitlines()
    except Exception:
        return found

    rel = fp.relative_to(base).as_posix()
    for idx, line in enumerate(lines, 1):
        if symbol not in line:
            continue
        stripped = line.strip()
        if stripped.startswith(("//", "*", "#", "/*", "import ", "package ")):
            if not stripped.startswith("#define") and not stripped.startswith("# define"):
                continue
        for kind, pat in pats:
            m = pat.search(line)
            if m:
                col = line.find(symbol) + 1
                found.append({
                    "path": rel,
                    "name": fp.name,
                    "line": idx,
                    "col": max(1, col),
                    "kind": kind,
                    "signature": stripped[:140],
                    "is_current": is_current,
                })
                break
        if len(found) >= 8:
            break
    return found


def _iter_candidate_files(base: Path, current_fp: Optional[Path], allowed_exts: set, max_files: int = 250):
    """Yield source files prioritizing current dir -> parent dir -> rest of workspace."""
    seen = set()
    yielded = 0

    def _walk_dir(start_dir: Path, max_depth: int):
        nonlocal yielded
        if not start_dir.is_dir():
            return
        start_parts = len(start_dir.parts)
        for cur_root, dirs, files in os.walk(start_dir):
            cur_p = Path(cur_root)
            depth = len(cur_p.parts) - start_parts
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            if depth >= max_depth:
                dirs[:] = []
            for fname in sorted(files):
                if Path(fname).suffix.lower() not in allowed_exts:
                    continue
                fp = (cur_p / fname).resolve()
                if fp in seen:
                    continue
                seen.add(fp)
                yield fp
                yielded += 1
                if yielded >= max_files:
                    return

    if current_fp and current_fp.is_file():
        rp = current_fp.resolve()
        seen.add(rp)
        yield rp
        yielded += 1
        # Same folder first, then parent folder
        for fp in _walk_dir(rp.parent, max_depth=2):
            yield fp
            if yielded >= max_files:
                return
        if rp.parent != base and rp.parent.parent != base.parent:
            try:
                rp.parent.parent.relative_to(base)
                for fp in _walk_dir(rp.parent.parent, max_depth=3):
                    yield fp
                    if yielded >= max_files:
                        return
            except Exception:
                pass

    for fp in _walk_dir(base, max_depth=5):
        yield fp
        if yielded >= max_files:
            return


def _extract_symbols_from_text(text: str, lang: str, source_name: str) -> List[dict]:
    """Extract classes, methods (with params & owner), fields, functions, and macros for autocomplete."""
    out: List[dict] = []
    seen = set()
    text = _mask_comments_and_strings(text, lang)

    def _add(label: str, kind: str, detail: str, insert_text: str, owner: str = "", sym_type: str = ""):
        key = (owner, label, kind, detail[:110])
        if not label or len(label) < 2 or key in seen:
            return
        seen.add(key)
        item = {
            "label": label,
            "kind": kind,
            "detail": detail[:110],
            "insertText": insert_text,
            "source": source_name,
        }
        if owner:
            item["owner"] = owner
        if sym_type:
            item["type"] = sym_type
        out.append(item)

    if lang in ("java", "kotlin"):
        # Track class/interface/enum/record declarations and their positions to assign owners
        class_spans: List[Tuple[int, str]] = []
        for m in re.finditer(r"\b(class|interface|enum|record|object)\s+([A-Za-z_]\w*)", text):
            cls_name = m.group(2)
            class_spans.append((m.start(), cls_name))
            _add(cls_name, "class", f"{m.group(1)} {cls_name}", cls_name)

        def _owner_at(pos: int) -> str:
            cur = ""
            for sp, cname in class_spans:
                if sp <= pos:
                    cur = cname
                else:
                    break
            return cur

        _skip_kw = {"if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "synchronized", "assert"}
        for m in re.finditer(
            r"^[ \t]*(?:(?:public|private|protected|static|final|synchronized|abstract|override|suspend|open|internal|default|native)\s+)*"
            r"(?:<[^>]+>\s+)?(?:(fun)\s+|([A-Za-z_][\w<>\[\],.?]*)\s+)"
            r"([a-zA-Z_]\w*)\s*(\([^)\n]{0,110}\))\s*(?:throws\s+[\w.,\s]+)?(?:\{|;)",
            text, re.M
        ):
            ret_type = (m.group(2) or "fun").strip()
            name, params = m.group(3), m.group(4)
            if name in _skip_kw or ret_type in _skip_kw:
                continue
            owner = _owner_at(m.start())
            clean_params = re.sub(r"\s+", " ", params).strip()
            _add(
                name,
                "method",
                f"{ret_type} {name}{clean_params}",
                f"{name}()" if clean_params == "()" else f"{name}(",
                owner=owner,
                sym_type=ret_type,
            )

        # Class fields / member variables (Java)
        for m in re.finditer(
            r"^[ \t]*(?:(?:public|private|protected|static|final|volatile|transient)\s+)+"
            r"([A-Za-z_][\w<>\[\],.?]*)\s+([a-zA-Z_]\w*)\s*(?:=|;)",
            text, re.M
        ):
            ftype, fname = m.group(1), m.group(2)
            if fname in _skip_kw or ftype in _skip_kw:
                continue
            owner = _owner_at(m.start())
            _add(fname, "field", f"{ftype} {fname}", fname, owner=owner, sym_type=ftype)

    elif lang == "cpp":
        class_spans: List[Tuple[int, str]] = []
        for m in re.finditer(r"\b(class|struct|enum(?:\s+class)?|namespace)\s+([A-Za-z_]\w*)", text):
            cname = m.group(2)
            if m.group(1) in ("class", "struct"):
                class_spans.append((m.start(), cname))
            _add(cname, "class", f"{m.group(1)} {cname}", cname)

        def _cpp_owner_at(pos: int) -> str:
            cur = ""
            for sp, cname in class_spans:
                if sp <= pos:
                    cur = cname
                else:
                    break
            return cur

        for m in re.finditer(r"^[ \t]*#\s*define\s+([A-Za-z_]\w*)", text, re.M):
            _add(m.group(1), "macro", f"#define {m.group(1)}", m.group(1))

        _cpp_skip = {"if", "for", "while", "switch", "catch", "return", "sizeof", "alignof", "decltype", "delete", "new"}
        for m in re.finditer(
            r"^[ \t]*(?:(?:virtual|static|inline|explicit|constexpr|extern|const)\s+)*"
            r"([A-Za-z_][\w:*&<>]*)\s+(?:([A-Za-z_]\w*)::)?([A-Za-z_~]\w*)\s*(\([^)\n]{0,110}\))\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?(?:final\s*)?(?:=\s*0\s*)?(?:\{|;)",
            text, re.M
        ):
            ret_type = m.group(1).strip()
            qual_cls = (m.group(2) or "").strip()
            name, params = m.group(3), m.group(4)
            if name in _cpp_skip or ret_type in _cpp_skip:
                continue
            # Skip indented local variable constructor-like statements inside function bodies
            # (e.g. `    std::lock_guard<std::mutex> guard(mLock);`)
            full_match = m.group(0)
            if full_match.rstrip().endswith(";") and not class_spans and (full_match.startswith(" ") or full_match.startswith("\t")):
                continue
            owner = qual_cls or _cpp_owner_at(m.start())
            clean_params = re.sub(r"\s+", " ", params).strip()
            kind = "method" if owner else "function"
            _add(
                name,
                kind,
                f"{ret_type} {name}{clean_params}",
                f"{name}()" if clean_params == "()" else f"{name}(",
                owner=owner,
                sym_type=ret_type,
            )

        # C++ member variables inside class/struct (e.g. "int mCount;" or "std::string mName_ = ...;")
        if class_spans:
            for m in re.finditer(
                r"^[ \t]+(?:(?:mutable|static|const|constexpr)\s+)*"
                r"([A-Za-z_][\w:*&<>]*)\s+([a-zA-Z_]\w*)\s*(?:=|;|\[)",
                text, re.M
            ):
                ftype, fname = m.group(1).strip(), m.group(2).strip()
                if fname in _cpp_skip or ftype in _cpp_skip or ftype in ("return", "using", "typedef", "friend", "public", "private", "protected"):
                    continue
                owner = _cpp_owner_at(m.start())
                if owner:
                    _add(fname, "field", f"{ftype} {fname}", fname, owner=owner, sym_type=ftype)

    elif lang == "python":
        for m in re.finditer(r"^[ \t]*class\s+([A-Za-z_]\w*)", text, re.M):
            _add(m.group(1), "class", f"class {m.group(1)}", m.group(1))
        for m in re.finditer(r"^[ \t]*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*(\([^)\n]{0,90}\))", text, re.M):
            name, params = m.group(1), m.group(2)
            _add(name, "function", f"def {name}{params}", f"{name}(")
    elif lang == "javascript":
        for m in re.finditer(r"\bclass\s+([A-Za-z_]\w*)", text):
            _add(m.group(1), "class", f"class {m.group(1)}", m.group(1))
        for m in re.finditer(r"\b(?:async\s+)?function\s+([A-Za-z_]\w*)\s*(\([^)\n]{0,90}\))", text):
            _add(m.group(1), "function", f"function {m.group(1)}{m.group(2)}", f"{m.group(1)}(")

    return out


@code_bp.route("/api/code/definition", methods=["GET"])
def api_code_definition():
    """Find definition(s) of a symbol in the current file and workspace."""
    root_id = request.args.get("root", "")
    symbol = (request.args.get("symbol") or "").strip()
    current_path = (request.args.get("current_path") or "").strip()
    lang = (request.args.get("lang") or "").strip().lower()
    no_bm25 = request.args.get("no_bm25", "0") in ("1", "true", "True")

    if not symbol or not re.match(r"^[A-Za-z_]\w*$", symbol):
        return jsonify({"ok": False, "error": "Invalid or empty symbol.", "matches": []}), 400

    base, _, err = _resolve_safe_path(root_id, "")
    if err or not base:
        return jsonify({"ok": False, "error": err or "Invalid root.", "matches": []}), 400

    cur_fp = None
    if current_path:
        _, target, terr = _resolve_safe_path(root_id, current_path)
        if not terr and target and target.is_file():
            cur_fp = target
            if not lang:
                lang = detect_language(target.name)

    allowed_exts = _SOURCE_EXTS_BY_LANG.get(lang, _ALL_CODE_EXTS)
    pats = _build_def_patterns(symbol, lang)
    matches: List[dict] = []
    max_scan = 260
    scanned_files = 0

    for fp in _iter_candidate_files(base, cur_fp, allowed_exts, max_files=max_scan):
        scanned_files += 1
        is_cur = bool(cur_fp and fp == cur_fp.resolve())
        hits = _scan_file_for_definition(fp, base, symbol, pats, is_cur)
        matches.extend(hits)
        if len(matches) >= 20:
            break

    if not no_bm25 and len(matches) < 5:
        seen_keys = {(m["path"], m["line"]) for m in matches}
        for bh in _bm25_search_for_vscode(symbol, limit=10, root_id=root_id, symbol_only=True):
            bkey = (bh["path"], bh["line"])
            if bkey in seen_keys:
                continue
            seen_keys.add(bkey)
            matches.append({
                "path": bh["path"],
                "root": bh["root"],
                "line": bh["line"],
                "col": bh.get("col", 1),
                "kind": "bm25",
                "preview": bh["preview"],
                "is_current": False,
                "cross_module": bh.get("cross_module", False),
                "source": "bm25s",
            })

    # Prioritize: current file first, then local exact class/method/function/macro, then cross-module BM25s
    matches.sort(key=lambda m: (0 if m["is_current"] else 1, 1 if m.get("cross_module") else 0, 0 if m["kind"] in ("class", "method", "function") else 1, m["path"], m["line"]))
    return jsonify({
        "ok": True,
        "symbol": symbol,
        "lang": lang,
        "matches": matches[:20],
        "truncated": scanned_files >= max_scan or len(matches) >= 20,
        "scanned_files": scanned_files,
    })


@code_bp.route("/api/code/symbols", methods=["GET"])
def api_code_symbols():
    """Return workspace symbols (methods, functions, classes, macros) for autocomplete."""
    root_id = request.args.get("root", "")
    current_path = (request.args.get("current_path") or "").strip()
    lang = (request.args.get("lang") or "").strip().lower()

    base, _, err = _resolve_safe_path(root_id, "")
    if err or not base:
        return jsonify({"ok": False, "error": err or "Invalid root.", "symbols": []}), 400

    cur_fp = None
    if current_path:
        _, target, terr = _resolve_safe_path(root_id, current_path)
        if not terr and target and target.is_file():
            cur_fp = target
            if not lang:
                lang = detect_language(target.name)

    allowed_exts = _SOURCE_EXTS_BY_LANG.get(lang, _ALL_CODE_EXTS)
    symbols: List[dict] = []
    seen = set()

    for fp in _iter_candidate_files(base, cur_fp, allowed_exts, max_files=55):
        try:
            if fp.stat().st_size > 512 * 1024:
                continue
            raw = fp.read_bytes()
            if _is_probably_binary(raw):
                continue
            text = raw.decode("utf-8", errors="replace")
            file_lang = detect_language(fp.name)
            for sym in _extract_symbols_from_text(text, file_lang, fp.name):
                k = (sym.get("owner", ""), sym["label"], sym["kind"], sym.get("detail", ""))
                if k not in seen:
                    seen.add(k)
                    symbols.append(sym)
                    if len(symbols) >= 600:
                        break
        except Exception:
            continue
        if len(symbols) >= 600:
            break

    return jsonify({"ok": True, "lang": lang, "symbols": symbols})


@code_bp.route("/api/code/references", methods=["GET"])
def api_code_references():
    """Find all references/usages of a symbol across the active workspace root."""
    root_id = request.args.get("root", "")
    symbol = (request.args.get("symbol") or "").strip()
    current_path = (request.args.get("current_path") or "").strip()
    lang = (request.args.get("lang") or "").strip().lower()
    no_bm25 = request.args.get("no_bm25", "0") in ("1", "true", "True")
    limit = _safe_int(request.args.get("limit"), 80, lo=1, hi=200)

    if not symbol or not re.match(r"^[A-Za-z_]\w*$", symbol):
        return jsonify({"ok": False, "error": "Invalid or empty symbol.", "matches": []}), 400

    base, _, err = _resolve_safe_path(root_id, "")
    if err or not base:
        return jsonify({"ok": False, "error": err or "Invalid root.", "matches": []}), 400

    cur_fp = None
    if current_path:
        _, target, terr = _resolve_safe_path(root_id, current_path)
        if not terr and target and target.is_file():
            cur_fp = target

    allowed_exts = _SOURCE_EXTS_BY_LANG.get(lang, _ALL_CODE_EXTS) | {".aidl", ".xml", ".bp", ".mk"}
    sym_re = re.compile(rf"\b{re.escape(symbol)}\b")
    matches: List[dict] = []
    max_scan = 320
    scanned_files = 0

    for fp in _iter_candidate_files(base, cur_fp, allowed_exts, max_files=max_scan):
        scanned_files += 1
        try:
            if fp.stat().st_size > 768 * 1024:
                continue
            raw = fp.read_bytes()
            if _is_probably_binary(raw):
                continue
            text = raw.decode("utf-8", errors="replace")
            if symbol not in text:
                continue
            rel = fp.relative_to(base).as_posix()
            is_cur = bool(cur_fp and fp == cur_fp.resolve())
            for lineno, line in enumerate(text.splitlines(), 1):
                m = sym_re.search(line)
                if m:
                    matches.append({
                        "path": rel,
                        "line": lineno,
                        "col": m.start() + 1,
                        "kind": "ref",
                        "preview": line.strip()[:160],
                        "is_current": is_cur,
                    })
                    if len(matches) >= limit:
                        break
        except Exception:
            continue
        if len(matches) >= limit:
            break

    if len(matches) < limit:
        seen_keys = {(m["path"], m["line"]) for m in matches}
        for bh in _bm25_search_for_vscode(symbol, limit=min(25, limit - len(matches)), root_id=root_id, symbol_only=True):
            bkey = (bh["path"], bh["line"])
            if bkey in seen_keys:
                continue
            seen_keys.add(bkey)
            matches.append({
                "path": bh["path"],
                "root": bh["root"],
                "line": bh["line"],
                "col": bh.get("col", 1),
                "kind": "ref",
                "preview": bh["preview"],
                "is_current": False,
                "cross_module": bh.get("cross_module", False),
                "source": "bm25s",
            })

    matches.sort(key=lambda m: (0 if m["is_current"] else 1, m["path"], m["line"]))
    return jsonify({
        "ok": True,
        "symbol": symbol,
        "matches": matches[:limit],
        "truncated": scanned_files >= max_scan or len(matches) >= limit,
        "scanned_files": scanned_files,
    })


def _bm25_search_for_vscode(
    query: str,
    limit: int = 25,
    root_id: str = "",
    project: str = "",
    aosp_version: str = "",
    symbol_only: bool = False,
    timeout_s: float = 4.0,
) -> List[dict]:
    """Run pure BM25s keyword search on the dedicated Visual Code thread pool (never blocks AI tab)."""
    q = str(query or "").strip()
    if not q:
        return []
    try:
        from concurrent.futures import TimeoutError as FuturesTimeoutError
        from ai.ai_executors import get_vscode_pool
        from ai.ai_path import resolve_knowledge_abs_path
        from ai.db import get_vector_db
        from ai.db.utils import find_matching_line_in_chunk
        from ai.telua_mcp_skill import get_all_configured_sources
    except Exception:
        return []

    roots_map, default_id, _ = _build_roots()
    active_rid = (root_id or default_id).strip()
    active_base = None
    if active_rid in roots_map and roots_map[active_rid].get("exists"):
        try:
            active_base = Path(roots_map[active_rid]["path"]).resolve()
        except Exception:
            active_base = None

    def _worker() -> List[dict]:
        data_dir = get_root() / "ai_agent" / "data"
        vdb = get_vector_db(base_dir=data_dir)
        recs, _ = vdb.query(
            query_text=q,
            n_results=max(1, min(int(limit), 50)),
            project=project,
            aosp_version=aosp_version,
            search_mode="keyword",
            alpha=0.0,
        )
        src_map = {}
        for s in get_all_configured_sources():
            sid = str(s.get("id") or "").strip()
            if sid and s.get("dir"):
                src_map[sid] = str(s["dir"])

        out: List[dict] = []
        seen = set()
        for rec in recs:
            meta = rec.get("meta") or {}
            abs_str = resolve_knowledge_abs_path(meta, source_dirs=src_map)
            if not abs_str:
                continue
            p_abs = Path(abs_str)
            if not p_abs.is_file():
                continue
            found = find_matching_line_in_chunk(
                str(rec.get("text") or ""),
                q,
                start_line=int(meta.get("start_line") or 1),
                symbol_only=symbol_only,
                fallback_name=p_abs.name,
            )
            if found is None:
                continue
            match_line, match_col, preview = found

            # Map to active Visual Code root if inside it, else open via safe "indexed" root
            target_root = "indexed"
            target_path = p_abs.resolve().as_posix()
            cross_module = True
            if active_base is not None:
                try:
                    target_path = p_abs.resolve().relative_to(active_base).as_posix()
                    target_root = active_rid
                    cross_module = False
                except ValueError:
                    pass

            dedup_key = (target_root, target_path, match_line)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            out.append({
                "root": target_root,
                "path": target_path,
                "name": p_abs.name,
                "rel_display": str(meta.get("rel_path") or p_abs.name),
                "line": match_line,
                "col": match_col,
                "preview": preview,
                "shard": str(rec.get("shard") or ""),
                "score": round(float(rec.get("bm25_score") or 0.0), 3),
                "cross_module": cross_module,
                "engine": str(rec.get("search_engine") or "bm25s"),
            })
        return out

    fut = get_vscode_pool().submit(_worker)
    try:
        return fut.result(timeout=timeout_s)
    except FuturesTimeoutError:
        fut.cancel()
        return []
    except Exception:
        return []


@code_bp.route("/api/code/bm25-search", methods=["GET"])
def api_code_bm25_search():
    """Ultra-fast BM25s indexed search for Visual Code Explorer & Quick Open (#symbol)."""
    q = (request.args.get("q") or "").strip()
    root_id = (request.args.get("root") or "").strip()
    project = (request.args.get("project") or "").strip()
    aosp_version = (request.args.get("aosp_version") or "").strip()
    limit = _safe_int(request.args.get("limit"), 25, lo=1, hi=50)
    if not q or len(q) < 2:
        return jsonify({"ok": True, "query": q, "matches": [], "engine": "bm25s"})
    t0 = time.perf_counter()
    matches = _bm25_search_for_vscode(
        q,
        limit=limit,
        root_id=root_id,
        project=project,
        aosp_version=aosp_version,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return jsonify({
        "ok": True,
        "query": q,
        "matches": matches,
        "elapsed_ms": elapsed_ms,
        "engine": matches[0]["engine"] if matches else "bm25s",
    })


_JVM_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z_][\w.]*)\s*;?")
_JVM_CLASS_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9_]{1,}$")
_JAVA_COMMON_IMPORTS = {
    "List": ["java.util.List"],
    "ArrayList": ["java.util.ArrayList"],
    "LinkedList": ["java.util.LinkedList"],
    "Map": ["java.util.Map"],
    "HashMap": ["java.util.HashMap"],
    "LinkedHashMap": ["java.util.LinkedHashMap"],
    "TreeMap": ["java.util.TreeMap"],
    "ConcurrentHashMap": ["java.util.concurrent.ConcurrentHashMap"],
    "Set": ["java.util.Set"],
    "HashSet": ["java.util.HashSet"],
    "LinkedHashSet": ["java.util.LinkedHashSet"],
    "Optional": ["java.util.Optional"],
    "Arrays": ["java.util.Arrays"],
    "Collections": ["java.util.Collections"],
    "Objects": ["java.util.Objects"],
    "UUID": ["java.util.UUID"],
    "Queue": ["java.util.Queue"],
    "Deque": ["java.util.Deque"],
    "ArrayDeque": ["java.util.ArrayDeque"],
    "Executor": ["java.util.concurrent.Executor"],
    "ExecutorService": ["java.util.concurrent.ExecutorService"],
    "Executors": ["java.util.concurrent.Executors"],
    "CompletableFuture": ["java.util.concurrent.CompletableFuture"],
    "CountDownLatch": ["java.util.concurrent.CountDownLatch"],
    "TimeUnit": ["java.util.concurrent.TimeUnit"],
    "AtomicBoolean": ["java.util.concurrent.atomic.AtomicBoolean"],
    "AtomicInteger": ["java.util.concurrent.atomic.AtomicInteger"],
    "AtomicReference": ["java.util.concurrent.atomic.AtomicReference"],
    "ReentrantLock": ["java.util.concurrent.locks.ReentrantLock"],
    "File": ["java.io.File"],
    "IOException": ["java.io.IOException"],
    "InputStream": ["java.io.InputStream"],
    "OutputStream": ["java.io.OutputStream"],
    "BufferedReader": ["java.io.BufferedReader"],
    "PrintWriter": ["java.io.PrintWriter"],
    "Path": ["java.nio.file.Path"],
    "Paths": ["java.nio.file.Paths"],
    "Files": ["java.nio.file.Files"],
    "StandardCharsets": ["java.nio.charset.StandardCharsets"],
    "Pattern": ["java.util.regex.Pattern"],
    "Matcher": ["java.util.regex.Matcher"],
    "Log": ["android.util.Log"],
    "Slog": ["android.util.Slog"],
    "SparseArray": ["android.util.SparseArray"],
    "ArrayMap": ["android.util.ArrayMap"],
    "Context": ["android.content.Context"],
    "Intent": ["android.content.Intent"],
    "IntentFilter": ["android.content.IntentFilter"],
    "BroadcastReceiver": ["android.content.BroadcastReceiver"],
    "ComponentName": ["android.content.ComponentName"],
    "ServiceConnection": ["android.content.ServiceConnection"],
    "Bundle": ["android.os.Bundle"],
    "Handler": ["android.os.Handler"],
    "HandlerThread": ["android.os.HandlerThread"],
    "Looper": ["android.os.Looper"],
    "Message": ["android.os.Message"],
    "Binder": ["android.os.Binder"],
    "IBinder": ["android.os.IBinder"],
    "Parcel": ["android.os.Parcel"],
    "Parcelable": ["android.os.Parcelable"],
    "RemoteException": ["android.os.RemoteException"],
    "SystemClock": ["android.os.SystemClock"],
    "UserHandle": ["android.os.UserHandle"],
    "Car": ["android.car.Car"],
    "CarPropertyManager": ["android.car.hardware.property.CarPropertyManager"],
    "CarPropertyValue": ["android.car.hardware.CarPropertyValue"],
    "VehiclePropertyIds": ["android.car.VehiclePropertyIds"],
    "NonNull": ["android.annotation.NonNull", "androidx.annotation.NonNull"],
    "Nullable": ["android.annotation.Nullable", "androidx.annotation.Nullable"],
    "VisibleForTesting": ["com.android.internal.annotations.VisibleForTesting", "androidx.annotation.VisibleForTesting"],
    "GuardedBy": ["com.android.internal.annotations.GuardedBy"],
    "Test": ["org.junit.Test"],
    "Before": ["org.junit.Before"],
    "After": ["org.junit.After"],
    "Mock": ["org.mockito.Mock"],
    "Mockito": ["org.mockito.Mockito"],
}


def _extract_jvm_package(fp: Path) -> str:
    """Read only the first ~40 lines of a Java/Kotlin file to extract its package name."""
    try:
        with fp.open("r", encoding="utf-8", errors="ignore") as f:
            for idx, line in enumerate(f):
                if idx >= 45:
                    break
                m = _JVM_PACKAGE_RE.match(line)
                if m:
                    return m.group(1).strip()
    except OSError:
        return ""
    return ""


@code_bp.route("/api/code/auto-import", methods=["GET"])
def api_code_auto_import():
    """Resolve Java/Kotlin FQN import candidates for a class name via workspace + BM25s + stdlib."""
    symbol = (request.args.get("symbol") or "").strip()
    root_id = (request.args.get("root") or "").strip()
    current_path = (request.args.get("current_path") or "").strip()
    if not _JVM_CLASS_NAME_RE.match(symbol):
        return jsonify({"ok": True, "symbol": symbol, "candidates": []})

    candidates: List[dict] = []
    seen_fqn = set()

    def _add_candidate(pkg: str, source: str, rel_path: str = ""):
        pkg_clean = str(pkg or "").strip()
        if not pkg_clean:
            return
        fqn = f"{pkg_clean}.{symbol}"
        if fqn in seen_fqn:
            return
        seen_fqn.add(fqn)
        candidates.append({
            "fqn": fqn,
            "package": pkg_clean,
            "symbol": symbol,
            "source": source,
            "path": rel_path,
        })

    # 1. Workspace Java/Kotlin files matching `<Symbol>.java` / `<Symbol>.kt` or declaring the type
    base, _, err = _resolve_safe_path(root_id, "")
    cur_fp = None
    if not err and base:
        if current_path:
            _, target, terr = _resolve_safe_path(root_id, current_path)
            if not terr and target and target.is_file():
                cur_fp = target
        decl_pat = re.compile(
            r"\b(?:class|interface|enum|record|object|@interface)\s+" + re.escape(symbol) + r"\b"
        )
        jvm_exts = {".java", ".kt", ".kts"}
        exact_names = {f"{symbol}.java", f"{symbol}.kt"}
        for fp in _iter_candidate_files(base, cur_fp, jvm_exts, max_files=320):
            if cur_fp and fp == cur_fp:
                continue
            try:
                rel = fp.relative_to(base).as_posix()
            except ValueError:
                rel = fp.name
            if fp.name in exact_names:
                pkg = _extract_jvm_package(fp)
                if pkg:
                    _add_candidate(pkg, "workspace", rel)
                    if len(candidates) >= 5:
                        break
            elif len(candidates) < 3:
                try:
                    if fp.stat().st_size > 160_000:
                        continue
                    txt = fp.read_text(encoding="utf-8", errors="ignore")
                    if decl_pat.search(txt):
                        m_pkg = _JVM_PACKAGE_RE.search(txt[:2500])
                        if m_pkg:
                            _add_candidate(m_pkg.group(1), "workspace", rel)
                except OSError:
                    continue

    # 2. Cross-module BM25s index (runs on dedicated vscode thread pool)
    if len(candidates) < 5:
        bm25_hits = _bm25_search_for_vscode(
            symbol,
            limit=10,
            root_id=root_id,
            symbol_only=True,
            timeout_s=2.0,
        )
        for hit in bm25_hits:
            name = str(hit.get("name") or "")
            if not (name.endswith(".java") or name.endswith(".kt")):
                continue
            hit_root = str(hit.get("root") or root_id)
            hit_path = str(hit.get("path") or "")
            _, fp, ferr = _resolve_safe_path(hit_root, hit_path)
            if ferr or not fp or not fp.is_file():
                continue
            # Prefer exact filename match or actual type declaration
            is_exact = name in (f"{symbol}.java", f"{symbol}.kt")
            if not is_exact:
                prev = str(hit.get("preview") or "")
                if not re.search(
                    r"\b(?:class|interface|enum|record|object|@interface)\s+" + re.escape(symbol) + r"\b",
                    prev,
                ):
                    continue
            pkg = _extract_jvm_package(fp)
            if pkg:
                _add_candidate(pkg, "bm25s", str(hit.get("rel_display") or hit_path))
                if len(candidates) >= 6:
                    break

    # 3. Common Java / Android / AAOS stdlib fallback
    for fqn in _JAVA_COMMON_IMPORTS.get(symbol, []):
        pkg = fqn.rsplit(".", 1)[0]
        _add_candidate(pkg, "stdlib", "")

    return jsonify({
        "ok": True,
        "symbol": symbol,
        "candidates": candidates[:6],
    })


@code_bp.route("/api/code/grep", methods=["GET"])
def api_code_grep():
    """Search text/code content across files in the active workspace root."""
    root_id = request.args.get("root", "")
    query = (request.args.get("q") or "").strip()
    case_sensitive = request.args.get("case", "0") in ("1", "true", "True")
    current_path = (request.args.get("current_path") or "").strip()
    limit = _safe_int(request.args.get("limit"), 100, lo=1, hi=200)

    if len(query) < 2:
        return jsonify({"ok": False, "error": "Nhập ít nhất 2 ký tự để tìm kiếm nội dung.", "matches": []}), 400

    base, _, err = _resolve_safe_path(root_id, "")
    if err or not base:
        return jsonify({"ok": False, "error": err or "Invalid root.", "matches": []}), 400

    cur_fp = None
    if current_path:
        _, target, terr = _resolve_safe_path(root_id, current_path)
        if not terr and target and target.is_file():
            cur_fp = target

    grep_exts = _ALL_CODE_EXTS | {
        ".md", ".rst", ".txt", ".json", ".yaml", ".yml", ".xml", ".aidl",
        ".bp", ".mk", ".sh", ".css", ".html", ".config", ".conf", ".ini",
    }
    needle = query if case_sensitive else query.lower()
    matches: List[dict] = []
    max_scan = 360
    scanned_files = 0

    for fp in _iter_candidate_files(base, cur_fp, grep_exts, max_files=max_scan):
        scanned_files += 1
        try:
            if fp.stat().st_size > 768 * 1024:
                continue
            raw = fp.read_bytes()
            if _is_probably_binary(raw):
                continue
            text = raw.decode("utf-8", errors="replace")
            hay_all = text if case_sensitive else text.lower()
            if needle not in hay_all:
                continue
            rel = fp.relative_to(base).as_posix()
            is_cur = bool(cur_fp and fp == cur_fp.resolve())
            for lineno, line in enumerate(text.splitlines(), 1):
                hay = line if case_sensitive else line.lower()
                idx = hay.find(needle)
                if idx >= 0:
                    matches.append({
                        "path": rel,
                        "line": lineno,
                        "col": idx + 1,
                        "preview": line.strip()[:160],
                        "is_current": is_cur,
                    })
                    if len(matches) >= limit:
                        break
        except Exception:
            continue
        if len(matches) >= limit:
            break

    if len(matches) < limit:
        seen_keys = {(m["path"], m["line"]) for m in matches}
        for bh in _bm25_search_for_vscode(query, limit=min(25, limit - len(matches)), root_id=root_id, symbol_only=False):
            bkey = (bh["path"], bh["line"])
            if bkey in seen_keys:
                continue
            seen_keys.add(bkey)
            matches.append({
                "path": bh["path"],
                "root": bh["root"],
                "line": bh["line"],
                "col": bh.get("col", 1),
                "kind": "bm25",
                "preview": bh["preview"],
                "is_current": False,
                "cross_module": bh.get("cross_module", False),
                "source": "bm25s",
            })

    matches.sort(key=lambda m: (0 if m["is_current"] else 1, 1 if m.get("cross_module") else 0, m["path"], m["line"]))
    return jsonify({
        "ok": True,
        "query": query,
        "matches": matches[:limit],
        "truncated": scanned_files >= max_scan or len(matches) >= limit,
        "scanned_files": scanned_files,
    })


@code_bp.route("/api/code/switch-header", methods=["GET"])
def api_code_switch_header():
    """Switch between C/C++ header (.h/.hpp/.hh) and source (.cpp/.cc/.cxx/.c) files."""
    root_id = request.args.get("root", "")
    rel_path = (request.args.get("path") or "").strip()
    if not rel_path:
        return jsonify({"ok": False, "error": "Missing path."}), 400
    base, target, err = _resolve_safe_path(root_id, rel_path)
    if err or not base or not target:
        return jsonify({"ok": False, "error": err or "Invalid path."}), 400

    ext = target.suffix.lower()
    stem = target.stem
    header_exts = (".h", ".hpp", ".hh", ".hxx")
    source_exts = (".cpp", ".cc", ".cxx", ".c")
    if ext in header_exts:
        want_exts = source_exts
    elif ext in source_exts:
        want_exts = header_exts
    else:
        return jsonify({"ok": False, "error": "Chỉ hỗ trợ chuyển đổi cho file C/C++ (.h/.hpp <-> .cpp/.cc/.c)."}), 400

    # 1. Check same directory first
    for wext in want_exts:
        cand = target.with_suffix(wext)
        if cand.is_file():
            return jsonify({"ok": True, "path": cand.relative_to(base).as_posix()})

    # 2. Check common sibling include/ <-> src/ folders
    parent_parts = list(target.parent.relative_to(base).parts)
    for idx, part in enumerate(parent_parts):
        swaps = ("src", "source", "jni") if part.lower() in ("include", "inc", "headers") else (
            ("include", "inc", "headers") if part.lower() in ("src", "source", "jni") else ()
        )
        for sw in swaps:
            alt_parts = list(parent_parts)
            alt_parts[idx] = sw
            alt_dir = base.joinpath(*alt_parts)
            for wext in want_exts:
                cand = alt_dir / f"{stem}{wext}"
                if cand.is_file():
                    return jsonify({"ok": True, "path": cand.relative_to(base).as_posix()})

    # 3. Fallback: search workspace candidate files for matching stem
    want_set = set(want_exts)
    for fp in _iter_candidate_files(base, None, want_set, max_files=350):
        if fp.stem == stem and fp.suffix.lower() in want_set:
            return jsonify({"ok": True, "path": fp.relative_to(base).as_posix()})

    return jsonify({"ok": False, "error": f"Không tìm thấy file tương ứng cho '{target.name}'."}), 404


@code_bp.route("/api/code/git-blame", methods=["GET"])
def api_code_git_blame():
    """Run git blame around a specific line in the active file."""
    root_id = request.args.get("root", "")
    rel_path = (request.args.get("path") or "").strip()
    line = _safe_int(request.args.get("line"), 1, lo=1)
    radius = _safe_int(request.args.get("radius"), 8, lo=0, hi=25)
    if not rel_path:
        return jsonify({"ok": False, "error": "Missing path."}), 400
    base, target, err = _resolve_safe_path(root_id, rel_path)
    if err or not base or not target or not target.is_file():
        return jsonify({"ok": False, "error": err or "File not found."}), 404

    start_ln = max(1, line - radius)
    end_ln = line + radius
    try:
        proc = subprocess.run(
            ["git", "-C", str(target.parent), "blame", "-L", f"{start_ln},{end_ln}", "--porcelain", "--", target.name],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "git blame failed").strip()
            return jsonify({"ok": False, "error": msg[:240]}), 400

        commits: Dict[str, dict] = {}
        entries: List[dict] = []
        cur_sha = ""
        cur_line = start_ln
        for raw_ln in proc.stdout.splitlines():
            m_hdr = re.match(r"^([0-9a-f]{40})\s+\d+\s+(\d+)", raw_ln)
            if m_hdr:
                cur_sha = m_hdr.group(1)
                cur_line = int(m_hdr.group(2))
                commits.setdefault(cur_sha, {"sha": cur_sha[:8], "author": "", "time": 0, "summary": ""})
            elif raw_ln.startswith("author ") and cur_sha:
                commits[cur_sha]["author"] = raw_ln[7:].strip()
            elif raw_ln.startswith("author-time ") and cur_sha:
                try:
                    commits[cur_sha]["time"] = int(raw_ln[12:].strip())
                except ValueError:
                    pass
            elif raw_ln.startswith("summary ") and cur_sha:
                commits[cur_sha]["summary"] = raw_ln[8:].strip()
            elif raw_ln.startswith("\t") and cur_sha:
                meta = commits.get(cur_sha, {})
                ts = meta.get("time") or 0
                date_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""
                entries.append({
                    "line": cur_line,
                    "sha": meta.get("sha", ""),
                    "author": meta.get("author", ""),
                    "date": date_str,
                    "summary": meta.get("summary", ""),
                    "code": raw_ln[1:][:140],
                    "is_focus": cur_line == line,
                })
        return jsonify({"ok": True, "path": rel_path, "focus_line": line, "entries": entries})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


# ==============================================================================
# Visual Code <-> AI Agent Live Context Bridge
# ==============================================================================

_CODE_AI_LOCK = threading.Lock()
_CODE_AI_CONTEXT: Dict[str, object] = {
    "active_file": None,
    "open_files": [],
    "updated_at": "",
}


def get_code_ai_context() -> dict:
    with _CODE_AI_LOCK:
        af = _CODE_AI_CONTEXT.get("active_file")
        return {
            "active_file": dict(af) if isinstance(af, dict) else None,
            "open_files": list(_CODE_AI_CONTEXT.get("open_files") or []),
            "updated_at": str(_CODE_AI_CONTEXT.get("updated_at") or ""),
        }


@code_bp.route("/api/code/ai-context", methods=["GET", "POST"])
def api_code_ai_context():
    if request.method == "GET":
        return jsonify({"ok": True, **get_code_ai_context()})

    body = request.get_json(silent=True) or {}
    af = body.get("active_file")
    clean_af = None
    if isinstance(af, dict) and af.get("path"):
        root_id = str(af.get("root") or "")
        rel_path = str(af.get("path") or "").replace("\\", "/").strip().lstrip("/")
        abs_path = ""
        _, target, err = _resolve_safe_path(root_id, rel_path)
        if not err and target:
            abs_path = str(target)
        clean_af = {
            "root": root_id,
            "path": rel_path,
            "abs_path": abs_path,
            "name": str(af.get("name") or Path(rel_path).name),
            "language": str(af.get("language") or detect_language(rel_path)),
            "line": _safe_int(af.get("line"), 1, lo=1),
            "col": _safe_int(af.get("col"), 1, lo=1),
            "total_lines": _safe_int(af.get("total_lines"), 0, lo=0),
            "dirty": bool(af.get("dirty")),
            "selected_text": str(af.get("selected_text") or "")[:4000],
            "content_snippet": str(af.get("content_snippet") or "")[:12000],
        }
    open_files = [
        str(p).replace("\\", "/").strip().lstrip("/")
        for p in (body.get("open_files") or [])[:25]
        if p
    ]
    with _CODE_AI_LOCK:
        _CODE_AI_CONTEXT["active_file"] = clean_af
        _CODE_AI_CONTEXT["open_files"] = open_files
        _CODE_AI_CONTEXT["updated_at"] = datetime.now().strftime("%d/%m %H:%M:%S")
    return jsonify({"ok": True, **get_code_ai_context()})



