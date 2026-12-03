import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator" / part) for part in ("bin", "overnight")]

import gate_policy
import gate_vote
import lane_driver as lane

REPO = "shyamsivakumar/tunerise"
PR = 7
HEAD, OLD_HEAD = "a" * 40, "b" * 40


def gate_reply(head, failure="", verdict="PASS", findings=()):
    block = json.dumps({"verdict": verdict, "findings": findings})
    return (
        f"```json\n{block}\n```\n"
        f"PROVIDES: PASS {head}\nCHECK: PASS {head}\n{failure}VERDICT: {verdict}"
    )


class GateMergeEvidenceTest(unittest.TestCase):
    def test_trusted_lane_refuses_mixed_fail_and_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(json.dumps({
                f"gate:{REPO}#{PR}:{HEAD}": "gate",
                "base:gate": "main",
            }))
            with patch.object(lane, "RECEIPTS", str(receipts)), \
                 patch.object(lane, "gate_in_flight", return_value=False), \
                 patch.object(lane, "last_reply") as reply:
                reply.return_value = gate_reply(HEAD)
                self.assertEqual(lane.gate_verdict(REPO, PR, HEAD, "main", {})[0], "PASS")
                for failure in (f"CHECK: FAIL {HEAD}", f"**PROVIDES: FAIL {HEAD}**"):
                    with self.subTest(failure=failure):
                        reply.return_value = gate_reply(HEAD, failure + "\n")
                        self.assertEqual(lane.gate_verdict(REPO, PR, HEAD, "main", {})[0], "SPLIT")

    def test_merge_evidence_refuses_an_older_head_and_an_incomplete_reply(self):
        self.assertTrue(gate_policy.complete_pass(gate_reply(HEAD), HEAD))
        self.assertFalse(gate_policy.complete_pass(gate_reply(OLD_HEAD), HEAD))
        self.assertFalse(gate_policy.complete_pass("VERDICT: PASS", HEAD))

    def test_minor_only_normalization_cannot_drop_an_indented_failure(self):
        minor = {"severity": "minor", "path": "example.py", "line": 1, "text": "wording"}
        clean = gate_reply(HEAD, verdict="FAIL", findings=[minor])
        self.assertTrue(gate_policy.complete_pass(clean, HEAD))
        mixed = gate_reply(HEAD, f"  CHECK: FAIL {HEAD}\n", verdict="FAIL", findings=[minor])
        self.assertFalse(gate_policy.complete_pass(mixed, HEAD))
        self.assertFalse(gate_policy.complete_pass(gate_policy.pass_lines(mixed, HEAD), HEAD))

    def test_current_pass_survives_quoted_and_older_failure_evidence(self):
        clean = gate_reply(HEAD)
        examples = (f"CHECK: FAIL {OLD_HEAD}\n", f"```text\nCHECK: FAIL {HEAD}\n```\n")
        for context in examples:
            with self.subTest(context=context):
                report = context + clean
                self.assertTrue(gate_policy.complete_pass(report, HEAD))
                minor = {"severity": "minor", "path": "example.py", "line": 1, "text": "wording"}
                reply = context + gate_reply(HEAD, verdict="FAIL", findings=[minor])
                self.assertTrue(gate_policy.complete_pass(gate_policy.pass_lines(reply, HEAD), HEAD))
        historical = f"CHECK: FAIL {OLD_HEAD}\n{clean}"
        self.assertTrue(gate_policy.complete_pass(gate_vote.merge_reports([clean, historical, ""], HEAD), HEAD))

    def test_vote_cannot_hide_failed_checks_from_the_launcher(self):
        clean = gate_reply(HEAD)
        for verdict in ("PASS", "FAIL"):
            with self.subTest(verdict=verdict):
                mixed = gate_reply(HEAD, f"CHECK: FAIL {HEAD}\n", verdict=verdict)
                result = gate_vote.merge_reports([clean, mixed, ""], HEAD)
                self.assertFalse(gate_policy.complete_pass(result, HEAD), result)
                result = gate_vote.merge_reports([clean, clean, mixed], HEAD)
                self.assertTrue(gate_policy.complete_pass(result, HEAD))
