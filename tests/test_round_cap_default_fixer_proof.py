from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests import test_coordq_round_cap_escalation_proof as gate_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator" / "overnight"))
import lane_driver as lane


class RoundCapDefaultFixerProof(unittest.TestCase):
    repo = "shyamsivakumar/alpha-agent"
    number = 590
    heads = [digit * 40 for digit in "abcde"]
    findings = "Major — engine.py:14. The second write loses the first update.\nVERDICT: FAIL"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.ident = f"{self.repo}#{self.number}"
        self.ledger = {f"fix:{self.ident}:{head}": "sent" for head in self.heads[:2]}
        self.events_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.events_dir.cleanup)
        stack.enter_context(patch.dict(os.environ, {"COORD_JOURNAL_DIR": self.events_dir.name,
                                                  "COORD_INBOX_HOOK": "off"}))
        stack.enter_context(patch.object(lane.journal, "installation_receipt", return_value={}))
        stack.enter_context(patch.object(lane, "CFG", {self.repo: {"key": "AA", "build": "here"}}))
        stack.enter_context(patch.object(lane, "MERGE_REPOS", [self.repo]))
        stack.enter_context(patch.object(lane, "DRY", False))
        stack.enter_context(patch.object(lane, "builder_thread", return_value=("10", "existing-builder")))
        stack.enter_context(patch.object(lane, "superseded_by", return_value=False))
        stack.enter_context(patch.object(lane, "publisher_status", return_value=None))
        stack.enter_context(patch.object(lane, "prereview_findings", return_value=None))
        stack.enter_context(patch.object(lane, "round_cap_to_board", return_value=False))
        stack.enter_context(patch.object(lane, "card_on_board", return_value=False))
        stack.enter_context(patch.object(lane.alarms, "_has_alarm", return_value=False))
        stack.enter_context(patch.object(lane, "scope_refused", return_value=False))
        stack.enter_context(patch.object(lane, "gatekeep_gave_up", return_value=False))
        self.receipts = {}
        self.history = {}
        self.fresh_head = None
        self.fixer_head = None
        stack.enter_context(patch.object(lane, "stall_receipts", return_value=self.receipts))
        stack.enter_context(patch.object(lane, "last_reply", side_effect=self.fixer_report))
        stack.enter_context(patch.object(lane, "prompt_pull", return_value=lane.prompt_paths.CLEAR))
        self.merge = stack.enter_context(patch.object(lane, "merge_passed_pr", return_value="would merge"))
        self.park = stack.enter_context(patch.object(lane, "park"))
        self.here = stack.enter_context(patch.object(lane, "herdr_build_card"))
        stack.enter_context(patch.object(lane, "owned_by_live_builder", return_value=None))
        self.sent = stack.enter_context(patch.object(lane, "send", side_effect=self.record_dispatch))
        self.cap_key = f"roundcap:{self.ident}"

    def fixer_report(self, thread):
        self.assertEqual(thread, "fresh-fixer")
        return f"Fixer head: {self.fixer_head}" if self.fixer_head else "Still working"

    def finish_fix(self, start, output):
        self.receipts[f"fix:{self.ident}:{start}"] = "fresh-fixer"
        self.fixer_head = output

    def record_dispatch(self, thread, message, title, ledger, key, **route):
        ledger[key] = "queued #42"
        return ledger[key]

    def act(self, head, reply=None, *, base="main"):
        pr = {"number": self.number, "headRefOid": head, "state": "OPEN", "mergeable": "MERGEABLE",
              "body": f"Refs #10\nBuilder check: PASS {head}", "baseRefName": base}
        snapshot = {"repos": {self.repo: {"prs": [pr], "issues": [{"number": 10, "labels": []}]}}}
        verdict = ("FAIL", {"threadId": "gate"}, reply) if reply is not None else ("absent", None, "")
        def read_pr(_repo, _number, *, fresh=False):
            return ({**pr, "headRefOid": self.fresh_head} if fresh and self.fresh_head else pr), None

        def gate_at(_repo, _number, reviewed, _base, _ledger):
            return verdict if reviewed == head else self.history.get(reviewed, ("absent", None, ""))

        with patch.object(lane, "SNAPSHOT", snapshot), \
             patch.object(lane, "pr_action_skip", side_effect=read_pr), \
             patch.object(lane, "gate_verdict", side_effect=gate_at):
            return lane.act_on_pr(self.repo, self.number, self.ledger, allow_merge_repo=True)

    def candidates(self, heads, *, targeted=False, base="main"):
        fixture = gate_fixture.TestCoordqRoundCapEscalation()
        fixture.setUp()
        prs = [fixture._pr(self.number, head=head) for head in heads]
        for pr in prs:
            pr["base"]["ref"] = base

        def github(argv, **_):
            if argv[:3] == ["gh", "api", "user"]:
                return gate_fixture._Run("shyamsivakumar\n")
            if argv[-1] == f"repos/{self.repo}/pulls?state=open&per_page=100":
                return gate_fixture._Run(json.dumps([prs]))
            if argv[-1] == f"repos/{self.repo}/pulls/{self.number}":
                return gate_fixture._Run(json.dumps(prs[0]))
            if argv[-1].endswith(("/files?per_page=100", "/statuses?per_page=100", "/comments?per_page=100")):
                return gate_fixture._Run("[[]]")
            raise AssertionError(argv)

        only = (self.repo, self.number) if targeted else None
        outcomes, _ = fixture._run_candidates(prs[0], self.ledger, github, only=only)
        for event in outcomes:
            if event["kind"] == "candidate":
                self.assertEqual(event["escalationGrant"], f"auto-round-cap:{self.ident}")
        return [(event["head"], event["kind"]) for event in outcomes]

    def test_round_cap_dispatches_fresh_fixer_and_opens_one_new_head(self):
        old, new, later = self.heads[2:]
        self.assertIn("round cap extended", self.act(old, self.findings))
        self.assertNotIn(self.cap_key, self.ledger)
        self.sent.assert_not_called()
        self.ledger = json.loads(json.dumps(self.ledger))
        self.assertIn("queued #42", self.act(old, self.findings))
        args, route = self.sent.call_args
        self.assertEqual(args[0], "")
        self.assertIn(self.findings, args[1])
        self.assertIn("Fixer head: <full checked SHA>", args[1])
        self.assertTrue(route["force_fresh"])
        self.assertEqual(route["expected_head"], old)
        self.act(old, self.findings)
        self.sent.assert_called_once()
        self.assertNotIn((old, "candidate"), self.candidates([old]))
        self.assertNotIn((new, "candidate"), self.candidates([new]))
        self.receipts[f"fix:{self.ident}:{old}"] = "fresh-fixer"
        self.act(later)
        self.assertEqual(self.candidates([later]), [(later, "skip")])
        self.fixer_head = new
        self.act(later)
        self.assertEqual(self.candidates([later]), [(later, "skip")])
        self.fresh_head = later
        self.act(new)
        self.assertEqual(self.candidates([new]), [(new, "skip")])
        self.fresh_head = None
        self.act(new, base="release")
        self.assertEqual(self.candidates([new], base="release"), [(new, "skip")])
        self.assertIn("waiting for gatekeep", self.act(new))
        self.assertEqual(self.candidates([new]), [(new, "candidate")])
        self.assertEqual(self.candidates([new], targeted=True), [(new, "candidate")])
        self.act(later)
        self.assertEqual(self.candidates([old, new, later]), [(old, "skip"), (new, "candidate"), (later, "skip")])
        rows = [row for row in lane.journal.recent_rows() if row["event"] == "round_cap_extended"]
        self.assertEqual([(row["pr"], row["head"]) for row in rows], [(self.number, old)])
        self.merge.assert_not_called()
        self.park.assert_not_called()

    def test_round_cap_recovers_prior_findings_after_a_checked_push(self):
        failed, current, fixed = self.heads[2:]
        self.ledger[f"rounds:{self.ident}"] = {"head": failed, "count": 3}
        self.history[failed] = ("FAIL", {"threadId": "prior-gate"}, self.findings)
        self.receipts["base:prior-gate"] = "release"
        self.assertIn("round cap is on coordq status", self.act(current))
        self.sent.assert_not_called()
        self.receipts["base:prior-gate"] = "main"
        self.assertIn("round cap extended", self.act(current))
        self.assertIn("queued #42", self.act(current))
        args, route = self.sent.call_args
        self.assertIn(f"at {failed} returned VERDICT: FAIL", args[1])
        self.assertEqual(route["expected_head"], current)
        self.finish_fix(current, fixed)
        self.assertIn("waiting for gatekeep", self.act(fixed))
        self.assertEqual(self.candidates([current, fixed]), [(current, "skip"), (fixed, "candidate")])
        self.sent.assert_called_once()

    def test_round_cap_failed_extra_gate_raises_item_even_with_no_open_findings(self):
        old, new = self.heads[2:4]
        self.act(old, self.findings)
        self.act(old, self.findings)
        self.finish_fix(old, new)
        self.act(new)
        reply = f"CHECK: PASS {new}\n{lane.OPEN_FINDINGS_NONE}\nVERDICT: FAIL"
        self.assertIn("round cap is on coordq status", self.act(new, reply))
        self.assertEqual(self.ledger[self.cap_key]["rounds"], 4)
        self.sent.assert_called_once()
        self.merge.assert_not_called()
        self.park.assert_not_called()
        self.assertEqual(self.candidates([new]), [(new, "skip")])

    def test_round_cap_journal_write_failure_stops_before_dispatch(self):
        old = self.heads[2]
        blocked = Path(self.events_dir.name) / "blocked"
        blocked.touch()
        with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(blocked)}):
            self.assertIn("round cap is on coordq status", self.act(old, self.findings))
        self.assertEqual(self.ledger[self.cap_key]["rounds"], 3)
        self.sent.assert_not_called()
        self.assertEqual(self.candidates([self.heads[3]]), [(self.heads[3], "skip")])

    def test_round_cap_preserves_harness_only_dispatch(self):
        lane.CFG[self.repo]["builtBy"] = "harness"
        self.assertIn("round cap is on coordq status", self.act(self.heads[2], self.findings))
        self.assertIn(self.cap_key, self.ledger)
        self.sent.assert_not_called()

    def test_round_cap_preserves_existing_pre_cap_ascend_routing(self):
        self.ledger.clear()
        lane.CFG[self.repo].update(build="remote", ascend=True)
        with patch.object(lane, "fail_size", return_value="recut"):
            self.act(self.heads[0], self.findings)
        self.park.assert_called_once()
        self.sent.assert_not_called()

    def test_round_cap_size_only_does_not_propose_a_recut(self):
        old, new = self.heads[2:4]
        size = "[major] engine.py:1 The design is wrong. The change exceeds the 150-line size cap.\nVERDICT: FAIL"
        with patch.object(lane, "fail_size", return_value="recut"):
            self.act(old, size)
            self.act(old, size)
            self.finish_fix(old, new)
            self.act(new)
            result = self.act(new, size)
        self.assertIn("round cap is on coordq status", result)
        self.assertNotIn("Re-cut", result)
        self.assertFalse(any("Re-cut" in option["label"]
                             for option in lane.gate_round_item(self.repo, self.number, new)["options"]))
        self.park.assert_not_called()

    def test_round_cap_design_failure_proposes_at_most_two_tickets(self):
        old, new = self.heads[2:4]
        self.act(old, self.findings)
        self.act(old, self.findings)
        self.finish_fix(old, new)
        self.act(new)
        reply = "**Major:** `engine.py:14` The design is wrong because both writers own the same row.\nVERDICT: FAIL"
        self.assertIn("at most two ordered tickets", self.act(new, reply))
        self.park.assert_not_called()


if __name__ == "__main__":
    unittest.main()
