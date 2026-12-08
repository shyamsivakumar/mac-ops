"""factory-watchdog cards are published through route_update, so they land on the Coordinator's owner board."""
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / "coordinator/overnight/lane_cards.py").read_text()


class WatchdogCardRouting(unittest.TestCase):
    def test_watchdog_raise_and_remove_use_route_update(self):
        self.assertNotIn('alarms.board_update(p, "factory-watchdog"', SOURCE)
        self.assertEqual(SOURCE.count('alarms.route_update(p, "factory-watchdog"'), 2)


if __name__ == "__main__":
    unittest.main()
