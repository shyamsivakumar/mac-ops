"""A board read that fails for one repository is that repository's stale pass.

The lane keeps that repository's last good entry, marks it stale, and reads a
pull request of it on its own before anything is done to that pull request.
The lane's selftest (case `stale-board`) replays the rest of the ticket.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _folder in (ROOT / "coordinator" / "overnight", ROOT / "coordinator" / "bin"):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

import coordinator.overnight.lane_driver as lane

BAD, GOOD = "shyamsivakumar/mac-ops", "shyamsivakumar/tunerise"
PR = dict(number=7, state="OPEN", headRefName="builder/x", baseRefName="main",
          headRefOid="a" * 40, body="Refs #1")
FAILED = RuntimeError("snapshot read failed: gh pr list (exit 1)")


def read_json_raising(errors):
    """A read of two repositories; `errors` names the error a repository raises."""
    def read(cmd, **_):
        if cmd[0] == "ticket":
            return {"issues": []}
        if cmd[cmd.index("-R") + 1] in errors:
            raise errors[cmd[cmd.index("-R") + 1]]
        return [PR] if cmd[1] == "pr" else []

    return read


class SnapshotToleranceTests(unittest.TestCase):
    def setUp(self):
        self.ledger, self.slept, self.lines = {}, [], []

    def refresh(self, errors):
        with patch.object(lane, "LANE_REPOS", [BAD, GOOD]), \
             patch.object(lane, "read_json", read_json_raising(errors)), \
             patch.object(lane, "PASS_PRS", {}), patch.object(lane, "BOARD_REFRESH_PASSES", 1), \
             patch.object(lane, "print", self.lines.append, create=True), \
             patch.object(lane.time, "sleep", self.slept.append):
            return lane.board_snapshot(self.ledger)

    def test_a_failed_read_keeps_the_last_good_entry_as_stale_and_reads_the_rest(self):
        first = self.refresh({})
        self.assertEqual((sorted(first["repos"]), first["refreshed_pass"]), ([BAD, GOOD], self.ledger["_pass"]))
        self.assertEqual((self.lines, self.slept, first["repos"][BAD].get("stale")), ([], [], None))
        second = self.refresh({BAD: FAILED})
        self.assertEqual(second["repos"][BAD], {**first["repos"][BAD], "stale": True})
        self.assertEqual(second["repos"][GOOD], first["repos"][GOOD])
        self.assertNotIn("stale", second["repos"][GOOD])

    def test_a_stale_pull_request_is_read_on_its_own_before_anything_is_done_to_it(self):
        reads = []

        def read(cmd, **_):
            reads.append(cmd[1:3])
            return dict(PR, state="CLOSED")

        stale = {"repos": {BAD: {"prs": [PR], "issues": [], "stale": True}}}
        with patch.object(lane, "SNAPSHOT", stale), patch.object(lane, "read_json", read):
            self.assertEqual(lane.pr_action_skip(BAD, 7)[1], "skip #7: PR is merged or closed")
        self.assertEqual(reads, [["pr", "view"]])
        with patch.object(lane, "SNAPSHOT", stale), patch.object(lane, "read_json", side_effect=FAILED):
            self.assertIn("could not be read", lane.pr_action_skip(BAD, 7)[1])
