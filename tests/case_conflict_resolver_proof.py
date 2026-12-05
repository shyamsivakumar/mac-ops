import json
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from tests.test_lane_snapshot_tolerance import load_lane


REPO = "shyamsivakumar/alpha-agent"
HEAD = "a" * 40
NEW_HEAD = "b" * 40
MODEL = {"instanceId": "proof", "model": "proof-fixer"}
PR = {"number": 667, "state": "OPEN", "isDraft": False, "mergeable": "CONFLICTING",
      "headRefOid": HEAD, "headRefName": "fix/667", "baseRefName": "main", "body": "Refs #468"}


class ConflictResolverProof(unittest.TestCase):
    def setUp(self):
        self.lane = lane = load_lane()
        self.pr = dict(PR)
        self.prs = {667: self.pr}
        self.ledger, self.dispatches = {}, []
        patches = ExitStack()
        self.addCleanup(patches.close)
        scratch = Path(patches.enter_context(tempfile.TemporaryDirectory()))
        self.decisions = scratch / "decisions.json"
        self.decisions.write_text('{"items": []}\n')
        for name, value in {
            "CFG": {REPO: {"key": "AT", "projectId": "alpha"}},
            "DECISIONS_PATH": str(self.decisions),
            "LANE_REPOS": [REPO], "DRY": False, "PASS_PRS": {},
            "SNAPSHOT": {"repos": {REPO: {"prs": [self.pr], "issues": [{"number": 468, "labels": []}]}}},
        }.items():
            patches.enter_context(patch.object(lane, name, value))
        for name, kwargs in {
            "open_prs": {"side_effect": lambda repo: self.prs},
            "read_json": {"return_value": {"state": "OPEN", "labels": []}},
            "builder_thread": {"return_value": ("468", "builder-667")},
            "gate_verdict": {"return_value": ("PASS", None, "")},
            "root_workspace": {"return_value": False},
            "branch_on_origin": {"return_value": True},
            "dropped_ledger_item": {"return_value": None},
            "journal_event": {},
            "clear_gate_round_decision": {"return_value": True},
            "publish_decision": {"return_value": "wrote"},
            "read_queue": {"return_value": {"items": []}},
            "t3": {"return_value": {"thread": {"status": "completed", "model": MODEL["model"],
                                              "providerInstanceId": MODEL["instanceId"]}}},
            "run": {"side_effect": self.dispatch},
        }.items():
            setattr(self, name, patches.enter_context(patch.object(lane, name, **kwargs)))
        self.fixer = patches.enter_context(patch.object(lane.model_list, "first_available",
                                                        return_value={"selection": MODEL}))

    def dispatch(self, command, **kwargs):
        self.assertEqual(command[:2], [self.lane.COORDQ, "start"])
        self.dispatches.append((json.loads(command[2]), command[3:]))
        return f"queued #{len(self.dispatches)}"

    def act(self):
        return self.lane.act_on_pr(REPO, 667, self.ledger)

    def test_pass_builder_gets_one_merge_request_for_each_head(self):
        self.ledger[f"check:{REPO}#667:{HEAD}"] = "queued #500"
        self.act()
        self.act()
        self.pr["headRefOid"] = NEW_HEAD
        self.act()
        self.assertEqual(len(self.dispatches), 2)
        for index, head in enumerate((HEAD, NEW_HEAD)):
            args, options = self.dispatches[index]
            self.assertEqual(args["threadId"], "builder-667")
            self.assertEqual(options[options.index("--tool") + 1], "t3_thread_send")
            self.assertIn(f"{REPO}#667:{head}", options[options.index("--action-key") + 1])
            self.assertIn("merge origin/main", args["message"])
            self.assertIn("both intents", args["message"])
            self.assertIn("latest open PR for ticket #468", args["message"])
            self.assertEqual(options[options.index("--title") + 1], f"AT#667 check {head}")
            self.assertIn("timeout 900 bash scripts/check.sh", args["message"])
            self.assertIn("push", args["message"])
            self.assertIn("Builder check: PASS <full new head sha>", args["message"])

    def test_fail_findings_and_merge_go_to_a_fresh_fixer_when_no_builder_exists(self):
        self.builder_thread.return_value = ("468", None)
        self.gate_verdict.return_value = ("FAIL", None, "[major] one.py:12 Keep both records.\n"
                                                       "[major] two.py:7 Preserve the second entry.\nVERDICT: FAIL")
        self.act()
        self.act()
        self.assertEqual(len(self.dispatches), 1)
        args, _ = self.dispatches[0]
        self.assertEqual(args["workspaceStrategy"],
                         {"type": "worktree", "baseRef": "origin/fix/667", "startFromOrigin": True})
        self.assertIn("merge origin/main", args["message"])
        self.assertIn("Keep both records.", args["message"])
        self.assertIn("Preserve the second entry.", args["message"])
        self.t3.assert_not_called()

    def test_newer_open_pr_supersedes_even_a_conflicting_pass(self):
        self.lane.SNAPSHOT["repos"][REPO]["prs"].append(dict(self.pr, number=668))
        self.assertIn("superseded", self.act())
        self.assertEqual(self.dispatches, [])

    def test_supersession_cancels_only_the_pending_conflict_item(self):
        self.act()
        _, options = self.dispatches[0]
        key = options[options.index("--action-key") + 1]
        self.read_queue.return_value = {"items": [{"id": 1, "actionKey": key}, {"id": 2, "actionKey": "other"}]}
        self.run.side_effect = None
        self.lane.SNAPSHOT["repos"][REPO]["prs"].append(dict(self.pr, number=668))
        self.assertIn("superseded", self.act())
        self.run.assert_called_with([self.lane.COORDQ, "drop", "1"])
        self.assertNotIn(key, self.ledger)

    def test_conflicting_fail_at_the_round_cap_uses_the_existing_hold(self):
        self.ledger[f"rounds:{REPO}#667"] = {"count": self.lane.GATE_ROUND_CAP - 1, "head": NEW_HEAD}
        self.gate_verdict.return_value = ("FAIL", None, "[major] one.py:12 Fix the issue.\nVERDICT: FAIL")
        self.assertIn("no fix round", self.act())
        self.assertEqual(self.ledger[f"roundcap:{REPO}#667"]["head"], HEAD)
        self.assertEqual(self.dispatches, [])

    def test_split_gate_raises_its_decision_without_conflict_dispatch(self):
        self.gate_verdict.return_value = ("SPLIT", None, "")
        self.assertIn("gate PASS and FAIL", self.act())
        self.publish_decision.assert_called_once()
        self.assertEqual(self.dispatches, [])

    def test_unreadable_thread_skips_then_retries_next_pass(self):
        for reply in ({}, [], {"thread": {"status": {}}}, subprocess.TimeoutExpired("t3mcp", 1)):
            with self.subTest(reply=reply):
                self.t3.side_effect = [reply]
                self.assertIn("builder thread could not be read", self.act())
                self.assertEqual(self.dispatches, [])
                self.assertEqual(self.ledger, {})
        self.t3.side_effect = None
        self.act()
        self.assertEqual(len(self.dispatches), 1)

    def test_unreadable_pr_skips_without_dispatch(self):
        self.prs.clear()
        self.read_json.side_effect = RuntimeError("PR read failed")
        self.assertIn("skip #667", self.act())
        self.assertEqual(self.dispatches, [])
        self.t3.assert_not_called()

    def test_waiting_gate_can_finish_with_findings(self):
        self.gate_verdict.return_value = ("running", None, "")
        self.assertIn("gate running", self.act())
        self.assertEqual(self.dispatches, [])
        self.gate_verdict.return_value = ("FAIL", None, "[major] lane.py:7 Keep state.\nVERDICT: FAIL")
        self.act()
        self.assertIn("Keep state.", self.dispatches[0][0]["message"])

    def test_a_floor_wait_cannot_send_for_a_changed_head_or_cleared_conflict(self):
        for field, value, reason in (
            ("headRefOid", NEW_HEAD, "PR head or draft status changed"),
            ("mergeable", "MERGEABLE", "PR is no longer conflicting"),
        ):
            with self.subTest(field=field):
                fixes = {}
                with patch.object(self.lane._WORKER_CANCEL, "floor_fixes", fixes, create=True):
                    self.assertIn("deferred", self.act())
                _, head, key, thread, message, title, worktree = fixes[REPO, 667]
                self.pr[field] = value
                result = self.lane.send(thread, message, title, self.ledger, key, repo=REPO, pr_number=667,
                                        expected_head=head, worktree_only=worktree, force_fresh=True)
                self.assertIn(reason, result)
                self.assertEqual(self.dispatches, [])
                self.pr[field] = PR[field]

    def test_a_newer_pr_arriving_during_the_floor_wait_suppresses_the_old_pr(self):
        fixes = {}
        with patch.object(self.lane._WORKER_CANCEL, "floor_fixes", fixes, create=True):
            self.assertIn("deferred", self.act())
        _, head, key, thread, message, title, worktree = fixes[REPO, 667]
        self.prs[668] = dict(self.pr, number=668)
        result = self.lane.send(thread, message, title, self.ledger, key, repo=REPO, pr_number=667,
                                expected_head=head, worktree_only=worktree, force_fresh=True)
        self.assertIn("superseded", result)
        self.assertEqual(self.dispatches, [])

    def test_queue_refusal_after_ledger_loss_keeps_one_dispatch(self):
        self.act()
        self.ledger.clear()
        _, options = self.dispatches[0]
        key = options[options.index("--action-key") + 1]
        self.run.side_effect = subprocess.CalledProcessError(
            1, ["coordq", "start"], stderr=f"refused: the action key {key} is already dispatched as coordq #1")
        self.assertIn("already recorded by the queue", self.act())
        self.assertEqual(len(self.dispatches), 1)
