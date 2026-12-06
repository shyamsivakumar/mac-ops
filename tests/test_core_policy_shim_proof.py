from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import core_policy, gate_reply, gate_state
from scripts import design_matrix

REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40
HEAD_2 = "b" * 40
CHECK = f"CHECK: PASS {HEAD}"
PROVIDES = f"PROVIDES: PASS {HEAD}"
PASS_REPLY = f"{CHECK}\n{PROVIDES}\nVERDICT: PASS"
MINOR = {"severity": "minor", "path": "a.py", "line": 1, "text": "Wording"}
MINOR_REPLY = (
    '```json\n{"verdict": "FAIL", "findings": [{"severity": "minor", "path": "a.py", "line": 1, "text": "Wording"}]}\n```\n'
    f"{CHECK}\n{PROVIDES}\nVERDICT: FAIL"
)


class CorePolicyShimDelegationProof(unittest.TestCase):
    def test_gate_state_aliases_and_delegates_to_core_policy(self) -> None:
        self.assertEqual(gate_state.GATE_ROUND_CAP, core_policy.GATE_ROUND_CAP)
        for name in (
            "_round_key",
            "_merge_fail_heads",
            "_tagged_heads",
            "_failed_heads",
            "failed_reviews",
            "rounds",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(gate_state, name), getattr(core_policy, name))

        ledger: dict[str, object] = {}
        with patch.object(core_policy, "used", wraps=core_policy.used) as mock_used:
            self.assertFalse(gate_state.used(REPO, 42, ledger, extra=1))
        mock_used.assert_called_once_with(REPO, 42, ledger, 1, cap=gate_state.GATE_ROUND_CAP)

        with patch.object(core_policy, "record_failed", wraps=core_policy.record_failed) as mock_record:
            self.assertEqual(gate_state.record_failed(REPO, 42, HEAD, ledger), (1, True))
        mock_record.assert_called_once_with(REPO, 42, HEAD, ledger, cap=gate_state.GATE_ROUND_CAP)

    def test_gate_reply_aliases_and_delegates_to_core_policy(self) -> None:
        self.assertEqual(gate_reply.OPEN_FINDINGS_NONE, core_policy.OPEN_FINDINGS_NONE)
        for name in (
            "EVIDENCE_STATUS",
            "JSON_BLOCK",
            "Reading",
            "verdict",
            "evidence_lines",
            "evidence_statuses",
            "valid_finding",
            "parse_verdict",
            "_outcome_and_findings",
            "read_verdict",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(gate_reply, name), getattr(core_policy, name))

        with patch.object(core_policy, "read", wraps=core_policy.read) as mock_read:
            reading = gate_reply.read(PASS_REPLY, HEAD, provides=False)
        self.assertIsInstance(reading, core_policy.Reading)
        self.assertTrue(reading.complete)
        mock_read.assert_called_once_with(
            PASS_REPLY, HEAD, False, open_findings_none=gate_reply.OPEN_FINDINGS_NONE
        )


class CorePolicyShimDynamicHooksProof(unittest.TestCase):
    def test_dynamic_gate_round_cap_override_is_honored(self) -> None:
        ledger_two = {f"rounds:{REPO}#11": {"count": 2, "head": HEAD}}
        two_merge_fails = {
            f"merge-pass:{REPO}#12:{HEAD}:gate": "FAIL",
            f"merge-pass:{REPO}#12:{HEAD_2}:gate": "FAIL",
        }
        with patch.object(gate_state, "GATE_ROUND_CAP", 2):
            self.assertTrue(gate_state.used(REPO, 11, ledger_two))
            self.assertFalse(gate_state.used(REPO, 11, ledger_two, extra=1))
            self.assertEqual(gate_state.record_failed(REPO, 12, HEAD, dict(two_merge_fails)), (2, True))

        with patch.object(gate_state, "GATE_ROUND_CAP", 4):
            ledger_three = {f"rounds:{REPO}#11": {"count": 3, "head": HEAD}}
            self.assertFalse(gate_state.used(REPO, 11, ledger_three))
            self.assertEqual(gate_state.record_failed(REPO, 12, HEAD, dict(two_merge_fails)), (2, False))

    def test_patch_gate_reply_read_intercepts_minor_only_and_complete_pass(self) -> None:
        fake_reading = core_policy.Reading("PASS", True, [MINOR], True, False)
        with patch.object(gate_reply, "read", return_value=fake_reading) as mock_read:
            self.assertTrue(gate_reply.minor_only_pass("ignored", HEAD, provides=False))
            self.assertTrue(gate_reply.complete_pass("ignored", HEAD, provides=True))
        self.assertEqual(mock_read.call_count, 2)
        mock_read.assert_any_call("ignored", HEAD, False)
        mock_read.assert_any_call("ignored", HEAD, True)

        self.assertTrue(gate_reply.minor_only_pass(MINOR_REPLY, HEAD))
        self.assertTrue(gate_reply.complete_pass(MINOR_REPLY, HEAD))

    def test_patch_gate_reply_open_findings_none_is_honored(self) -> None:
        custom = "No open blockers"
        reply = f"{CHECK}\n{custom}\nVERDICT: FAIL"
        self.assertFalse(gate_reply.read(reply, HEAD).no_open_findings)
        with patch.object(gate_reply, "OPEN_FINDINGS_NONE", custom):
            self.assertTrue(gate_reply.read(reply, HEAD).no_open_findings)


class CorePolicyDesignMatrixAndScriptModeProof(unittest.TestCase):
    def test_design_matrix_registers_core_policy_tier0_with_no_violations(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_policy.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/gate_state.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/gate_reply.py")), 2)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/gate_state.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        self.assertIn(
            ("import", Path("coordinator/bin/gate_reply.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/gate_state.py -> coordinator/bin/core_policy.py", findings)
        self.assertNotIn("import coordinator/bin/gate_reply.py -> coordinator/bin/core_policy.py", findings)

    def test_script_mode_imports_work_for_gate_state_and_gate_reply(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, gate_reply, gate_state; "
            "assert gate_reply.Reading is core_policy.Reading; "
            "assert gate_reply.verdict is core_policy.verdict; "
            "assert gate_state.rounds is core_policy.rounds; "
            "head = 'a' * 40; "
            "reply = f'CHECK: PASS {head}\\nPROVIDES: PASS {head}\\nVERDICT: PASS'; "
            "print(gate_state.GATE_ROUND_CAP, gate_reply.complete_pass(reply, head))"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=BIN_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "3 True")


if __name__ == "__main__":
    unittest.main()
