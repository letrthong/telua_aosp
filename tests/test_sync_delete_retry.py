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


class TestRecoverStaleSyncNoRecursion(unittest.TestCase):
    def test_recover_stale_is_sync_runs_once_without_recursion(self):
        from unittest.mock import patch
        from web.ai import telua_mcp_skill as ms

        state = {
            "source_sync_status": {"telua_cli_ref": ms.SOURCE_SYNC_IS_SYNC},
            "last_sync_progress": {"phase": "done"},
        }
        writes = []

        def _fake_get_state():
            return dict(state)

        def _fake_save_state(upd):
            state.update(upd)
            writes.append(dict(upd))
            return dict(state)

        with patch.object(ms, "get_mcp_skill_state", side_effect=_fake_get_state), \
             patch.object(ms, "save_mcp_skill_state", side_effect=_fake_save_state), \
             patch.object(ms, "get_vectordb_disk_usage", return_value={"per_source": {"aosp__shared::telua_cli_ref": {"chunks": 5}}}):
            prev_prog = dict(ms._SYNC_PROGRESS)
            ms._SYNC_PROGRESS.clear()
            try:
                prog = ms.get_sync_progress()
            finally:
                ms._SYNC_PROGRESS.update(prev_prog)

        self.assertEqual(prog["source_statuses"].get("telua_cli_ref"), ms.SOURCE_SYNC_READY)
        self.assertEqual(len(writes), 1, "stale IS_SYNC must be recovered exactly once, never recursively")

    def test_get_skill_content_accepts_str_source_dir(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from web.ai import telua_mcp_skill as ms

        with tempfile.TemporaryDirectory() as td:
            rules = Path(td) / "rules"
            rules.mkdir()
            (rules / "sample_rule.md").write_text("# Sample Rule\nKeep methods short.\n", encoding="utf-8")
            fake_sources = [{"id": "telua_skill", "name": "Telua", "dir": str(td)}]
            with patch.object(ms, "resolve_skill_sources", return_value=fake_sources):
                res = ms.get_skill_content("sample_rule.md")
        self.assertIsNotNone(res)
        self.assertEqual(res["name"], "sample_rule.md")
        self.assertIn("Keep methods short.", res["content"])

    def test_git_pull_disables_rebase_and_filemode(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from web.ai import mcp_git_sync as mgs

        captured = []

        def _fake_run(cmd, **kw):
            captured.append(list(cmd))
            return SimpleNamespace(returncode=0, stdout="Already up to date.\n", stderr="")

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "telua_skill"
            sub = repo / "Java_Android"
            (repo / ".git").mkdir(parents=True)
            sub.mkdir(parents=True)
            with patch.object(mgs, "get_github_token", return_value=("", "none")), \
                 patch.object(mgs.subprocess, "run", side_effect=_fake_run):
                ok, _msg, _info = mgs.sync_git_source(
                    repo_url="https://github.com/letrthong/telua_skill/tree/main/Java_Android",
                    local_path=str(sub),
                    branch="main",
                )
        self.assertTrue(ok)
        pull_cmd = next(c for c in captured if "pull" in c)
        self.assertIn("core.fileMode=false", pull_cmd)
        self.assertIn("pull.rebase=false", pull_cmd)
        self.assertIn("--no-rebase", pull_cmd)
        self.assertIn("--ff-only", pull_cmd)


if __name__ == "__main__":
    unittest.main()
