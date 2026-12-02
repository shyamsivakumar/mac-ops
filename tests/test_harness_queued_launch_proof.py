"""A build the Harness tab queues is launched when the dispatch service drains it later.

Live bug: dispatch.log 2026-12-02 12:27:52-55, #19772 refused 3 times then DROPPED ("built only by the
Harness tab"): it was queued by `COORD_HARNESS=1 ticket start` and drained by the service, which has no
COORD_HARNESS. These tests go through cmd_start (enqueue) and drain (launch) with the real guard."""
import argparse, json, os, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

ARGS = {"projectId": "mcp:harness-proj", "taskType": "standard", "title": "MO-1 build", "message": "m",
        "modelSelection": {"instanceId": "codex", "model": "example-model"}}


class HarnessQueuedLaunch(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(); self.addCleanup(self.scratch.cleanup)
        root = Path(self.scratch.name)
        (root / "tickets.json").write_text(json.dumps({"repos": {"o/mac-ops": {"projectId": "mcp:harness-proj", "builtBy": "harness"}}}))
        self.use(patch.dict(os.environ, {"COORDQ_DIR": str(root), "COORD_JOURNAL_DIR": str(root / "journal"),
                                         "COORD_INBOX_HOOK": "off", "ORB_DISPATCH": "0"}))
        os.environ.pop("COORD_HARNESS", None)
        self.q = load_coordq()
        self.q.TICKETS_CONFIG = str(root / "tickets.json")
        self.q.save({"next": 1, "items": []})
        for name, value in (("kill_switch_on", False), ("cap", 20), ("review_max", 20), ("wants_rules", False),
                            ("reviewer_cooling", False), ("live", 0), ("active_thread_ids", set())):
            self.use(patch.object(self.q, name, return_value=value))
        self.use(patch.object(self.q, "rebalance_launch_args", side_effect=lambda args, *_a, **_kw: args))
        self.use(patch.object(self.q.journal, "installation_receipt", return_value={}))
        self.launched, self.refused = [], []

        def call(tool, args, rules=None, project=None):  # the real guard, then a fake T3 launch
            if tool != "t3_thread_launch":
                return 0, json.dumps({"thread": {"threadId": "mcp:launch:x", "status": "running"}})
            refusal = self.q.harness_only_refusal(args)
            if refusal:
                self.refused.append(refusal); return 1, refusal
            self.launched.append(args.get("title") or args.get("clientRequestId") or "launch"); return 0, json.dumps({"thread": {"threadId": "mcp:launch:x"}})
        self.use(patch.object(self.q, "call", side_effect=call))

    def use(self, patcher):
        patcher.start(); self.addCleanup(patcher.stop)

    def enqueue(self, harness):
        env = {"COORD_HARNESS": "1"} if harness else {}
        with patch.dict(os.environ, env):
            try:
                self.q.cmd_start(argparse.Namespace(args=json.dumps(ARGS), title=None, priority=0, tool=None, action_key=None),
                                 sync_drain=False)
            except SystemExit:
                pass
        os.environ.pop("COORD_HARNESS", None)

    def test_harness_queued_build_launches_when_drained_without_the_env(self):
        self.enqueue(harness=True)
        self.assertTrue(self.q.load()["items"][0].get("harness"))
        self.q.drain()
        self.assertEqual((len(self.launched), self.refused), (1, []))

    def test_unmarked_build_is_refused_at_enqueue_and_at_drain(self):
        self.enqueue(harness=False)
        self.assertEqual(self.q.load()["items"], [])
        queue = self.q.load()  # an item queued by another path, without the mark
        queue["items"].append({"id": queue["next"], "tool": "t3_thread_launch", "args": dict(ARGS), "pre": [],
                               "title": ARGS["title"], "priority": 0}); queue["next"] += 1
        self.q.save(queue)
        self.q.drain()
        self.assertEqual(self.launched, [])
        self.assertIn("built only by the Harness tab", " ".join(self.refused))

    def test_the_mark_is_off_after_the_drain_and_in_other_threads(self):
        self.enqueue(harness=True)
        self.q.drain()
        seen = []
        t = threading.Thread(target=lambda: seen.append(self.q.harness_only_refusal(ARGS))); t.start(); t.join()
        self.assertIn("built only by the Harness tab", seen[0] or "")
        self.assertIn("built only by the Harness tab", self.q.harness_only_refusal(ARGS) or "")


if __name__ == "__main__":
    unittest.main()
