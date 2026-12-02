"""Two lane passes over the same board queue each message once.

The lane driver is replayed against the real queue logic: the `coordq
start` the driver makes is handed to the loaded coordq module, and the
queue's refusal comes back to the driver as a skip. The second pass runs
with an empty ledger, because the queue is the record that has to hold
when a pass dies before it saves one.
"""

import argparse
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

ROOT = Path(__file__).resolve().parents[1]
LANE_DIR = ROOT / "coordinator" / "overnight"
REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.q = load_coordq()
        self.q.DIR = self.tmp.name
        self.q.cap = lambda: 6
        self.q.live = lambda: 6
        # A send holds no slot, so a queued message waits where the replay can
        # count it only because the dispatcher is stubbed.
        self.q.drain = lambda: None
        self.q.save({"next": 1, "items": []})
        if str(LANE_DIR) not in sys.path:
            sys.path.insert(0, str(LANE_DIR))
        if "lane_driver" in sys.modules:
            self.lane = sys.modules["lane_driver"]
        else:
            loader = SourceFileLoader("lane_driver", str(LANE_DIR / "lane_driver.py"))
            spec = importlib.util.spec_from_loader("lane_driver", loader)
            self.lane = importlib.util.module_from_spec(spec)
            loader.exec_module(self.lane)
            sys.modules["lane_driver"] = self.lane

    def queue_start(self, cmd):
        """Hand the driver's coordq start to the real queue."""
        payload = json.loads(cmd[2])
        options = cmd[3:]
        title = options[options.index("--title") + 1] if "--title" in options else None
        tool = options[options.index("--tool") + 1] if "--tool" in options else None
        priority = int(options[options.index("--priority") + 1]) if "--priority" in options else 0
        args = argparse.Namespace(args=json.dumps(payload), title=title,
                                  priority=priority, tool=tool, action_key=None)
        err = io.StringIO()
        with patch.object(self.q, "read_rules", return_value="rules"), redirect_stderr(err):
            try:
                with redirect_stdout(io.StringIO()):
                    self.q.cmd_start(args)
            except SystemExit as exc:
                out = err.getvalue()
                raise subprocess.CalledProcessError(1, cmd, output="", stderr=out) from None
        return "queued"

    def snapshot(self, prs):
        return {"repos": {REPO: {"prs": prs, "issues": [{"number": 10, "labels": []}]}}}

    def pr(self, number=20, head=HEAD, body=None):
        body = f"Refs #10\nBuilder check: PASS {head}" if body is None else body
        return {"number": number, "state": "OPEN", "headRefOid": head, "body": body,
                "mergeable": "MERGEABLE", "isDraft": False, "statusCheckRollup": []}

    def pass_once(self, ledger, prs, verdict="FAIL", builder="live-builder",
                  status="running", reply="finding\nVERDICT: FAIL"):
        commands = []

        def run(cmd, timeout=150):
            commands.append(cmd)
            if cmd[:2] == ["gh", "pr"] and "view" in cmd:
                return json.dumps({"number": 20, "state": "OPEN",
                                   "headRefName": "builder/fixture", "baseRefName": "main"})
            if cmd[0] == self.lane.COORDQ:
                return self.queue_start(cmd)
            raise AssertionError(f"unexpected command: {cmd}")

        def threads(tool, args):
            if tool == "t3_thread_read":
                if args.get("threadId") == "live-builder":
                    fixer = self.lane.model_list.first_available("fix")["selection"]
                    return {"thread": {"providerInstanceId": fixer["instanceId"], "model": fixer["model"],
                                       "status": status, "sendable": True}}
            if tool == "t3_thread_organize":
                return {}
            raise AssertionError(f"unexpected T3 call: {tool}")

        with patch.object(self.lane, "CFG", {REPO: {"key": "MO", "projectId": "fixture"}}), \
             patch.object(self.lane, "LANE_REPOS", [REPO]), \
             patch.object(self.lane, "SNAPSHOT", self.snapshot(prs)), \
             patch.object(self.lane, "DRY", False), \
             patch.object(self.lane, "builder_thread", return_value=("10", builder)), \
             patch.object(self.lane, "gate_verdict", return_value=(verdict, {"threadId": "gate"}, reply)), \
             patch.object(self.lane, "claim_options", return_value=[]), \
             patch.object(self.lane, "run", run), patch.object(self.lane, "t3", threads), \
             patch.dict(self.lane.PASS_PRS, {REPO: {
                 pr["number"]: {**pr, "headRefName": "builder/fixture", "baseRefName": "main"}
                 for pr in prs}}, clear=True):
            return self.lane.act_on_pr(REPO, 20, ledger), commands

    def items(self):
        return [(item["title"], item["tool"]) for item in self.q.load()["items"]]

    def title(self, head=HEAD, action="gate findings"):
        """The title the lane gives one head's message for one pull request."""
        return f"MO#20 {action} {head}"

    def test_two_passes_over_the_same_board_queue_one_findings_message(self):
        prs = [self.pr()]
        first, _ = self.pass_once({}, prs)
        self.assertTrue(first.startswith("#20 fix: "), first)
        self.assertEqual(self.items(), [(self.title(), "t3_thread_launch")])
        # The second pass has no ledger record: the queue is what holds.
        second, _ = self.pass_once({}, prs)
        self.assertIn("already holds this message", second)
        self.assertEqual(self.items(), [(self.title(), "t3_thread_launch")])

    def test_a_second_head_is_not_refused_while_the_first_is_queued(self):
        first, _ = self.pass_once({}, [self.pr(head=HEAD)])
        second, _ = self.pass_once({}, [self.pr(head="b" * 40)])
        self.assertTrue(first.startswith("#20 fix: "), first)
        self.assertTrue(second.startswith("#20 fix: "), second)
        self.assertEqual(self.items(), [(self.title(HEAD), "t3_thread_launch"),
                                        (self.title("b" * 40), "t3_thread_launch")])

    def test_two_heads_with_one_prefix_are_two_messages(self):
        first, second = "a" * 8 + "1" * 32, "a" * 8 + "2" * 32
        self.assertTrue(self.pass_once({}, [self.pr(head=first)])[0].startswith("#20 fix: "))
        after, _ = self.pass_once({}, [self.pr(head=second)])
        self.assertTrue(after.startswith("#20 fix: "), after)
        self.assertEqual(self.items(), [(self.title(first), "t3_thread_launch"),
                                        (self.title(second), "t3_thread_launch")])

    def test_a_message_whose_thread_finished_goes_out_again(self):
        self.q.save({"next": 2, "items": [], "started": [{
            "id": 1, "title": self.title(), "target": f"fix:{REPO}#20:{HEAD}",
            "thread": "fixer-1", "actionKey": "", "at": self.q.time.time()}]})
        with patch.object(self.q, "active_thread_ids", return_value=set()):
            again, _ = self.pass_once({}, [self.pr()])
        self.assertTrue(again.startswith("#20 fix: "), again)
        self.assertEqual(self.items(), [(self.title(), "t3_thread_launch")])

    def test_a_new_head_goes_out_once_the_builder_stopped(self):
        self.q.save({"next": 2, "items": [], "started": [{
            "id": 1, "title": self.title(), "target": f"fix:{REPO}#20:{HEAD}",
            "thread": "fixer-1", "actionKey": "", "at": self.q.time.time()}]})
        with patch.object(self.q, "active_thread_ids", return_value={"fixer-1"}):
            same_head, _ = self.pass_once({}, [self.pr()])
            other_head, _ = self.pass_once({}, [self.pr(head="b" * 40)])
        self.assertIn("already holds this message", same_head)
        self.assertTrue(other_head.startswith("#20 fix: "), other_head)
        self.assertEqual(self.items(), [(self.title("b" * 40), "t3_thread_launch")])

    def test_findings_already_with_a_running_builder_are_not_sent_again(self):
        head = self.pr()["headRefOid"]
        ledger = {f"fix:{REPO}#20:{head}": "started #1"}
        result, commands = self.pass_once(ledger, [self.pr()], status="running")
        self.assertTrue(result.startswith("skip "), result)
        self.assertEqual([c for c in commands if c[0] == self.lane.COORDQ], [])

    def test_dropped_fix_and_check_actions_repick_with_fresh_thread(self):
        head = self.pr()["headRefOid"]
        self.q.save({"next": 9, "items": [], "failed": [
            {"id": 7, "tool": "t3_thread_send", "title": "MO#20 gate findings"},
            {"id": 8, "tool": "t3_thread_send", "title": "MO#20 check"},
        ]})
        ledger = {f"fix:{REPO}#20:{head}": "queued #7"}
        with patch.object(self.lane, "QUEUE", self.q.path("queue.json")):
            res, _ = self.pass_once(ledger, [self.pr()], builder="", reply="Major: fix foo\nVERDICT: FAIL")
        self.assertIn("dropped retry", res)
        queued = self.q.load()["items"][-1]
        self.assertEqual(queued["tool"], "t3_thread_launch")
        self.assertIn("Major: fix foo", queued["args"]["message"])
        self.assertEqual(queued["args"]["clientRequestId"], f"fix:{REPO}#20:{head}:retry7")
        self.assertEqual(queued["args"]["workspaceStrategy"],
                         {"type": "worktree", "baseRef": "origin/builder/fixture", "startFromOrigin": True})
        check_ledger = {f"check:{REPO}#20:{head}": "queued #8"}
        pr_no_check = self.pr(body="Refs #10\n")
        with patch.object(self.lane, "QUEUE", self.q.path("queue.json")), \
                patch.object(self.lane, "branch_on_origin", return_value=True):
            res2, _ = self.pass_once(check_ledger, [pr_no_check], builder="")
        self.assertIn("dropped retry", res2)
        queued2 = self.q.load()["items"][-1]
        self.assertEqual(queued2["tool"], "t3_thread_launch")
        self.assertEqual(queued2["args"]["clientRequestId"], f"check:{REPO}#20:{head}:retry8")

    def test_coordq_cmd_fix_launches_fresh_fixer_and_repicks_dropped_head(self):
        head = self.HEAD if hasattr(self, "HEAD") else HEAD
        key = f"fix:{REPO}#20:{head}"
        self.q.save({"next": 5, "items": [], "failed": [{"id": 4, "tool": "t3_thread_send"}],
                     "fixedHeads": {key: 4}})
        receipts = Path(self.tmp.name) / "dispatch-receipts.json"
        receipts.write_text(json.dumps({f"gate:{REPO}#20:{head}": "gate-1"}))
        tickets = Path(self.tmp.name) / "tickets.json"
        tickets.write_text(json.dumps({"repos": {REPO: {"key": "MO", "projectId": "proj-1"}}}))
        pr_json = json.dumps({"state": "open", "head": {"sha": head, "ref": "builder/fixture"}, "body": ""})
        gate_json = json.dumps({"items": [{"type": "assistant_message", "text": "Major: fix bar\nVERDICT: FAIL"}]})
        fake_gh = type("R", (), {"returncode": 0, "stdout": pr_json, "stderr": ""})()
        fixer = {"selection": {"instanceId": "codex", "model": "gpt-5.4"}}
        with patch.object(self.q, "TICKETS_CONFIG", str(tickets)), \
                patch.object(self.q.gh_gateway, "run", return_value=fake_gh), \
                patch.object(self.q, "call", return_value=(0, gate_json)), \
                patch.object(self.q.model_list, "first_available", return_value=fixer), \
                redirect_stdout(io.StringIO()):
            self.q.cmd_fix(argparse.Namespace(ref=f"{REPO}#20"))
        loaded = self.q.load()
        self.assertEqual(loaded["fixedHeads"][key], 5)
        item = loaded["items"][-1]
        self.assertEqual(item["tool"], "t3_thread_launch")
        self.assertEqual(item["args"]["clientRequestId"], f"{key}:retry4")
        self.assertIn("Major: fix bar", item["args"]["message"])
        self.assertEqual(item["args"]["workspaceStrategy"],
                         {"type": "worktree", "baseRef": "origin/builder/fixture", "startFromOrigin": True})
        # Verify rev-parse HEAD before --abbrev-ref HEAD reuses matching existing_worktree and rejects stale HEAD
        pr_obj = json.loads(pr_json)
        th_done = json.dumps({"thread": {"status": "completed", "worktreePath": "/tmp/wt"}})
        with patch.object(self.q, "TICKETS_CONFIG", str(tickets)), \
                patch.object(self.q.model_list, "first_available", return_value=fixer), \
                patch.object(self.q, "call", return_value=(0, th_done)), \
                patch.object(self.q.subprocess, "check_output", return_value=f".git/worktrees/w\n/repo/.git\n{head}\nbuilder/fixture\n") as co:
            args_ok, _ = self.q._fresh_fix_args(REPO, 20, head, pr_obj, "b-1", "msg", key)
            self.assertEqual(co.call_args[0][0][3:], ["rev-parse", "--git-dir", "--git-common-dir", "HEAD", "--abbrev-ref", "HEAD"])
            self.assertEqual(args_ok["workspaceStrategy"], {"type": "existing_worktree", "worktreePath": "/tmp/wt"})
        with patch.object(self.q, "TICKETS_CONFIG", str(tickets)), \
                patch.object(self.q.model_list, "first_available", return_value=fixer), \
                patch.object(self.q, "call", return_value=(0, th_done)), \
                patch.object(self.q.subprocess, "check_output", return_value=".git/worktrees/w\n/repo/.git\n" + "0" * 40 + "\nbuilder/fixture\n"):
            args_stale, _ = self.q._fresh_fix_args(REPO, 20, head, pr_obj, "b-1", "msg", key)
            self.assertEqual(args_stale["workspaceStrategy"],
                             {"type": "worktree", "baseRef": "origin/builder/fixture", "startFromOrigin": True})

    def test_a_closed_pull_request_gets_no_message(self):
        pr = self.pr(body="Refs #10")
        pr["state"] = "CLOSED"
        result, commands = self.pass_once({}, [pr])
        self.assertIsNone(result)
        self.assertEqual([c for c in commands if c[0] == self.lane.COORDQ], [])

    def test_a_superseded_pull_request_gets_no_message(self):
        # A newer pull request for the same ticket carries the work now.
        prs = [self.pr(number=20), self.pr(number=21, head="c" * 40)]
        result, commands = self.pass_once({}, prs)
        self.assertTrue(result.startswith("skip #20: superseded"), result)
        self.assertEqual([c for c in commands if c[0] == self.lane.COORDQ], [])


if __name__ == "__main__":
    unittest.main()
