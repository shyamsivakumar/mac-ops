"""partial-* cards go to the Coordinator's owner board, not Shyam's decisions board."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/tools"))
import core_store  # noqa: E402


class CoordinatorCardsRouting(unittest.TestCase):
    def test_partial_cards_go_to_owner_board(self):
        decisions = Path("/tmp/x/decisions.json")
        for card in ("partial-alpha-agent-749-776", "design-note-shyamsivakumar-CineJar-90"):
            self.assertEqual(core_store.alarm_board_for(decisions, card).name, "mac-ops-owner.json", card)

    def test_other_decisions_stay_on_shyams_board(self):
        decisions = Path("/tmp/x/decisions.json")
        self.assertEqual(core_store.alarm_board_for(decisions, "herdr-build-JAR-85"), decisions)


if __name__ == "__main__":
    unittest.main()
