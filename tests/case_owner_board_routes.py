"""Harness tooling alarms go to the mac-ops owner board (t1j), not Shyam's decisions board (Coordinator 2026-12-04:
factory-watchdog 'dispatch stuck' and harness-install-mismatch reached Shyam's board)."""
import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/overnight"))
import alarms  # noqa: E402


class OwnerBoardRoutes(unittest.TestCase):
    def test_harness_alarms_go_to_the_owner_board(self):
        for alarm in ("factory-watchdog", "harness-install-mismatch", "partial-mac-ops-1741-1797"):
            self.assertEqual(alarms.board_for("/x/decisions.json", alarm).name, "mac-ops-owner.json")

    def test_product_alarms_stay_on_the_decisions_board(self):
        self.assertEqual(alarms.board_for("/x/decisions.json", "approval-alpha-agent-700").name, "decisions.json")
        self.assertEqual(alarms.board_for("/x/decisions.json", "partial-alpha-agent-433-670").name, "mac-ops-owner.json")  # Coordinator item (2026-12-07)


if __name__ == "__main__":
    unittest.main()
