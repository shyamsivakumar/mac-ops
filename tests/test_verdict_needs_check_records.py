import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "coordinator"
sys.path[:0] = [str(ROOT / part) for part in ("bin", "overnight")]

import gate_policy as gate
import lane_driver as lane
from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO = "shyamsivakumar/mac-ops"
HEAD, OLD = "a" * 40, "b" * 40
CFG = {REPO: {"key": "MO"}}
PASS = f"PROVIDES: PASS {HEAD}\nCHECK: PASS {HEAD}\nVERDICT: PASS"
ROW = f"CHECK RECORD: {HEAD} installed selftest | passed"


class CheckRecordTests(unittest.TestCase):
    def test_pinned_pass_requires_a_passed_record(self):
        for row in ("", ROW.replace(HEAD, OLD), ROW.replace("passed", "not run"),
                    f"```text\n{ROW}\n```", f"{ROW}\nCHECK RECORD: unparseable"):
            self.assertIsNone(gate.verdict(f"{row}\n{PASS}", HEAD), row)
        reply = f"{ROW}\n{ROW}\n{ROW.replace('installed selftest', 'python syntax: gate_policy.py')}\n{PASS}"
        self.assertEqual(gate.check_record_count(reply, HEAD), 2)
        self.assertEqual(gate.verdict(gate.pass_lines(reply, HEAD), HEAD), "PASS")

    def test_lane_refuses_an_uncited_pass_and_can_read_the_next_reply(self):
        with lane.lane_config(CFG), patch.object(lane, "_read_gate_verdict") as read, \
             patch.object(lane, "gate_receipt_names", return_value={"installed selftest"}):
            for citation, outcome in (("", "none"), (ROW, "PASS"), (ROW.replace("installed selftest", "invented"), "none")):
                read.return_value = ("PASS", {}, f"{citation}\n{PASS}")
                self.assertEqual(lane.gate_verdict(REPO, 1, HEAD, "main", {})[0], outcome)

    def test_gate_brief_checks_receipt_scope_and_names_unreadable_evidence(self):
        brief = gate.build_gate_brief(CFG[REPO], REPO, 1704, 7, HEAD, False,
                                      proof="the read timed out", proof_state="unreadable")
        for text in ("headRefOid,statusCheckRollup", "could not be read", "leave out the CHECK, PROVIDES and VERDICT",
                     "git diff --name-only <checked commit> <PR head>", "only changed file may be the receipt",
                     "keep the check findings list empty", f"CHECK RECORD: {HEAD}"):
            self.assertIn(text, brief)

    def test_configured_lane_rejects_missing_pending_and_malformed_rollups(self):
        pr = {"headRefOid": HEAD, "body": f"Refs #1704\nBuilder check: PASS {HEAD}"}
        passing = {"context": "mac-ops/size", "state": "SUCCESS"}
        for rows, action in ((None, "none"), ([], "none"), ([None], "none"),
                             ([passing, {"name": "other", "state": "PENDING"}], "none"), ([passing], "merge")):
            self.assertEqual(lane.pr_action({**pr, "statusCheckRollup": rows}, "builder", "PASS",
                                           repo=REPO, cfg=CFG)[1], action)

    def test_partial_signals_beyond_the_exact_line(self):
        self.assertEqual(gate.partial_claim("Partial. Adds x.\n## Left for later\n- runtime veto"), "- runtime veto")
        self.assertEqual(gate.partial_claim("Refs #1", "AT-168 add preview (Partial)"), "")
        self.assertEqual(gate.partial_claim("Partial: yes\n## Left for later\n- more"), "- more")
        for body, title in (("- Partial failure is covered by test_x.\n## Left for later\n- a note", "Bound the live dispatch pass (Refs #1789)"),
                            ("Refs #1", "partial-mac-ops cards go to the owner board")):
            self.assertIsNone(gate.partial_claim(body, title))

    def test_gate_brief_asks_for_every_acceptance_item(self):
        body = "## Acceptance and proof\n- one\n  - nested\n2. two\n## Empirical proof\n- not this"
        self.assertEqual(gate.acceptance_items(body), ["one", "two"])
        self.assertEqual(gate.acceptance_items("## Provides\n- x"), [])
        listed = gate.build_gate_brief(CFG[REPO], REPO, 1704, 7, HEAD, False, acceptance=["one", "two"])
        for text in ("1. one", "2. two", "ACCEPTANCE <n>: met"):
            self.assertIn(text, listed)
        self.assertNotIn("Partial: yes", listed)
        self.assertIn("Partial: yes", gate.build_gate_brief(CFG[REPO], REPO, 1704, 7, HEAD, False, partial=False, acceptance=["one"]))
        self.assertIn("Number the items", gate.build_gate_brief(CFG[REPO], REPO, 1704, 7, HEAD, False, acceptance=None))

    def test_runner_thread_reads_go_through_the_orb_registry_without_orb_dispatch(self):
        q = load_coordq()
        done = subprocess.CompletedProcess([], 0, stdout="{}", stderr="")
        with patch.dict(os.environ, clear=False) as env:
            env.pop("ORB_DISPATCH", None)
            with patch.object(q.orb_bridge, "call", return_value={"thread": {"status": "completed"}}) as call:
                self.assertEqual(q.t3_call("t3_thread_read", {"threadId": "runner:" + "a" * 64})[0], 0)
                call.assert_called_once()
            with patch.object(q.orb_bridge, "call") as call, patch.object(q.subprocess, "run", return_value=done):
                q.t3_call("t3_thread_read", {"threadId": "thr_plain"})
                call.assert_not_called()
