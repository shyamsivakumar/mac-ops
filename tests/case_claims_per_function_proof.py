"""Two tickets may hold the same file when the functions they name do not overlap (lane_merge.py, 2026-12-02:
#1484 waited on #1492 for lane_merge.py although they edit different functions)."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/bin"))
import claims  # noqa: E402

F = "coordinator/overnight/lane_merge.py"


class ClaimsPerFunction(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": self.tmp.name}); env.start(); self.addCleanup(env.stop)

    def take(self, n, *files):
        return claims.claim(f"o/r#{n}", list(files), f"ticket:o/r#{n}:a1", 3600, None)

    def test_disjoint_functions_in_one_file_both_claim(self):
        self.take(1, f"{F}::after_merge,merge_pass")
        self.take(2, f"{F}::settle_ticket_threads")
        self.assertEqual(len(claims.live()), 2)

    def test_shared_function_is_refused(self):
        self.take(1, f"{F}::after_merge,merge_pass")
        with self.assertRaisesRegex(claims.Refused, "held by"):
            self.take(2, f"{F}::merge_pass")

    def test_whole_file_claim_conflicts_with_any_function_claim(self):
        self.take(1, F)
        with self.assertRaisesRegex(claims.Refused, "held by"):
            self.take(2, f"{F}::settle_ticket_threads")
        with self.assertRaisesRegex(claims.Refused, "held by"):
            self.take(3, "coordinator/overnight")

    def test_scope_naming_a_file_whole_and_by_function_claims_by_function(self):
        self.take(1, F, f"{F}::after_merge")
        self.take(2, f"{F}::settle_ticket_threads")
        self.assertEqual(sorted(claims.live()[0]["data"]["files"]), [f"{F}::after_merge"])


if __name__ == "__main__":
    unittest.main()
