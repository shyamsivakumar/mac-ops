import argparse
import json
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO = "shyamsivakumar/mac-ops"
REF = f"{REPO}#7"
HEAD = "a" * 40
KEY = f"gate:{REF}:{HEAD}"
MODEL = {"instanceId": "codex", "model": "fixture"}
SETTINGS = {"key": "MO", "projectId": "fixture"}
THREAD = "fixture-thread"


class AfterLaunchTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"cap": 10, "repos": {REPO: SETTINGS}}))
        self.calls = self.root / "actor-arguments"
        self.actor = self.root / "actor"
        self.actor.write_text(
            '#!/bin/sh\nprintf "%s %s %s\\n" "$1" "$2" "$3" >> "$FAKE_ACTOR_ARGUMENTS"\n'
            'if [ "$2" = "shyamsivakumar/mac-ops#8" ]; then exit 17; fi\n'
        )
        self.actor.chmod(0o700)
        stack.enter_context(patch.dict("os.environ", {
            "COORDQ_DIR": str(self.root), "COORDQ_GATE_ACT": str(self.actor),
            "COORD_JOURNAL_DIR": str(self.root), "COORDQ_TICKETS_CONFIG": str(self.config),
            "COORD_INBOX_HOOK": "off", "FAKE_ACTOR_ARGUMENTS": str(self.calls),
        }))
        self.q = load_coordq()
        self.args = self.q.gate_args(SETTINGS, REPO, 1631, 7, HEAD, False, MODEL)
        for name, value in {"kill_switch_on": False, "live": 0, "active_thread_ids": {THREAD},
                            "launch_statuses": {}, "reviewer_cooling": False, "live_runner": None,
                            "queued_gate_refusal": None, "flush_provider_blocks": None}.items():
            stack.enter_context(patch.object(self.q, name, return_value=value))
        stack.enter_context(patch.object(self.q, "rebalance_launch_args", side_effect=lambda args, *a, **kw: args))
        stack.enter_context(patch.object(self.q, "t3_call", side_effect=AssertionError("live T3 call")))
        stack.enter_context(redirect_stdout(StringIO()))
        self.launch = stack.enter_context(patch.object(self.q, "call", side_effect=self.fake_launch))
        self.children = []
        self.Popen = subprocess.Popen
        stack.enter_context(patch.object(self.q.subprocess, "Popen", side_effect=self.spawn))
        self.addCleanup(self.reap_children)

    def fake_launch(self, tool, args, *_unused, **_kwargs):
        self.assertEqual(tool, "t3_thread_launch")
        with self.q.Lock(True):
            queue = self.q.load()
            queue["changed_during_launch"] = True
            self.q.save(queue)
        return 0, json.dumps({"thread": {"threadId": THREAD}})

    def spawn(self, argv, **kwargs):
        queue = self.q.load()
        self.assertEqual(queue["items"], [])
        self.assertEqual(queue["started"][-1]["thread"], THREAD)
        self.assertEqual(self.q.load_receipts()[KEY], THREAD)
        self.assertTrue(kwargs["start_new_session"])
        child = self.Popen(argv, **kwargs)
        self.children.append(child)
        return child

    def reap_children(self):
        for child in self.children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
                self.fail("afterLaunch worker did not exit")
        self.children.clear()

    def enqueue_gatekeep(self, args):
        event = {"kind": "candidate", "pr": REF, "head": HEAD, "key": KEY, "args": args}
        with ExitStack() as stack:
            for name, value in {"gate_candidates": [event], "lane_ledger": {}, "post_size_status": None,
                                "prereview_gate": True, "failed_gate_reviewer": None}.items():
                stack.enter_context(patch.object(self.q, name, return_value=value))
            stack.enter_context(patch.object(self.q.model_list, "is_blocked", return_value=False))
            stack.enter_context(patch.object(self.q.model_list, "blocked_lock", side_effect=nullcontext))
            stack.enter_context(patch.object(self.q.gh_gateway, "remaining_or_none", return_value={}))
            self.q.gatekeep_run(argparse.Namespace(dry_run=False), {"repos": {REPO: SETTINGS}}, REF)
        return self.q.load()

    def journal_rows(self, event):
        rows = [json.loads(line) for path in self.root.glob("events-*.jsonl")
                for line in path.read_text().splitlines()]
        return [row for row in rows if row["event"] == event]

    def test_gatekeep_queues_command_and_dispatch_starts_it_once_after_saving(self):
        queue = self.enqueue_gatekeep(self.args)
        self.assertEqual(queue["items"][0].get("afterLaunch"), [["gate-act", REF]])
        self.q.drain()
        self.q.drain()
        self.reap_children()
        self.launch.assert_called_once()
        self.assertEqual(self.calls.read_text().splitlines(), [f"act {REF} --after={THREAD}"])
        self.assertTrue(self.q.load()["changed_during_launch"])
        self.assertEqual(len(self.journal_rows("launched")), 1)
        self.assertEqual(self.journal_rows("after_launch_failed"), [])

    def test_explicit_gate_queues_the_same_command(self):
        reply = subprocess.CompletedProcess([], 0, json.dumps({"state": "open", "head": {"sha": HEAD}}))
        with patch.object(self.q.gh_gateway, "run", return_value=reply), patch.object(
            self.q, "read_live_login", return_value="fixture"
        ), patch.object(self.q, "gate_request", return_value=(KEY, self.args, [])):
            self.q.cmd_gate(argparse.Namespace(config=self.config, ref=REF))
        self.assertEqual(self.q.load()["items"][0].get("afterLaunch"), [["gate-act", REF]])

    def test_launcher_merge_and_vote_have_no_command(self):
        args = self.q.gate_args(SETTINGS, "shyamsivakumar/fixture", 1631, 7, HEAD, False, MODEL)
        fields = self.q._gate_receipt_fields(args)
        self.assertEqual(fields["brief:"], "launcher-merges")
        self.assertEqual(fields.get("afterLaunch"), [])
        vote = {**self.args, "clientRequestId": KEY.replace("gate:", "vote:", 1) + ":2"}
        self.assertEqual(self.q._gate_receipt_fields(vote).get("afterLaunch"), [])

    def test_legacy_m1_gate_item_gets_a_command(self):
        queue = self.enqueue_gatekeep(self.args)
        queue["items"][0].pop("afterLaunch", None)
        self.q.save(queue)
        self.q.drain()
        self.reap_children()
        self.assertEqual(self.calls.read_text().splitlines(), [f"act {REF} --after={THREAD}"])

    def test_exit_and_bad_command_are_journaled_and_other_commands_run(self):
        queue = self.enqueue_gatekeep(self.args)
        queue["items"][0]["afterLaunch"] = [["gate-act", f"{REPO}#8"], ["unregistered"], ["gate-act", REF]]
        self.q.save(queue)
        self.q.drain()
        self.q.drain()
        self.reap_children()
        self.launch.assert_called_once()
        self.assertEqual(self.q.load_receipts()[KEY], THREAD)
        self.assertEqual(self.q.load()["items"], [])
        self.assertCountEqual(self.calls.read_text().splitlines(), [
            f"act {REPO}#8 --after={THREAD}", f"act {REF} --after={THREAD}",
        ])
        failed = self.journal_rows("after_launch_failed")
        self.assertCountEqual([row["data"]["reason"] for row in failed], [
            "gate-act exited 17", "unknown afterLaunch command",
        ])
        self.assertTrue(all((row["item"], row["thread"], row["head"]) == (1, THREAD, HEAD) for row in failed))

    def test_missing_actor_is_journaled_without_relaunch(self):
        self.enqueue_gatekeep(self.args)
        self.actor.unlink()
        self.q.drain()
        self.q.drain()
        self.reap_children()
        self.launch.assert_called_once()
        self.assertEqual(self.q.load_receipts()[KEY], THREAD)
        self.assertEqual([row["thread"] for row in self.journal_rows("after_launch_failed")], [THREAD])

    def test_bad_launch_reply_does_not_start_command(self):
        self.enqueue_gatekeep(self.args)
        self.launch.side_effect = None
        self.launch.return_value = (0, "{}")
        self.q.drain()
        self.launch.assert_called_once()
        self.assertEqual(self.children, [])
        self.assertEqual(self.q.load_receipts(), {})
        self.assertEqual(self.journal_rows("launched"), [])
