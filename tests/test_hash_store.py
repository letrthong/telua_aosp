import tempfile
import unittest
from pathlib import Path

from web.ai.hash_store import load_chroma_hashes, save_hashes

NAME = "mcp_skills_hashes_chroma.json"


class HashStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.legacy = self.root / "config" / NAME
        self.first = self.root / "db_a" / NAME
        self.second = self.root / "db_b" / NAME

    def test_old_file_is_moved_once(self):
        save_hashes({"a": 1}, self.legacy)

        self.assertEqual(load_chroma_hashes(self.first, [self.legacy]), {"a": 1})
        self.assertTrue(self.first.is_file())
        self.assertFalse(self.legacy.exists())
        self.assertTrue(self.legacy.with_name(NAME + ".migrated").is_file())

    def test_switching_folder_does_not_reuse_hashes(self):
        save_hashes({"a": 1}, self.legacy)
        load_chroma_hashes(self.first, [self.legacy])

        self.assertEqual(load_chroma_hashes(self.second, [self.legacy]), {})
        self.assertEqual(load_chroma_hashes(self.first, [self.legacy]), {"a": 1})

    def test_existing_target_wins_over_old_file(self):
        save_hashes({"old": 1}, self.legacy)
        save_hashes({"new": 2}, self.first)

        self.assertEqual(load_chroma_hashes(self.first, [self.legacy]), {"new": 2})
        self.assertFalse(self.legacy.exists())

    def test_failed_move_keeps_old_file(self):
        save_hashes({"a": 1}, self.legacy)
        blocker = self.root / "not_a_folder"
        blocker.write_text("x", encoding="utf-8")

        self.assertEqual(load_chroma_hashes(blocker / NAME, [self.legacy]), {"a": 1})
        self.assertTrue(self.legacy.is_file())


if __name__ == "__main__":
    unittest.main()
