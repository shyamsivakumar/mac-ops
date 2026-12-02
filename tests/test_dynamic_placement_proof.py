"""Proof: per-launch local vs Amp placement by slots and load (Refs #1451)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))

import orb_bridge as bridge


class DynamicPlacementProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(
            os.environ, {"COORDQ_DIR": self.tmp.name, "ORB_DISPATCH": "1"}, clear=False
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        Path(self.tmp.name, "config.json").write_text(
            json.dumps({"localSlots": 4, "cap": 999})
        )
        self.remote = {
            "id": "alpha",
            "repositoryIdentity": {"displayName": "shyamsivakumar/alpha-agent"},
        }
        self.local = {
            "id": "mac-ops",
            "repositoryIdentity": {"displayName": "shyamsivakumar/mac-ops"},
        }
        self.ios = {
            "id": "openscan",
            "repositoryIdentity": {"displayName": "shyamsivakumar/openscan"},
        }
        self.cores = os.cpu_count() or 1
        self.limit = 0.75 * self.cores

    def test_place_exists_and_local_repos_never_go_to_amp(self):
        self.assertTrue(hasattr(bridge, "place"))
        for project in (self.local, self.ios):
            self.assertEqual(bridge.place(project, 0, 0.0), "local")
            self.assertIn("placed local:", bridge.LAST_PLACEMENT)
            self.assertIn("LOCAL", bridge.LAST_PLACEMENT)
            self.assertFalse(bridge.eligible(project, live_local=0, load=0.0))

    def test_room_keeps_non_local_on_m4_full_slots_or_load_go_to_amp(self):
        quiet = max(0.0, self.limit - 1.0)
        busy = self.limit + 1.0
        self.assertEqual(bridge.place(self.remote, 3, quiet), "local")
        self.assertRegex(bridge.LAST_PLACEMENT, r"placed local: 3/4 slots, load ")
        self.assertFalse(bridge.eligible(self.remote, live_local=3, load=quiet))

        self.assertEqual(bridge.place(self.remote, 4, quiet), "amp")
        self.assertRegex(bridge.LAST_PLACEMENT, r"placed amp: 4/4 slots, load ")
        self.assertTrue(bridge.eligible(self.remote, live_local=4, load=quiet))

        self.assertEqual(bridge.place(self.remote, 1, busy), "amp")
        self.assertRegex(bridge.LAST_PLACEMENT, r"placed amp: load ")
        self.assertTrue(bridge.eligible(self.remote, live_local=1, load=busy))

    def test_unread_load_or_slots_place_locally_and_log_why(self):
        self.assertEqual(bridge.place(self.remote, 0, None), "local")
        self.assertEqual(bridge.LAST_PLACEMENT, "placed local: load unread")
        self.assertEqual(bridge.place(self.remote, None, 0.0), "local")
        self.assertEqual(bridge.LAST_PLACEMENT, "placed local: live unread")
        Path(self.tmp.name, "config.json").write_text("{not-json")
        self.assertEqual(bridge.place(self.remote, 0, 0.0), "local")
        self.assertEqual(bridge.LAST_PLACEMENT, "placed local: slots unread")

    def test_eligible_ignores_orb_repos_allowlist(self):
        with patch.dict(os.environ, {"ORB_REPOS": "other-only"}):
            self.assertTrue(
                bridge.eligible(self.remote, live_local=4, load=self.limit + 1.0)
            )
            self.assertFalse(
                bridge.eligible(self.local, live_local=4, load=self.limit + 1.0)
            )

    def test_dry_run_decision_line_on_this_machine(self):
        load = os.getloadavg()[0]
        live = 0
        where = bridge.place(self.remote, live, load)
        self.assertIn(where, ("local", "amp"))
        self.assertTrue(bridge.LAST_PLACEMENT.startswith(f"placed {where}:"))
        print(bridge.LAST_PLACEMENT, flush=True)

    def test_call_routes_local_ios_and_room_without_amp(self):
        ios = {"id": "openscan", "repositoryIdentity": {"displayName": "shyamsivakumar/openscan"},
               "workspaceRoot": self.tmp.name}
        self.assertIsNone(bridge.call("t3_thread_launch", {"message": "ios"}, ios))
        remote = dict(self.remote, workspaceRoot=self.tmp.name)
        with patch.object(bridge, "_read_live_local", return_value=None), patch.object(bridge, "_read_load", return_value=0.0):
            self.assertIsNone(bridge.call("t3_thread_launch", {"message": "room"}, remote))
            self.assertEqual(bridge.LAST_PLACEMENT, "placed local: live unread")
        with patch.object(bridge, "_read_live_local", return_value=0), patch.object(bridge, "_read_load", return_value=0.0):
            self.assertIsNone(bridge.call("t3_thread_launch", {"message": "room"}, remote))
            self.assertRegex(bridge.LAST_PLACEMENT, r"placed local: 0/4 slots, load ")


if __name__ == "__main__":
    unittest.main()
