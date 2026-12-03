import importlib.util
import json
from importlib.machinery import SourceFileLoader
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "coordinator" / "overnight" / "overnight"
LOADER = SourceFileLoader("overnight_gate_reply_proof", str(SCRIPT))
overnight = importlib.util.module_from_spec(importlib.util.spec_from_loader(LOADER.name, LOADER))
LOADER.exec_module(overnight)

import gate_policy
import lane_driver

HEAD = "a" * 40
STALE = "b" * 40
CHECK = f"CHECK: PASS {HEAD}"
PROVIDES = f"PROVIDES: PASS {HEAD}"
PROOF = f"{PROVIDES}\n{CHECK}"
PASS = f"{PROOF}\nVERDICT: PASS"
UPDATED = "2026-12-03T10:00:00Z"


def block(verdict, findings):
    return f"```json\n{json.dumps({'verdict': verdict, 'findings': findings})}\n```"


def assistant(text, run="current"):
    return {"type": "assistant_message", "runId": run, "text": text}


class GateReplyProof(unittest.TestCase):
    def read_thread(self, *items):
        data = {"recentRuns": [{"runId": "old", "ordinal": 1}, {"runId": "current", "ordinal": 2}],
                "thread": {"updatedAt": UPDATED}, "items": items}
        with patch.object(overnight, "read_thread_data", return_value=data):
            return overnight.read_gate_report("t-gate", 100, HEAD)

    def test_overnight_and_lane_agree_on_pass_evidence(self):
        minor = {"severity": "minor", "path": "a.py", "line": 1, "text": "Small finding"}
        cases = [
            ("plain", PASS, "PASS"),
            ("bold verdict", f"{PROOF}\n**VERDICT: PASS**", "PASS"),
            ("punctuated verdict", PASS + ".", "PASS"),
            ("missing PROVIDES", f"{CHECK}\nVERDICT: PASS", ""),
            ("stale CHECK", PASS.replace(CHECK, f"CHECK: PASS {STALE}"), ""),
            ("JSON conflicts with prose", f"{block('FAIL', [])}\n{PASS}", ""),
            ("truncated before final verdict", f"{block('PASS', [])}\n{PROOF}", ""),
            ("minor-only FAIL qualifies", f"{block('FAIL', [minor])}\n{PROOF}\nVERDICT: FAIL", "PASS"),
            ("major FAIL", f"{block('FAIL', [minor | {'severity': 'major'}])}\n{PROOF}\nVERDICT: FAIL", "FAIL"),
            ("malformed JSON without verdict", f"```json\n{{broken}}\n```\n{PROOF}", ""),
        ]
        for name, text, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(gate_policy.complete_pass(text, HEAD), expected == "PASS")
                self.assertEqual(lane_driver.complete_pass(text, HEAD), expected == "PASS")
                self.assertEqual(self.read_thread(assistant(text)), (expected, text, UPDATED))

    def test_latest_run_supersedes_old_and_prior_messages(self):
        self.assertEqual(self.read_thread(assistant(PASS, "old")), ("", "", UPDATED))
        current = f"{CHECK}\nVERDICT: PASS"
        self.assertEqual(self.read_thread(assistant(PASS, "old"), assistant(PASS), assistant(current)),
                         ("", current, UPDATED))

    def test_truncated_json_fail_waits_for_terminal_verdict(self):
        partial = f"{block('FAIL', [])}\n{CHECK}"
        item = assistant(partial) | {"textTruncated": True}
        self.assertEqual(self.read_thread(item), ("", partial, UPDATED))

    def test_unreadable_thread_has_no_verdict(self):
        for error in (overnight.RepoError("unavailable"), ValueError("malformed response")):
            with self.subTest(error=type(error)), patch.object(overnight, "read_thread_data", side_effect=error):
                self.assertEqual(overnight.read_gate_report("t-gate", 100, HEAD), ("", "", ""))

    def test_shared_read_preserves_round_cap_and_optional_provides(self):
        import gate_reply

        marker = lane_driver.OPEN_FINDINGS_NONE
        cases = [
            (f"{CHECK}\n{marker}\nVERDICT: FAIL", True),
            (f"{CHECK}\n {marker}\nVERDICT: FAIL", False),
            (f"{block('FAIL', [])}\n{CHECK}\nVERDICT: FAIL", True),
            (f"{block('FAIL', [])}\n{CHECK}\nCHECK: FAIL {HEAD}\nVERDICT: FAIL", False),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                reading = gate_reply.read(text, HEAD)
                self.assertEqual((reading.verdict, reading.complete, reading.findings, reading.only_minor),
                                 ("FAIL", False, [], False))
                self.assertEqual(reading.no_open_findings, expected)
                self.assertEqual(lane_driver.no_open_findings(text, HEAD), expected)
        self.assertTrue(gate_reply.read(f"{CHECK}\nVERDICT: PASS", HEAD, provides=False).complete)
