"""The overnight selftest reads the repo's default ticket config, never the live one, and its failure card goes to
the harness owner (t1j) board, not Shyam's (2026-12-03: RUNNER_PORT on in the live config failed four fixtures)."""
import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import hourly_selftest  # noqa: E402


class SelftestIsolation(unittest.TestCase):
    def test_selftest_pins_the_repo_ticket_config(self):
        src = (ROOT / "tests/overnight_selftest_proof.py").read_text()
        main = src[src.index("def main():"):src.index("def main():") + 1200]
        self.assertIn('os.environ["COORDQ_TICKETS_CONFIG"]', main)
        self.assertIn('"config/tickets.json"', main)
        self.assertIn('live.pop("RUNNER_PORT", None)', main)

    def test_card_goes_to_the_owner_board_for_t1j(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(Path, "home", return_value=Path(home)), \
             mock.patch.object(hourly_selftest, "resolve_executable", return_value=(None, "fixture missing")):
            (Path(home) / "Code/coordinator").mkdir(parents=True)
            self.assertEqual(hourly_selftest.tick_selftest(), "FAIL")
            owner = json.loads((Path(home) / "Code/coordinator/mac-ops-owner.json").read_text())
            card, = [i for i in owner["items"] if i["id"] == hourly_selftest.ALARM]
            self.assertEqual(card["owner"], "t1j")
            self.assertFalse((Path(home) / "Code/coordinator/decisions.json").exists())


if __name__ == "__main__":
    unittest.main()
