"""VectorDB disk usage, shard pruning, source purging & serialization extracted from telua_mcp_skill.py."""

from datetime import datetime
import hashlib
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _mcp_facade():
    """Late import of telua_mcp_skill so unittest mock.patch on the facade always applies."""
    try:
        from .. import telua_mcp_skill as ms
    except ImportError:
        import telua_mcp_skill as ms
    return ms


def purge_removed_sources(removed_sources: List[dict], collection_name: str = "telua_knowledge") -> dict:
    """Remove VectorDB chunks, hash cache entries, and any newly-empty shards for deleted sources."""
    _ms = _mcp_facade()
    _load_skill_hashes = _ms._load_skill_hashes
    _log = _ms._log
    _save_skill_hashes = _ms._save_skill_hashes
    _vectordb_base_dir = _ms._vectordb_base_dir
    get_vectordb_disk_usage = _ms.get_vectordb_disk_usage
    if not removed_sources:
        return {"deleted_docs": 0, "dropped_shards": [], "purged_hashes": 0}
    try:
        from ..db import (
            get_vector_db,
            get_vector_db_config,
            shard_key as _shard_key,
            shard_part_for_path as _shard_part_for_path,
        )
    except ImportError:
        from db import (
            get_vector_db,
            get_vector_db_config,
            shard_key as _shard_key,
            shard_part_for_path as _shard_part_for_path,
        )

    vdb = get_vector_db(base_dir=_vectordb_base_dir())
    backend = vdb.backend_name
    deleted_docs = 0
    dropped_shards = []
    affected_shards = set()
    removed_ids = []

    db_ok, _ = vdb.is_available()
    purged_ok_ids: List[str] = []
    failed_sources: List[dict] = []
    for src in removed_sources:
        s_id = str(src.get("id") or "").strip()
        if not s_id:
            continue
        removed_ids.append(s_id)
        proj = str(src.get("project") or "aosp_aaos")
        ver = str(src.get("aosp_version") or "")
        affected_shards.add((proj, ver, _shard_key(proj, ver)))
        if db_ok:
            try:
                deleted_docs += vdb.delete_by_source(
                    source_id=s_id,
                    project=proj,
                    aosp_version=ver,
                    collection_name=collection_name,
                )
                purged_ok_ids.append(s_id)
            except Exception as _exc:
                _log.warning("purge_removed_sources failed for source '%s': %s", s_id, _exc)
                failed_sources.append({"source_id": s_id, "error": str(_exc)})
        else:
            purged_ok_ids.append(s_id)

    # Drop any affected shard that now has 0 docs remaining
    if db_ok and affected_shards:
        try:
            st = vdb.status(collection_name=collection_name)
            shard_counts = {sh["key"]: sh.get("doc_count", 0) for sh in (st.get("shards") or [])}
            for proj, ver, sk in affected_shards:
                if sk in shard_counts and shard_counts[sk] == 0:
                    if vdb.drop_shard(project=proj, aosp_version=ver, collection_name=collection_name):
                        dropped_shards.append(sk)
        except Exception as _exc:
            _log.debug("purge_removed_sources ignored error: %s", _exc, exc_info=True)

    # Purge hash cache entries ONLY for sources whose DB delete succeeded (prevents orphan chunks)
    purged_hashes = 0
    if purged_ok_ids:
        hashes = _load_skill_hashes(backend=backend)
        prefixes = tuple(f"skill_{sid}_" for sid in purged_ok_ids)
        to_del = [k for k in hashes if k.startswith(prefixes)]
        for k in to_del:
            hashes.pop(k, None)
        purged_hashes = len(to_del)
        if purged_hashes:
            _save_skill_hashes(hashes, backend=backend)

    try:
        get_vectordb_disk_usage(refresh=True)
    except Exception as _exc:
        _log.debug("purge_removed_sources ignored error: %s", _exc, exc_info=True)

    return {
        "deleted_docs": deleted_docs,
        "dropped_shards": dropped_shards,
        "purged_hashes": purged_hashes,
        "failed_sources": failed_sources,
    }


def prune_unused_vectordb_shards(collection_name: str = "telua_knowledge") -> dict:
    """Delete renamed or unused VectorDB shard folders (including their bm25s/ sidecars)
    that no longer correspond to any configured knowledge source, and purge orphan hash entries.
    """
    _ms = _mcp_facade()
    _load_skill_hashes = _ms._load_skill_hashes
    _log = _ms._log
    _repo_root = _ms._repo_root
    _save_skill_hashes = _ms._save_skill_hashes
    _vectordb_base_dir = _ms._vectordb_base_dir
    get_all_configured_sources = _ms.get_all_configured_sources
    get_vectordb_disk_usage = _ms.get_vectordb_disk_usage
    invalidate_skill_scan_cache = _ms.invalidate_skill_scan_cache
    try:
        from ..db import (
            get_vector_db,
            parse_shard_key as _parse_shard_key,
            parse_shard_part as _parse_shard_part,
            shard_key as _shard_key,
            strip_shard_part as _strip_shard_part,
        )
    except ImportError:
        from db import (
            get_vector_db,
            parse_shard_key as _parse_shard_key,
            parse_shard_part as _parse_shard_part,
            shard_key as _shard_key,
            strip_shard_part as _strip_shard_part,
        )

    sources = get_all_configured_sources()
    active_shards = set()
    active_source_ids = set()
    for s in sources:
        sid = str(s.get("id") or "").strip()
        if sid:
            active_source_ids.add(sid)
        proj = str(s.get("project") or "aosp_aaos").strip()
        ver = str(s.get("aosp_version") or "").strip()
        active_shards.add(_shard_key(proj, ver))

    # Built-in AI.md CLI reference indexes into default aosp_aaos shard when present
    if (_repo_root() / "AI.md").is_file():
        active_shards.add(_shard_key("aosp_aaos", ""))
        active_source_ids.add("telua_cli_ref")

    base_dir = _vectordb_base_dir()
    vdb = get_vector_db(base_dir=base_dir)
    backend = vdb.backend_name
    shards_dir = base_dir / "shards"

    dropped_shards: List[str] = []
    if shards_dir.is_dir():
        for child in sorted(shards_dir.iterdir()):
            if not child.is_dir():
                continue
            sk = child.name
            base_sk = _strip_shard_part(sk)
            if sk in active_shards or base_sk in active_shards:
                continue
            sp, sv = _parse_shard_key(sk)
            s_part = _parse_shard_part(sk)
            dropped = False
            try:
                drop_kw = {"project": sp, "aosp_version": sv, "collection_name": collection_name}
                if s_part > 0:
                    drop_kw["shard_part"] = s_part
                dropped = bool(vdb.drop_shard(**drop_kw))
            except Exception:
                dropped = False
            if child.exists():
                try:
                    shutil.rmtree(child, ignore_errors=True)
                    dropped = not child.exists()
                except OSError as _exc:
                    _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)
            if dropped or not child.exists():
                dropped_shards.append(sk)

    # Purge hash cache entries belonging to deleted/renamed source IDs or dropped shards
    purged_hashes = 0
    try:
        hashes = _load_skill_hashes(backend=backend)
        if hashes:
            active_prefixes = tuple(f"skill_{sid}_" for sid in active_source_ids)
            dropped_set = set(dropped_shards)
            to_del = []
            for k, val in hashes.items():
                val_shard = val.get("shard", "") if isinstance(val, dict) else ""
                if (val_shard and val_shard in dropped_set) or (
                    k.startswith("skill_") and active_prefixes and not k.startswith(active_prefixes)
                ):
                    to_del.append(k)
            for k in to_del:
                hashes.pop(k, None)
            purged_hashes = len(to_del)
            if purged_hashes:
                _save_skill_hashes(hashes, backend=backend)
    except Exception as _exc:
        _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)

    invalidate_skill_scan_cache()
    try:
        from ..agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)
    db_usage = {}
    try:
        db_usage = get_vectordb_disk_usage(refresh=True)
    except Exception as _exc:
        _log.debug("prune_unused_vectordb_shards ignored error: %s", _exc, exc_info=True)
    return {
        "dropped_shards": dropped_shards,
        "purged_hashes": purged_hashes,
        "active_shards": sorted(active_shards),
        "db_usage": db_usage,
    }


def get_vectordb_disk_usage(refresh: bool = False, allow_scan: bool = True) -> dict:
    """Return disk usage of local VectorDB shards, BM25s sidecars, and per-source proportional share.

    - Fast path (refresh=False): reads cached `db_usage` directly from
      `config/overlay/ai_agent/mcp_skills_state.json` without scanning disk.
    - When `allow_scan=False` (used by `?lite=1` UI endpoints) and no cached snapshot exists yet,
      returns an immediate empty placeholder in <1ms and triggers a single background refresh
      thread so the UI never stalls on large VectorDB shards or HGFS.
    - Refresh path (refresh=True, or `allow_scan=True` on first run): computes sizes
      via iterative os.scandir + read-only SQLite chunk counts and persists into `mcp_skills_state.json`.
    """
    _ms = _mcp_facade()
    _dir_size_bytes = _ms._dir_size_bytes
    _disk_shard_count = _ms._disk_shard_count
    _format_bytes = _ms._format_bytes
    _log = _ms._log
    _sqlite_shard_source_chunks = _ms._sqlite_shard_source_chunks
    _start_bg_usage_refresh = _ms._start_bg_usage_refresh
    _vectordb_base_dir = _ms._vectordb_base_dir
    get_mcp_skill_state = _ms.get_mcp_skill_state
    save_mcp_skill_state = _ms.save_mcp_skill_state
    global _DB_USAGE_BG_RUNNING
    if not refresh:
        try:
            cached = get_mcp_skill_state().get("db_usage")
            if (
                isinstance(cached, dict)
                and "total_bytes" in cached
                and isinstance(cached.get("per_shard"), dict)
                and isinstance(cached.get("per_source"), dict)
            ):
                # Stale-shard detection: a hard-killed sync (OOM / crash / Ctrl-C) never
                # reaches the end-of-sync refresh, leaving the cached snapshot blind to
                # newly created shard folders. Compare cached shard_count against a <1ms
                # single-level scandir; on mismatch serve the stale snapshot with
                # pending_scan=True and refresh it in the background.
                disk_shards = _disk_shard_count()
                cached_shards = int(cached.get("shard_count") or 0)
                if disk_shards >= 0 and disk_shards != cached_shards:
                    out = dict(cached)
                    out["pending_scan"] = True
                    out["stale_cache"] = True
                    _start_bg_usage_refresh()
                    return out
                return cached
        except Exception as _exc:
            _log.debug("get_vectordb_disk_usage ignored error: %s", _exc, exc_info=True)
        if not allow_scan:
            _start_bg_usage_refresh()
            return {
                "total_bytes": 0,
                "total_human": "0 B",
                "vectordb_bytes": 0,
                "vectordb_human": "0 B",
                "bm25_bytes": 0,
                "bm25_human": "0 B",
                "shard_count": 0,
                "per_shard": {},
                "per_source": {},
                "pending_scan": True,
            }

    base_dir = _vectordb_base_dir()
    shards_dir = base_dir / "shards"
    per_shard: Dict[str, dict] = {}
    per_source: Dict[str, dict] = {}
    total_vdb = 0
    total_bm25 = 0

    if shards_dir.is_dir():
        for child in sorted(shards_dir.iterdir()):
            if not child.is_dir():
                continue
            sk = child.name
            bm25_b = _dir_size_bytes(child / "bm25s")
            vdb_b = _dir_size_bytes(child, exclude_names={"bm25s"})
            sh_total = vdb_b + bm25_b
            total_vdb += vdb_b
            total_bm25 += bm25_b

            src_chunks = _sqlite_shard_source_chunks(child)
            total_chunks = sum(src_chunks.values())
            shared_count = len(src_chunks)
            if total_chunks > 0:
                for sid, cnt in src_chunks.items():
                    ratio = cnt / float(total_chunks)
                    sv_b = int(round(vdb_b * ratio))
                    sb_b = int(round(bm25_b * ratio))
                    per_source[f"{sk}::{sid}"] = {
                        "vectordb_bytes": sv_b,
                        "vectordb_human": _format_bytes(sv_b),
                        "bm25_bytes": sb_b,
                        "bm25_human": _format_bytes(sb_b),
                        "total_bytes": sv_b + sb_b,
                        "total_human": _format_bytes(sv_b + sb_b),
                        "chunks": cnt,
                        "shared_with": shared_count,
                    }

            per_shard[sk] = {
                "vectordb_bytes": vdb_b,
                "vectordb_human": _format_bytes(vdb_b),
                "bm25_bytes": bm25_b,
                "bm25_human": _format_bytes(bm25_b),
                "total_bytes": sh_total,
                "total_human": _format_bytes(sh_total),
                "source_count": shared_count,
                "total_chunks": total_chunks,
            }

    legacy_db = base_dir / "chroma.sqlite3"
    if legacy_db.is_file():
        try:
            total_vdb += legacy_db.stat().st_size
        except OSError as _exc:
            _log.debug("get_vectordb_disk_usage ignored error: %s", _exc, exc_info=True)

    grand_total = total_vdb + total_bm25
    usage = {
        "total_bytes": grand_total,
        "total_human": _format_bytes(grand_total),
        "vectordb_bytes": total_vdb,
        "vectordb_human": _format_bytes(total_vdb),
        "bm25_bytes": total_bm25,
        "bm25_human": _format_bytes(total_bm25),
        "shard_count": len(per_shard),
        "per_shard": per_shard,
        "per_source": per_source,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        save_mcp_skill_state({"db_usage": usage})
    except Exception as _exc:
        _log.debug("get_vectordb_disk_usage ignored error: %s", _exc, exc_info=True)
    return usage


def serialize_mcp_source(s: dict, count_map: dict = None, disk_usage: dict = None) -> dict:
    """Serialize a configured source dict for JSON API responses (including VectorDB & BM25s paths and per-source disk sizes)."""
    _ms = _mcp_facade()
    _dir_size_bytes = _ms._dir_size_bytes
    _format_bytes = _ms._format_bytes
    _log = _ms._log
    _repo_root = _ms._repo_root
    _vectordb_base_dir = _ms._vectordb_base_dir
    get_cached_source_sizes = _ms.get_cached_source_sizes
    get_mcp_skill_state = _ms.get_mcp_skill_state
    get_source_last_synced_map = _ms.get_source_last_synced_map
    get_source_sync_status = _ms.get_source_sync_status
    try:
        from ..db import shard_key as _shard_key
    except ImportError:
        from db import shard_key as _shard_key

    proj = s.get("project", "aosp_aaos")
    ver = s.get("aosp_version", "")
    sk = _shard_key(proj, ver)
    vdb_dir = (_vectordb_base_dir() / "shards" / sk).resolve()
    bm25_dir = vdb_dir / "bm25s"
    try:
        vdb_rel = vdb_dir.relative_to(_repo_root().resolve()).as_posix()
        bm25_rel = bm25_dir.relative_to(_repo_root().resolve()).as_posix()
    except ValueError:
        vdb_rel = str(vdb_dir)
        bm25_rel = str(bm25_dir)
    per_shard_map = (disk_usage or {}).get("per_shard") or {}
    per_source_map = (disk_usage or {}).get("per_source") or {}
    # Match both unsplit base shard (`sk`) and auto-split part shards (`sk__p1`, `sk__p2`, ...)
    part_prefix = f"{sk}__p"
    matched_shard_keys = [
        k for k in sorted(per_shard_map.keys())
        if k == sk or (k.startswith(part_prefix) and k[len(part_prefix):].isdigit())
    ]
    matched_src_entries = [
        (k, per_source_map[f"{k}::{s['id']}"])
        for k in matched_shard_keys
        if f"{k}::{s['id']}" in per_source_map
    ]
    part_keys = [k for k in matched_shard_keys if k.startswith(part_prefix)]
    if matched_src_entries:
        eff_vdb_b = sum(int(e.get("vectordb_bytes") or 0) for _, e in matched_src_entries)
        eff_bm25_b = sum(int(e.get("bm25_bytes") or 0) for _, e in matched_src_entries)
        indexed_chunks = sum(int(e.get("chunks") or 0) for _, e in matched_src_entries)
        is_shared = any(int(e.get("shared_with", 1)) > 1 for _, e in matched_src_entries)
        eff_vdb_h = _format_bytes(eff_vdb_b)
        eff_bm25_h = _format_bytes(eff_bm25_b)
        sh_total_h = _format_bytes(sum(int((per_shard_map.get(k) or {}).get("total_bytes") or 0) for k in matched_shard_keys))
    else:
        sh_usage = per_shard_map.get(sk)
        if sh_usage is None:
            if disk_usage is not None:
                vdb_b, bm25_b = 0, 0
            else:
                vdb_b = _dir_size_bytes(vdb_dir, exclude_names={"bm25s"}) if vdb_dir.is_dir() else 0
                bm25_b = _dir_size_bytes(bm25_dir) if bm25_dir.is_dir() else 0
            sh_usage = {
                "vectordb_bytes": vdb_b,
                "vectordb_human": _format_bytes(vdb_b),
                "bm25_bytes": bm25_b,
                "bm25_human": _format_bytes(bm25_b),
                "total_bytes": vdb_b + bm25_b,
                "total_human": _format_bytes(vdb_b + bm25_b),
                "source_count": 0,
                "total_chunks": 0,
            }
        if int(sh_usage.get("total_chunks", 0)) > 0:
            eff_vdb_b, eff_vdb_h = 0, "0 B"
            eff_bm25_b, eff_bm25_h = 0, "0 B"
            indexed_chunks = 0
            is_shared = int(sh_usage.get("source_count", 0)) > 1
        else:
            eff_vdb_b = sh_usage["vectordb_bytes"]
            eff_vdb_h = sh_usage["vectordb_human"]
            eff_bm25_b = sh_usage["bm25_bytes"]
            eff_bm25_h = sh_usage["bm25_human"]
            indexed_chunks = 0
            is_shared = False
        sh_total_h = sh_usage["total_human"]

    saved_parts_map = get_mcp_skill_state().get("source_shard_parts") or {}
    saved_parts = int(saved_parts_map.get(s["id"]) or 0) if isinstance(saved_parts_map, dict) else 0
    # Sources listed in interrupted_sync_sources had their last sync cancelled/aborted
    # mid-way (partial chunks only). They stay queryable but their index is stale until
    # the next resume sync finishes them — surfaced so the UI can show a warning badge.
    _state_snapshot = get_mcp_skill_state()
    _interrupted_ids = _state_snapshot.get("interrupted_sync_sources") or []
    is_sync_interrupted = bool(s["id"] and isinstance(_interrupted_ids, list) and s["id"] in _interrupted_ids)
    shard_parts_count = len(part_keys) if len(part_keys) > 1 else (saved_parts if saved_parts > 1 else 1)
    ready_parts_count = sum(
        1 for pk in part_keys
        if (_vectordb_base_dir() / "shards" / pk / "chroma.sqlite3").is_file()
        and int((per_shard_map.get(pk) or {}).get("total_chunks") or 0) > 0
    ) if part_keys else (1 if (indexed_chunks > 0 or ((vdb_dir / "chroma.sqlite3").is_file() and eff_vdb_b > 0)) else 0)
    any_vdb_exists = (vdb_dir / "chroma.sqlite3").is_file() or any(
        (_vectordb_base_dir() / "shards" / pk / "chroma.sqlite3").is_file() for pk in part_keys
    )
    any_bm25_exists = bm25_dir.is_dir() or any(
        (_vectordb_base_dir() / "shards" / pk / "bm25s").is_dir() for pk in part_keys
    )

    # Source folder size & file count (cached from last sync or in-memory scan — zero disk scan on page load)
    cached_src_sizes = get_cached_source_sizes()
    src_sz = cached_src_sizes.get(s["id"]) or {}
    src_size_b = int(src_sz.get("bytes") or 0)
    src_size_h = _format_bytes(src_size_b) if src_size_b > 0 else ""
    eff_count = (count_map or {}).get(s["id"], 0) or int(src_sz.get("files") or 0)

    eff_sync_status = get_source_sync_status(
        s["id"],
        has_data=bool(indexed_chunks > 0 or any_vdb_exists),
    )

    last_synced_at = get_source_last_synced_map().get(s["id"], "")
    if not last_synced_at and any_vdb_exists and not is_shared:
        try:
            sq_candidates = [vdb_dir / "chroma.sqlite3"] + [
                _vectordb_base_dir() / "shards" / pk / "chroma.sqlite3" for pk in part_keys
            ]
            mtimes = [p.stat().st_mtime for p in sq_candidates if p.is_file()]
            if mtimes:
                last_synced_at = datetime.fromtimestamp(max(mtimes)).strftime("%Y-%m-%d %H:%M:%S")
        except OSError as _exc:
            _log.debug("serialize_mcp_source ignored error: %s", _exc, exc_info=True)

    is_git_repo = bool(str(s.get("repo_url") or "").strip())
    if not is_git_repo:
        rp_str = str(s.get("resolved_path") or "").strip()
        if rp_str:
            try:
                cur_g = Path(rp_str)
                if cur_g.is_dir():
                    for _ in range(3):
                        if (cur_g / ".git").exists():
                            is_git_repo = True
                            break
                        if cur_g.parent == cur_g:
                            break
                        cur_g = cur_g.parent
            except OSError as _exc:
                _log.debug("serialize_mcp_source ignored error: %s", _exc, exc_info=True)

    return {
        "uuid": str(s.get("uuid") or "").strip(),
        "id": s["id"],
        "name": s["name"],
        "sync_status": eff_sync_status,
        "sync_interrupted": is_sync_interrupted,
        "last_synced_at": last_synced_at,
        "is_git_repo": is_git_repo,
        "repo_url": s.get("repo_url", ""),
        "local_path": s.get("local_path", ""),
        "project": proj,
        "aosp_version": ver,
        "api_level": s.get("api_level"),
        "branch": s.get("branch", ""),
        "enabled": bool(s.get("enabled", True)),
        "visibility": s.get("visibility", "public"),
        "is_private": bool(s.get("visibility") == "private" or s.get("is_private")),
        "exists": bool(s.get("exists", False)),
        "resolved_path": s.get("resolved_path", ""),
        "count": eff_count,
        "source_size_bytes": src_size_b,
        "source_size_human": src_size_h,
        "shard_key": sk,
        "shard_parts": shard_parts_count,
        "ready_parts": ready_parts_count,
        "queryable": bool(indexed_chunks > 0 or ready_parts_count > 0 or any_vdb_exists),
        "shard_keys": matched_shard_keys or [sk],
        "vectordb_path": str(vdb_dir),
        "vectordb_rel_path": vdb_rel,
        "vectordb_exists": any_vdb_exists,
        "vectordb_size_bytes": eff_vdb_b,
        "vectordb_size_human": eff_vdb_h,
        "bm25_path": str(bm25_dir),
        "bm25_rel_path": bm25_rel,
        "bm25_exists": any_bm25_exists,
        "bm25_size_bytes": eff_bm25_b,
        "bm25_size_human": eff_bm25_h,
        "indexed_chunks": indexed_chunks,
        "is_shared_shard": is_shared,
        "shard_total_size_human": sh_total_h,
    }

