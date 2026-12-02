import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

OVERNIGHT = Path(__file__).resolve().parents[1] / "coordinator" / "overnight"
sys.path.insert(0, str(OVERNIGHT))
import lane_driver as lane  # noqa: E402

REPO = "shyamsivakumar/mac-ops"
THREAD = "mcp:launch:proof"
HEAD = "a" * 40
PR = 20


class DeadRunSettlesProof(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.decisions = self.root / "decisions.json"
        self.owner = self.root / "mac-ops-owner.json"
        self.decisions.write_text('{"items": []}')
        self.thread = {"threadId": THREAD, "title": "fixture", "worktreePath": "/fixture",
                       "status": "failed", "pullRequests": [{"repository": REPO, "number": PR}]}
        self.prs = {PR: self.pr("OPEN")}
        self.settled = []
        self.ledger = {}
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.root / "journal"),
            "COORD_INBOX_HOOK": "off",
            "COORDINATOR_OWNER_BOARD": str(self.owner),
        }))
        patches.enter_context(patch.multiple(
            lane, DRY=False, DECISIONS_PATH=str(self.decisions), LANE_REPOS=[REPO],
            CFG={REPO: {"key": "MO", "projectId": "fixture"}}, PATHS={REPO: "mac-ops"},
        ))
        patches.enter_context(patch.object(lane.alarms, "MUTE_PATH", str(self.root / "mute.json")))
        patches.enter_context(patch.object(lane, "t3", side_effect=self.t3))
        patches.enter_context(patch.object(lane, "last_reply", return_value=""))
        patches.enter_context(patch.object(lane, "stall_receipts", return_value={f"ticket:{REPO}#7:a1": THREAD}))
        patches.enter_context(patch.object(lane, "open_prs", return_value={}))
        patches.enter_context(patch.object(lane, "read_json", side_effect=self.read_json))
        patches.enter_context(patch.object(lane, "dead_run_model", return_value={"model": "fixture"}))
        patches.enter_context(patch.object(
            lane, "run", side_effect=AssertionError("settled or unread work must not relaunch"),
        ))

    def t3(self, tool, args):
        if tool == "t3_thread_list":
            statuses = args.get("statuses")
            return {"threads": [self.thread] if statuses is None or self.thread["status"] in statuses else []}
        if tool == "t3_thread_read":
            return {"thread": self.thread}
        if tool == "t3_thread_organize":
            self.assertEqual(args, {"threadId": THREAD, "action": "settle"})
            self.settled.append(args["threadId"])
            return {"sequence": 1}
        self.fail(f"unexpected T3 call {tool}")

    def pr(self, state, number=PR):
        return {"number": number, "state": state, "headRefOid": HEAD,
                "headRefName": "fixture", "baseRefName": "main", "body": f"Builder check: PASS {HEAD}"}

    def read_json(self, args, **_kwargs):
        if args[:3] == ["gh", "issue", "view"]:
            return {"state": "OPEN"}
        self.assertEqual(args[:3], ["gh", "pr", "view"])
        result = self.prs[int(args[3])]
        if isinstance(result, Exception):
            raise result
        return result

    def pass_once(self):
        out = io.StringIO()
        with redirect_stdout(out):
            lane.recover_dead_runs(self.ledger, [REPO])
        self.ledger = json.loads(json.dumps(self.ledger))
        return out.getvalue()

    def items(self, path=None):
        path = path or self.owner
        return json.loads(path.read_text())["items"] if path.exists() else []

    def events(self, name):
        return [
            event for path in (self.root / "journal").glob("events-*.jsonl")
            for event in map(json.loads, path.read_text().splitlines())
            if event["event"] == name
        ]

    def test_three_passes_report_once_then_closed_settles_silently(self):
        passes = [self.pass_once() for _ in range(3)]
        self.assertIn("open PR head cannot be compared", passes[0])
        self.assertEqual(passes[1:], ["", ""])
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.items()[0]["owner"], lane.alarms.OWNER_SESSION)
        self.assertEqual(len(self.events("alarm_raised")), 1)
        self.assertFalse(self.settled)
        self.prs[PR] = self.pr("CLOSED")
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(self.settled, [THREAD])
        self.assertEqual(self.items(), [])

    def test_failed_and_malformed_pr_reads_retry_without_printing_again(self):
        self.prs[PR] = subprocess.TimeoutExpired(["gh", "pr", "view"], 1)
        self.assertIn("state unread", self.pass_once())
        self.prs[PR] = {"state": None}
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(len(self.events("alarm_raised")), 1)
        self.assertFalse(self.settled)
        self.prs[PR] = self.pr("MERGED")
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(self.settled, [THREAD])

    def test_expiry_cannot_settle_a_second_open_comparable_pr(self):
        with patch.object(lane.time, "time", return_value=1000) as clock:
            self.assertIn("open PR head cannot be compared", self.pass_once())
            self.prs[PR + 1] = self.pr("OPEN", PR + 1)
            self.thread["pullRequests"].append({"repository": REPO, "number": PR + 1, "headSha": HEAD})
            clock.return_value += 24 * 3600
            self.assertEqual(self.pass_once(), "")
            self.assertFalse(self.settled)
            self.prs[PR + 1] = self.pr("MERGED", PR + 1)
            self.assertEqual(self.pass_once(), "")
        self.assertEqual(self.settled, [THREAD])
        self.assertEqual(self.items(), [])

    def test_failed_board_publication_retries_without_a_second_report(self):
        self.owner.write_text("broken board")
        self.assertIn("open PR head cannot be compared", self.pass_once())
        self.assertEqual(self.events("alarm_raised"), [])
        self.owner.write_text('{"items": []}')
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(len(self.events("alarm_raised")), 1)

    def test_board_cleanup_retries_after_the_thread_has_disappeared(self):
        self.pass_once()
        active_card = self.owner.read_text()
        self.owner.write_text("broken board")
        self.prs[PR] = self.pr("CLOSED")
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(self.settled, [THREAD])
        self.thread["settled"] = True
        self.owner.write_text(active_card)
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(self.items(), [])
        self.assertEqual(len(self.events("alarm_withdrawn")), 1)

    def test_completed_builder_with_a_linked_pr_settles_on_close(self):
        self.thread["status"] = "completed"
        self.assertEqual(self.pass_once(), "")
        self.assertFalse(self.settled)
        self.prs[PR] = self.pr("CLOSED")
        self.assertEqual(self.pass_once(), "")
        self.assertEqual(self.settled, [THREAD])

    def test_closed_snapshot_race_does_not_print_gate_wait_or_leave_builder(self):
        self.prs[PR] = self.pr("CLOSED")
        snapshot = {"repos": {REPO: {"prs": [self.pr("OPEN")], "issues": []}}}
        with patch.object(lane, "SNAPSHOT", snapshot), patch.object(
            lane, "builder_thread", return_value=(None, THREAD),
        ):
            self.assertIsNone(lane.act_on_pr(REPO, PR, self.ledger))
        self.assertEqual(self.settled, [THREAD])

    def test_ledgerless_gate_round_withdraws_and_can_raise_again(self):
        item = lane.gate_round_item(REPO, PR, HEAD)
        lane.publish_decision(item)
        self.assertTrue(lane.clear_gate_round_decision(REPO, PR, self.ledger))
        self.assertEqual(self.items(), [])
        self.assertEqual(len(self.events("alarm_withdrawn")), 1)
        lane.publish_decision(item)
        self.assertEqual(len(self.events("alarm_raised")), 2)

    def test_stall_recovery_withdraws_on_first_healthy_pass(self):
        loader = SourceFileLoader("overnight_dead_settles_proof", str(OVERNIGHT / "overnight"))
        runner = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(runner)
        state = runner.stall.new_state()
        event = runner.stall.board(state, False, 1, cap=1)
        runner.stall_records(self.root, [event], str(self.decisions), state)
        self.assertEqual(len(self.items()), 1)
        runner.stall.board(state, True, 1)
        runner.stall_records(self.root, [], str(self.decisions), state)
        self.assertEqual(self.items(), [])
        self.assertEqual(len(self.events("alarm_withdrawn")), 1)
