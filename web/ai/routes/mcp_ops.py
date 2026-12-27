"""MCP config import/export, sync, bundle, Chroma train/query, approval, and HTTP MCP routes.

Extracted from ``web/ai/telua_web_ai.py``; imported at the bottom of ``telua_web_ai.py``
to register routes on ``ai_bp``.
"""

from datetime import datetime
import io
import json
import os
import zipfile

from flask import Response, jsonify, request, send_file

from .. import telua_web_ai as _tw
from ..telua_web_ai import (
    CHROMA_COLLECTION_NAME,
    _CHAT_CTX,
    _PENDING_WRITES,
    _PENDING_WRITES_LOCK,
    _build_chroma_where,
    _clean_filter_val,
    _parse_version_list,
    _tool_edit_file,
    _tool_save_training_knowledge,
    _tool_write_file,
    ai_bp,
    get_ai_guardrails,
)


def _read_providers_json():
    return _tw._read_providers_json()


def _write_providers_json(data):
    return _tw._write_providers_json(data)


@ai_bp.post("/api/ai/mcp/config/import")
def api_ai_mcp_config_import():
    """Import knowledge sources from an uploaded JSON file (export format).

    Accepts multipart 'file' upload or a JSON body. The JSON may be:
      - {"sources": [...]} (export format), or
      - a bare list of source objects.
    Imported entries are merged by id (existing sources with the same id are
    updated, new ones appended); nothing is deleted.
    """
    from ..telua_mcp_skill import (
        save_mcp_skill_config,
        invalidate_skill_scan_cache,
        get_all_configured_sources,
    )

    if "file" in request.files:
        raw = request.files["file"].read()
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            return jsonify({"ok": False, "error": f"Invalid JSON file: {exc}"}), 400
    else:
        data = request.get_json(silent=True)
    if isinstance(data, list):
        data = {"sources": data}
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list) or not data["sources"]:
        return jsonify({"ok": False, "error": "JSON must contain a non-empty 'sources' list."}), 400

    def _clean(s, i):
        is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
        local_path = str(s.get("local_path", "")).strip()
        return {
            "id": str(s.get("id", "")).strip() or f"imported_{i + 1}",
            "name": str(s.get("name", "")).strip() or f"Imported source {i + 1}",
            "local_path": local_path,
            "repo_url": str(s.get("repo_url", "")).strip(),
            "project": str(s.get("project", "")).strip() or "aosp_aaos",
            "aosp_version": str(s.get("aosp_version", "")).strip(),
            "api_level": int(s["api_level"]) if s.get("api_level") else None,
            "branch": str(s.get("branch", "")).strip(),
            "enabled": bool(s.get("enabled", True)),
            "visibility": "private" if is_priv else "public",
            "is_private": is_priv,
        }

    incoming = {}
    order = []
    for i, s in enumerate(data["sources"]):
        if not isinstance(s, dict):
            continue
        entry = _clean(s, i)
        if not entry["local_path"]:
            continue
        key = entry["id"].lower()
        if key not in incoming:
            order.append(key)
        incoming[key] = entry
    if not incoming:
        return jsonify({"ok": False, "error": "No valid sources (with 'local_path') found in the uploaded file."}), 400

    # Merge with existing sources: imported overrides same-id, others appended.
    merged = {}
    merged_order = []
    for s in get_all_configured_sources():
        key = str(s.get("id", "")).strip().lower()
        if not key or key in merged:
            continue
        merged[key] = _clean(s, len(merged_order))
        merged_order.append(key)
    for key in order:
        if key in merged:
            merged_order.remove(key)
        merged[key] = incoming[key]
        merged_order.append(key)

    updated = save_mcp_skill_config({"sources": [merged[k] for k in merged_order]})
    invalidate_skill_scan_cache()
    return jsonify({
        "ok": True,
        "imported": len(incoming),
        "total": len(merged_order),
        "config": updated,
    })


@ai_bp.post("/api/ai/mcp/sync")
def api_ai_mcp_sync():
    """Start a background sync of all enabled sources into ChromaDB (ai_agent/data).

    Returns immediately (202); poll GET /api/ai/mcp/sync/status for progress.
    Body (optional): {"incremental": true}
    """
    from ..telua_mcp_skill import start_sync_job
    data = request.get_json(silent=True) or {}
    res = start_sync_job(incremental=bool(data.get("incremental", True)), trigger="web")
    return jsonify(res), (202 if res.get("started") else 200)


@ai_bp.get("/api/ai/mcp/sync/status")
def api_ai_mcp_sync_status():
    """Live progress snapshot of the running / last ChromaDB sync job."""
    from ..telua_mcp_skill import get_sync_progress
    return jsonify({"ok": True, "progress": get_sync_progress()})


@ai_bp.post("/api/ai/mcp/sync/cancel")
def api_ai_mcp_sync_cancel():
    """Request cancellation of the running ChromaDB sync job."""
    from ..telua_mcp_skill import cancel_sync_job
    return jsonify(cancel_sync_job())


# ------------------------------------------------------------------------------
# Knowledge Bundle (ZIP) export / import
#
# One .zip containing up to 3 files:
#   knowledge_sources.json  — MCP knowledge sources (public + private)
#   ai_providers.json       — AI provider/model config (API keys included)
#   mcp_state.json          — last sync / indexed count runtime state
# ------------------------------------------------------------------------------

@ai_bp.get("/api/ai/mcp/bundle/export")
def api_ai_mcp_bundle_export():
    """Download a single .zip bundling knowledge sources + AI provider config + MCP state."""
    from ..telua_mcp_skill import get_all_configured_sources, get_mcp_skill_state

    def _clean_src(s):
        is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
        return {
            "id": s.get("id", ""),
            "name": s.get("name", ""),
            "local_path": s.get("local_path", ""),
            "repo_url": s.get("repo_url", ""),
            "project": s.get("project", "aosp_aaos"),
            "aosp_version": s.get("aosp_version", ""),
            "api_level": s.get("api_level"),
            "branch": s.get("branch", ""),
            "enabled": bool(s.get("enabled", True)),
            "visibility": "private" if is_priv else "public",
        }

    sources = [_clean_src(s) for s in get_all_configured_sources()]
    providers = _read_providers_json()
    state = get_mcp_skill_state()

    manifest = {
        "bundle": "telua_knowledge_bundle",
        "version": 1,
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "files": ["knowledge_sources.json", "ai_providers.json", "mcp_state.json"],
        "counts": {"sources": len(sources), "providers": len(providers)},
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        zf.writestr("knowledge_sources.json", json.dumps({"sources": sources}, indent=2, ensure_ascii=False))
        zf.writestr("ai_providers.json", json.dumps(providers, indent=2, ensure_ascii=False))
        zf.writestr("mcp_state.json", json.dumps(state, indent=2, ensure_ascii=False))
    buf.seek(0)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"telua_knowledge_bundle_{stamp}.zip",
    )


@ai_bp.post("/api/ai/mcp/bundle/import")
def api_ai_mcp_bundle_import():
    """Upload a knowledge bundle .zip (or a single JSON) and merge its contents.

    - knowledge_sources.json -> merged into MCP sources by id (nothing deleted)
    - ai_providers.json      -> merged by provider name (existing apiKey kept when omitted)
    - mcp_state.json         -> last_sync / indexed_count restored
    """
    from ..telua_mcp_skill import (
        save_mcp_skill_config,
        save_mcp_skill_state,
        invalidate_skill_scan_cache,
        get_all_configured_sources,
    )

    if "file" not in request.files:
        return jsonify({"ok": False, "error": "No file uploaded."}), 400
    f = request.files["file"]
    fname = (f.filename or "").lower()
    raw = f.read()

    BUNDLE_ID = "telua_knowledge_bundle"
    SUPPORTED_VERSIONS = (1,)
    REQUIRED_BUNDLE_FILES = ("knowledge_sources.json", "ai_providers.json", "mcp_state.json")
    ALLOWED_BUNDLE_FILES = ("manifest.json",) + REQUIRED_BUNDLE_FILES

    parts = {}  # name -> parsed JSON
    if fname.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                entries = {}
                unexpected = []
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    norm = info.filename.replace("\\", "/")
                    if norm.startswith("__MACOSX/") or os.path.basename(norm).startswith("."):
                        continue
                    if ".." in norm.split("/"):
                        return jsonify({"ok": False, "error": f"Invalid ZIP entry path: {info.filename}"}), 400
                    base = os.path.basename(norm).lower()
                    if base not in ALLOWED_BUNDLE_FILES:
                        unexpected.append(info.filename)
                        continue
                    entries[base] = info.filename

                if unexpected:
                    sample = ", ".join(unexpected[:5])
                    return jsonify({
                        "ok": False,
                        "error": f"Invalid bundle ZIP: contains unexpected file(s) ({sample}). Please upload a ZIP exported by Telua Export ZIP.",
                    }), 400

                if "manifest.json" not in entries:
                    return jsonify({
                        "ok": False,
                        "error": "Invalid bundle ZIP: missing 'manifest.json'. Only ZIP files created by Telua Export ZIP are accepted.",
                    }), 400

                for base, orig_name in entries.items():
                    try:
                        parts[base] = json.loads(zf.read(orig_name).decode("utf-8"))
                    except (UnicodeDecodeError, ValueError) as exc:
                        return jsonify({
                            "ok": False,
                            "error": f"Corrupt JSON inside ZIP ('{orig_name}'): {exc}",
                        }), 400
        except zipfile.BadZipFile:
            return jsonify({"ok": False, "error": "Invalid ZIP file (corrupt or not a ZIP archive)."}), 400

        # Validate manifest.json strictly against Export ZIP format
        manifest = parts.get("manifest.json")
        if not isinstance(manifest, dict):
            return jsonify({"ok": False, "error": "Invalid 'manifest.json': expected a JSON object."}), 400
        if manifest.get("bundle") != BUNDLE_ID:
            return jsonify({
                "ok": False,
                "error": f"Invalid bundle type '{manifest.get('bundle')}'. Expected '{BUNDLE_ID}'.",
            }), 400
        if manifest.get("version") not in SUPPORTED_VERSIONS:
            return jsonify({
                "ok": False,
                "error": f"Unsupported bundle version '{manifest.get('version')}' (supported: {SUPPORTED_VERSIONS}).",
            }), 400

        manifest_files = manifest.get("files")
        if not isinstance(manifest_files, list) or not all(isinstance(x, str) for x in manifest_files):
            return jsonify({"ok": False, "error": "Invalid 'manifest.json': 'files' must be a list of filenames."}), 400
        missing_files = [rf for rf in REQUIRED_BUNDLE_FILES if rf not in parts]
        if missing_files:
            return jsonify({
                "ok": False,
                "error": f"Incomplete bundle ZIP: missing required file(s): {', '.join(missing_files)}.",
            }), 400
        for mf in manifest_files:
            if mf.lower() not in parts:
                return jsonify({
                    "ok": False,
                    "error": f"Bundle ZIP mismatch: manifest lists '{mf}' but it is missing from the archive.",
                }), 400

        # Strict schema validation for each bundle JSON file
        src_obj = parts.get("knowledge_sources.json")
        if not isinstance(src_obj, dict) or not isinstance(src_obj.get("sources"), list):
            return jsonify({
                "ok": False,
                "error": "Invalid 'knowledge_sources.json': expected {\"sources\": [...]}.",
            }), 400
        for idx, s in enumerate(src_obj["sources"]):
            if not isinstance(s, dict):
                return jsonify({
                    "ok": False,
                    "error": f"Invalid 'knowledge_sources.json': sources[{idx}] must be an object.",
                }), 400

        prov_obj = parts.get("ai_providers.json")
        if not isinstance(prov_obj, list):
            return jsonify({
                "ok": False,
                "error": "Invalid 'ai_providers.json': expected a JSON array of providers.",
            }), 400
        for idx, p in enumerate(prov_obj):
            if not isinstance(p, dict) or not str(p.get("name") or "").strip():
                return jsonify({
                    "ok": False,
                    "error": f"Invalid 'ai_providers.json': entry [{idx}] must be an object with a non-empty 'name'.",
                }), 400

        st_obj = parts.get("mcp_state.json")
        if not isinstance(st_obj, dict):
            return jsonify({
                "ok": False,
                "error": "Invalid 'mcp_state.json': expected a JSON object.",
            }), 400

        # Verify manifest counts match actual payload
        counts = manifest.get("counts")
        if isinstance(counts, dict):
            if "sources" in counts and int(counts["sources"]) != len(src_obj["sources"]):
                return jsonify({
                    "ok": False,
                    "error": f"Bundle integrity error: manifest says {counts['sources']} sources, found {len(src_obj['sources'])}.",
                }), 400
            if "providers" in counts and int(counts["providers"]) != len(prov_obj):
                return jsonify({
                    "ok": False,
                    "error": f"Bundle integrity error: manifest says {counts['providers']} providers, found {len(prov_obj)}.",
                }), 400

    elif fname.endswith(".json"):
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            return jsonify({"ok": False, "error": f"Invalid JSON file: {exc}"}), 400
        if isinstance(data, dict) and isinstance(data.get("sources"), list) and all(isinstance(s, dict) for s in data["sources"]):
            parts["knowledge_sources.json"] = data
        elif (
            isinstance(data, list)
            and data
            and all(
                isinstance(p, dict)
                and str(p.get("name") or "").strip()
                and any(k in p for k in ("models", "vendor", "apiType", "apiKey"))
                for p in data
            )
        ):
            parts["ai_providers.json"] = data
        else:
            return jsonify({
                "ok": False,
                "error": "Unrecognized JSON format. Expected knowledge_sources.json ({\"sources\": [...]}) or ai_providers.json ([{\"name\": ..., \"models\": [...]}]).",
            }), 400
    else:
        return jsonify({"ok": False, "error": "Expected a .zip bundle or .json file."}), 400

    if not parts:
        return jsonify({"ok": False, "error": "No usable JSON files found in the bundle."}), 400

    summary = {"imported_sources": 0, "imported_providers": 0, "state_restored": False}

    def _clean_src(s, i):
        is_priv = bool(s.get("visibility") == "private" or s.get("is_private"))
        local_path = str(s.get("local_path", "")).strip()
        return {
            "id": str(s.get("id", "")).strip() or f"imported_{i + 1}",
            "name": str(s.get("name", "")).strip() or f"Imported source {i + 1}",
            "local_path": local_path,
            "repo_url": str(s.get("repo_url", "")).strip(),
            "project": str(s.get("project", "")).strip() or "aosp_aaos",
            "aosp_version": str(s.get("aosp_version", "")).strip(),
            "api_level": int(s["api_level"]) if s.get("api_level") else None,
            "branch": str(s.get("branch", "")).strip(),
            "enabled": bool(s.get("enabled", True)),
            "visibility": "private" if is_priv else "public",
            "is_private": is_priv,
        }

    # 1. Knowledge sources (merge by id, nothing deleted)
    src_data = parts.get("knowledge_sources.json")
    if isinstance(src_data, dict) and isinstance(src_data.get("sources"), list):
        incoming = {}
        order = []
        for i, s in enumerate(src_data["sources"]):
            if not isinstance(s, dict):
                continue
            entry = _clean_src(s, i)
            if not entry["local_path"]:
                continue
            key = entry["id"].lower()
            if key not in incoming:
                order.append(key)
            incoming[key] = entry
        if incoming:
            merged = {}
            merged_order = []
            for s in get_all_configured_sources():
                key = str(s.get("id", "")).strip().lower()
                if not key or key in merged:
                    continue
                merged[key] = _clean_src(s, len(merged_order))
                merged_order.append(key)
            for key in order:
                if key in merged:
                    merged_order.remove(key)
                merged[key] = incoming[key]
                merged_order.append(key)
            save_mcp_skill_config({"sources": [merged[k] for k in merged_order]})
            summary["imported_sources"] = len(incoming)

    # 2. AI providers (merge by name; keep stored apiKey when omitted)
    prov_data = parts.get("ai_providers.json")
    if isinstance(prov_data, list) and prov_data:
        existing = {p.get("name"): dict(p) for p in _read_providers_json() if isinstance(p, dict) and p.get("name")}
        merged_provs = []
        seen = set()
        for p in prov_data:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            name = p["name"]
            prev = existing.get(name) or {}
            if not p.get("apiKey") and prev.get("apiKey"):
                p["apiKey"] = prev["apiKey"]
            merged_provs.append(p)
            seen.add(name)
        for name, p in existing.items():
            if name not in seen:
                merged_provs.append(p)
        if merged_provs:
            try:
                _write_providers_json(merged_provs)
                summary["imported_providers"] = len(merged_provs)
            except Exception as exc:
                summary["providers_error"] = str(exc)

    # 3. MCP runtime state (last_sync / indexed_count)
    st_data = parts.get("mcp_state.json")
    if isinstance(st_data, dict) and ("last_sync" in st_data or "indexed_count" in st_data):
        try:
            save_mcp_skill_state({
                "last_sync": str(st_data.get("last_sync", "")),
                "indexed_count": int(st_data.get("indexed_count") or 0),
            })
            summary["state_restored"] = True
        except Exception:
            pass

    invalidate_skill_scan_cache()
    summary["ok"] = True
    return jsonify(summary)


@ai_bp.get("/api/ai/mcp/skills")
def api_ai_mcp_skills():
    """List scanned skills (capped by ?limit=, default 500; 'count' is the full total)."""
    from ..telua_mcp_skill import scan_skills
    try:
        limit = max(0, min(int(request.args.get("limit", 500)), 20000))
    except (TypeError, ValueError):
        limit = 500
    total = len(scan_skills(with_meta=False))
    skills = scan_skills(limit=limit)
    return jsonify({"ok": True, "skills": skills, "count": total, "truncated": total > len(skills)})


@ai_bp.get("/api/ai/mcp/skill")
def api_ai_mcp_skill():
    """Get raw content of one skill file."""
    path = request.args.get("path") or request.args.get("name") or ""
    if not path:
        return jsonify({"ok": False, "error": "Missing 'path' or 'name'."}), 400
    from ..telua_mcp_skill import get_skill_content
    res = get_skill_content(path)
    if not res:
        return jsonify({"ok": False, "error": f"Skill not found: {path}"}), 404
    return jsonify({"ok": True, "skill": res})



@ai_bp.post("/api/ai/chroma/train")
def api_ai_chroma_train():
    """Add a new document/snippet to the ChromaDB training knowledge collection."""
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or data.get("content") or "").strip()
    topic = str(data.get("topic") or "user_trained").strip()
    source = str(data.get("source") or "web_ui").strip()
    if not text:
        return jsonify({"ok": False, "error": "Missing 'text' content to train."}), 400
    res = _tool_save_training_knowledge({"content": text, "topic": topic, "source": source})
    if res.startswith("[ERROR"):
        return jsonify({"ok": False, "error": res}), 500
    return jsonify({"ok": True, "result": res})


@ai_bp.post("/api/ai/chroma/query")
def api_ai_chroma_query():
    """Query sharded VectorDB databases (supports optional project, aosp_version, source_id filters)."""
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()
    n_results = max(1, min(int(data.get("n_results", 4)), 25))
    if not query:
        return jsonify({"ok": False, "error": "Missing 'query'."}), 400
    try:
        from ..db import get_vector_db
        from ..agent_tools import _filter_rag_records
        vdb = get_vector_db()
        allow_private = bool(get_ai_guardrails().get("allow_private_in_rag", False))
        fetch_n = n_results if allow_private else min(n_results * 3, 50)
        project = _clean_filter_val(data.get("project"))
        source_id = _clean_filter_val(data.get("source_id"))
        versions = _parse_version_list(data.get("aosp_versions"))
        get_warns = getattr(vdb, "get_last_query_warnings", None)
        if len(versions) >= 2:
            by_version = {}
            all_records = []
            queried = []
            all_warnings = []
            for ver in versions[:6]:
                raw_recs, q = vdb.query(
                    query_text=query,
                    n_results=fetch_n,
                    project=project,
                    aosp_version=ver,
                    source_id=source_id,
                    collection_name=CHROMA_COLLECTION_NAME,
                )
                if callable(get_warns):
                    all_warnings.extend(get_warns())
                recs = _filter_rag_records(raw_recs, allow_private, n_results)
                by_version[ver] = recs
                all_records.extend(recs)
                queried.extend(q)
            return jsonify({
                "ok": True,
                "backend": vdb.backend_name,
                "records": all_records,
                "by_version": by_version,
                "count": len(all_records),
                "allow_private_in_rag": allow_private,
                "shards_queried": list(dict.fromkeys(queried)),
                "warnings": list(dict.fromkeys(all_warnings)),
                "filter": {"project": project, "aosp_versions": versions, "source_id": source_id},
            })

        aosp_version = (versions[0] if len(versions) == 1 else "") or _clean_filter_val(data.get("aosp_version"))
        where = _build_chroma_where(project=project, aosp_version=aosp_version, source_id=source_id)
        raw_records, queried = vdb.query(
            query_text=query,
            n_results=fetch_n,
            project=project,
            aosp_version=aosp_version,
            source_id=source_id,
            collection_name=CHROMA_COLLECTION_NAME,
        )
        q_warnings = list(get_warns()) if callable(get_warns) else []
        records = _filter_rag_records(raw_records, allow_private, n_results)
        return jsonify({
            "ok": True,
            "backend": vdb.backend_name,
            "records": records,
            "count": len(records),
            "allow_private_in_rag": allow_private,
            "shards_queried": queried,
            "warnings": q_warnings,
            "filter": where,
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@ai_bp.post("/api/ai/approvals/<approval_id>/approve")
def api_ai_approval_approve(approval_id: str):
    """Execute a staged write_file / edit_file change after user confirmation."""
    with _PENDING_WRITES_LOCK:
        item = _PENDING_WRITES.pop(approval_id, None)
    if not item:
        return jsonify({"ok": False, "error": "Pending approval not found or already handled."}), 404
    tool_name = item["tool"]
    fn = _tool_write_file if tool_name == "write_file" else _tool_edit_file
    # Restore chat context (Active_Docs_Dir / target_dir) captured when the write was staged
    prev_docs = getattr(_CHAT_CTX, "docs_dir", "")
    prev_target = getattr(_CHAT_CTX, "target_dir", "")
    _CHAT_CTX.docs_dir = str(item.get("docs_dir") or "").strip()
    _CHAT_CTX.target_dir = str(item.get("target_dir") or "").strip()
    try:
        result = fn(item["args"])
    finally:
        _CHAT_CTX.docs_dir = prev_docs
        _CHAT_CTX.target_dir = prev_target
    if result.startswith("[ERROR"):
        # Re-insert pending item so user can retry instead of hitting "not found"
        with _PENDING_WRITES_LOCK:
            _PENDING_WRITES[approval_id] = item
        return jsonify({"ok": False, "error": result, "path": item["path"]}), 400
    return jsonify({"ok": True, "result": result, "path": item["path"], "tool": tool_name})


@ai_bp.post("/api/ai/approvals/<approval_id>/reject")
def api_ai_approval_reject(approval_id: str):
    """Discard a staged write_file / edit_file change without modifying disk."""
    with _PENDING_WRITES_LOCK:
        item = _PENDING_WRITES.pop(approval_id, None)
    if not item:
        return jsonify({"ok": False, "error": "Pending approval not found or already handled."}), 404
    return jsonify({"ok": True, "rejected": True, "path": item["path"], "tool": item["tool"]})


# ------------------------------------------------------------------------------
# Remote MCP (Model Context Protocol — Streamable HTTP JSON-RPC 2.0) Endpoint
# Connects remote VS Code / Cursor / Claude Code clients over IP:
#   http://<SERVER_IP>:<PORT>/mcp
# ------------------------------------------------------------------------------

def _mcp_cors_headers(resp, session_id: str = ""):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, Mcp-Session-Id, Accept"
    resp.headers["Access-Control-Expose-Headers"] = "Mcp-Session-Id"
    if session_id:
        resp.headers["Mcp-Session-Id"] = session_id
    return resp


def _mcp_check_bearer_auth():
    expected = str(os.environ.get("TELUA_MCP_TOKEN") or "").strip()
    if not expected:
        return True
    auth_hdr = str(request.headers.get("Authorization") or "").strip()
    if auth_hdr.startswith("Bearer ") and auth_hdr[7:].strip() == expected:
        return True
    return False


@ai_bp.route("/mcp", methods=["GET", "POST", "DELETE", "OPTIONS"])
def api_mcp_http_endpoint():
    """MCP Streamable HTTP endpoint exposing Telua VectorDB & Knowledge tools over IP."""
    import uuid
    from ..telua_vectordb_mcp import (
        MCP_PROTOCOL_VERSION,
        SERVER_NAME,
        SERVER_VERSION,
        _get_tool_definitions,
        handle_mcp_request,
    )

    if request.method == "OPTIONS":
        return _mcp_cors_headers(Response("", status=204))

    if not _mcp_check_bearer_auth():
        resp = jsonify({
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32001, "message": "Unauthorized: invalid or missing Bearer token."},
        })
        resp.status_code = 401
        return _mcp_cors_headers(resp)

    if request.method == "DELETE":
        return _mcp_cors_headers(Response("", status=204))

    if request.method == "GET":
        accept = str(request.headers.get("Accept") or "").lower()
        # Stateless HTTP MCP server does not open unsolicited SSE streams on GET
        if "text/event-stream" in accept and "application/json" not in accept:
            return _mcp_cors_headers(Response("", status=405))
        resp = jsonify({
            "ok": True,
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "transport": "streamable-http",
            "endpoint": "/mcp",
            "tools": [t["name"] for t in _get_tool_definitions()],
        })
        return _mcp_cors_headers(resp)

    # POST /mcp — JSON-RPC 2.0 request or batch
    raw_body = request.get_data(as_text=True) or ""
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        resp = jsonify({
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": f"Parse error: {exc}"},
        })
        resp.status_code = 400
        return _mcp_cors_headers(resp)

    session_id = str(request.headers.get("Mcp-Session-Id") or "").strip()

    if isinstance(payload, list):
        if not payload:
            resp = jsonify({
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: empty batch."},
            })
            resp.status_code = 400
            return _mcp_cors_headers(resp)
        results = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            if item.get("method") == "initialize" and not session_id:
                session_id = uuid.uuid4().hex
            r = handle_mcp_request(item)
            if r is not None:
                results.append(r)
        if not results:
            return _mcp_cors_headers(Response("", status=202), session_id=session_id)
        resp = Response(json.dumps(results, ensure_ascii=False), status=200, mimetype="application/json")
        return _mcp_cors_headers(resp, session_id=session_id)

    if not isinstance(payload, dict):
        resp = jsonify({
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON object or batch array."},
        })
        resp.status_code = 400
        return _mcp_cors_headers(resp)

    if payload.get("method") == "initialize" and not session_id:
        session_id = uuid.uuid4().hex

    out = handle_mcp_request(payload)
    if out is None:
        return _mcp_cors_headers(Response("", status=202), session_id=session_id)

    resp = Response(json.dumps(out, ensure_ascii=False), status=200, mimetype="application/json")
    return _mcp_cors_headers(resp, session_id=session_id)





