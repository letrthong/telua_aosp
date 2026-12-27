"""Verify deleted-file cleanup retries on failure and isolates live/moved chunks."""
import unittest

from web.ai.sync_cleanup import remove_deleted_files


def _entry(*ids, shard="proj__v1__p1"):
    return {"h": "abc", "k": shard, "ids": list(ids)}


class TestSyncDeleteRetry(unittest.TestCase):
    def test_partial_shard_failure_keeps_only_failed_shard_entries_for_retry(self):
        hashes = {
            "skill_s1_a_java": _entry("c_a1", "c_a2", shard="proj__v1__p1"),
            "skill_s1_b_java": _entry("c_b1", shard="proj__v1__p2"),
            "skill_s1_keep_java": _entry("c_keep", shard="proj__v1__p1"),
        }
        deleted_by_shard = {}
        errors = []

        def _delete(shard, ids):
            if shard == "proj__v1__p2":
                raise RuntimeError("sqlite busy")
            deleted_by_shard.setdefault(shard, []).extend(ids)

        removed = remove_deleted_files(
            hashes,
            seen_by_source={"s1": {"skill_s1_keep_java"}},
            source_ids=["s1"],
            shard_of_source={"s1": "proj__v1"},
            delete_chunks=_delete,
            on_error=errors.append,
        )
        self.assertEqual(removed, 1)
        self.assertEqual(deleted_by_shard, {"proj__v1__p1": ["c_a1", "c_a2"]})
        self.assertNotIn("skill_s1_a_java", hashes)
        self.assertIn("skill_s1_b_java", hashes, "failed shard entry must stay queued for next sync")
        self.assertEqual(len(errors), 1)

        # Next sync succeeds on proj__v1__p2 -> entry is removed
        errors.clear()
        removed2 = remove_deleted_files(
            hashes,
            seen_by_source={"s1": {"skill_s1_keep_java"}},
            source_ids=["s1"],
            shard_of_source={"s1": "proj__v1"},
            delete_chunks=lambda sh, ids: deleted_by_shard.setdefault(sh, []).extend(ids),
            on_error=errors.append,
        )
        self.assertEqual(removed2, 1)
        self.assertEqual(deleted_by_shard["proj__v1__p2"], ["c_b1"])
        self.assertEqual(sorted(hashes), ["skill_s1_keep_java"])
        self.assertEqual(errors, [])

    def test_never_deletes_chunk_id_still_referenced_by_live_file(self):
        hashes = {
            "skill_s1_old_java": _entry("shared_id", "old_only", shard="proj__v1"),
            "skill_s1_new_java": _entry("shared_id", shard="proj__v1"),
        }
        deleted = []
        removed = remove_deleted_files(
            hashes,
            seen_by_source={"s1": {"skill_s1_new_java"}},
            source_ids=["s1"],
            shard_of_source={"s1": "proj__v1"},
            delete_chunks=lambda sh, ids: deleted.extend(ids),
            on_error=lambda e: self.fail(e),
        )
        self.assertEqual(removed, 1)
        self.assertEqual(deleted, ["old_only"])


if __name__ == "__main__":
    unittest.main()
