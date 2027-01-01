#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
#
# telua_web_docs.py — Flask Blueprint routes & public facade for Sphinx Docs tab
# Helpers live in:
#   - telua_web_docs_paths.py      (scanning, path resolution, safe tree ops)
#   - telua_web_docs_convert.py    (RST <-> HTML converter, PlantUML encoding)
#   - telua_web_docs_templates.py  (Sphinx template catalog & classifiers)
#   - telua_web_docs_preview.py    (Sphinx staging build & preview server lifecycle)

import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from flask import Blueprint, Response, abort, jsonify, request

try:
    from .telua_web_docs_paths import (
        _DOCS_TREE_SKIP,
        _build_docs_tree_nodes,
        _extract_rst_title,
        _is_within_allowed_docs_roots,
        _resolve_docs_root_dir,
        _safe_docs_subpath,
        detect_docs_project_dir,
        resolve_rst_target,
        scan_docs_files,
    )
    from .telua_web_docs_convert import (
        PLANTUML_ALPHABET,
        STANDARD_BASE64_ALPHABET,
        TRANSLATE_TO_PLANTUML,
        BeautifulSoup,
        _clean_rst_spacing,
        _convert_table_to_rst,
        _inline_to_rst,
        _protect_rst_directives,
        encode_plantuml,
        get_plantuml_url,
        html_to_rst,
        publish_parts,
        rst_to_html,
    )
    from .telua_web_docs_templates import (
        _classify_mermaid_diagram,
        _classify_uml_diagram,
        _extract_rst_directive_blocks,
        extract_sphinx_templates_catalog,
    )
    from .telua_web_docs_preview import (
        _DOCS_SERVER_DIR,
        _DOCS_SERVER_PORT,
        _DOCS_SERVER_PROC,
        _build_sphinx_docs_py,
        _kill_docs_server,
        get_root,
        open_browser,
    )
except ImportError:
    from telua_web_docs_paths import (
        _DOCS_TREE_SKIP,
        _build_docs_tree_nodes,
        _extract_rst_title,
        _is_within_allowed_docs_roots,
        _resolve_docs_root_dir,
        _safe_docs_subpath,
        detect_docs_project_dir,
        resolve_rst_target,
        scan_docs_files,
    )
    from telua_web_docs_convert import (
        PLANTUML_ALPHABET,
        STANDARD_BASE64_ALPHABET,
        TRANSLATE_TO_PLANTUML,
        BeautifulSoup,
        _clean_rst_spacing,
        _convert_table_to_rst,
        _inline_to_rst,
        _protect_rst_directives,
        encode_plantuml,
        get_plantuml_url,
        html_to_rst,
        publish_parts,
        rst_to_html,
    )
    from telua_web_docs_templates import (
        _classify_mermaid_diagram,
        _classify_uml_diagram,
        _extract_rst_directive_blocks,
        extract_sphinx_templates_catalog,
    )
    from telua_web_docs_preview import (
        _DOCS_SERVER_DIR,
        _DOCS_SERVER_PORT,
        _DOCS_SERVER_PROC,
        _build_sphinx_docs_py,
        _kill_docs_server,
        get_root,
        open_browser,
    )

docs_bp = Blueprint("docs", __name__)


@docs_bp.get("/api/docs/files")
def api_docs_files():
    """List all discoverable .rst documentation files."""
    root = get_root()
    custom_dir = request.args.get("dir", "").strip()
    files, effective_dir = scan_docs_files(root, custom_dir=custom_dir or None)
    return jsonify({"ok": True, "files": files, "dir": effective_dir})



@docs_bp.get("/api/docs/tree")
def api_docs_tree():
    """Return nested folder/file tree rooted at the selected Docs Root Directory."""
    root = get_root()
    custom_dir = request.args.get("dir", "").strip()
    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400
    tree = _build_docs_tree_nodes(base_dir, base_dir)
    return jsonify({
        "ok": True,
        "dir": base_dir.as_posix(),
        "name": base_dir.name or base_dir.as_posix(),
        "tree": tree,
    })


@docs_bp.post("/api/docs/create")
def api_docs_create():
    """Create a new file (default .rst) or folder inside the selected Docs Root Directory."""
    root = get_root()
    data = request.get_json(silent=True) or {}
    custom_dir = str(data.get("dir") or "").strip()
    rel_path = str(data.get("path") or "").strip()
    kind = str(data.get("kind") or "file").strip().lower()
    if kind not in ("file", "folder"):
        return jsonify({"ok": False, "error": "Invalid kind (expected 'file' or 'folder')."}), 400

    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400

    if kind == "file" and rel_path and "." not in Path(rel_path).name:
        rel_path = rel_path + ".rst"

    target, perr = _safe_docs_subpath(base_dir, rel_path)
    if perr or target is None:
        return jsonify({"ok": False, "error": perr or "Invalid path."}), 400

    try:
        if kind == "folder":
            target.mkdir(parents=True, exist_ok=True)
        else:
            if target.exists():
                return jsonify({"ok": False, "error": f"File already exists: {rel_path}"}), 409
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.suffix.lower() == ".rst":
                stem_title = target.stem.replace("_", " ").replace("-", " ").strip().title() or "New Document"
                underline = "=" * max(len(stem_title), 12)
                target.write_text(f"{stem_title}\n{underline}\n\n", encoding="utf-8")
            else:
                target.write_text("", encoding="utf-8")
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Failed to create {kind}: {exc}"}), 500

    rel_out = target.relative_to(base_dir.resolve()).as_posix()
    return jsonify({
        "ok": True,
        "kind": kind,
        "path": rel_out,
        "full_path": target.as_posix(),
        "dir": base_dir.as_posix(),
    })


@docs_bp.post("/api/docs/delete")
def api_docs_delete():
    """Delete a file or folder inside the selected Docs Root Directory."""
    root = get_root()
    data = request.get_json(silent=True) or {}
    custom_dir = str(data.get("dir") or "").strip()
    rel_path = str(data.get("path") or "").strip()

    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400

    target, perr = _safe_docs_subpath(base_dir, rel_path)
    if perr or target is None:
        return jsonify({"ok": False, "error": perr or "Invalid path."}), 400

    if not target.exists():
        return jsonify({"ok": False, "error": f"Not found: {rel_path}"}), 404

    try:
        kind = "folder" if target.is_dir() else "file"
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Failed to delete: {exc}"}), 500

    return jsonify({
        "ok": True,
        "deleted": target.relative_to(base_dir.resolve()).as_posix(),
        "kind": kind,
    })


@docs_bp.post("/api/docs/rename")
def api_docs_rename():
    """Rename a file or folder inside the selected Docs Root Directory."""
    root = get_root()
    data = request.get_json(silent=True) or {}
    custom_dir = str(data.get("dir") or "").strip()
    rel_path = str(data.get("path") or "").strip()
    new_name = str(data.get("new_name") or "").strip().replace("\\", "/")

    if not new_name or "/" in new_name or new_name in (".", ".."):
        return jsonify({"ok": False, "error": "Invalid new name (must be a single file/folder name)."}), 400

    base_dir, err = _resolve_docs_root_dir(root, custom_dir or None)
    if err or base_dir is None:
        return jsonify({"ok": False, "error": err or "Docs directory not found."}), 400

    src, perr = _safe_docs_subpath(base_dir, rel_path)
    if perr or src is None:
        return jsonify({"ok": False, "error": perr or "Invalid source path."}), 400
    if not src.exists():
        return jsonify({"ok": False, "error": f"Not found: {rel_path}"}), 404

    parent_rel = src.parent.relative_to(base_dir.resolve()).as_posix()
    dst_rel = f"{parent_rel}/{new_name}" if parent_rel and parent_rel != "." else new_name
    dst, derr = _safe_docs_subpath(base_dir, dst_rel)
    if derr or dst is None:
        return jsonify({"ok": False, "error": derr or "Invalid target name."}), 400
    if dst.exists():
        return jsonify({"ok": False, "error": f"Target already exists: {dst_rel}"}), 409

    try:
        kind = "folder" if src.is_dir() else "file"
        src.rename(dst)
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Failed to rename: {exc}"}), 500

    return jsonify({
        "ok": True,
        "kind": kind,
        "old_path": src.relative_to(base_dir.resolve()).as_posix(),
        "new_path": dst.relative_to(base_dir.resolve()).as_posix(),
    })



@docs_bp.get("/api/docs/templates")
def api_docs_templates():
    """Return Sphinx template catalog, supported UML/Mermaid directives, rules, and live examples from sphinx/templates."""
    root = get_root()
    template_name = request.args.get("template", "").strip()
    kind = request.args.get("kind", "all").strip()
    try:
        max_examples = int(request.args.get("max_examples", 12))
    except (TypeError, ValueError):
        max_examples = 12
    catalog = extract_sphinx_templates_catalog(
        root=root,
        template_name=template_name,
        kind=kind,
        max_examples=max_examples,
    )
    return jsonify({"ok": True, **catalog})


@docs_bp.post("/api/docs/validate-dir")
def api_docs_validate_dir():
    """Validate a user-entered Docs Root Directory before saving it."""
    root = get_root()
    payload = request.get_json(silent=True) or {}
    raw_dir = str(payload.get("dir") or "").strip()

    if not raw_dir:
        files, effective_dir = scan_docs_files(root, custom_dir=None)
        return jsonify({
            "ok": True,
            "resolved_dir": "",
            "effective_dir": effective_dir,
            "rst_count": len(files),
            "has_sphinx_project": True,
        })

    cand = Path(raw_dir)
    target = (cand if cand.is_absolute() else (root / cand)).resolve()
    if not target.exists():
        return jsonify({"ok": False, "error": f"Thư mục không tồn tại: {target}"}), 400
    if not target.is_dir():
        return jsonify({"ok": False, "error": f"Đường dẫn không phải thư mục: {target}"}), 400

    def _has_markers(d: Path) -> bool:
        return d.is_dir() and any((d / m).is_file() for m in ("metadata.json", "conf.py", "index.rst"))

    resolved = target
    auto_resolved = False
    if not _has_markers(target) and _has_markers(target / "docs"):
        resolved = (target / "docs").resolve()
        auto_resolved = True

    rst_files = [
        p for p in resolved.rglob("*.rst")
        if p.is_file() and not any(part in ("_build", ".staging", ".git") for part in p.parts)
    ]
    has_markers = _has_markers(resolved)

    if not rst_files and not has_markers:
        return jsonify({
            "ok": False,
            "error": f"Không tìm thấy file .rst hoặc Sphinx project (index.rst / conf.py / metadata.json) trong: {resolved}",
        }), 400

    warning = ""
    if not has_markers:
        warning = "Thư mục có file .rst nhưng thiếu index.rst / conf.py / metadata.json (có thể cần 'telua docs init' để build Sphinx)."

    return jsonify({
        "ok": True,
        "resolved_dir": resolved.as_posix(),
        "auto_resolved": auto_resolved,
        "rst_count": len(rst_files),
        "has_sphinx_project": has_markers,
        "warning": warning,
    })


@docs_bp.get("/api/docs/file")
def api_docs_file_read():
    """Read a specific .rst file, returning both raw RST and converted HTML."""
    root = get_root()
    name = request.args.get("name", "").strip()
    custom_dir = request.args.get("dir", "").strip()
    if not name or ".." in name or not name.endswith(".rst"):
        abort(400, description="Invalid .rst file name.")
    target, full_name = resolve_rst_target(name, root, custom_dir=custom_dir or None)
    if not _is_within_allowed_docs_roots(target, root, custom_dir=custom_dir or None):
        abort(400, description="File path escapes allowed Docs directory.")
    if not target.is_file():
        abort(404, description=f"File '{name}' not found.")
    try:
        raw_bytes = target.read_bytes()
        non_utf8 = False
        try:
            content = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            content = raw_bytes.decode("utf-8", errors="replace")
            non_utf8 = True
        stat = target.stat()
        mtime = float(stat.st_mtime)
    except OSError as exc:
        abort(500, description=f"Failed to read file: {exc}")

    return jsonify({
        "ok": True,
        "name": name,
        "full_path": full_name,
        "rst": content,
        "html": rst_to_html(content),
        "mtime": mtime,
        "non_utf8": non_utf8,
        "readonly": non_utf8 or (not os.access(str(target), os.W_OK)),
    })


@docs_bp.post("/api/docs/file")
def api_docs_file_write():
    """Write/save a .rst file from either raw RST or Quill.js HTML."""
    root = get_root()
    payload = request.get_json(silent=True) or {}
    name = payload.get("name", "").strip()
    custom_dir = payload.get("dir", "").strip()
    content = payload.get("content", "")
    fmt = payload.get("format", "rst").lower()
    force = bool(payload.get("force", False))
    expected_mtime = payload.get("expected_mtime")

    if not name or ".." in name or not name.endswith(".rst"):
        abort(400, description="Invalid .rst file name.")
    target, full_name = resolve_rst_target(name, root, custom_dir=custom_dir or None)
    if not _is_within_allowed_docs_roots(target, root, custom_dir=custom_dir or None):
        abort(400, description="File path escapes allowed Docs directory.")

    if target.is_file() and not force:
        # Refuse to silently overwrite a non-UTF-8 file with lossy UTF-8 unless force=True
        try:
            target.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            return jsonify({
                "ok": False,
                "non_utf8": True,
                "error": "Document is not valid UTF-8; refusing to overwrite without force=True.",
            }), 409
        except OSError:
            pass

    if target.is_file() and expected_mtime is not None and not force:
        try:
            exp_val = float(expected_mtime)
            disk_mtime = float(target.stat().st_mtime)
            if abs(disk_mtime - exp_val) > 0.01:
                return jsonify({
                    "ok": False,
                    "conflict": True,
                    "disk_mtime": disk_mtime,
                    "error": "Document changed on disk since it was opened. Reload or force overwrite.",
                }), 409
        except (TypeError, ValueError, OSError):
            pass

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        abort(500, description=f"Failed to create directory: {exc}")

    # If incoming format is HTML, convert to RST first
    if fmt == "html":
        rst_content = html_to_rst(content, file_name=name)
    else:
        rst_content = content

    # Create backup .bak if target exists
    if target.is_file():
        try:
            bak = target.with_suffix(".rst.bak")
            shutil.copyfile(str(target), str(bak))
        except OSError:
            pass

    try:
        raw = str(rst_content).encode("utf-8")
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
        stat = target.stat()
    except OSError as exc:
        abort(500, description=f"Failed to write file: {exc}")

    return jsonify({
        "ok": True,
        "name": name,
        "full_path": full_name,
        "rst": rst_content,
        "html": rst_to_html(rst_content),
        "mtime": float(stat.st_mtime),
    })


@docs_bp.post("/api/docs/convert")
def api_docs_convert():
    """Convert on-the-fly between RST and HTML."""
    payload = request.get_json(silent=True) or {}
    content = payload.get("content", "")
    direction = payload.get("direction", "rst2html").lower()

    if direction in ("rst2html", "rst_to_html"):
        return jsonify({"ok": True, "html": rst_to_html(content)})
    elif direction in ("html2rst", "html_to_rst"):
        file_name = payload.get("name", "")
        return jsonify({"ok": True, "rst": html_to_rst(content, file_name=file_name)})
    abort(400, description="Unknown conversion direction. Use 'rst2html' or 'html2rst'.")


_PLANTUML_CACHE: Dict[str, str] = {}
_PLANTUML_CACHE_MAX = 128


def _plantuml_cache_set(key: str, svg: str) -> None:
    if len(_PLANTUML_CACHE) >= _PLANTUML_CACHE_MAX and key not in _PLANTUML_CACHE:
        try:
            _PLANTUML_CACHE.pop(next(iter(_PLANTUML_CACHE)))
        except StopIteration:
            pass
    _PLANTUML_CACHE[key] = svg


@docs_bp.route("/api/docs/plantuml/svg", methods=["GET", "POST"])
def api_docs_plantuml_svg():
    """Render PlantUML code to SVG using local plantuml, jar, or server proxy with cache."""
    import urllib.request

    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        code = payload.get("code", "")
    else:
        code = request.args.get("code", "")

    code = (code or "").strip()
    if not code:
        return Response('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="30"></svg>', mimetype="image/svg+xml")

    if code in _PLANTUML_CACHE:
        return Response(_PLANTUML_CACHE[code], mimetype="image/svg+xml")

    # 1. Local plantuml or jar if available
    plantuml_bin = shutil.which("plantuml")
    if plantuml_bin:
        try:
            p = subprocess.run([plantuml_bin, "-tsvg", "-pipe"], input=code.encode("utf-8"), capture_output=True, timeout=10)
            if p.returncode == 0 and p.stdout and b"<svg" in p.stdout:
                svg_text = p.stdout.decode("utf-8", errors="replace")
                _plantuml_cache_set(code, svg_text)
                return Response(svg_text, mimetype="image/svg+xml")
        except Exception:
            pass

    # 2. Online plantuml server via backend proxy (avoids client-side hotlink/referer blocking)
    try:
        url = get_plantuml_url(code)
        if url:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                    "Accept": "image/svg+xml,image/*,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                svg_data = resp.read().decode("utf-8", errors="replace")
                if "<svg" in svg_data and "HUFFMAN" not in svg_data and "bad URL" not in svg_data:
                    _plantuml_cache_set(code, svg_data)
                    return Response(svg_data, mimetype="image/svg+xml")
    except Exception:
        pass

    # 3. Fallback SVG: generate clean vector diagram
    lines = [l.strip() for l in code.splitlines() if l.strip() and not l.strip().startswith("@")]
    h = max(120, 60 + len(lines) * 24)
    escaped_lines = "\n".join(
        f'<text x="24" y="{45 + idx * 24}" fill="#e2e8f0" font-family="monospace" font-size="12">{l.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}</text>'
        for idx, l in enumerate(lines[:20])
    )
    fallback_svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="600" height="{h}">'
        f'<rect width="100%" height="100%" fill="#1e1e2e" stroke="#a855f7" stroke-width="2" rx="8"/>'
        f'<rect x="0" y="0" width="100%" height="28" fill="#2d1b4e" rx="8"/>'
        f'<text x="14" y="19" fill="#c084fc" font-family="sans-serif" font-size="12" font-weight="bold">📐 PlantUML Architecture Diagram</text>'
        f'{escaped_lines}'
        f'</svg>'
    )
    return Response(fallback_svg, mimetype="image/svg+xml")


@docs_bp.route("/api/docs/plantuml/url", methods=["GET", "POST"])
def api_docs_plantuml_url():
    """Generate PlantUML SVG URL from code."""
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        code = payload.get("code", "")
    else:
        code = request.args.get("code", "")
    if not code:
        return jsonify({"ok": False, "error": "No PlantUML code provided"}), 400
    url = get_plantuml_url(code)
    return jsonify({"ok": True, "url": url})



@docs_bp.post("/api/docs/build")
def api_docs_build():
    """Trigger Sphinx build for target docs directory."""
    import sys
    root = get_root()
    payload = request.get_json(silent=True) or {}
    custom_dir = payload.get("dir", "").strip()
    current_file = payload.get("current_file", "").strip()

    target_dir = detect_docs_project_dir(current_file=current_file, custom_dir=custom_dir, root=root)

    if not target_dir.is_dir():
        return jsonify({"ok": False, "error": f"Documentation directory '{target_dir}' does not exist"}), 404

    # On Linux/macOS with build_apk.sh, delegate to bash build_apk.sh docs build <target_dir>
    if (root / "build_apk.sh").is_file() and not sys.platform.startswith("win"):
        cmd = ["bash", "build_apk.sh", "docs", "build", str(target_dir)]
        try:
            proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=60)
            return jsonify({
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "target_dir": str(target_dir),
                "html_dir": str(target_dir / "_build" / "html"),
            })
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    # Cross-platform / Windows fallback
    try:
        ok, ret, stdout, stderr, tdir, ohtml = _build_sphinx_docs_py(target_dir)
        return jsonify({
            "ok": ok,
            "exit_code": ret,
            "stdout": stdout,
            "stderr": stderr,
            "target_dir": str(tdir),
            "html_dir": str(ohtml),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@docs_bp.post("/api/docs/clean")
def api_docs_clean():
    """Remove _build directory and cached doctrees for target docs project."""
    root = get_root()
    payload = request.get_json(silent=True) or {}
    custom_dir = payload.get("dir", "").strip()
    current_file = payload.get("current_file", "").strip()

    target_dir = detect_docs_project_dir(current_file=current_file, custom_dir=custom_dir, root=root)
    if not target_dir.is_dir():
        return jsonify({"ok": False, "error": f"Documentation directory '{target_dir}' does not exist"}), 404

    build_dir = target_dir / "_build"
    cleaned = False
    if build_dir.is_dir():
        try:
            shutil.rmtree(build_dir, ignore_errors=True)
            cleaned = True
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Failed to clean _build: {exc}"}), 500

    return jsonify({
        "ok": True,
        "target_dir": str(target_dir),
        "cleaned_dir": str(build_dir),
        "was_present": cleaned,
    })



@docs_bp.post("/api/docs/start")
def api_docs_start():
    """Launch Sphinx HTTP preview server (telua docs start) and open in browser."""
    import sys
    import time
    global _DOCS_SERVER_PROC, _DOCS_SERVER_DIR, _DOCS_SERVER_PORT
    import telua_web
    root = get_root()
    payload = request.get_json(silent=True) or {}
    custom_dir = payload.get("dir", "").strip()
    current_file = payload.get("current_file", "").strip()
    try:
        port = int(payload.get("port", 8789))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid port number."}), 400
    if not (1024 <= port <= 65535):
        return jsonify({"ok": False, "error": "Port must be between 1024 and 65535."}), 400
    clean_requested = bool(payload.get("clean", False))

    target_dir = detect_docs_project_dir(current_file=current_file, custom_dir=custom_dir, root=root)
    if not target_dir.is_dir():
        return jsonify({"ok": False, "error": f"Documentation directory '{target_dir}' does not exist"}), 404
    html_dir = target_dir / "_build" / "html"

    # If clean requested, wipe _build completely
    if clean_requested:
        build_dir = target_dir / "_build"
        if build_dir.is_dir():
            shutil.rmtree(build_dir, ignore_errors=True)

    # Always restart: terminate running server process or port occupier
    _kill_docs_server(target_dir=target_dir, port=port)

    # Always re-compile docs to ensure http://localhost:8789 serves 100% fresh content
    build_ok = True
    build_err_msg = ""
    if (root / "build_apk.sh").is_file() and not sys.platform.startswith("win"):
        try:
            proc = subprocess.run(
                ["bash", "build_apk.sh", "docs", "build", str(target_dir)],
                cwd=str(root), capture_output=True, text=True, errors="replace", timeout=60,
            )
            if proc.returncode != 0:
                build_ok = False
                raw_err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
                build_err_msg = re.sub(r"\x1b\[[0-9;]*m", "", raw_err)[-500:]
        except Exception as exc:
            build_ok = False
            build_err_msg = str(exc)
    else:
        try:
            ok, ret, stdout, stderr, _, _ = _build_sphinx_docs_py(target_dir)
            if not ok:
                build_ok = False
                build_err_msg = (stderr or stdout or f"exit code {ret}").strip()[-500:]
        except Exception as exc:
            build_ok = False
            build_err_msg = str(exc)

    if not build_ok:
        return jsonify({
            "ok": False,
            "error": build_err_msg or f"Sphinx build failed for '{target_dir}'",
            "target_dir": str(target_dir),
        }), 400

    if not html_dir.is_dir():
        html_dir.mkdir(parents=True, exist_ok=True)
        (html_dir / "index.html").write_text("<h1>Sphinx Docs Preview</h1><p>Ready to build.</p>", encoding="utf-8")

    url = f"http://localhost:{port}"

    # Pre-flight check: if another process is already listening on 127.0.0.1:port,
    # fail cleanly with HTTP 409 instead of returning ok: True (also catches Windows SO_REUSEADDR).
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return jsonify({
                    "ok": False,
                    "error": f"Port {port} is already in use by another process.",
                    "port": port,
                }), 409
    except OSError:
        pass

    try:
        server_script = (
            "import http.server, sys, os, mimetypes\n"
            "mimetypes.add_type('image/svg+xml', '.svg')\n"
            "port = int(sys.argv[1])\n"
            "directory = os.path.abspath(sys.argv[2])\n"
            "class NoCacheHandler(http.server.SimpleHTTPRequestHandler):\n"
            "    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, '.svg': 'image/svg+xml'}\n"
            "    def __init__(self, *args, **kwargs):\n"
            "        super().__init__(*args, directory=directory, **kwargs)\n"
            "    def end_headers(self):\n"
            "        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate, max-age=0')\n"
            "        self.send_header('Pragma', 'no-cache')\n"
            "        self.send_header('Expires', '0')\n"
            "        super().end_headers()\n"
            "    def send_head(self):\n"
            "        if 'If-Modified-Since' in self.headers:\n"
            "            del self.headers['If-Modified-Since']\n"
            "        if 'If-None-Match' in self.headers:\n"
            "            del self.headers['If-None-Match']\n"
            "        return super().send_head()\n"
            "    def log_message(self, format, *args):\n"
            "        pass\n"
            "server = http.server.ThreadingHTTPServer(('127.0.0.1', port), NoCacheHandler)\n"
            "server.serve_forever()\n"
        )
        # Send stderr to a temp log file (never subprocess.PIPE, which deadlocks once the 64KB buffer fills)
        err_log_tf = tempfile.NamedTemporaryFile(
            mode="wb", prefix="telua_docs_srv_", suffix=".log", delete=False
        )
        err_log_path = err_log_tf.name
        try:
            proc = subprocess.Popen(
                [sys.executable, "-c", server_script, str(port), str(html_dir)],
                stdout=subprocess.DEVNULL,
                stderr=err_log_tf,
            )
        finally:
            err_log_tf.close()
        # Verify the server actually bound the port and did not exit immediately (e.g. port busy)
        time.sleep(0.25)
        if proc.poll() is not None:
            err_msg = ""
            try:
                err_msg = Path(err_log_path).read_text(encoding="utf-8", errors="replace").strip()[-300:]
            except OSError:
                pass
            try:
                os.unlink(err_log_path)
            except OSError:
                pass
            return jsonify({
                "ok": False,
                "error": f"Preview server failed to bind 127.0.0.1:{port} (port may already be in use). {err_msg}".strip(),
                "port": port,
            }), 409
        _DOCS_SERVER_PROC = proc
        telua_web._DOCS_SERVER_PROC = _DOCS_SERVER_PROC
        _DOCS_SERVER_DIR = str(html_dir)
        _DOCS_SERVER_PORT = port
    except Exception as exc:
        abort(500, description=f"Failed to start docs server: {exc}")

    cache_bust_url = f"{url}/?_t={int(time.time())}"
    open_browser(cache_bust_url)

    return jsonify({
        "ok": True,
        "url": url,
        "cache_bust_url": cache_bust_url,
        "port": port,
        "pid": _DOCS_SERVER_PROC.pid if _DOCS_SERVER_PROC else None,
        "target_dir": str(target_dir),
        "html_dir": str(html_dir),
    })
