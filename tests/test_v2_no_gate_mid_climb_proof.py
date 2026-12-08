"""v2 does not gate a repo's PRs while a design climb in that repo is mid-pass (2026-12-08: M1 load 161)."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from coordinator.v2 import journal, tick  # noqa: E402

REPO, PID = "shyamsivakumar/tunerise", "proj-tunerise"
CFG = {REPO: {"key": "TNR", "projectId": PID}}


def live_prs(status, updated=None):
    cur = {"open_prs": {(REPO, 169): {"head": "a" * 40}, ("shyamsivakumar/other", 1): {"head": "b" * 40}},
           "open_issues": {},
           "unsettled_threads": {"mcp:launch:" + "c" * 64: {"status": status, "title": "Tunerise design passes · Fable 5.2", "projectId": PID, "updatedAt": updated}}}
    return tick._live_targets(cur, journal.state([]), CFG)[2]


class NoGateMidClimb(unittest.TestCase):
    def test_running_climb_holds_its_repo_prs(self):
        self.assertIn((REPO, 169), live_prs("running"))
        self.assertNotIn(("shyamsivakumar/other", 1), live_prs("running"))

    def test_waiting_climb_between_passes_does_not_hold(self):
        self.assertNotIn((REPO, 169), live_prs("waiting", time.time() - 3 * 3600))

    def test_waiting_climb_touched_recently_holds(self):
        # The climb waits on its M1 pass build (2026-12-08 21:42Z, catalouge#142).
        self.assertIn((REPO, 169), live_prs("waiting", time.time() - 120))


if __name__ == "__main__":
    unittest.main()
