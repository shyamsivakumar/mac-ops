"""v2 does not gate a repo's PRs while a design climb in that repo is mid-pass (2026-12-08: M1 load 161)."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from coordinator.v2 import journal, tick  # noqa: E402

REPO, PID = "shyamsivakumar/tunerise", "proj-tunerise"
CFG = {REPO: {"key": "TNR", "projectId": PID}}


def live_prs(status, updated=None, labels=()):
    cur = {"open_prs": {(REPO, 169): {"head": "a" * 40, "labels": list(labels)}, ("shyamsivakumar/other", 1): {"head": "b" * 40}},
           "open_issues": {},
           "unsettled_threads": {"mcp:launch:" + "c" * 64: {"status": status, "title": "Tunerise design passes · Fable 5.2", "projectId": PID, "updatedAt": updated}}}
    return tick._live_targets(cur, journal.state([]), CFG)[2]


class NoGateMidClimb(unittest.TestCase):
    def test_running_climb_holds_its_repo_prs(self):
        self.assertIn((REPO, 169), live_prs("running"))
        self.assertNotIn(("shyamsivakumar/other", 1), live_prs("running"))

    def test_waiting_climb_holds_however_long_it_waits(self):
        # 2026-12-09: climbs waited on heavy jobs for hours; openscan#38 was gated 8 times overnight.
        self.assertIn((REPO, 169), live_prs("waiting", time.time() - 3 * 3600))

    def test_climb_ready_label_releases_the_pr(self):
        self.assertNotIn((REPO, 169), live_prs("waiting", time.time() - 3 * 3600, ("climb:ready",)))


if __name__ == "__main__":
    unittest.main()
