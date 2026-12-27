"""Unit tests for web/ai/ai_log.py (auto-reopen rotating file handler)."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "web") not in sys.path:
    sys.path.insert(0, str(ROOT / "web"))

from ai import ai_log  # noqa: E402


def _get_file_handler():
    root = ai_log.logging.getLogger(ai_log._ROOT_LOGGER_NAME)
    for h in root.handlers:
        if isinstance(h, ai_log._AutoReopenRotatingFileHandler):
            return h
    return None


class TestAiLogAutoReopen(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="telua_ailog_test_"))
        self.log_file = self.tmp / "logs" / "telua_ai_debug.log"

    def tearDown(self):
        # Close handlers cleanly before removing temp dir (required on Windows)
        ai_log.configure_ai_logging(force=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_recreates_deleted_file_and_parent_dir(self):
        ai_log.configure_ai_logging(log_file=self.log_file, force=True)
        logger = ai_log.get_logger("test_reopen")
        logger.info("first line")
        self.assertTrue(self.log_file.is_file())
        self.assertIn("first line", self.log_file.read_text(encoding="utf-8"))

        fh = _get_file_handler()
        self.assertIsNotNone(fh)

        if os.name != "nt":
            # POSIX: unlink while FD is still open (exact Linux / VM scenario)
            self.log_file.unlink()
            self.assertFalse(self.log_file.exists())
            logger.info("after delete")
        else:
            # Windows locks open FDs against unlink; verify the exact reopen branch when
            # os.stat reports FileNotFoundError (file/dir deleted externally, e.g. on Linux/VM).
            real_stat = os.stat
            called = {"n": 0}

            def _missing_once(path, *a, **kw):
                if str(path) == fh.baseFilename and called["n"] == 0:
                    called["n"] += 1
                    raise FileNotFoundError(path)
                return real_stat(path, *a, **kw)

            old_stream = fh.stream
            with patch("ai.ai_log.os.stat", side_effect=_missing_once):
                logger.info("after delete")
            self.assertTrue(old_stream.closed, "old stream must be closed on reopen")
            self.assertIsNot(fh.stream, old_stream)

        self.assertTrue(self.log_file.is_file())
        self.assertIn("after delete", self.log_file.read_text(encoding="utf-8"))

    def test_reopens_when_inode_changes(self):
        ai_log.configure_ai_logging(log_file=self.log_file, force=True)
        logger = ai_log.get_logger("test_inode")
        logger.info("line 1")
        fh = _get_file_handler()
        self.assertIsNotNone(fh)
        old_stream = fh.stream
        fh._cur_dev_ino = (-1, -1)  # simulate file replaced by a different inode

        logger.info("line 2")
        self.assertTrue(old_stream.closed)
        self.assertIsNot(fh.stream, old_stream)
        self.assertNotEqual(fh._cur_dev_ino, (-1, -1))
        self.assertIn("line 2", self.log_file.read_text(encoding="utf-8"))

    def test_recreates_missing_parent_directory_when_stream_closed(self):
        ai_log.configure_ai_logging(log_file=self.log_file, force=True)
        logger = ai_log.get_logger("test_dir")
        logger.info("before")
        fh = _get_file_handler()
        fh.stream.close()
        fh.stream = None
        shutil.rmtree(self.log_file.parent)
        self.assertFalse(self.log_file.parent.exists())

        # Re-opening on next emit must recreate missing logs/ directory too
        fh.stream = open(os.devnull, "w", encoding="utf-8")
        try:
            logger.info("after dir deleted")
        finally:
            pass
        self.assertTrue(self.log_file.is_file())
        self.assertIn("after dir deleted", self.log_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
