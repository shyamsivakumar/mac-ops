import argparse
import hashlib
import json
import tempfile
import unittest
from contextlib import ExitStack, nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO = "shyamsivakumar/fixture"
PR = f"{REPO}#7"
HEAD = "a" * 40
BASE = "release/fixture"
KEY = f"gate:{PR}:{HEAD}:retarget"
MODEL = {"instanceId": "codex", "model": "fixture"}
SETTINGS = {"key": "MO", "projectId": "fixture", "proofOnOpen": True}
PROOF = "\n\nFixture proof captured before queueing."


class GateBriefAtEnqueueTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"cap": 10, "repos": {REPO: SETTINGS}}))
        stack.enter_context(patch.dict("os.environ", {"COORDQ_TICKETS_CONFIG": str(self.config),
                                                      "COORD_JOURNAL_DIR": str(self.root)}))
        self.q = load_coordq()
        self.q.DIR = str(self.root)
        self.q.GATE_ACT = "fixture-watcher"
        self.args = self.q.gate_args(SETTINGS, REPO, 4, 7, HEAD, False, MODEL, base=BASE)
        self.args["clientRequestId"] = KEY
        event = {"kind": "candidate", "pr": PR, "head": HEAD, "key": KEY, "args": self.args.copy(),
                 "scopeIssue": "4", "builderModels": ["fixture-builder"], "paths": ["a.py", "b.py"]}
        for name, value in {"kill_switch_on": False, "live": 0, "active_thread_ids": set(),
                            "launch_statuses": {}, "reviewer_cooling": False, "post_size_status": None,
                            "gate_candidates": [event], "lane_ledger": {}, "scope_gate": True,
                            "proof_gate": PROOF, "prereview_gate": True, "failed_gate_reviewer": None,
                            "flush_provider_blocks": None}.items():
            stack.enter_context(patch.object(self.q, name, return_value=value))
        for owner, name, value in (
            (self.q.gh_gateway, "remaining_or_none", {}),
            (self.q.model_list, "is_blocked", False),
            (self.q.journal, "assigned_arm", "treatment"),
            (self.q.journal, "emit", {}),
        ):
            stack.enter_context(patch.object(owner, name, return_value=value))
        stack.enter_context(patch.object(self.q.model_list, "blocked_lock", side_effect=nullcontext))
        stack.enter_context(patch.object(self.q.journal, "treatment_names",
                                         side_effect=lambda arm, side, name: name == "vote3"))
        stack.enter_context(patch.object(self.q, "diversify_ballots", side_effect=lambda ballots, *_: ballots))
        stack.enter_context(patch.object(self.q, "rebalance_launch_args", side_effect=lambda args, *a, **kw: args))
        stack.enter_context(patch.object(self.q, "t3_call", side_effect=AssertionError("live T3 call")))
        stack.enter_context(redirect_stdout(StringIO()))
        self.watcher = stack.enter_context(patch.object(self.q, "watch_gate"))

    def enqueue(self):
        self.q.cmd_gatekeep(argparse.Namespace(config=self.config, pr=PR, dry_run=False))
        return self.q.load()["items"]

    def launch(self, tool, args, *unused, **kwargs):
        self.assertEqual(tool, "t3_thread_launch")
        return 0, json.dumps({"thread": {"threadId": args["clientRequestId"]}})

    def test_gatekeep_persists_final_ballot_fields_before_dispatch(self):
        items = self.enqueue()
        self.assertEqual([item.get("base:") for item in items], [BASE] * 3)
        self.assertEqual(items[0]["brief:"], "launcher-merges")
        self.assertTrue(all("brief:" not in item for item in items[1:]))
        messages = {item["args"]["clientRequestId"]: item["args"]["message"] for item in items}

        def launch(tool, args, *unused, **kwargs):
            self.assertEqual(args["message"], messages[args["clientRequestId"]])
            with self.q.Lock(True):
                queue = self.q.load()
                queue["updated_while_waiting"] = True
                self.q.save(queue)
            return self.launch(tool, args)

        import gate_policy
        prefix = gate_policy.gate_brief_prefix()
        self.assertIn(PROOF, messages[KEY])
        for message in messages.values():
            self.assertEqual(hashlib.sha256(message[:len(prefix)].encode()).hexdigest(),
                             gate_policy.gate_brief_prefix_sha())

        with patch.object(self.q, "call", side_effect=launch), patch.object(
            gate_policy, "brief_base", side_effect=AssertionError("reparsed a queued base")
        ), patch.object(gate_policy, "brief_merger", side_effect=AssertionError("reparsed a queued mode")):
            self.q.drain()
        receipts = self.q.load_receipts()
        self.assertEqual(receipts[KEY.removesuffix(":retarget")], KEY)
        self.assertEqual(receipts[f"brief:{KEY}"], "launcher-merges")
        self.assertEqual(receipts[f"voters:{KEY}"], 3)
        self.assertEqual(receipts[f"builder_models:{KEY}"], ["fixture-builder"])
        for request in messages:
            self.assertEqual(receipts[f"base:{request}"], BASE)
            if request != KEY:
                self.assertNotIn(f"brief:{request}", receipts)
        self.assertTrue(self.q.load()["updated_while_waiting"])
        self.watcher.assert_not_called()

    def test_legacy_queue_items_keep_their_receipts(self):
        self.enqueue()
        queue = self.q.load()
        for item in queue["items"]:
            item.pop("base:", None)
            item.pop("brief:", None)
        self.q.save(queue)
        with patch.object(self.q, "call", side_effect=self.launch):
            self.q.drain()
        receipts = self.q.load_receipts()
        for item in queue["items"]:
            request = item["args"]["clientRequestId"]
            self.assertEqual(receipts[f"base:{request}"], BASE)
        self.assertEqual(receipts[f"brief:{KEY}"], "launcher-merges")

    def test_bad_base_and_malformed_launch_reply_do_not_create_a_merge_receipt(self):
        self.q.gate_candidates.return_value[0]["args"]["message"] = "Missing the reviewed base."
        self.enqueue()
        item = self.q.load()["items"][0]
        self.assertIn("base:", item)
        self.assertIsNone(item["base:"])
        with patch.object(self.q, "call", return_value=(0, "{}")):
            self.q.drain()
        self.assertEqual(self.q.load_receipts(), {})
        self.watcher.assert_not_called()
