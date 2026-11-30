import sys
import unittest
from pathlib import Path

OVERNIGHT = str(Path(__file__).resolve().parents[1] / "coordinator" / "overnight")
if OVERNIGHT not in sys.path:
    sys.path.insert(0, OVERNIGHT)
import lane_driver  # noqa: E402


class GatePassMergeActionTests(unittest.TestCase):
    def _pr(self, mergeable="MERGEABLE"):
        head = "a" * 40
        return {
            "headRefOid": head,
            "body": f"Refs #412\n\nBuilder check: PASS {head}\n",
            "statusCheckRollup": [],
            "isDraft": False,
            "mergeable": mergeable,
        }

    def test_gate_pass_returns_merge_not_fix(self):
        self.assertEqual(
            lane_driver.pr_action(self._pr(), "builder-1", verdict="PASS"),
            ("gate-pass-unmerged", "merge"),
        )
        self.assertEqual(
            lane_driver.pr_action(self._pr(), None, verdict="PASS"),
            ("gate-pass-unmerged", "merge"),
        )

    def test_conflicting_pr_still_routes_to_rebase(self):
        self.assertEqual(
            lane_driver.pr_action(self._pr(mergeable="CONFLICTING"), "builder-1", verdict="PASS"),
            ("conflict", "rebase"),
        )

    def test_gate_fail_still_routes_to_fix(self):
        self.assertEqual(
            lane_driver.pr_action(self._pr(), "builder-1", verdict="FAIL"),
            ("gate-fail", "fix"),
        )


if __name__ == "__main__":
    unittest.main()
