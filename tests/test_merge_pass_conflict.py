import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

OVERNIGHT = str(Path(__file__).resolve().parents[1] / "coordinator" / "overnight")
if OVERNIGHT not in sys.path:
    sys.path.insert(0, OVERNIGHT)
import lane_driver

HEAD = "a" * 40


def fake_run(views, merge_fails=False):
    calls = []

    def run(cmd, timeout=150):
        calls.append(cmd)
        if cmd[:3] == ["gh", "pr", "merge"]:
            if merge_fails:
                raise subprocess.CalledProcessError(1, cmd, output="not mergeable")
            return ""
        return json.dumps(views.pop(0))
    return run, calls


class MergeConflictHold(unittest.TestCase):
    def merges(self, calls):
        return [c for c in calls if c[:3] == ["gh", "pr", "merge"]]

    def test_conflicting_head_holds_without_merge(self):
        run, calls = fake_run([{"baseRefName": "main", "headRefOid": HEAD, "mergeable": "CONFLICTING"}])
        with mock.patch.object(lane_driver, "run", run):
            merged, note = lane_driver.merge_on_reviewed_base("o/r", 7, HEAD, "main")
        self.assertFalse(merged)
        self.assertTrue(note.endswith("no merge until it is"))
        self.assertEqual(self.merges(calls), [])

    def test_retargeted_conflicting_head_reports_the_move(self):
        run, calls = fake_run([{"baseRefName": "other", "headRefOid": HEAD, "mergeable": "CONFLICTING"}])
        events = []
        with mock.patch.object(lane_driver, "run", run), \
                mock.patch.object(lane_driver, "journal_event", lambda *a, **k: events.append(k)):
            merged, note = lane_driver.merge_on_reviewed_base("o/r", 7, HEAD, "main")
        self.assertFalse(merged)
        self.assertIn("pull request moved", note)
        self.assertEqual(events, [{"reason": "base moved"}])
        self.assertEqual(self.merges(calls), [])

    def test_failed_merge_then_conflicting_holds(self):
        run, calls = fake_run([{"baseRefName": "main", "headRefOid": HEAD, "mergeable": "MERGEABLE"},
                               {"state": "OPEN", "mergeable": "CONFLICTING"}], merge_fails=True)
        with mock.patch.object(lane_driver, "run", run):
            merged, note = lane_driver.merge_on_reviewed_base("o/r", 7, HEAD, "main")
        self.assertFalse(merged)
        self.assertIn("conflicts with main", note)
        self.assertEqual(len(self.merges(calls)), 1)

    def test_failed_merge_for_other_reason_still_raises(self):
        run, _ = fake_run([{"baseRefName": "main", "headRefOid": HEAD, "mergeable": "MERGEABLE"},
                           {"state": "OPEN", "mergeable": "MERGEABLE"}], merge_fails=True)
        with mock.patch.object(lane_driver, "run", run):
            with self.assertRaises(subprocess.CalledProcessError):
                lane_driver.merge_on_reviewed_base("o/r", 7, HEAD, "main")

    def test_clean_head_merges(self):
        run, calls = fake_run([{"baseRefName": "main", "headRefOid": HEAD, "mergeable": "MERGEABLE"},
                               {"baseRefName": "main"}])
        with mock.patch.object(lane_driver, "run", run):
            merged, _ = lane_driver.merge_on_reviewed_base("o/r", 7, HEAD, "main")
        self.assertTrue(merged)
        self.assertEqual(len(self.merges(calls)), 1)


if __name__ == "__main__":
    unittest.main()
