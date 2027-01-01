"""Multi-threaded VectorDB & BM25s sync pipeline extracted from telua_mcp_skill.py."""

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


def _run_sync_pipeline(
    collection_name: str,
    incremental: bool,
    source_ids: Optional[List[str]] = None,
) -> dict:
    """Run the walker/readers/writer pipeline. Caller must hold _CHROMA_LOCK."""
    _ms = _mcp_facade()
    CHUNKER_VERSION = _ms.CHUNKER_VERSION
    DEFAULT_BGE_RUNTIME = _ms.DEFAULT_BGE_RUNTIME
    DEFAULT_EMBEDDING_MODEL = _ms.DEFAULT_EMBEDDING_MODEL
    DEFAULT_SYNC_AUTO_SPLIT_MB = _ms.DEFAULT_SYNC_AUTO_SPLIT_MB
    DEFAULT_SYNC_MAX_FILE_KB = _ms.DEFAULT_SYNC_MAX_FILE_KB
    DEFAULT_SYNC_MAX_RAM_GB = _ms.DEFAULT_SYNC_MAX_RAM_GB
    SKILL_CODE_EXTS = _ms.SKILL_CODE_EXTS
    SKILL_CONFIG_EXTS = _ms.SKILL_CONFIG_EXTS
    SKILL_IGNORE_DIRS = _ms.SKILL_IGNORE_DIRS
    SKILL_VALID_EXTS = _ms.SKILL_VALID_EXTS
    SOURCE_SYNC_ERROR = _ms.SOURCE_SYNC_ERROR
    SOURCE_SYNC_IS_SYNC = _ms.SOURCE_SYNC_IS_SYNC
    SOURCE_SYNC_NOT_SYNCED = _ms.SOURCE_SYNC_NOT_SYNCED
    SOURCE_SYNC_READY = _ms.SOURCE_SYNC_READY
    _ACTIVE_SYNCING_SOURCES = _ms._ACTIVE_SYNCING_SOURCES
    _HASH_CHECKPOINT_S = _ms._HASH_CHECKPOINT_S
    _SYNC_CANCEL = _ms._SYNC_CANCEL
    _SYNC_PROGRESS = _ms._SYNC_PROGRESS
    _SYNC_STATE_LOCK = _ms._SYNC_STATE_LOCK
    _auto_sync_concurrency = _ms._auto_sync_concurrency
    _cfg_int = _ms._cfg_int
    _detect_available_ram_gb = _ms._detect_available_ram_gb
    _estimate_indexable_dir_size = _ms._estimate_indexable_dir_size
    _format_bytes = _ms._format_bytes
    _load_skill_hashes = _ms._load_skill_hashes
    _log = _ms._log
    _make_skill_entry = _ms._make_skill_entry
    _parse_skill_metadata_text = _ms._parse_skill_metadata_text
    _pre_sync_git_sources = _ms._pre_sync_git_sources
    _prog_error = _ms._prog_error
    _prog_event = _ms._prog_event
    _prog_inc = _ms._prog_inc
    _prog_set = _ms._prog_set
    _repo_root = _ms._repo_root
    _resolve_sources_with_fallback = _ms._resolve_sources_with_fallback
    _retry_hash_entry = _ms._retry_hash_entry
    _save_skill_hashes = _ms._save_skill_hashes
    _skill_doc_id = _ms._skill_doc_id
    _source_sync_priority_key = _ms._source_sync_priority_key
    _sqlite_shard_source_chunks = _ms._sqlite_shard_source_chunks
    _sync_ram_log = _ms._sync_ram_log
    _vectordb_base_dir = _ms._vectordb_base_dir
    get_cached_source_sizes = _ms.get_cached_source_sizes
    get_mcp_skill_config = _ms.get_mcp_skill_config
    get_mcp_skill_state = _ms.get_mcp_skill_state
    get_source_last_synced_map = _ms.get_source_last_synced_map
    get_source_snapshots = _ms.get_source_snapshots
    get_source_sync_statuses = _ms.get_source_sync_statuses
    get_sync_progress = _ms.get_sync_progress
    get_vectordb_disk_usage = _ms.get_vectordb_disk_usage
    invalidate_skill_scan_cache = _ms.invalidate_skill_scan_cache
    save_mcp_skill_state = _ms.save_mcp_skill_state
    save_source_snapshots = _ms.save_source_snapshots
    set_source_last_synced = _ms.set_source_last_synced
    set_source_sync_status = _ms.set_source_sync_status
    set_source_sync_statuses = _ms.set_source_sync_statuses
    trigger_bm25s_sync = _ms.trigger_bm25s_sync
    import queue

    cfg = get_mcp_skill_config()
    target_id_set = {str(x).strip() for x in (source_ids or []) if str(x).strip()}
    git_sync_summary = (
        {}
        if target_id_set
        else _pre_sync_git_sources(cfg, timeout_s=_cfg_int(cfg, "git_pull_timeout_s", 20, 5, 120))
    )

    sources = _resolve_sources_with_fallback()
    if target_id_set:
        sources = [s for s in sources if str(s.get("id") or "") in target_id_set]
    if not sources:
        return {"ok": False, "error": "No active skill sources found to index.", "indexed": 0, "git_sync": git_sync_summary}

    from ..code_structure_engine import CodeStructureEngine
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

    avail_ram_gb, total_ram_gb = _detect_available_ram_gb()
    ram_limit_gb = _cfg_int(cfg, "sync_max_ram_gb", DEFAULT_SYNC_MAX_RAM_GB, 0, 2048)  # 0 = unlimited
    eff_ram_gb = min(avail_ram_gb, float(ram_limit_gb)) if ram_limit_gb > 0 else avail_ram_gb
    vdb_cfg_pre = get_vector_db_config()
    embed_cfg_pre = (vdb_cfg_pre.get("embedding") or {}) if isinstance(vdb_cfg_pre, dict) else {}
    embed_model_pre = str(embed_cfg_pre.get("model") or DEFAULT_EMBEDDING_MODEL).strip()
    bge_runtime_pre = str(embed_cfg_pre.get("bge_runtime") or DEFAULT_BGE_RUNTIME).strip()
    auto_conc = _auto_sync_concurrency(
        avail_gb=eff_ram_gb,
        model=embed_model_pre,
        bge_runtime=bge_runtime_pre,
    )
    try:
        from ..db.embeddings import set_active_sync_profile
        set_active_sync_profile(auto_conc)
    except Exception as _exc:
        _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
    n_readers = _cfg_int(cfg, "sync_reader_threads", auto_conc["readers"], 1, 32)
    n_embed_workers = _cfg_int(cfg, "sync_embed_workers", auto_conc["embed_workers"], 1, 16)
    batch_size = _cfg_int(cfg, "sync_batch_size", auto_conc["batch_size"], 10, 1000)
    max_file_bytes = _cfg_int(cfg, "sync_max_file_kb", DEFAULT_SYNC_MAX_FILE_KB, 16, 102400) * 1024

    chroma_base = _vectordb_base_dir()
    chroma_base.mkdir(parents=True, exist_ok=True)
    vdb = get_vector_db(base_dir=chroma_base)
    db_ok, db_err = vdb.is_available()
    if not db_ok:
        return {"ok": False, "error": db_err or "VectorDB backend not available.", "indexed": 0}

    # Prioritize skill & small/doc sources FIRST so coding rules/skills become READY in seconds
    # before large 100-300 MB codebases start indexing.
    cached_sizes_pre = get_cached_source_sizes()
    sources = sorted(sources, key=lambda s: _source_sync_priority_key(s, cached_sizes_pre))

    # NOTE: sources are marked IS_SYNC lazily in the walker (when their scan actually
    # starts), NOT here — pre-marking everything made the UI show IS_SYNC for sources
    # that were still queued behind large codebases.

    # Sharded VectorDB: 1 dedicated writer thread per shard (auto-splits sources > sync_auto_split_mb into __p1..__pN)
    import math as _math
    import zlib as _zlib
    auto_split_mb = _cfg_int(cfg, "sync_auto_split_mb", DEFAULT_SYNC_AUTO_SPLIT_MB, 0, 2000)
    auto_split_bytes = auto_split_mb * 1024 * 1024
    prev_saved_parts_map = get_mcp_skill_state().get("source_shard_parts") or {}
    if not isinstance(prev_saved_parts_map, dict):
        prev_saved_parts_map = {}
    source_part_counts: Dict[str, int] = {}
    shard_specs: Dict[str, Tuple[str, str, int]] = {}
    for src in sources:
        sid = str(src.get("id") or "")
        p = str(src.get("project") or "aosp_aaos")
        v = str(src.get("aosp_version") or "")
        n_parts = 1
        if auto_split_bytes > 0 and vdb.backend_name == "chroma":
            pinned_parts = int(prev_saved_parts_map.get(sid) or 0) if incremental else 0
            if pinned_parts >= 1:
                # Keep existing shard count stable on incremental sync even if the folder grows
                # (changing N -> N+1 remaps ~90% of hash(path) % N files). Only Regenerate
                # (incremental=False) recalculates shard count from scratch.
                n_parts = min(pinned_parts, 32)
            else:
                est_bytes = int((cached_sizes_pre.get(sid) or {}).get("bytes") or 0)
                if est_bytes <= 0 and src.get("dir"):
                    try:
                        est_bytes, _, _ = _estimate_indexable_dir_size(
                            Path(src["dir"]),
                            deadline=time.monotonic() + 4.0,
                            max_file_bytes=max_file_bytes,
                        )
                    except Exception:
                        est_bytes = 0
                if est_bytes > auto_split_bytes:
                    n_parts = max(2, min(int(_math.ceil(est_bytes / float(auto_split_bytes))), 32))
                    _prog_event(
                        f"✂️ Auto-sharding '{src.get('name') or sid}' ({_format_bytes(est_bytes)}) "
                        f"into {n_parts} shards (threshold > {auto_split_mb} MB)"
                    )
        source_part_counts[sid] = n_parts
        if n_parts > 1:
            for pt in range(1, n_parts + 1):
                sk = _shard_key(p, v, part=pt)
                if sk not in shard_specs:
                    shard_specs[sk] = (p, v, pt)
        else:
            sk = _shard_key(p, v)
            if sk not in shard_specs:
                shard_specs[sk] = (p, v, 0)

    # Always include built-in AI.md (Telua CLI reference) in the shared shard if present (full sync only)
    ai_md_path = _repo_root() / "AI.md"
    ai_md_src = None
    if not target_id_set and ai_md_path.is_file():
        ai_md_src = {
            "id": "telua_cli_ref",
            "name": "Telua CLI Reference (AI.md)",
            "project": "aosp_aaos",
            "aosp_version": "",
            "api_level": None,
            "branch": "",
            "visibility": "public",
            "is_private": False,
            "dir": _repo_root(),
        }
        sk_cli = _shard_key("aosp_aaos", "")
        if sk_cli not in shard_specs:
            shard_specs[sk_cli] = ("aosp_aaos", "", 0)

    q_mult = 64 if eff_ram_gb >= 24.0 else 16
    shard_queues: Dict[str, "queue.Queue"] = {
        sk: queue.Queue(maxsize=max(64, n_readers * q_mult))
        for sk in shard_specs
    }

    db_backend = vdb.backend_name
    try:
        vdb_cfg_now = get_vector_db_config()
        embed_model_now = str((vdb_cfg_now.get("embedding") or {}).get("model") or "all-MiniLM-L6-v2")
    except Exception:
        embed_model_now = "all-MiniLM-L6-v2"
    # Pinned to this run's storage folder, even if the config changes mid-sync
    previous_hashes = _load_skill_hashes(backend=db_backend, base_dir=chroma_base)

    # Auto-repair corrupted ChromaDB shards BEFORE starting readers/embedders:
    # A corrupted HNSW segment (e.g. bloated sparse link_lists.bin after a crash/OOM)
    # cannot be opened by ChromaDB, so continuing without dropping it would waste CPU
    # embedding thousands of chunks that all fail on upsert.
    if db_backend == "chroma":
        try:
            from ..db.chroma.store import _inspect_shard_health
        except ImportError:
            from db.chroma.store import _inspect_shard_health
        repaired_shards: List[str] = []
        for sk, (sp, sv, s_part) in list(shard_specs.items()):
            shard_dir = chroma_base / "shards" / sk
            if not shard_dir.is_dir():
                continue
            healthy, warn = _inspect_shard_health(shard_dir)
            if not healthy:
                try:
                    drop_kw = {"collection_name": collection_name}
                    if s_part > 0:
                        drop_kw["shard_part"] = s_part
                    vdb.drop_shard(sp, sv, **drop_kw)
                    if shard_dir.exists():
                        shutil.rmtree(shard_dir, ignore_errors=True)
                    repaired_shards.append(sk)
                    _prog_event(f"🧹 Auto-dropped corrupted shard '{sk}' ({warn}) — recreating cleanly…")
                    _sync_ram_log("REPAIR", f"dropped corrupted shard={sk} reason={warn}")
                except Exception as exc:
                    _prog_error(f"auto_repair[{sk}]: {exc}")
        if repaired_shards and previous_hashes:
            repaired_set = set(repaired_shards)
            for hk in [
                k for k, v in previous_hashes.items()
                if isinstance(v, dict) and str(v.get("k") or "") in repaired_set
            ]:
                previous_hashes.pop(hk, None)

    # Self-healing incremental sync: if a source has stale "ghost" hashes in mcp_skills_hashes_*.json
    # but actually has 0 chunks in its target ChromaDB shard on disk (e.g. after shard wipe/move/recovery),
    # evict those stale hashes so incremental sync automatically re-indexes the missing source.
    # For auto-split sources (__p1..__pN), check each part shard individually so finished parts
    # NEVER have their hashes wiped and never re-sync from scratch!
    if incremental and db_backend == "chroma" and previous_hashes:
        try:
            shard_actual_sources: Dict[str, Dict[str, int]] = {}
            for sk in shard_specs:
                shard_actual_sources[sk] = _sqlite_shard_source_chunks(chroma_base / "shards" / sk)
            all_sync_sources = list(sources) + ([ai_md_src] if ai_md_src is not None else [])
            missing_prefixes = []
            for src in all_sync_sources:
                sid = str(src.get("id") or "").strip()
                if not sid:
                    continue
                n_parts_chk = source_part_counts.get(sid, 1)
                if n_parts_chk > 1:
                    base_sk = _shard_key(src.get("project"), src.get("aosp_version"))
                    total_chunks_src = sum(
                        shard_actual_sources.get(f"{base_sk}__p{pi}", {}).get(sid, 0)
                        for pi in range(1, n_parts_chk + 1)
                    )
                    if total_chunks_src <= 0:
                        missing_prefixes.append(f"skill_{sid}_")
                    else:
                        empty_part_keys = {
                            f"{base_sk}__p{pi}"
                            for pi in range(1, n_parts_chk + 1)
                            if shard_actual_sources.get(f"{base_sk}__p{pi}", {}).get(sid, 0) <= 0
                        }
                        if empty_part_keys:
                            pfx_s = f"skill_{sid}_"
                            evicted_p = 0
                            for hk in [
                                k for k, v in previous_hashes.items()
                                if k.startswith(pfx_s) and isinstance(v, dict) and str(v.get("k") or "") in empty_part_keys
                            ]:
                                previous_hashes.pop(hk, None)
                                evicted_p += 1
                            if evicted_p:
                                _log.warning(
                                    "[Telua Sync] EVICT_HASHES source=%s empty_parts=%s evicted=%d",
                                    sid, sorted(empty_part_keys), evicted_p,
                                )
                else:
                    sk = _shard_key(src.get("project"), src.get("aosp_version"))
                    if shard_actual_sources.get(sk, {}).get(sid, 0) <= 0:
                        missing_prefixes.append(f"skill_{sid}_")
            if missing_prefixes:
                pfx_t = tuple(missing_prefixes)
                evicted_all = 0
                for k in [hk for hk in previous_hashes if hk.startswith(pfx_t)]:
                    previous_hashes.pop(k, None)
                    evicted_all += 1
                if evicted_all:
                    _log.warning(
                        "[Telua Sync] EVICT_HASHES prefixes=%s evicted=%d (0 chunks on disk)",
                        missing_prefixes, evicted_all,
                    )
        except Exception as _exc:
            _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)

    current_hashes = dict(previous_hashes)                    # guarded by hash_lock across shard writers
    hash_lock = threading.Lock()
    last_hash_save = [time.time()]
    _last_prog_sig = [(-1, -1, 0)]  # (files_processed, chunks_written, stall_streak)

    _prog_set(
        phase="indexing",
        backend=db_backend,
        embedding_model=embed_model_now,
        sources_total=len(sources),
        reader_threads=n_readers,
        embed_workers=n_embed_workers,
        writer_threads=len(shard_specs),
        batch_size=batch_size,
        ram_avail_gb=avail_ram_gb,
        ram_total_gb=total_ram_gb,
        ram_limit_gb=ram_limit_gb,
        ram_effective_gb=round(eff_ram_gb, 1),
        shards=sorted(shard_specs.keys()),
    )
    cap_str = f"{ram_limit_gb}GB" if ram_limit_gb > 0 else "Unlimited"
    _sync_ram_log(
        "START",
        f"model={embed_model_now} sources={len(sources)} shards={len(shard_specs)} "
        f"threads={n_readers}R/{n_embed_workers}E/{len(shard_specs)}W batch={batch_size} "
        f"cap={cap_str} eff={eff_ram_gb:.1f}GB incremental={incremental}",
    )
    _prog_event(
        f"🚀 Sync started: {', '.join(str(s.get('name') or s.get('id') or '') for s in sources[:4])}"
        + (f" (+{len(sources) - 4} more)" if len(sources) > 4 else "")
        + f" · {embed_model_now} · {len(shard_specs)} shard(s)",
        stage="Scanning & Indexing…",
    )

    file_q: "queue.Queue" = queue.Queue(maxsize=50000)
    abort = threading.Event()
    SENTINEL = None

    def stopped() -> bool:
        return abort.is_set() or _SYNC_CANCEL.is_set()

    def put(q, item) -> bool:
        while True:
            try:
                q.put(item, timeout=0.5)
                return True
            except queue.Full:
                if stopped():
                    return False

    def checkpoint_hashes(force: bool = False, log_progress: bool = True) -> None:
        with hash_lock:
            now = time.time()
            if force or (now - last_hash_save[0] > _HASH_CHECKPOINT_S):
                _save_skill_hashes(current_hashes, backend=db_backend, base_dir=chroma_base)
                last_hash_save[0] = now
                _prog_event(f"💾 Checkpointed {len(current_hashes):,} file hashes to disk")
                if log_progress:
                    with _SYNC_STATE_LOCK:
                        fp_n = _SYNC_PROGRESS.get("files_processed", 0)
                        fd_n = _SYNC_PROGRESS.get("files_discovered", 0)
                        fi_n = _SYNC_PROGRESS.get("files_indexed", 0)
                        fs_n = _SYNC_PROGRESS.get("files_skipped", 0)
                        cw_n = _SYNC_PROGRESS.get("chunks_written", 0)
                        bw_n = _SYNC_PROGRESS.get("batches_written", 0)
                        cur_src_n = _SYNC_PROGRESS.get("current_source", "")
                    _sync_ram_log(
                        "PROGRESS",
                        f"files={fp_n}/{fd_n} indexed={fi_n} skipped={fs_n} chunks={cw_n} batches={bw_n} src={cur_src_n!r}",
                    )
                    prev_fp, prev_cw, streak = _last_prog_sig[0]
                    if fp_n == prev_fp and cw_n == prev_cw:
                        streak += 1
                        if streak >= 2:
                            _log.warning(
                                "[Telua Sync] STALL_WARNING no progress for %d checkpoints (files=%d/%d chunks=%d src=%r)",
                                streak, fp_n, fd_n, cw_n, cur_src_n,
                            )
                    else:
                        streak = 0
                    _last_prog_sig[0] = (fp_n, cw_n, streak)

    # ---------------- walker ----------------
    try:
        from ..mcp_sync_snapshot import (
            can_use_source_snapshot as _can_use_source_snapshot,
            compute_subfolder_snapshots as _compute_subfolder_snapshots,
            get_git_repo_fingerprint as _get_git_repo_fingerprint,
        )
    except ImportError:
        from mcp_sync_snapshot import (
            can_use_source_snapshot as _can_use_source_snapshot,
            compute_subfolder_snapshots as _compute_subfolder_snapshots,
            get_git_repo_fingerprint as _get_git_repo_fingerprint,
        )

    prev_snapshots: Dict[str, dict] = get_source_snapshots()
    prev_sync_statuses = get_source_sync_statuses()
    new_snapshots: Dict[str, dict] = {}
    cur_exts_sig = hashlib.md5(",".join(sorted(SKILL_VALID_EXTS)).encode("utf-8")).hexdigest()[:12]

    def _source_has_retry_or_missing_hashes(sid_chk: str) -> Tuple[bool, bool]:
        pfx = f"skill_{sid_chk}_"
        has_any = False
        has_retry = False
        for hk, hv in previous_hashes.items():
            if hk.startswith(pfx):
                has_any = True
                if isinstance(hv, dict) and not hv.get("h"):
                    has_retry = True
                    break
        return has_any, has_retry

    source_size_acc: Dict[str, dict] = {}
    seen_by_source: Dict[str, set] = {}   # only sources whose scan was complete
    src_track_lock = threading.Lock()
    src_pending: Dict[str, int] = {}
    src_scan_done: Dict[str, bool] = {}
    src_marked_active: set = set()
    src_marked_done: set = set()
    src_written_shards: Dict[str, set] = {}
    src_synced_at: Dict[str, str] = {}
    # Per-part (__p1..__pN) tracking for parallel BM25s warmup as soon as each shard part finishes
    part_pending: Dict[str, int] = {}
    part_enqueue_done: Dict[str, bool] = {}
    part_had_writes: set = set()
    part_warmed: set = set()
    with _SYNC_STATE_LOCK:
        _ACTIVE_SYNCING_SOURCES.clear()
        if target_id_set:
            _ACTIVE_SYNCING_SOURCES.update(target_id_set)

    def _mark_source_active(sid: str) -> None:
        if not sid:
            return
        newly = False
        with src_track_lock:
            if sid not in src_marked_active and sid not in src_marked_done:
                src_marked_active.add(sid)
                newly = True
        if newly:
            set_source_sync_status(sid, SOURCE_SYNC_IS_SYNC)

    def _maybe_finish_source(sid: str) -> None:
        if not sid:
            return
        finished = False
        written_sh: List[str] = []
        with src_track_lock:
            if (
                sid not in src_marked_done
                and src_scan_done.get(sid)
                and src_pending.get(sid, 0) <= 0
            ):
                src_marked_done.add(sid)
                finished = True
                written_sh = sorted(src_written_shards.get(sid) or ())
        if finished:
            if not stopped():
                set_source_sync_status(sid, SOURCE_SYNC_READY)
                if written_sh or not incremental or not get_source_last_synced_map().get(sid):
                    ts_done = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    src_synced_at[sid] = ts_done
                    set_source_last_synced({sid: ts_done})
                if sid in new_snapshots:
                    try:
                        snaps_cur = get_source_snapshots()
                        snaps_cur[sid] = new_snapshots[sid]
                        save_source_snapshots(snaps_cur)
                    except Exception as _exc:
                        _log.debug("_maybe_finish_source ignored error: %s", _exc, exc_info=True)
                if written_sh:
                    try:
                        checkpoint_hashes(force=True)
                    except Exception as _exc:
                        _log.debug("_maybe_finish_source ignored error: %s", _exc, exc_info=True)
                _prog_event(f"✅ Source READY: {sid}")
                # Build BM25s immediately for this source's shards instead of waiting for remaining large sources
                if written_sh:
                    trigger_bm25s_sync(
                        vdb,
                        collection_name=collection_name,
                        shard_keys=written_sh,
                        async_mode=True,
                        label=f"{sid} ({len(written_sh)} shard(s))",
                    )
            else:
                with _SYNC_STATE_LOCK:
                    _ACTIVE_SYNCING_SOURCES.discard(sid)

    def _maybe_warm_finished_part(part_s_key: str) -> None:
        if not part_s_key:
            return
        should_warm = False
        with src_track_lock:
            if (
                part_s_key not in part_warmed
                and part_enqueue_done.get(part_s_key)
                and part_pending.get(part_s_key, 0) <= 0
                and part_s_key in part_had_writes
            ):
                part_warmed.add(part_s_key)
                should_warm = True
                # Avoid redundant duplicate warmup when the whole parent source later finishes
                for wset in src_written_shards.values():
                    wset.discard(part_s_key)
        if should_warm and not stopped():
            done_cnt = len(part_warmed)
            _log.info("[Telua Sync] PART_DONE part=%s done_parts=%d", part_s_key, done_cnt)
            _prog_event(f"✅ Part DONE: [{part_s_key}] ({done_cnt} part(s) ready for query)")
            trigger_bm25s_sync(
                vdb,
                collection_name=collection_name,
                shard_keys=[part_s_key],
                async_mode=True,
                label=f"[{part_s_key}]",
            )

    def _mark_source_file_done(sid: str, part_s_key: str = "") -> None:
        if sid:
            with src_track_lock:
                src_pending[sid] = max(0, src_pending.get(sid, 0) - 1)
                if part_s_key:
                    part_pending[part_s_key] = max(0, part_pending.get(part_s_key, 0) - 1)
            if part_s_key:
                _maybe_warm_finished_part(part_s_key)
            _maybe_finish_source(sid)

    def walker():
        try:
            if ai_md_src is not None and not stopped():
                ai_sid = str(ai_md_src.get("id") or "")
                try:
                    st = ai_md_path.stat()
                    if ai_sid:
                        with src_track_lock:
                            src_pending[ai_sid] = src_pending.get(ai_sid, 0) + 1
                    if put(file_q, (ai_md_src, str(ai_md_path), "AI.md", ".md", st.st_size, st.st_mtime)):
                        _prog_inc(files_discovered=1, bytes_discovered=st.st_size)
                    elif ai_sid:
                        with src_track_lock:
                            src_pending[ai_sid] = max(0, src_pending.get(ai_sid, 0) - 1)
                except OSError as _exc:
                    _log.debug("walker ignored error: %s", _exc, exc_info=True)
                if ai_sid:
                    with src_track_lock:
                        src_scan_done[ai_sid] = True
                    _maybe_finish_source(ai_sid)
            for src in sources:
                if stopped():
                    break
                sid = str(src.get("id") or "")
                _prog_set(current_source=src.get("name") or sid)

                has_any_h, has_retry_h = _source_has_retry_or_missing_hashes(sid) if sid else (False, False)
                is_ready_prev = bool(sid and prev_sync_statuses.get(sid) == SOURCE_SYNC_READY and has_any_h)
                prev_snap = prev_snapshots.get(sid) if (incremental and sid) else None
                cur_parts = source_part_counts.get(sid, 1)
                allow_snap = bool(
                    incremental
                    and sid
                    and _can_use_source_snapshot(
                        prev_snap,
                        cur_model=embed_model_now,
                        cur_parts=cur_parts,
                        cur_chunker_v=CHUNKER_VERSION,
                        has_retry_entries=has_retry_h,
                        source_is_ready=is_ready_prev,
                        cur_exts_sig=cur_exts_sig,
                    )
                )

                _log.info(
                    "[Telua Sync] SOURCE_ENTER sid=%s parts=%d incremental=%s allow_snap=%s prev_status=%s has_hashes=%s has_retry=%s",
                    sid, cur_parts, incremental, allow_snap, prev_sync_statuses.get(sid, ""), has_any_h, has_retry_h,
                )

                # Layer 1: Git Fast-Path (~50 ms) — skip whole clean repo if HEAD is unchanged
                git_fp = _get_git_repo_fingerprint(src["dir"]) if (incremental and sid) else None
                if (
                    allow_snap
                    and git_fp
                    and git_fp.get("clean")
                    and prev_snap.get("git_head")
                    and prev_snap.get("git_head") == git_fp.get("head")
                ):
                    prev_sz = cached_sizes_pre.get(sid) or {}
                    pf = int(prev_sz.get("files") or 0)
                    pb = int(prev_sz.get("bytes") or 0)
                    if pf or pb:
                        source_size_acc[sid] = {"bytes": pb, "files": pf}
                        _prog_inc(
                            files_discovered=pf,
                            files_processed=pf,
                            files_skipped=pf,
                            bytes_discovered=pb,
                            bytes_processed=pb,
                        )
                    new_snapshots[sid] = dict(prev_snap)
                    with src_track_lock:
                        src_scan_done[sid] = True
                        src_marked_done.add(sid)
                    _prog_event(f"⚡ Skipped unchanged Git source: {sid} ({git_fp['head'][:8]})")
                    continue

                # Layer 2: Per-subfolder (mtime, size) snapshot — skip unchanged subfolders
                dir_hashes, files_by_dir, s_bytes, s_files, scan_errors = _compute_subfolder_snapshots(
                    src["dir"], SKILL_VALID_EXTS, SKILL_IGNORE_DIRS, should_stop=stopped
                )
                prev_dirs = (prev_snap.get("dirs") or {}) if (allow_snap and isinstance(prev_snap, dict)) else {}
                seen_ids: set = set()
                skipped_dirs = 0
                skipped_files_fast = 0
                to_enqueue: List[Tuple[str, str, str, int, float]] = []
                for rel_dir, d_files in files_by_dir.items():
                    if stopped():
                        return
                    for _full, rel, _ext, _sz, _mt in d_files:
                        seen_ids.add(_skill_doc_id(sid, rel))
                    if allow_snap and prev_dirs.get(rel_dir) == dir_hashes.get(rel_dir):
                        d_cnt = len(d_files)
                        d_bytes = sum(f[3] for f in d_files)
                        _prog_inc(
                            files_discovered=d_cnt,
                            files_processed=d_cnt,
                            files_skipped=d_cnt,
                            bytes_discovered=d_bytes,
                            bytes_processed=d_bytes,
                        )
                        skipped_dirs += 1
                        skipped_files_fast += d_cnt
                        continue
                    to_enqueue.extend(d_files)

                # For auto-split sources (e.g. 300 MB -> 10 shards __p1..__p10), enqueue files
                # part-by-part (__p1 first, then __p2, ...) so each shard finishes quickly and
                # remains immediately queryable with zero lock contention on the other parts.
                if cur_parts > 1 and len(to_enqueue) > 1:
                    to_enqueue.sort(key=lambda f: _shard_part_for_path(f[1], cur_parts))
                    _prog_event(
                        f"🧩 {sid}: syncing {len(to_enqueue):,} file(s) part-by-part across {cur_parts} shards "
                        f"(__p1..__p{cur_parts})"
                    )
                _log.info(
                    "[Telua Sync] SOURCE_PLAN sid=%s total=%d skipped_dirs=%d skipped_files=%d to_enqueue=%d parts=%d",
                    sid, s_files, skipped_dirs, skipped_files_fast, len(to_enqueue), cur_parts,
                )

                prev_part_key = ""
                enqueued_doc_ids: set = set()
                dup_logged = 0
                for full, rel, ext, size, mtime in to_enqueue:
                    if sid:
                        _did_chk = _skill_doc_id(sid, rel)
                        if _did_chk in enqueued_doc_ids:
                            dup_logged += 1
                            if dup_logged <= 5:
                                _log.warning("[Telua Sync] LOOP_WARNING duplicate enqueue sid=%s rel=%s", sid, rel)
                            continue
                        enqueued_doc_ids.add(_did_chk)
                    cur_part_key = ""
                    if cur_parts > 1:
                        p_idx_w = _shard_part_for_path(rel, cur_parts)
                        cur_part_key = _shard_key(src.get("project"), src.get("aosp_version"), part=p_idx_w)
                        if cur_part_key != prev_part_key:
                            if prev_part_key:
                                with src_track_lock:
                                    part_enqueue_done[prev_part_key] = True
                                _maybe_warm_finished_part(prev_part_key)
                            _log.info("[Telua Sync] PART_ENQUEUE sid=%s part=%s/%d", sid, cur_part_key, cur_parts)
                            prev_part_key = cur_part_key
                    if sid:
                        with src_track_lock:
                            src_pending[sid] = src_pending.get(sid, 0) + 1
                            if cur_part_key:
                                part_pending[cur_part_key] = part_pending.get(cur_part_key, 0) + 1
                    if not put(file_q, (src, full, rel, ext, size, mtime)):
                        if sid:
                            with src_track_lock:
                                src_pending[sid] = max(0, src_pending.get(sid, 0) - 1)
                                if cur_part_key:
                                    part_pending[cur_part_key] = max(0, part_pending.get(cur_part_key, 0) - 1)
                        return
                    _prog_inc(files_discovered=1, bytes_discovered=size)
                if prev_part_key:
                    with src_track_lock:
                        part_enqueue_done[prev_part_key] = True
                    _maybe_warm_finished_part(prev_part_key)

                if skipped_dirs > 0:
                    _prog_event(f"⚡ {sid}: skipped {skipped_dirs} unchanged subfolder(s) ({skipped_files_fast:,} files)")

                if sid:
                    source_size_acc[sid] = {"bytes": s_bytes, "files": s_files}
                    if not scan_errors and not stopped():
                        new_snapshots[sid] = {
                            "model": embed_model_now,
                            "parts": cur_parts,
                            "cv": CHUNKER_VERSION,
                            "exts_sig": cur_exts_sig,
                            "git_head": (git_fp["head"] if (git_fp and git_fp.get("clean")) else ""),
                            "dirs": dir_hashes,
                        }
                    with src_track_lock:
                        src_scan_done[sid] = True
                    _maybe_finish_source(sid)
                # An empty or partly unreadable scan (e.g. unmounted tree) must never trigger deletes
                if sid and s_files and not scan_errors and not stopped():
                    seen_by_source[sid] = seen_ids
        except Exception as e:
            _prog_error(f"scan: {e}")
        finally:
            _prog_set(scan_done=True)
            for _ in range(n_readers):
                put(file_q, SENTINEL)

    # ---------------- readers ----------------
    def build_records(src, rel, ext, size, content):
        s_id = src["id"]
        doc_id = _skill_doc_id(s_id, rel)
        title, summary = _parse_skill_metadata_text(rel.rsplit("/", 1)[-1], content[:1500])
        s = _make_skill_entry(src, rel, ext, size, title, summary)
        is_priv = s["is_private"]
        proj = str(s.get("project") or "aosp_aaos").strip().lower()
        aosp_ver = str(s.get("aosp_version") or "").strip().lower()
        api_lvl = s.get("api_level") or 0
        abs_file_path = ""
        try:
            src_base = src.get("dir")
            if src_base:
                abs_file_path = (Path(src_base) / rel).resolve().as_posix()
        except Exception:
            abs_file_path = ""
        metadata = {
            "source_id": s_id,
            "source_name": s["source_name"],
            "project": proj,
            "aosp_version": aosp_ver,
            "api_level": api_lvl,
            "branch": s.get("branch") or "",
            "category": s["category"],
            "name": s["name"],
            "title": s["title"],
            "rel_path": rel,
            "scoped_path": s["scoped_path"],
            "abs_path": abs_file_path,
            "source": f"{s_id}/{rel}",
            "ext": ext,
            "type": "agent_skill",
            "visibility": "private" if is_priv else "public",
            "is_private": is_priv,
            "indexed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if ext in SKILL_CODE_EXTS:
            # AST / Structure-Aware Semantic Chunking for source code
            chunks = CodeStructureEngine.chunk_code_for_vector_db(content, rel, metadata, max_chunk_chars=4000)
            return [(ch["id"], ch["document"], ch["metadata"]) for ch in chunks]
        if ext in SKILL_CONFIG_EXTS:
            # Structure-aware chunking for AOSP build/config files (.bp, .xml, .rc, .mk, .te, .config, .json)
            chunks = CodeStructureEngine.chunk_config_for_vector_db(content, rel, metadata, max_chunk_chars=3500)
            return [(ch["id"], ch["document"], ch["metadata"]) for ch in chunks]
        # Section-chunk AI.md by '## ' headings so search_knowledge pulls only the relevant CLI section (~200-400 tokens)
        if s_id == "telua_cli_ref" and "\n## " in content:
            raw_sections = re.split(r"(?m)^(?=## )", content)
            out_recs = []
            for idx, sec in enumerate(raw_sections):
                sec = sec.strip()
                if not sec:
                    continue
                sec_title = sec.splitlines()[0].lstrip("#").strip()
                sec_meta = dict(metadata)
                sec_meta["title"] = sec_title or s["title"]
                sec_meta["category"] = "telua_cli"
                sec_doc = (
                    f"PROJECT: {proj} | AOSP_VERSION: generic | SOURCE: Telua CLI Reference (AI.md)\n"
                    f"SECTION: {sec_title}\n\n"
                    f"{sec[:4000]}"
                )
                out_recs.append((f"{doc_id}_sec_{idx}", sec_doc, sec_meta))
            if out_recs:
                return out_recs
        full_doc = (
            f"PROJECT: {proj} | AOSP_VERSION: {aosp_ver or 'generic'} | API_LEVEL: {api_lvl or 'N/A'}\n"
            f"SOURCE: {s['source_name']} ({s_id})\n"
            f"CATEGORY: {s['category']}\n"
            f"TITLE: {s['title']}\n"
            f"FILE: {s['name']} (Path: {s['scoped_path']})\n"
            f"SUMMARY: {s['summary']}\n\n"
            f"{content}"
        )
        return [(doc_id, full_doc[:15000], metadata)]

    def reader():
        try:
            while True:
                try:
                    item = file_q.get(timeout=0.5)
                except queue.Empty:
                    if stopped():
                        return
                    continue
                if item is SENTINEL or stopped():
                    return
                src, full, rel, ext, size, mtime = item
                s_id = str(src.get("id") or "")
                _mark_source_active(s_id)
                doc_id = _skill_doc_id(src["id"], rel)
                n_parts_src = source_part_counts.get(s_id, 1)
                part_idx = _shard_part_for_path(rel, n_parts_src)
                s_key = _shard_key(src.get("project"), src.get("aosp_version"), part=part_idx)
                part_sk_track = s_key if part_idx > 0 else ""
                target_q = shard_queues[s_key]
                try:
                    if size > max_file_bytes:
                        _prog_inc(files_processed=1, files_too_large=1, bytes_processed=size)
                        _mark_source_file_done(s_id, part_sk_track)
                        continue
                    prev = previous_hashes.get(doc_id) if incremental else None
                    mtime_r = round(mtime, 3)
                    need_cv = CHUNKER_VERSION if ext in SKILL_CODE_EXTS else 0
                    # Fast path: unchanged size + mtime + shard key + chunker version -> skip without reading the file
                    if (isinstance(prev, dict)
                            and prev.get("s") == size
                            and prev.get("m") == mtime_r
                            and prev.get("k") == s_key
                            and (not need_cv or prev.get("cv") == need_cv)):
                        _prog_inc(files_processed=1, files_skipped=1, bytes_processed=size)
                        _mark_source_file_done(s_id, part_sk_track)
                        continue
                    with open(full, "r", encoding="utf-8", errors="replace") as fh:
                        content = fh.read()
                    if not content.strip():
                        _prog_inc(files_processed=1, files_skipped=1, bytes_processed=size)
                        _mark_source_file_done(s_id, part_sk_track)
                        continue
                    file_hash = hashlib.md5(content.encode("utf-8")).hexdigest()
                    prev_h = prev.get("h") if isinstance(prev, dict) else prev
                    prev_k = prev.get("k") if isinstance(prev, dict) else None
                    prev_cv = prev.get("cv") if isinstance(prev, dict) else 0
                    prev_ids = list(prev.get("ids") or []) if isinstance(prev, dict) else []
                    if incremental and prev_h == file_hash and prev_k == s_key and (not need_cv or prev_cv == need_cv):
                        # Content, shard & chunker version unchanged (only touched) -> refresh mtime entry only
                        hash_entry = {"h": file_hash, "m": mtime_r, "s": size, "k": s_key, "ids": prev_ids}
                        if need_cv:
                            hash_entry["cv"] = need_cv
                        put(target_q, ("hash", doc_id, hash_entry, None, None, None, s_id))
                        _prog_inc(files_processed=1, files_skipped=1, bytes_processed=size)
                        continue
                    records = build_records(src, rel, ext, size, content)
                    new_ids = [r[0] for r in records]
                    new_id_set = set(new_ids)
                    hash_entry = {"h": file_hash, "m": mtime_r, "s": size, "k": s_key, "ids": new_ids}
                    if need_cv:
                        hash_entry["cv"] = need_cv
                    # Identify stale chunk IDs (e.g. deleted/renamed/shifted methods or moved shard)
                    stale_same = [oid for oid in prev_ids if oid not in new_id_set] if prev_k == s_key else []
                    stale_other = (prev_k, prev_ids) if (prev_k and prev_k != s_key and prev_ids) else None
                    rel_dir_lbl = rel.rsplit("/", 1)[0] if "/" in rel else "."
                    part_tag = f" · part {part_idx}/{n_parts_src}" if n_parts_src > 1 else ""
                    _prog_set(
                        current_source=f"{src.get('name') or src['id']} [{s_key}{part_tag}]",
                        current_file=f"📁 {rel_dir_lbl} — {rel.rsplit('/', 1)[-1]}",
                    )
                    put(target_q, ("docs", doc_id, hash_entry, records, stale_same, stale_other, s_id))
                    _prog_inc(files_processed=1, bytes_processed=size)
                except Exception as e:
                    _prog_inc(files_processed=1, files_failed=1, bytes_processed=size)
                    _prog_error(f"{src['id']}/{rel}: {e}")
                    _mark_source_file_done(s_id, part_sk_track)
        finally:
            for q in shard_queues.values():
                put(q, SENTINEL)

    # ---------------- writers (1 dedicated writer thread per VectorDB shard) ----------------
    try:
        from ..db import parse_shard_key as _parse_shard_key, parse_shard_part as _parse_shard_part
    except ImportError:
        from db import parse_shard_key as _parse_shard_key, parse_shard_part as _parse_shard_part

    try:
        from ..db.chroma.store import wait_for_active_queries as _wait_for_active_queries
    except ImportError:
        try:
            from db.chroma.store import wait_for_active_queries as _wait_for_active_queries
        except ImportError:
            def _wait_for_active_queries(timeout_s: float = 5.0, should_stop=None) -> bool:
                return True

    from concurrent.futures import ThreadPoolExecutor as _SyncEmbedPool
    try:
        from ..sync_embed_window import EmbedGroup, InFlightWindow
    except ImportError:
        from sync_embed_window import EmbedGroup, InFlightWindow

    # ONE shared embed pool across ALL shards (prevents N_shards x 16 = 80 ONNX sessions -> OOM kill!)
    can_parallel_embed = n_embed_workers > 1 and callable(getattr(vdb, "_compute_embeddings_off_lock", None))
    shared_embed_pool = _SyncEmbedPool(max_workers=n_embed_workers, thread_name_prefix="SyncEmbed") if can_parallel_embed else None

    def make_writer(s_key: str):
        s_proj, s_ver, s_part = shard_specs[s_key]
        doc_q = shard_queues[s_key]
        flush_trigger = batch_size * n_embed_workers if can_parallel_embed else batch_size

        def writer():
            ids: list = []
            docs: list = []
            metas: list = []
            seen: set = set()          # per-batch: VectorDB rejects duplicate ids in one upsert
            stale_ids: list = []       # old chunk IDs in this shard to delete
            stale_other_map: Dict[str, list] = {}  # old_shard_key -> [ids] if source changed shard
            pending: list = []         # (doc_id, hash_entry, is_indexed_file)
            embed_pool = shared_embed_pool

            def commit(group):
                ids, metas, pending = group.ids, group.metas, group.pending
                stale_ids, stale_other_map = group.stale_ids, group.stale_other
                ok = True
                shard_recovered: set = set()
                if stale_ids or stale_other_map or ids:
                    # Reader-priority: pause cleanly between batches while any VectorDB query() is active
                    _wait_for_active_queries(timeout_s=5.0, should_stop=stopped)
                    if stopped():
                        group.cancel()
                        return
                if ids:
                    try:
                        last_meta = metas[-1] if metas else {}
                        active_src_lbl = str(last_meta.get("source_name") or last_meta.get("source_id") or s_key).strip()
                        active_file_lbl = str(last_meta.get("rel_path") or last_meta.get("file") or "").strip()
                        _w_part = _parse_shard_part(s_key)
                        _w_total_p = source_part_counts.get(str((metas[0] or {}).get("source_id") or ""), 1) if metas else 1
                        _w_ptag = f" · part {_w_part}/{_w_total_p}" if (_w_part > 0 and _w_total_p > 1) else ""
                        _w_dir = active_file_lbl.rsplit("/", 1)[0] if "/" in active_file_lbl else ""
                        _w_fname = active_file_lbl.rsplit("/", 1)[-1] if active_file_lbl else ""
                        _prog_set(
                            current_source=f"{active_src_lbl} [{s_key}{_w_ptag}]",
                            current_file=(f"📁 {_w_dir} — {_w_fname}" if _w_dir else (f"[{s_key}] {active_file_lbl}" if active_file_lbl else f"[{s_key}] ({len(ids)} chunks)")),
                        )
                        def _commit_one_batch(b_ids, b_docs, b_metas, b_embs):
                            nonlocal ok
                            if stopped():
                                ok = False
                                return False
                            _wait_for_active_queries(timeout_s=5.0, should_stop=stopped)
                            if stopped():
                                ok = False
                                return False
                            bm = b_metas[-1] if b_metas else {}
                            b_file = str(bm.get("rel_path") or bm.get("file") or "").strip()
                            if b_file:
                                _prog_set(current_file=f"[{s_key}] {b_file}", active_stage=f"Committing +{len(b_ids)} chunks to {s_key}")
                            up_kwargs: Dict[str, Any] = {
                                "ids": b_ids,
                                "documents": b_docs,
                                "metadatas": b_metas,
                                "project": s_proj,
                                "aosp_version": s_ver,
                                "collection_name": collection_name,
                            }
                            if b_embs is not None:
                                up_kwargs["embeddings"] = b_embs
                            if s_part > 0:
                                up_kwargs["shard_part"] = s_part
                            vdb.upsert(**up_kwargs)
                            consume_rec = getattr(vdb, "consume_recovered_shards", None)
                            recovered = consume_rec() if callable(consume_rec) else set()
                            if recovered:
                                shard_recovered.update(recovered)
                                _prog_event(
                                    f"🩹 Quarantined corrupted ChromaDB shard(s): {', '.join(sorted(recovered))} "
                                    "(recreated cleanly; cleared shard hashes so next sync backfills all sources)"
                                )
                                with hash_lock:
                                    stale_hash_keys = [
                                        k for k, v in current_hashes.items()
                                        if isinstance(v, dict)
                                        and (v.get("shard") in recovered or v.get("shard_key") in recovered)
                                    ]
                                    for k in stale_hash_keys:
                                        current_hashes.pop(k, None)
                            _prog_inc(chunks_written=len(b_ids), batches_written=1)
                            b_num = _SYNC_PROGRESS.get("batches_written", 0)
                            if b_num <= 5 or (b_num % 4 == 0):
                                _prog_event(f"✓ Batch #{b_num} (+{len(b_ids)} chunks) → [{s_key}] {b_file or ''}")
                            return True

                        # Commit each batch as soon as its embedding is ready (poll with stopped() so Cancel is instant)
                        for b_ids, b_docs, b_metas, b_embs in group.batches(should_stop=stopped):
                            if not _commit_one_batch(b_ids, b_docs, b_metas, b_embs):
                                break
                    except Exception as e:
                        ok = False
                        _prog_error(f"upsert[{s_key}]: {e}")
                # Delete stale chunks only after the new ones are safely written
                if ok and stale_ids:
                    try:
                        del_kw = {"project": s_proj, "aosp_version": s_ver, "collection_name": collection_name}
                        if s_part > 0:
                            del_kw["shard_part"] = s_part
                        vdb.delete_ids(stale_ids, **del_kw)
                    except Exception as e:
                        ok = False
                        _prog_error(f"delete_stale[{s_key}]: {e}")
                if ok and stale_other_map:
                    for old_sk, oids in stale_other_map.items():
                        try:
                            op, ov = _parse_shard_key(old_sk)
                            o_part = _parse_shard_part(old_sk)
                            del_kw = {"project": op, "aosp_version": ov, "collection_name": collection_name}
                            if o_part > 0:
                                del_kw["shard_part"] = o_part
                            vdb.delete_ids(oids, **del_kw)
                        except Exception as e:
                            ok = False
                            _prog_error(f"delete_moved[{old_sk}]: {e}")
                n_files = sum(1 for p in pending if p[2])
                with hash_lock:
                    for did, he, is_file, _psid in pending:
                        if ok and s_key not in shard_recovered:
                            current_hashes[did] = he
                        elif is_file:
                            current_hashes[did] = _retry_hash_entry(current_hashes.get(did), he)
                if ok and (n_files or stale_other_map):
                    with src_track_lock:
                        if s_part > 0 and n_files:
                            part_had_writes.add(s_key)
                        for _did, _he, is_f, psid in pending:
                            if is_f and psid:
                                src_written_shards.setdefault(psid, set()).add(s_key)
                                for old_sk in stale_other_map:
                                    src_written_shards.setdefault(psid, set()).add(old_sk)
                part_sk_w = s_key if s_part > 0 else ""
                for _did, _he, _is_file, psid in pending:
                    _mark_source_file_done(psid, part_sk_w)
                if ok:
                    if n_files:
                        _prog_inc(files_indexed=n_files)
                elif n_files:
                    _prog_inc(files_failed=n_files)
                group.cancel()  # no-op unless the batch loop stopped early
                checkpoint_hashes(force=False)

            window = InFlightWindow(commit, max_groups=2)

            def flush():
                nonlocal ids, docs, metas, seen, stale_ids, stale_other_map, pending
                group = EmbedGroup(ids, docs, metas, batch_size, stale_ids, stale_other_map, pending)
                ids, docs, metas, seen, stale_ids, stale_other_map, pending = [], [], [], set(), [], {}, []
                if embed_pool is not None and group.ids and not stopped():
                    try:
                        get_col = getattr(vdb, "_get_collection", None)
                        col_handle = (
                            (get_col(s_proj, s_ver, collection_name, shard_part=s_part) if s_part > 0 else get_col(s_proj, s_ver, collection_name))
                            if callable(get_col)
                            else None
                        )
                        group.submit(embed_pool, vdb._compute_embeddings_off_lock, col_handle)
                        _prog_set(active_stage=f"Parallel Embedding ({len(group.ids)} chunks · {n_embed_workers} workers)")
                        _prog_event(f"⚡ Dispatched {len(group.ids)} chunks ({len(group.sub_batches)} batches) [{s_key}]")
                    except Exception as e:
                        _prog_error(f"embed dispatch[{s_key}]: {e}")
                window.push(group)

            sentinels = 0
            try:
                while sentinels < n_readers:
                    if stopped():
                        break
                    try:
                        item = doc_q.get(timeout=0.5)
                    except queue.Empty:
                        if stopped():
                            break
                        window.drain()  # readers are idle: commit what is already embedding
                        continue
                    if item is SENTINEL:
                        sentinels += 1
                        continue
                    kind, did, he, records, s_same, s_other, item_sid = item
                    if kind == "docs":
                        if s_same:
                            stale_ids.extend(s_same)
                        if s_other:
                            old_sk, oids = s_other
                            stale_other_map.setdefault(old_sk, []).extend(oids)
                        for rid, doc, meta in records:
                            if rid in seen:
                                continue
                            seen.add(rid)
                            ids.append(rid)
                            docs.append(doc)
                            metas.append(meta)
                        pending.append((did, he, True, item_sid))
                    else:
                        pending.append((did, he, False, item_sid))
                    if len(ids) >= flush_trigger or len(pending) >= 2000:
                        flush()
                        # Cooperative GIL/IO yield between batches so 100GB+ syncs never starve
                        # Flask HTTP handlers, Visual Code BM25s, or AI Agent SSE streaming.
                        if not _SYNC_CANCEL.is_set():
                            time.sleep(0.02)
                if not stopped():
                    flush()
                    window.drain()
            except Exception as e:
                _prog_error(f"writer[{s_key}]: {e}")
                abort.set()
            finally:
                window.cancel()  # empty after a normal drain

        return writer

    threads = [threading.Thread(target=walker, name="ChromaSyncWalker", daemon=True)]
    threads += [threading.Thread(target=reader, name=f"ChromaSyncReader-{i}", daemon=True) for i in range(n_readers)]
    threads += [
        threading.Thread(target=make_writer(sk), name=f"ChromaSyncWriter-{sk}", daemon=True)
        for sk in shard_specs
    ]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        with _SYNC_STATE_LOCK:
            _ACTIVE_SYNCING_SOURCES.clear()
        if shared_embed_pool is not None:
            if stopped():
                # Cancel all queued ONNX futures immediately instead of waiting for the entire backlog
                shared_embed_pool.shutdown(wait=False, cancel_futures=True)
            else:
                shared_embed_pool.shutdown(wait=True)
        try:
            from ..db.embeddings import set_sync_cancel_flag
            set_sync_cancel_flag(False)
        except Exception as _exc:
            _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
        # Release all pooled sync ONNX sessions and return freed glibc heap arenas to Linux OS
        freed_s = 0
        try:
            from ..db.embeddings import release_sync_bge_sessions
            freed_s = release_sync_bge_sessions()
            if freed_s > 0:
                _prog_event(f"🧹 Released {freed_s} ONNX session(s) & trimmed RAM")
        except Exception:
            import gc
            gc.collect()
        p_end = get_sync_progress()
        _sync_ram_log(
            "DONE",
            f"cancelled={_SYNC_CANCEL.is_set()} indexed={p_end.get('files_indexed', 0)} "
            f"chunks={p_end.get('chunks_written', 0)} elapsed={p_end.get('elapsed_s', 0)}s freed_onnx={freed_s}",
        )

    deleted_shards: set = set()
    if not _SYNC_CANCEL.is_set() and not abort.is_set():
        try:
            from ..sync_cleanup import remove_deleted_files
        except ImportError:
            from sync_cleanup import remove_deleted_files

        def _delete_chunks(shard_k, chunk_ids):
            proj, ver = _parse_shard_key(shard_k)
            s_pt = _parse_shard_part(shard_k)
            _wait_for_active_queries(timeout_s=5.0, should_stop=stopped)
            del_kw = {"project": proj, "aosp_version": ver, "collection_name": collection_name}
            if s_pt > 0:
                del_kw["shard_part"] = s_pt
            vdb.delete_ids(chunk_ids, **del_kw)
            if shard_k:
                deleted_shards.add(shard_k)

        all_ids = (
            [str(s.get("id") or "") for s in sources]
            if target_id_set
            else [str(s.get("id") or "") for s in [*(cfg.get("sources") or []), *sources]]
        )
        shard_of_source = {
            str(s.get("id") or ""): _shard_key(s.get("project"), s.get("aosp_version")) for s in sources
        }
        n_removed = remove_deleted_files(current_hashes, seen_by_source, [i for i in all_ids if i],
                                         shard_of_source, _delete_chunks, _prog_error)
        if n_removed:
            _prog_event(f"🗑️ Removed chunks of {n_removed:,} deleted file(s)")

    try:
        checkpoint_hashes(force=True, log_progress=False)
    except Exception as e:
        _prog_error(f"save hashes: {e}")

    cancelled = _SYNC_CANCEL.is_set()

    # BM25 warmup: schedule asynchronously on the dedicated bounded BM25 thread pool
    # right after VectorDB sync finishes so sync completion is never blocked and
    # each shard is protected by a per-shard timeout. For targeted single-source / subset
    # syncs (e.g. Regenerate), only rebuild the shards belonging to those sources.
    bm25_warmup = {"scheduled": False}
    if not cancelled and not abort.is_set():
        post_shards: Optional[List[str]] = None
        post_label = "post-sync (all shards)"
        if target_id_set:
            touched = {k for shs in src_written_shards.values() for k in shs} | deleted_shards
            for s in sources:
                touched.add(_shard_key(s.get("project"), s.get("aosp_version")))
            post_shards = sorted(k for k in touched if k) or None
            if post_shards:
                post_label = f"post-sync ({','.join(post_shards[:3])})"
        bm25_warmup = trigger_bm25s_sync(
            vdb,
            collection_name=collection_name,
            shard_keys=post_shards,
            async_mode=True,
            label=post_label,
            is_final=True,
        )

    p = get_sync_progress()
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db_usage = {}
    try:
        db_usage = get_vectordb_disk_usage(refresh=True)
    except Exception as _exc:
        _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
    if not cancelled and not abort.is_set():
        prev_st = get_mcp_skill_state()
        state_payload = {"last_sync": timestamp, "indexed_count": p["files_discovered"], "db_usage": db_usage}
        if source_size_acc:
            merged_sizes = dict(prev_st.get("source_sizes") or {}) if target_id_set else {}
            merged_sizes.update(source_size_acc)
            state_payload["source_sizes"] = merged_sizes
        if source_part_counts:
            merged_parts = dict(prev_st.get("source_shard_parts") or {}) if target_id_set else {}
            merged_parts.update(source_part_counts)
            state_payload["source_shard_parts"] = merged_parts
        merged_statuses = dict(prev_st.get("source_sync_status") or {})
        merged_last_synced = dict(prev_st.get("source_last_synced") or {})
        for s in sources:
            sid = str(s.get("id") or "")
            if sid:
                merged_statuses[sid] = SOURCE_SYNC_READY
                if sid in src_synced_at:
                    merged_last_synced[sid] = src_synced_at[sid]
                elif src_written_shards.get(sid) or not incremental or not merged_last_synced.get(sid):
                    merged_last_synced[sid] = timestamp
        state_payload["source_sync_status"] = merged_statuses
        state_payload["source_last_synced"] = merged_last_synced
        if new_snapshots:
            merged_snaps = get_source_snapshots()
            merged_snaps.update(new_snapshots)
            save_source_snapshots(merged_snaps)
        # Keep mcp_skills_state.json tiny (strip any legacy inline source_snapshots)
        if "source_snapshots" in prev_st:
            state_payload["source_snapshots"] = {}
        # Sync finished cleanly: clear any previous interrupted-resume list so the
        # next startup sync covers ALL sources again.
        state_payload["interrupted_sync_sources"] = []
        save_mcp_skill_state(state_payload)
    else:
        # Mark interrupted sources clearly instead of leaving them stuck in IS_SYNC forever.
        # Any source NOT in `src_marked_done` (e.g. stopped at 10/30 MB) is ALWAYS recorded in
        # `interrupted_sync_sources` so the next startup sync resumes the remaining files using
        # the checkpointed file hashes — even when partial chunks already exist on disk.
        per_src_now = (db_usage or {}).get("per_source") or {}
        end_statuses = {}
        interrupted_ids = []
        completed_snaps = {}
        for s in sources:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            is_fully_done = sid in src_marked_done
            has_chunks = any(k.endswith(f"::{sid}") and int((v or {}).get("chunks") or 0) > 0 for k, v in per_src_now.items())
            if is_fully_done:
                end_statuses[sid] = SOURCE_SYNC_READY
                if sid in new_snapshots:
                    completed_snaps[sid] = new_snapshots[sid]
            else:
                end_statuses[sid] = SOURCE_SYNC_READY if has_chunks else (SOURCE_SYNC_NOT_SYNCED if cancelled else SOURCE_SYNC_ERROR)
                interrupted_ids.append(sid)
        set_source_sync_statuses(end_statuses)
        # Persist the not-finished sources (and snapshots of any sources that DID finish cleanly)
        try:
            if completed_snaps:
                merged_snaps_i = get_source_snapshots()
                merged_snaps_i.update(completed_snaps)
                save_source_snapshots(merged_snaps_i)
            save_mcp_skill_state({"interrupted_sync_sources": interrupted_ids})
        except Exception as _exc:
            _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)
    invalidate_skill_scan_cache()
    try:
        from ..agent_tools import invalidate_search_knowledge_cache
        invalidate_search_knowledge_cache()
    except Exception as _exc:
        _log.debug("_run_sync_pipeline ignored error: %s", _exc, exc_info=True)

    return {
        "ok": not cancelled and not abort.is_set(),
        "cancelled": cancelled,
        "error": p.get("last_error", "") if abort.is_set() else "",
        "indexed": p["files_indexed"],
        "chunks": p["chunks_written"],
        "skipped": p["files_skipped"],
        "too_large": p["files_too_large"],
        "failed": p["files_failed"],
        "errors": p["errors"],
        "total_files": p["files_discovered"],
        "sources_count": len(sources),
        "shards": sorted(shard_specs.keys()),
        "elapsed_s": p["elapsed_s"],
        "last_sync": timestamp,
        "collection": collection_name,
        "chroma_path": str(chroma_base / "shards"),
        "bm25_warmup": bm25_warmup,
    }

