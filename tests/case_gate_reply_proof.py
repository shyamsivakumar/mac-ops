from contextlib import ExitStack
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.test_check_proof import load

ROOT = Path(__file__).resolve().parents[1]
SHIFT = load(ROOT / "coordinator/overnight/overnight", "shift_gate_reply_proof")

import gate_policy
import lane_driver

REPO, THREAD, HEAD, STALE = "shyamsivakumar/mac-ops", "gate", "a" * 40, "b" * 40
RECEIPTS = {f"gate:{REPO}#42:{HEAD}": THREAD}
CHECK, PROVIDES = f"CHECK: PASS {HEAD}", f"PROVIDES: PASS {HEAD}"
EVIDENCE = f"{CHECK}\n{PROVIDES}"
PASS = f"{EVIDENCE}\nVERDICT: PASS"
MINOR = {"severity": "minor", "path": "a.py", "line": 1, "text": "Wording"}


def block(verdict, findings):
    return f"```json\n{json.dumps({'verdict': verdict, 'findings': findings})}\n```"


def assistant(text, run="current", **fields):
    return {"type": "assistant_message", "runId": run, "text": text, **fields}


class GateReplyProof(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.reader = stack.enter_context(patch.object(SHIFT, "read_thread_data"))
        stack.enter_context(patch("orb_dispatch.live_runner", return_value=None))

    def read_shift(self, *items):
        self.reader.return_value = {
            "thread": {"threadId": THREAD, "updatedAt": "now"},
            "recentRuns": [{"runId": "old", "ordinal": 1}, {"runId": "current", "ordinal": 2}],
            "items": list(items),
        }
        return SHIFT.gate_verdict(RECEIPTS, REPO, 42, HEAD, 100)

    def test_named_head_status_and_lane_agree(self):
        cases = [
            ("plain", PASS, "PASS"),
            ("bold", f"{EVIDENCE}\n**VERDICT: PASS**", "PASS"),
            ("trailing period", PASS + ".", "PASS"),
            ("missing PROVIDES", f"{CHECK}\nVERDICT: PASS", ""),
            ("CHECK from another head", PASS.replace(CHECK, f"CHECK: PASS {STALE}"), ""),
            ("JSON disagrees", f"{block('FAIL', [])}\n{PASS}", ""),
            ("CHECK FAIL for current head", f"CHECK: FAIL {HEAD}\n{PASS}", ""),
            ("CHECK FAIL for earlier head", f"CHECK: FAIL {STALE}\n{PASS}", "PASS"),
            ("evidence in a code block", f"```text\n{EVIDENCE}\n```\nVERDICT: PASS", ""),
            ("minor finding", f"{block('FAIL', [MINOR])}\n{EVIDENCE}\nVERDICT: FAIL", "PASS"),
            ("major finding", f"{block('FAIL', [MINOR | {'severity': 'major'}])}\nVERDICT: FAIL", "FAIL"),
            ("malformed JSON with no final line", "```json\n{bad}\n```", ""),
        ]
        for name, reply, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(gate_policy.complete_pass(reply, HEAD), expected == "PASS")
                self.assertEqual(lane_driver.complete_pass(reply, HEAD), expected == "PASS")
                self.assertEqual(self.read_shift(assistant(reply)), expected)

    def test_latest_run_and_latest_message_win(self):
        self.assertEqual(self.read_shift(assistant(PASS, "old")), "")
        self.assertEqual(self.read_shift(assistant(PASS, "old"), assistant(PASS)), "PASS")
        partial = f"{CHECK}\nVERDICT: PASS"
        self.assertEqual(self.read_shift(assistant(PASS), assistant(partial)), "")
        self.assertEqual(SHIFT.read_gate_report(THREAD, 100, HEAD, provides=True), ("", partial, "now"))

    def test_truncated_reply_and_read_failure(self):
        self.assertEqual(self.read_shift(assistant(PASS, textTruncated=True)), "")
        self.assertEqual(self.read_shift(assistant(f"{block('FAIL', [])}\n{CHECK}")), "")
        self.assertEqual(self.read_shift(assistant(42)), "")
        for error in (SHIFT.RepoError("unavailable"), ValueError("invalid response")):
            with self.subTest(error=type(error)):
                self.reader.side_effect = error
                self.assertEqual(SHIFT.read_gate_report(THREAD, 100, HEAD), ("", "", ""))

    def test_reader_fields_and_existing_round_cap_contract(self):
        from gate_reply import read

        none = lane_driver.OPEN_FINDINGS_NONE
        for reply, expected in (
            (f"{CHECK}\n{none}\nVERDICT: FAIL", True),
            (f"{CHECK}\n {none}\nVERDICT: FAIL", False),
            (f"{block('FAIL', [])}\n{CHECK}\nVERDICT: FAIL", True),
            (f"{block('FAIL', [])}\n{CHECK}\nCHECK: FAIL {HEAD}\nVERDICT: FAIL", False),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(read(reply, HEAD).no_open_findings, expected)
                self.assertEqual(lane_driver.no_open_findings(reply, HEAD), expected)
        minor = f"{block('FAIL', [MINOR])}\n{EVIDENCE}\nVERDICT: FAIL"
        self.assertEqual(read(minor, HEAD), ("PASS", True, [MINOR], True, False))
        check_only = f"{CHECK}\nVERDICT: PASS"
        self.assertEqual(read(check_only, HEAD).verdict, None)
        self.assertTrue(read(check_only, HEAD, provides=False).complete)
