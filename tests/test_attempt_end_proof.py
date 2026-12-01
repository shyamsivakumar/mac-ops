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


class MergedOutsideLane(unittest.TestCase):
    def test_outside_merge_is_written_as_merged_with_via(self):
        sys.path.insert(0, str(ROOT / "coordinator/overnight"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": tmp}):
            import lane_driver
            with mock.patch.object(lane_driver, "DRY", False):
                lane_driver.journal_merged("o/r", 5, "a" * 40, {}, event="merged_outside_lane", ticket="9")
                lane_driver.journal_merged("o/r", 5, "a" * 40, {}, event="merged_outside_lane", ticket="9")
            rows = [r for r in journal.recent_rows() if r["event"].startswith("merged")]
        self.assertEqual([(r["event"], r["ticket"], r["data"].get("via")) for r in rows],
                         [("merged", "9", "outside_lane")])


class Replay(unittest.TestCase):
    def test_replay_of_real_shaped_rows_ends_leaked_attempts(self):
        sys.path.insert(0, str(ROOT / "evidence/MO-1404"))
        import replay
        rows = [{"ts": 0, "event": "ticket_started", "repo": "o/r", "ticket": 1, "attempt": 1},
                {"ts": 300, "event": "ticket_started", "repo": "o/r", "ticket": 1, "attempt": 2},
                {"ts": 900, "event": "ticket_started", "repo": "o/r", "ticket": 1, "attempt": 3},
                {"ts": 950, "event": "gate_queued", "repo": "o/r", "pr": 2, "head": "h", "data": {"reviewer": "sol"}},
                {"ts": 960, "event": "gate_queued", "repo": "o/r", "pr": 2, "head": "h", "data": {"reviewer": "sol"}},
                {"ts": 970, "event": "merged_outside_lane", "repo": "o/r", "pr": 2, "head": "h", "data": {}}]
        self.assertEqual(replay.count(rows), {"I4_leaked_attempts": 2, "dup_side_effects": 2, "I0_merged_outside_lane": 1})
        self.assertEqual(replay.count(replay.replay(rows)), {"merged_rows": 1, "dup_side_effects": 1})


if __name__ == "__main__":
    unittest.main()
