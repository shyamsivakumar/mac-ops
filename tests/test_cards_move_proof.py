import json
import sys
import unittest

from scripts.design_matrix import ROOT, frdp_cells


for _folder in ("coordinator/overnight", "coordinator/bin"):
    if str(ROOT / _folder) not in sys.path:
        sys.path.insert(0, str(ROOT / _folder))


class CardsMoveProof(unittest.TestCase):
    def test_driver_binds_cards_implementations_to_live_lane_globals(self):
        import lane_cards
        import lane_driver

        for name in ("board_snapshot", "reconcile_prompt_items"):
            with self.subTest(action=name):
                action = getattr(lane_driver, name)
                self.assertIs(action.__code__, getattr(lane_cards, name).__code__)
                self.assertIs(action.__globals__, vars(lane_driver))

    def test_cards_do_not_depend_on_gate(self):
        policy = json.loads((ROOT / "policy/fr_dp.json").read_bytes())
        self.assertNotIn(("Cards", "Gate"), frdp_cells(ROOT, policy))
