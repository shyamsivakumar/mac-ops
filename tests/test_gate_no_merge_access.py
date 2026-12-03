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


def pass_reply(head, failure=""):
    return (
        '```json\n{"verdict":"PASS","findings":[]}\n```\n'
        f"PROVIDES: PASS {head}\nCHECK: PASS {head}\n{failure}VERDICT: PASS"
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
                reply.return_value = pass_reply(HEAD)
                self.assertEqual(lane.gate_verdict(REPO, PR, HEAD, "main", {})[0], "PASS")
                for failure in (f"CHECK: FAIL {HEAD}", f"**PROVIDES: FAIL {HEAD}**"):
                    with self.subTest(failure=failure):
                        reply.return_value = pass_reply(HEAD, failure + "\n")
                        self.assertEqual(lane.gate_verdict(REPO, PR, HEAD, "main", {})[0], "SPLIT")

    def test_merge_evidence_refuses_an_older_head_and_an_incomplete_reply(self):
        self.assertTrue(gate_policy.complete_pass(pass_reply(HEAD), HEAD))
        self.assertFalse(gate_policy.complete_pass(pass_reply(OLD_HEAD), HEAD))
        self.assertFalse(gate_policy.complete_pass("VERDICT: PASS", HEAD))

    def test_vote_cannot_hide_failed_checks_from_the_launcher(self):
        mixed = pass_reply(HEAD, f"CHECK: FAIL {HEAD}\n")
        clean = pass_reply(HEAD)
        result = gate_vote.merge_reports([clean, mixed, mixed], HEAD)
        self.assertFalse(gate_policy.complete_pass(result, HEAD), result)
        self.assertTrue(gate_policy.complete_pass(gate_vote.merge_reports([clean, clean, mixed], HEAD), HEAD))
