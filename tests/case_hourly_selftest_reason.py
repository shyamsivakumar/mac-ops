import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator/bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import hourly_selftest


class HourlySelftestReasonTests(unittest.TestCase):
    def _run(self, runner):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            state = base / "state.json"
            decisions = base / "decisions.json"
            decisions.write_text(json.dumps({"items": []}))
            outcome = hourly_selftest.hourly(state, decisions, ["overnight", "selftest"],
                                             clock=lambda: 10000, runner=runner)
            return outcome, json.loads(state.read_text()), json.loads(decisions.read_text())

    def test_timeout_is_240_and_pass_has_no_reason(self):
        seen = {}
        def runner(command, **options):
            seen.update(options)
            return SimpleNamespace(returncode=0, stdout="".join(f"PASS {n}\n" for n in sorted(hourly_selftest.EXPECTED)), stderr="")
        outcome, state, _ = self._run(runner)
        self.assertEqual(outcome, "PASS")
        self.assertEqual(seen["timeout"], 240)
        self.assertEqual(state, {"last_run": 10000, "passed": True})

    def test_failing_fixture_name_recorded_in_state_and_card(self):
        def runner(command, **options):
            return SimpleNamespace(returncode=1, stdout="PASS inbox\nFAIL held-merge\n", stderr="")
        outcome, state, board = self._run(runner)
        self.assertEqual(outcome, "FAIL")
        self.assertIn("FAIL held-merge", state["reason"])
        self.assertIn("exit 1", state["reason"])
        self.assertEqual(board["items"][0]["why"], state["reason"])

    def test_stderr_tail_and_timeout_exception_recorded(self):
        def runner_err(command, **options):
            return SimpleNamespace(returncode=2, stdout="", stderr="boom line 1\nKeyError: missing_repo\n")
        outcome, state, _ = self._run(runner_err)
        self.assertEqual(outcome, "FAIL")
        self.assertIn("exit 2", state["reason"])
        self.assertIn("KeyError: missing_repo", state["reason"])

        def runner_to(command, **options):
            raise subprocess.TimeoutExpired(command, 240)
        outcome2, state2, _ = self._run(runner_to)
        self.assertEqual(outcome2, "FAIL")
        self.assertEqual(state2["reason"], "TimeoutExpired")

    def test_missing_fixture_names_recorded_when_exit_zero(self):
        def runner(command, **options):
            return SimpleNamespace(returncode=0, stdout="PASS inbox\n")
        outcome, state, _ = self._run(runner)
        self.assertEqual(outcome, "FAIL")
        self.assertIn("missing", state["reason"])


if __name__ == "__main__":
    unittest.main()
