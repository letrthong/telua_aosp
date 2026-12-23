"""Remove chunks of files that no longer exist in a fully scanned source."""

DELETE_BATCH = 1000


def _owner_of(doc_id: str, source_ids) -> str:
    """Longest matching source id, so source 'a' never claims files of 'a_b'."""
    matches = [s for s in source_ids if doc_id.startswith(f"skill_{s}_")]
    return max(matches, key=len, default="")


def _find_deleted(hashes: dict, seen_by_source: dict, source_ids) -> list:
    known = set(source_ids) | set(seen_by_source)
    deleted = []
    for doc_id in hashes:
        owner = _owner_of(doc_id, known)
        if owner in seen_by_source and doc_id not in seen_by_source[owner]:
            deleted.append((doc_id, owner))
    return deleted


def _chunk_ids(doc_id: str, entry) -> list:
    ids = entry.get("ids") if isinstance(entry, dict) else None
    return list(ids) if ids else [doc_id]


def _group_by_shard(hashes: dict, deleted: list, shard_of_source: dict) -> dict:
    """Map shard key -> (doc_ids, chunk_ids), never including ids a kept file uses."""
    gone = {doc_id for doc_id, _ in deleted}
    live = {cid for k, v in hashes.items() if k not in gone for cid in _chunk_ids(k, v)}
    groups: dict = {}
    for doc_id, owner in deleted:
        entry = hashes[doc_id]
        shard = (entry.get("k") if isinstance(entry, dict) else None) or shard_of_source[owner]
        doc_ids, chunk_ids = groups.setdefault(shard, ([], []))
        doc_ids.append(doc_id)
        chunk_ids.extend(c for c in _chunk_ids(doc_id, entry) if c not in live)
    return groups


def remove_deleted_files(hashes: dict, seen_by_source: dict, source_ids,
                         shard_of_source: dict, delete_chunks, on_error) -> int:
    """Delete chunks of vanished files and drop their hash entries.

    delete_chunks(shard_key, ids) must raise on failure; the entries of a failed
    shard are kept so the next sync retries them. Returns the files removed.
    """
    deleted = _find_deleted(hashes, seen_by_source, source_ids)
    removed = 0
    for shard, (doc_ids, chunk_ids) in _group_by_shard(hashes, deleted, shard_of_source).items():
        try:
            for off in range(0, len(chunk_ids), DELETE_BATCH):
                delete_chunks(shard, chunk_ids[off:off + DELETE_BATCH])
        except Exception as e:
            on_error(f"delete_removed[{shard}]: {e}")
            continue
        for doc_id in doc_ids:
            hashes.pop(doc_id, None)
        removed += len(doc_ids)
    return removed
