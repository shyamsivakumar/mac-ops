from pathlib import Path
import subprocess
import sys
from textwrap import dedent
import unittest


ROOT = Path(__file__).resolve().parents[1]


class GateStateConstantProof(unittest.TestCase):
    def test_lane_uses_shared_round_cap(self):
        probe = dedent("""\
            import sys
            sys.path[:0] = ["coordinator/bin", "coordinator/overnight"]

            import gate_state
            gate_state.GATE_ROUND_CAP += 1

            import lane_driver as lane

            pr = lane.PrActionState("owner/repo", "head", "base", False, False, {}, "extension")
            cap = gate_state.GATE_ROUND_CAP
            for count in (cap - 1, cap):
                gate = lane.GateActionState("FAIL", "", reviews=count)
                print(lane.decide_pr_action(pr, gate, {}))
            """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe], cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["continue", "check_waiver"])
