"""Root cause of the intermittent selftest `inbox` failure ('claimed' where 'pending' was expected).

The pass alarm can fire between inbox.claim and the runner on a loaded machine. coalesce(rows) ran
outside the try that releases rows, so a timeout there left the rows claimed until the lease expired.
This test raises the timeout exactly there, with no timing involved.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import inbox  # noqa: E402
import inbox_worker  # noqa: E402


class PassAlarmRace(unittest.TestCase):
    def test_a_timeout_during_coalesce_returns_the_rows(self):
        with tempfile.TemporaryDirectory() as box, tempfile.TemporaryDirectory() as jdir, \
                patch.dict(os.environ, {"COORD_INBOX_DIR": box, "COORD_JOURNAL_DIR": jdir}), \
                patch.object(inbox_worker, "coalesce", side_effect=inbox_worker.PassTimeout()):
            inbox.enqueue("round_cap", "round_cap:o/r#1:x", source="journal", ts=0.0, repo="o/r", pr=1)
            inbox_worker.shadow_pass(now=100.0, runner=lambda lines: "", alarm_seconds=60,
                                     beat_seconds=0.05, clock=lambda: 555.0)
            state = [tuple(r) for r in inbox.connect().execute("SELECT status, attempts FROM inbox")]
        self.assertEqual(state, [("pending", 1)])


if __name__ == "__main__":
    unittest.main()
