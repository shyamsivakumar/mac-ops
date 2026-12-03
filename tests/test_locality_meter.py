import json
from pathlib import Path
import subprocess
import sys
import unittest

class LocalityMeterTests(unittest.TestCase):
    def test_fixed_commits_map_named_units_and_filter_the_pair(self):
        result = subprocess.check_output([
            sys.executable, Path(__file__).resolve().parents[1] / "scripts/locality.py",
            "ae880102dfb3a918c66a9f94e78c866668898800..609f86bd76fb8d4982cf656635a06cc9aaeeaa91",
            "--seam", "cmd_gatekeep,gate_candidates", "--pair",
            "coordinator/bin/coordq::cmd_gatekeep,coordinator/overnight/lane_driver.py::act_on_pr",
        ], text=True, timeout=40)
        gate, supervisor, refusal, summary = map(json.loads, result.splitlines())
        self.assertEqual([gate["pr"], supervisor["pr"], refusal["pr"]], [1548, 1544, 1543])
        self.assertEqual(gate["frs"], ["Drive", "Gate"])
        self.assertEqual(gate["coupled_cells"], ["Drive -> Gate"])
        self.assertEqual((gate["pair"], summary["total"]["pair_prs"]), (True, 1))
