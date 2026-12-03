import argparse
import importlib
import importlib.machinery
import importlib.util
import json
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

REPO = "shyamsivakumar/alpha-agent"
HEAD = "1db42739" + "a" * 32
ACT = f"overnight act {REPO}#675"
CONFIG = {REPO: {"key": "AT", "macPublisher": False}}


def load_overnight():
    path = Path(__file__).resolve().parents[1] / "coordinator/overnight/overnight"
    loader = importlib.machinery.SourceFileLoader("overnight_held_ticket", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class BoardHeldTicketProof(unittest.TestCase):
    def read_board(self, labels, *, body="Refs #414", extra_issues=(), stage="started", action_only=False, verdict=""):
        board = load_overnight()
        ticket = {"number": 414, "title": "AT-52 Login and alerts", "body": "Spec"}
        issue_rows = [ticket | {"labels": labels}, *extra_issues]
        board_ticket = ticket | {"repo": REPO, "key": "AT-52", "stage": stage}
        pull = {"number": 675, "title": "AT-52 Login and alerts", "body": body,
                "headRefOid": HEAD, "isDraft": False, "mergeable": "MERGEABLE"}
        receipts = {f"ticket:{REPO}#414:a1": "builder"}
        if verdict:
            pull["body"] += f"\nBuilder check: PASS {HEAD}"
            receipts[f"gate:{REPO}#675:{HEAD}"] = "gate"

        def run(argv, *args, **kwargs):
            if argv[1:3] == ["issue", "list"]:
                if labels == "unreadable":
                    raise board.RepoError("fixture issue list unavailable")
                return json.dumps(issue_rows)
            if argv[1:3] == ["pr", "list"]:
                return json.dumps([pull])
            if argv[1:3] == ["call", "t3_thread_list"]:
                return '{"threads":[]}'
            self.fail(f"unexpected external call: {argv[:3]}")

        with patch.multiple(
            board,
            load_config=Mock(return_value={"repos": CONFIG}),
            policy_snapshot=Mock(return_value={}),
            read_board=Mock(return_value=([board_ticket], False)),
            read_decisions=Mock(return_value=(Path("fixture"), ["Decisions"])),
            read_receipts=Mock(return_value=(receipts, "")),
            read_queue_state=Mock(return_value={"gatedHeads": set(), "queuedTickets": set(), "error": ""}),
            read_live_threads=Mock(return_value={"ids": set(), "keys": set(), "error": ""}),
            read_all_checks=Mock(return_value={(REPO, 675): ([], "")}),
            read_gate_report=Mock(return_value=(verdict, "gate report", "")),
            read_thread_messages=Mock(return_value=("", [], 0)),
            tick_alarm=Mock(return_value={}),
            run=Mock(side_effect=run),
            emit=Mock(),
        ), patch.object(board.gh_gateway, "remaining_or_none", return_value=None), patch.dict(
            importlib.import_module("lane_driver").CFG, CONFIG, clear=True
        ):
            self.assertEqual(board.cmd_board(argparse.Namespace(deadline=60, action=action_only)), 0)
            payload = json.loads(board.emit.call_args.args[0])
        return [row for row in payload["items"] if row["kind"] == "pull-request"]

    def assert_held(self, row, stage):
        self.assertEqual((row["state"], row["action"], row["actionCommand"]),
                         ("held", "none", ""), row)
        self.assertEqual(row["issue"], 414)
        self.assertEqual(row["actionReason"], f"held: ticket #414 is {stage}")

    def test_backlog_pr_loses_check_command_and_started_pr_keeps_it(self):
        held, = self.read_board([{"name": "stage:backlog"}], stage="backlog")
        self.assert_held(held, "stage:backlog")
        self.assertEqual(self.read_board([{"name": "stage:backlog"}], stage="backlog", action_only=True), [])
        started, = self.read_board([{"name": "stage:started"}], action_only=True)
        self.assertEqual((started["state"], started["action"], started["actionCommand"]),
                         ("check-missing", "check", ACT))

    def test_hold_wins_over_gate_verdict_and_duplicate_stage(self):
        labels = [{"name": "stage:started"}, {"name": "stage:hold"}]
        for verdict in ("PASS", "FAIL"):
            with self.subTest(verdict=verdict):
                held, = self.read_board(labels, stage=None, verdict=verdict)
                self.assert_held(held, "stage:hold")
                self.assertEqual(held["gate"], verdict.lower())

    def test_multiple_refs_follow_open_ticket_and_builder_receipt(self):
        for other_issues in ((), ({"number": 413, "labels": [{"name": "stage:started"}]},)):
            with self.subTest(open_first=bool(other_issues)):
                held, = self.read_board([{"name": "stage:hold"}], body="Refs #413\nRefs #414",
                                        extra_issues=other_issues)
                self.assert_held(held, "stage:hold")

    def test_unreadable_label_record_keeps_check_state(self):
        for labels in (None, [{"bad": "stage:hold"}], "unreadable"):
            with self.subTest(labels=labels):
                row, = self.read_board(labels)
                self.assertEqual((row["state"], row["action"], row["actionCommand"]),
                                 ("check-missing", "check", ACT))
                self.assertIn("ticket #414 was unreadable", row["actionReason"])

    def test_unreadable_ticket_keeps_existing_gate_fix_action(self):
        row, = self.read_board(None, stage=None, verdict="FAIL")
        self.assertEqual((row["state"], row["action"], row["actionCommand"]),
                         ("gate-fail", "fix", f"coordq fix {REPO}#675"))
        self.assertIn("ticket #414 was unreadable", row["actionReason"])

    def test_label_read_uses_fresh_stage_when_cached_stage_is_stale(self):
        board = load_overnight()
        ticket = {"repo": REPO, "number": 414, "title": "AT-52 Login and alerts", "body": "Spec"}
        cached = json.dumps([ticket | {"labels": [{"name": "stage:started"}]}])
        fresh = json.dumps([ticket | {"labels": [{"name": "stage:backlog"}]}])
        process = Mock(returncode=0)
        process.communicate.return_value = (fresh, "")
        labels = {}
        with patch.multiple(board.gh_gateway, cached=Mock(return_value=cached), store=Mock(), record=Mock()), \
             patch.object(board.subprocess, "Popen", return_value=process) as launch:
            _, unread, _ = board.read_bodies([ticket], time.monotonic() + 60, ticket_labels=labels)
        self.assertEqual(unread, [])
        self.assertEqual(labels[(REPO, 414)], [{"name": "stage:backlog"}])
        launch.assert_called_once()
        self.assertIn("number,title,body,labels", launch.call_args.args[0])
