from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator" / "overnight"))
import lane_driver


HEAD = "a" * 40
OTHER_HEAD = "b" * 40
CHECK = f"CHECK: PASS {HEAD}"
EMPTY_FINDINGS = lane_driver.OPEN_FINDINGS_NONE
LEGACY_FAIL = f"{EMPTY_FINDINGS}\nVERDICT: FAIL"
JSON_FAIL = '```json\n{"verdict": "FAIL", "findings": []}\n```'


class GateReplyLaneFixProof(unittest.TestCase):
    def test_lane_delegates_to_shared_reader(self):
        import gate_reply

        reply = f"{CHECK}\n{LEGACY_FAIL}"
        with patch.object(gate_reply, "read", wraps=gate_reply.read) as read:
            self.assertTrue(lane_driver.no_open_findings(reply, HEAD))
        read.assert_called_once_with(reply, HEAD)

    def test_round_cap_reply_cases(self):
        from gate_reply import read

        cases = (
            ("legacy report", f"{CHECK}\n{LEGACY_FAIL}", True),
            ("JSON report", f"{JSON_FAIL}\n{CHECK}\nVERDICT: FAIL", True),
            ("missing CHECK", LEGACY_FAIL, False),
            ("CHECK for old head", f"CHECK: PASS {OTHER_HEAD}\n{LEGACY_FAIL}", False),
            ("conflicting CHECK", f"{CHECK}\nCHECK: FAIL {HEAD}\n{LEGACY_FAIL}", False),
            ("indented empty-findings line", f"{CHECK}\n {LEGACY_FAIL}", False),
            ("unfinished report", f"{CHECK}\n{EMPTY_FINDINGS}", False),
            ("malformed JSON", f"```json\n{{bad}}\n```\n{CHECK}\nVERDICT: FAIL", False),
            ("empty reply", "", False),
        )
        for name, reply, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(read(reply, HEAD).no_open_findings, expected)
                self.assertEqual(lane_driver.no_open_findings(reply, HEAD), expected)
