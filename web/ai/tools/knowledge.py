"""VectorDB knowledge search, training save, and Telua skill lookup tools extracted from agent_tools.py."""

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


def _filter_rag_records(records: list, allow_private: bool, limit: int, query: str = "") -> list:
    """Filter private records, deduplicate identical/copied chunk content, and apply 0ms path/symbol boost."""
    _at = _tools_facade()
    _is_private_rag_record = _at._is_private_rag_record
    import hashlib
    from ..db.utils import strip_chunk_header

    raw = list(records or [])
    if not allow_private:
        raw = [r for r in raw if not _is_private_rag_record(r)]
    if not raw:
        return []

    # 1. Deduplicate by normalized content body (prevents sending duplicate chunks to LLM)
    unique: list = []
    seen_hashes = set()
    seen_locs = set()
    for rec in raw:
        m = rec.get("meta") or {}
        rel = str(m.get("abs_path") or m.get("rel_path") or m.get("source") or "").strip().lower()
        sl = str(m.get("start_line") or "")
        if rel and sl:
            loc_key = (rel, sl)
            if loc_key in seen_locs:
                continue
            seen_locs.add(loc_key)

        body_lines = strip_chunk_header(str(rec.get("text") or ""))
        body = "\n".join(body_lines) if isinstance(body_lines, list) else str(body_lines or "")
        norm = re.sub(r"\s+", " ", body).strip()
        if norm:
            h = hashlib.md5(norm.encode("utf-8", errors="ignore")).hexdigest()
            if h in seen_hashes:
                continue
            seen_hashes.add(h)
        unique.append(rec)

    # 2. Lightweight 0ms heuristic re-ranker: boost hits whose file/class path matches query tokens
    q_tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]{3,}", str(query or ""))]
    if q_tokens and len(unique) > 1:
        def _rank_key(pair):
            orig_idx, rec = pair
            m = rec.get("meta") or {}
            path_l = str(m.get("rel_path") or m.get("source") or "").lower()
            base_l = path_l.rsplit("/", 1)[-1]
            boost = 0
            for tok in q_tokens:
                if tok in base_l:
                    boost += 3
                elif tok in path_l:
                    boost += 1
            return (-boost, orig_idx)

        unique = [rec for _, rec in sorted(enumerate(unique), key=_rank_key)]

    return unique[:limit]


def _tool_search_knowledge_impl(args: dict) -> str:
    """Backward-compatible wrapper returning only the formatted text."""
    _at = _tools_facade()
    _tool_search_knowledge_impl_with_refs = _at._tool_search_knowledge_impl_with_refs
    out, _refs, _ckeys = _tool_search_knowledge_impl_with_refs(args, None)
    return out


def _tool_search_knowledge_impl_with_refs(
    args: dict,
    sess_state: Optional[dict] = None,
) -> Tuple[str, List[str], List[Tuple[str, str, str]]]:
    """Search sharded VectorDB knowledge base with automatic project / aosp_version(s) / source_id isolation.

    Returns (formatted_output, compact_refs, chunk_keys).
    Chunks already shown earlier in the same session are rendered as compact references (body omitted).
    """
    _at = _tools_facade()
    CHROMA_COLLECTION_NAME = _at.CHROMA_COLLECTION_NAME
    _CHAT_CTX = _at._CHAT_CTX
    _build_chroma_where = _at._build_chroma_where
    _clean_filter_val = _at._clean_filter_val
    _effective_chroma_data_dir = _at._effective_chroma_data_dir
    _filter_rag_records = _at._filter_rag_records
    _format_knowledge_hit = _at._format_knowledge_hit
    _format_knowledge_ref = _at._format_knowledge_ref
    _get_configured_source_dir_map = _at._get_configured_source_dir_map
    _knowledge_chunk_key = _at._knowledge_chunk_key
    _parse_version_list = _at._parse_version_list
    query = str(args.get("query", "")).strip()
    if not query:
        return "[ERROR] missing 'query' parameter", [], []
    seen_chunks = sess_state.get("chunks") if isinstance(sess_state, dict) else None

    def _render_records(
        recs: list,
        *,
        enrich_project: str = "",
        enrich_version: str = "",
        base_dir: Optional[Path] = None,
    ) -> Tuple[str, List[str], List[Tuple[str, str, str]]]:
        s_map = _get_configured_source_dir_map()
        blocks: List[str] = []
        refs_out: List[str] = []
        ckeys_out: List[Tuple[str, str, str]] = []
        cg_enriched = 0
        try:
            from ..db.code_graph import lookup_code_graph_for_location
        except Exception:
            lookup_code_graph_for_location = None

        for i, rec in enumerate(recs, 1):
            ck = _knowledge_chunk_key(rec)
            ref_ln = _format_knowledge_ref(i, rec, source_dirs=s_map)
            refs_out.append(ref_ln)
            ckeys_out.append(ck)
            if seen_chunks is not None and ck in seen_chunks:
                blocks.append(f"{ref_ln}\n[ALREADY SHOWN IN SESSION — body omitted; refer to earlier context above]")
            else:
                hit_txt = _format_knowledge_hit(i, rec, source_dirs=s_map)
                if lookup_code_graph_for_location is not None and cg_enriched < 3:
                    meta = rec.get("meta") or {}
                    rel_f = str(meta.get("rel_path") or meta.get("file") or meta.get("source") or "").strip()
                    s_ln = meta.get("start_line")
                    e_ln = meta.get("end_line") or s_ln
                    if rel_f and s_ln:
                        try:
                            cg_info = lookup_code_graph_for_location(
                                rel_f,
                                int(s_ln),
                                int(e_ln),
                                source_id=str(meta.get("source_id") or ""),
                                shard=str(rec.get("shard") or ""),
                                project=enrich_project,
                                aosp_version=enrich_version,
                                base_dir=base_dir,
                            )
                            if cg_info.get("text"):
                                hit_txt = f"{hit_txt}\n{cg_info['text']}"
                                cg_enriched += 1
                        except Exception:
                            pass
                blocks.append(hit_txt)
        return "\n\n---\n\n".join(blocks), refs_out, ckeys_out

    try:
        from ..db import get_vector_db, get_vector_db_config
        from ..llm_providers import get_ai_guardrails
        vdb = get_vector_db(base_dir=_effective_chroma_data_dir())
        allow_private = bool(get_ai_guardrails().get("allow_private_in_rag", False))
        embed_model = str((get_vector_db_config().get("embedding") or {}).get("model") or "all-MiniLM-L6-v2")
        is_high_res = embed_model in ("bge-m3", "gemini-embedding-2")
        default_k = 10 if is_high_res else 4
        max_k = 20 if is_high_res else 15
        raw_k = args.get("n_results")
        n_results = max(1, min(int(raw_k if raw_k is not None else default_k), max_k))
        fetch_n = n_results if allow_private else min(n_results * 3, 60 if is_high_res else 30)
        project = _clean_filter_val(args.get("project")) or _clean_filter_val(getattr(_CHAT_CTX, "project", ""))
        source_id = _clean_filter_val(args.get("source_id"))
        mode_override = str(args.get("_search_mode_override") or "").strip().lower()
        q_extra = {"search_mode": mode_override} if mode_override in ("hybrid", "vector", "keyword") else {}

        versions = _parse_version_list(args.get("aosp_versions"))
        if len(versions) >= 2:
            # Multi-version comparison mode: query each version shard independently and group results
            per_ver = max(1, min(n_results, 10 if is_high_res else 6))
            per_ver_fetch = per_ver if allow_private else min(per_ver * 3, 30 if is_high_res else 18)
            sections = []
            all_refs: List[str] = []
            all_ckeys: List[Tuple[str, str, str]] = []
            for ver in versions[:6]:
                raw_recs, _ = vdb.query(
                    query_text=query,
                    n_results=per_ver_fetch,
                    project=project,
                    aosp_version=ver,
                    source_id=source_id,
                    collection_name=CHROMA_COLLECTION_NAME,
                    **q_extra,
                )
                recs = _filter_rag_records(raw_recs, allow_private, per_ver, query=query)
                if not recs:
                    sections.append(f"=== AOSP VERSION: {ver} (0 matches) ===")
                else:
                    body, v_refs, v_ckeys = _render_records(
                        recs, enrich_project=project, enrich_version=ver, base_dir=_effective_chroma_data_dir()
                    )
                    all_refs.extend(f"[{ver}] {r}" for r in v_refs)
                    all_ckeys.extend(v_ckeys)
                    sections.append(f"=== AOSP VERSION: {ver} ({len(recs)} match(es)) ===\n{body}")
            return "\n\n".join(sections), all_refs, all_ckeys

        aosp_version = (
            (versions[0] if len(versions) == 1 else "")
            or _clean_filter_val(args.get("aosp_version"))
            or _clean_filter_val(getattr(_CHAT_CTX, "aosp_version", ""))
        )
        where = _build_chroma_where(project=project, aosp_version=aosp_version, source_id=source_id)

        raw_records, _queried_shards = vdb.query(
            query_text=query,
            n_results=fetch_n,
            project=project,
            aosp_version=aosp_version,
            source_id=source_id,
            collection_name=CHROMA_COLLECTION_NAME,
            **q_extra,
        )
        get_warns = getattr(vdb, "get_last_query_warnings", None)
        q_warnings = list(get_warns()) if callable(get_warns) else []
        try:
            from ..telua_mcp_skill import check_matching_sources_sync_status
            src_sync_info = check_matching_sources_sync_status(
                project=project, aosp_version=aosp_version, source_id=source_id
            )
        except Exception:
            src_sync_info = {"syncing": [], "not_synced": [], "ready": [], "error": []}
        syncing_names = [x["name"] for x in src_sync_info.get("syncing") or []]
        not_synced_names = [x["name"] for x in src_sync_info.get("not_synced") or []]
        ready_names = [x["name"] for x in src_sync_info.get("ready") or []]

        records = _filter_rag_records(raw_records, allow_private, n_results, query=query)
        if not records:
            filt_str = f" with filter {where}" if where else ""
            if q_warnings:
                warn_lines = "\n".join(f"- {w}" for w in q_warnings[:6])
                return (
                    f"[DEGRADED: true | SEARCH WARNINGS] 0 results returned for '{query}'{filt_str}, "
                    "BUT one or more VectorDB shards/branches failed — do NOT conclude the code does not exist:\n"
                    f"{warn_lines}\n"
                    "Inspect the file directly (read_file / gerrit_get_file_content) or repair/re-sync the affected shard."
                ), [], []
            if syncing_names and not ready_names:
                return (
                    f"[DEGRADED: true | STATUS: IS_SYNC] Source(s) {', '.join(syncing_names[:5])} are currently syncing/regenerating "
                    "into VectorDB for the first time (status=IS_SYNC — not ready yet). "
                    "Do NOT conclude the code does not exist; use read_file / list_files / gerrit_get_file_content or retry once status is READY."
                ), [], []
            if not_synced_names and not ready_names:
                return (
                    f"[DEGRADED: true | STATUS: NOT_SYNCED] Source(s) {', '.join(not_synced_names[:5])} have not been synced "
                    "to VectorDB yet (status=NOT_SYNCED). Please run 'Sync to ChromaDB' first, or inspect files directly with read_file / list_files."
                ), [], []
            return (
                f"[NO MATCHES] 0 knowledge records matched query: '{query}'{filt_str}. "
                "Do NOT retry similar VectorDB queries in a loop — stop searching and ask the user for missing code/docs "
                "or inspect the exact file directly (gerrit_get_file_content / read_file)."
            ), [], []
        body, refs, ckeys = _render_records(
            records, enrich_project=project, enrich_version=aosp_version, base_dir=_effective_chroma_data_dir()
        )

        # Auto-enrich with top 2 lessons from `work_experience` shard when searching another project
        # (e.g. `aosp_aaos`) so the AI Agent automatically recalls past bugfixes & review pitfalls
        # without spending an extra tool-call turn (<5ms; 0ms if `work_experience` shard is empty).
        if project and project != "work_experience" and not source_id:
            try:
                we_raw, _we_shards = vdb.query(
                    query_text=query,
                    n_results=2,
                    project="work_experience",
                    aosp_version="",
                    collection_name=CHROMA_COLLECTION_NAME,
                    **q_extra,
                )
                we_recs = _filter_rag_records(we_raw, allow_private, 2, query=query)
                if we_recs:
                    we_body, we_refs, we_ckeys = _render_records(we_recs)
                    body = (
                        f"{body}\n\n"
                        f"--- [WORK EXPERIENCE / PAST LESSONS LEARNED] ---\n"
                        f"{we_body}"
                    )
                    refs.extend(we_refs)
                    ckeys.extend(we_ckeys)
            except Exception:
                pass

        banners = []
        # Detect distinctive code identifiers in the query (PascalCase/camelCase/snake_case)
        # that do NOT appear verbatim in any returned chunk so the AI never mistakes a
        # semantically similar hit (e.g. TelemetryCollector) for a missing symbol (TelemetryDaemon).
        _ident_cands = []
        for _tok in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{4,}\b", str(query or "")):
            is_camel = any(c.isupper() for c in _tok[1:]) and any(c.islower() for c in _tok)
            is_snake = "_" in _tok and len(_tok) >= 6
            if (is_camel or is_snake) and _tok not in _ident_cands:
                _ident_cands.append(_tok)
        if _ident_cands and records:
            _hay = "\n".join(
                f"{r.get('document') or ''}\n{(r.get('meta') or {}).get('rel_path') or ''}\n"
                f"{(r.get('meta') or {}).get('file') or ''}\n{(r.get('meta') or {}).get('symbol_name') or ''}"
                for r in records
            ).lower()
            _missing = [t for t in _ident_cands if t.lower() not in _hay]
            if _missing:
                _fmt = ", ".join(f"`{m}`" for m in _missing[:4])
                banners.append(
                    f"⚠️ [NO EXACT MATCH for {_fmt}] — Results below are semantically similar only; "
                    f"do NOT assume {_fmt} exists in the codebase without verifying via grep_search / read_file."
                )
        if q_warnings:
            warn_lines = "\n".join(f"- {w}" for w in q_warnings[:6])
            banners.append(f"[SEARCH WARNINGS — partial results; some shard(s)/branch(es) failed]:\n{warn_lines}")
        if syncing_names:
            banners.append(
                f"[SYNC_STATUS: IS_SYNC] Source(s) {', '.join(syncing_names[:5])} are currently syncing/regenerating; "
                "results may be partial until status becomes READY."
            )
        if banners:
            body = "\n\n".join(banners) + "\n\n" + body
        return body, refs, ckeys
    except Exception as exc:
        return f"[ERROR querying VectorDB] {exc}", [], []


def _tool_save_training_knowledge(args: dict) -> str:
    """Save new training knowledge / notes directly to the matching VectorDB shard."""
    _at = _tools_facade()
    CHROMA_COLLECTION_NAME = _at.CHROMA_COLLECTION_NAME
    _CHAT_CTX = _at._CHAT_CTX
    _clean_filter_val = _at._clean_filter_val
    _effective_chroma_data_dir = _at._effective_chroma_data_dir
    invalidate_search_knowledge_cache = _at.invalidate_search_knowledge_cache
    content = str(args.get("content", "")).strip()
    if not content:
        return "[ERROR] missing 'content' to train/save"
    topic = str(args.get("topic", "general")).strip()
    source = str(args.get("source", "agent_train")).strip()
    project = _clean_filter_val(args.get("project")) or "work_experience"
    aosp_version = _clean_filter_val(args.get("aosp_version")) or (
        "" if project == "work_experience" else _clean_filter_val(getattr(_CHAT_CTX, "aosp_version", ""))
    )
    try:
        from ..db import get_vector_db
        vdb = get_vector_db(base_dir=_effective_chroma_data_dir())
        import uuid
        import time
        doc_id = f"doc_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        meta = {
            "topic": topic,
            "source": source,
            "project": project,
            "aosp_version": aosp_version,
            "timestamp": int(time.time()),
        }
        s_key = vdb.add(
            doc_id=doc_id,
            document=content,
            metadata=meta,
            project=project,
            aosp_version=aosp_version,
            collection_name=CHROMA_COLLECTION_NAME,
        )
        invalidate_search_knowledge_cache()
        return f"✓ Successfully persisted to VectorDB ({vdb.backend_name}) shard '{s_key}': id={doc_id}, topic={topic}, {len(content)} chars."
    except Exception as exc:
        return f"[ERROR saving to VectorDB] {exc}"


def _tool_get_telua_skill(args: dict) -> str:
    """Timeout guard: report NOT READY instead of blocking while skill sources are still being scanned."""
    _at = _tools_facade()
    _SKILL_LOOKUP_PENDING = _at._SKILL_LOOKUP_PENDING
    _SKILL_LOOKUP_TIMEOUT_S = _at._SKILL_LOOKUP_TIMEOUT_S
    _lookup_telua_skill = _at._lookup_telua_skill
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError

    key = str(args.get("name") or args.get("rel_path") or args.get("topic") or "").strip()
    fut = _SKILL_LOOKUP_PENDING.get(key)
    if fut is None:
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skill-lookup")
        fut = pool.submit(_lookup_telua_skill, dict(args))
        pool.shutdown(wait=False)
        _SKILL_LOOKUP_PENDING[key] = fut
    try:
        result = fut.result(timeout=_SKILL_LOOKUP_TIMEOUT_S)
    except FuturesTimeoutError:
        return (
            f"[NOT READY] Skill data is still loading (waited {int(_SKILL_LOOKUP_TIMEOUT_S)}s). "
            "Do NOT retry in a loop — read the rule file directly with read_file from "
            "repos/telua_skill/Java_Android/rules/, repos/telua_skill/Java_Android/examples/ "
            "or repos/claude-code-java/skills/<skill>/SKILL.md."
        )
    except Exception as exc:
        _SKILL_LOOKUP_PENDING.pop(key, None)
        return f"[ERROR] skill lookup failed: {exc}"
    _SKILL_LOOKUP_PENDING.pop(key, None)
    return result


def _lookup_telua_skill(args: dict) -> str:
    """Retrieve raw content of a specific Telua rule/skill/template (with smart keyword fallback)."""
    name = str(args.get("name") or args.get("rel_path") or args.get("topic") or "").strip()
    if not name:
        return "[ERROR] missing skill/rule 'name' or 'rel_path'"
    from ..telua_mcp_skill import get_skill_content, scan_skills
    res = get_skill_content(name)
    if res:
        src_label = res.get("source_name") or res.get("source_id") or "skill"
        return f"=== SKILL/RULE: {res['name']} (Source: {src_label}, Category: {res['category']}) ===\n" + res["content"]

    # Smart fallback: match rules/skills by keyword/topic (e.g. "singleton", "method length", "Java_Android", "C++")
    tokens = [t for t in re.split(r"[\s/_-]+", name.lower()) if len(t) >= 2]
    if tokens:
        scored = []
        for s in scan_skills():
            hay = " ".join([
                str(s.get("name") or ""),
                str(s.get("rel_path") or ""),
                str(s.get("category") or ""),
                str(s.get("title") or ""),
                str(s.get("summary") or ""),
            ]).lower()
            hits = sum(1 for tok in tokens if tok in hay)
            if hits > 0:
                scored.append((hits, s))
        scored.sort(key=lambda pair: (-pair[0], pair[1].get("name") or ""))
        if len(scored) == 1:
            only = scored[0][1]
            res2 = get_skill_content(only.get("rel_path") or only.get("name") or "")
            if res2:
                src_label = res2.get("source_name") or res2.get("source_id") or "skill"
                return f"=== SKILL/RULE: {res2['name']} (Source: {src_label}, Category: {res2['category']}) ===\n" + res2["content"]
        if scored:
            lines = [
                f"- [{s.get('source_id')}:{s.get('category')}] `{s.get('name')}` (`{s.get('rel_path')}`) — {s.get('title')}"
                for _, s in scored[:15]
            ]
            return (
                f"No exact single file named '{name}', but found {len(scored)} matching Telua rules/skills. "
                f"Call `get_telua_skill(name=\"<exact_name>\")` for the specific rules/templates you need:\n"
                + "\n".join(lines)
            )
    return f"[ERROR] skill/rule not found: {name}. Call `list_telua_skills()` to see available rules and templates."


def _tool_list_telua_skills(args: dict) -> str:
    """List ALL available rules, templates, and skills grouped cleanly by source & category (no truncation)."""
    cat = str(args.get("category", "")).strip()
    src = str(args.get("source", "")).strip()
    kw = str(args.get("keyword", "")).strip().lower()
    from ..telua_mcp_skill import scan_skills
    all_skills = scan_skills(source_id=src if src else None)
    skills = list(all_skills)
    fallback_note = ""
    if cat:
        cat_low = cat.lower()
        exact = [s for s in skills if s["category"].lower() == cat_low]
        if exact:
            skills = exact
        else:
            # Handle plural/substring (e.g. "rule"->"rules", "example"->"examples") or repo-level names like "Java_Android"
            fuzzy = [
                s for s in skills
                if cat_low in s["category"].lower()
                or s["category"].lower() in cat_low
                or cat_low in str(s.get("rel_path") or "").lower()
            ]
            if fuzzy:
                skills = fuzzy
            else:
                # e.g. category="Java_Android" when base dir is already repos/telua_skill/Java_Android
                fallback_note = f"(Note: no category named '{cat}' — categories are e.g. 'rules', 'examples', 'design', 'docs'. Showing all {len(all_skills)} items grouped by category.)\n"
                cat = ""
                skills = all_skills
    if kw:
        skills = [
            s for s in skills
            if kw in f"{s.get('name','')} {s.get('rel_path','')} {s.get('title','')} {s.get('summary','')}".lower()
        ]
    if not skills:
        return "No matching Telua skills/rules found."

    # Detailed listing when filtered to a specific category/keyword
    if cat or kw:
        lines = [
            f"- [{s.get('source_id')}:{s['category']}] `{s['name']}` — {s.get('title')}: {s.get('summary')}"
            for s in skills
        ]
        return f"Found {len(skills)} matching skills/rules:\n" + "\n".join(lines)

    # Full grouped overview (shows 100% of rules & examples without cutting off at [:45])
    grouped: dict = {}
    for s in skills:
        gkey = (str(s.get("source_id") or "skill"), str(s.get("category") or "other"))
        grouped.setdefault(gkey, []).append(str(s.get("name") or ""))

    def _group_order(item):
        (sid, cname), _ = item
        prio = 0 if (sid == "telua_skill" and cname == "rules") else (
            1 if (sid == "telua_skill" and cname == "examples") else (
                2 if sid == "telua_skill" else 3
            )
        )
        return (prio, sid, cname)

    out_lines = [f"{fallback_note}Found {len(skills)} skills/rules across all configured repositories (call `get_telua_skill(name=...)` to read any file):"]
    for (sid, cname), names in sorted(grouped.items(), key=_group_order):
        out_lines.append(f"- **[{sid}:{cname}] ({len(names)})**: " + ", ".join(sorted(names)))
    return "\n".join(out_lines)


def _tool_query_code_graph(args: dict) -> str:
    """Query pre-built per-shard SQLite Code Graph for callers/callees/inheritance."""
    sym = str(args.get("symbol") or "").strip()
    if not sym:
        return "[ERROR] missing 'symbol'"
    direction = str(args.get("direction") or "both").strip().lower()
    try:
        depth = max(1, min(3, int(args.get("depth") or 2)))
    except (TypeError, ValueError):
        depth = 2
    _at = _tools_facade()
    _CHAT_CTX = _at._CHAT_CTX
    _clean_filter_val = _at._clean_filter_val
    project = _clean_filter_val(args.get("project")) or _clean_filter_val(getattr(_CHAT_CTX, "project", ""))
    aosp_version = _clean_filter_val(args.get("aosp_version")) or _clean_filter_val(getattr(_CHAT_CTX, "aosp_version", ""))
    file_hint = str(args.get("file_hint") or "").strip()
    mermaid_kind = str(args.get("mermaid_kind") or "").strip().lower()
    try:
        from ..db.code_graph import query_code_graph
    except ImportError:
        from db.code_graph import query_code_graph
    res = query_code_graph(
        sym,
        direction=direction,
        depth=depth,
        project=project,
        aosp_version=aosp_version,
        file_hint=file_hint,
    )
    if not res.get("ok"):
        return f"[ERROR] {res.get('error') or 'code graph query failed'}"
    md = str(res.get("markdown") or "")
    if mermaid_kind in ("class", "sequence", "flowchart", "all"):
        try:
            from ..db.code_graph_mermaid import render_code_graph_mermaid
        except ImportError:
            from db.code_graph_mermaid import render_code_graph_mermaid
        mmd_sec = render_code_graph_mermaid(res, kind=mermaid_kind)
        if mmd_sec:
            md = f"{md.rstrip()}\n{mmd_sec}\n"
    return md


