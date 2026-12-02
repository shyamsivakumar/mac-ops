"""mac-ops close-check cards go to the harness owner board, not Shyam's decisions board (t56, 2026-12-02)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator/overnight"), str(ROOT / "coordinator/bin")]
import alarms  # noqa: E402


class CloseCheckOwner(unittest.TestCase):
    def test_mac_ops_close_check_cards_route_to_the_owner_board(self):
        decisions = "/tmp/x/decisions.json"
        for card in ("close-check-mac-ops-1437-1438", "close-check-mac-ops-1404-1424"):
            self.assertNotEqual(alarms.board_for(decisions, card), Path(decisions), card)

    def test_other_repos_close_check_cards_stay_on_the_decisions_board(self):
        decisions = "/tmp/x/decisions.json"
        self.assertEqual(alarms.board_for(decisions, "close-check-alpha-agent-628-650"), Path(decisions))


if __name__ == "__main__":
    unittest.main()
