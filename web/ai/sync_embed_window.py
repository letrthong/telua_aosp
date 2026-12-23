"""Bounded in-flight embedding window for VectorDB sync writers.

The next group of batches is submitted before the previous one is committed,
so embed workers are not left idle behind the slowest batch of a group.
"""

from collections import deque
from concurrent.futures import as_completed


class EmbedGroup:
    """One flush worth of chunks plus the bookkeeping committed with it."""

    def __init__(self, ids, docs, metas, batch_size, stale_ids, stale_other, pending):
        self.ids = ids
        self.docs = docs
        self.metas = metas
        self.stale_ids = stale_ids
        self.stale_other = stale_other
        self.pending = pending
        self.sub_batches = [
            (ids[off:off + batch_size], docs[off:off + batch_size], metas[off:off + batch_size])
            for off in range(0, len(ids), batch_size)
        ]
        self._futures = {}

    def submit(self, pool, embed_fn, col_handle):
        """Queue every sub-batch on the shared embed pool."""
        for batch in self.sub_batches:
            self._futures[pool.submit(embed_fn, batch[1], col_handle)] = batch

    def batches(self):
        """Yield (ids, docs, metas, embeddings); embeddings is None if not precomputed."""
        if not self._futures:
            for b_ids, b_docs, b_metas in self.sub_batches:
                yield b_ids, b_docs, b_metas, None
            return
        for future in as_completed(self._futures):
            b_ids, b_docs, b_metas = self._futures[future]
            try:
                embeddings = future.result()
            except Exception:
                embeddings = None  # upsert() embeds these itself and reports real errors
            yield b_ids, b_docs, b_metas, embeddings

    def cancel(self):
        """Cancel embeddings that have not started yet."""
        for future in self._futures:
            future.cancel()


class InFlightWindow:
    """FIFO of submitted groups. Owned by a single writer thread (not thread-safe)."""

    def __init__(self, commit, max_groups=2):
        self._commit = commit
        self._max_groups = max(1, max_groups)
        self._groups = deque()

    def push(self, group):
        """Add a submitted group, committing the oldest ones once the window is full."""
        self._groups.append(group)
        while len(self._groups) >= self._max_groups:
            self._commit(self._groups.popleft())

    def drain(self):
        while self._groups:
            self._commit(self._groups.popleft())

    def cancel(self):
        """Drop uncommitted groups; their files have no new hash, so they are redone."""
        while self._groups:
            self._groups.popleft().cancel()
