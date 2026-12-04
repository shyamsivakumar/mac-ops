"""A PR that refs folded (closed) issues and an open ticket belongs to the open ticket (t56, AT#637)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator/overnight"), str(ROOT / "coordinator/bin")]
import lane_driver as lane  # noqa: E402

REPO = "shyamsivakumar/alpha-agent"
BODY = "Refs #429\nRefs #430\nRefs #630\n"


class OpenRefsWin(unittest.TestCase):
    def pick(self, open_issues, receipts):
        snap = {"repos": {REPO: {"prs": [], "issues": [{"number": n, "labels": []} for n in open_issues]}}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(receipts, f)
        with mock.patch.object(lane, "SNAPSHOT", snap), mock.patch.object(lane, "RECEIPTS", f.name):
            return lane.builder_thread(REPO, BODY)

    def test_open_ticket_wins_over_a_folded_ref_with_a_receipt(self):
        self.assertEqual(self.pick([630], {f"ticket:{REPO}#429:a1": "old-thread"}), ("630", None))

    def test_open_ticket_with_a_receipt(self):
        self.assertEqual(self.pick([630], {f"ticket:{REPO}#630:a2": "racer"}), ("630", "racer"))

    def test_all_closed_keeps_todays_behavior(self):
        self.assertEqual(self.pick([], {f"ticket:{REPO}#429:a1": "old-thread"}), ("429", "old-thread"))


if __name__ == "__main__":
    unittest.main()
