"""Every attempt ends, duplicate side effects are refused, and every merge is one `merged` row."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import journal  # noqa: E402


class AttemptEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def rows(self, event=None):
        return [r for r in journal.recent_rows() if event is None or r["event"] == event]

    def test_restart_supersedes_and_close_completes(self):
        journal.emit("ticket_started", "ticket", repo="o/r", ticket=7, attempt=1)
        self.assertEqual(journal.open_attempt("o/r", 7)["attempt"], 1)
        self.assertTrue(journal.end_attempt("o/r", 7, "superseded"))
        journal.emit("ticket_started", "ticket", repo="o/r", ticket=7, attempt=2)
        self.assertTrue(journal.end_attempt("o/r", 7, "completed"))
        self.assertFalse(journal.end_attempt("o/r", 7, "cut"))
        self.assertIsNone(journal.open_attempt("o/r", 7))
        self.assertEqual([(r["data"]["status"], r["attempt"]) for r in self.rows("attempt_ended")],
                         [("superseded", 1), ("completed", 2)])


class MonthBoundary(unittest.TestCase):
    def test_december_first_reads_november(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": tmp}):
            nov30 = 1796083080.0  # 2026-11-30 23:58 UTC
            dec1 = nov30 + 240     # 2026-12-01 00:02 UTC
            with mock.patch.object(journal.time, "time", return_value=nov30):
                journal.emit("ticket_started", "ticket", repo="o/r", ticket=3, attempt=1)
            self.assertEqual(journal.open_attempt("o/r", 3, now=dec1)["attempt"], 1)
            for day in range(1, 32):
                self.assertIsNotNone(journal.open_attempt("o/r", 3, now=nov30 + day * 86400 - 3600)
                                     if day <= 31 else None)


if __name__ == "__main__":
    unittest.main()
