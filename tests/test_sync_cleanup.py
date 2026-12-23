"""Chunks of deleted files must be removed, without touching other data."""
import unittest

from web.ai.sync_cleanup import remove_deleted_files


def _entry(*ids, shard="shard1"):
    return {"h": "x", "k": shard, "ids": list(ids)}


class RemoveDeletedFilesTest(unittest.TestCase):
    def setUp(self):
        self.deleted = []
        self.errors = []
        self.hashes = {
            "skill_a_kept_md": _entry("kept"),
            "skill_a_gone_md": _entry("gone"),
            "skill_a_b_other_md": _entry("other"),
        }

    def _run(self, seen, delete=None):
        return remove_deleted_files(
            self.hashes, seen, ["a", "a_b"], {"a": "shard1", "a_b": "shard1"},
            delete or (lambda shard, ids: self.deleted.extend(ids)), self.errors.append)

    def test_removes_only_vanished_file(self):
        self.assertEqual(self._run({"a": {"skill_a_kept_md"}}), 1)
        self.assertEqual(self.deleted, ["gone"])
        self.assertEqual(sorted(self.hashes), ["skill_a_b_other_md", "skill_a_kept_md"])

    def test_unscanned_source_is_untouched(self):
        self.assertEqual(self._run({}), 0)
        self.assertEqual(self.deleted, [])
        self.assertEqual(len(self.hashes), 3)

    def test_failed_delete_keeps_entry_for_retry(self):
        def _fail(shard, ids):
            raise RuntimeError("delete failed")

        self.assertEqual(self._run({"a": {"skill_a_kept_md"}}, _fail), 0)
        self.assertIn("skill_a_gone_md", self.hashes)
        self.assertEqual(len(self.errors), 1)


if __name__ == "__main__":
    unittest.main()
