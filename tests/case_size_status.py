import importlib.machinery
import json
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HEAD = "a" * 40

def load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_size_status", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module

class SizeStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        with patch.dict(os.environ, {"COORDQ_DIR": cls.tmp.name,
                                     "COORDINATOR_MODELS": str(ROOT / "tests/fixtures/models_routing.json")}):
            cls.q = load_coordq()
        # These cases prove the strict-repo status; mac-ops is no longer strict (cap lifted 2026-12-06), so mark it strict here.
        import gate_policy
        cls._strict = patch.object(gate_policy, "STRICT_SIZE_REPOS", frozenset({"shyamsivakumar/mac-ops"}))
        cls._strict.start()

    @classmethod
    def tearDownClass(cls):
        cls._strict.stop()
        cls.tmp.cleanup()

    EVENT = {"size": "ok", "lines": 40, "files": 2, "whole": False, "number": 20}

    def setUp(self):
        with self.q.Lock(True):
            queue = self.q.load()
            queue.pop("sizeStatuses", None)
            self.q.save(queue)

    def post(self, event=None, repo="shyamsivakumar/mac-ops", head=HEAD, rc=0, reply=None):
        event = dict(self.EVENT, **(event or {}))
        state = "success" if event.get("size") == "ok" or event.get("whole") is True else "failure"
        body = json.dumps(reply if reply is not None else {"state": state, "context": "mac-ops/size"})
        done = subprocess.CompletedProcess([], rc, body, "boom" if rc else "")
        with patch.object(self.q.gh_gateway, "run", return_value=done) as run:
            result = self.q.post_size_status(repo, head, event)
        return result, run

    def fields(self, run):
        argv = run.call_args.args[0]
        return {argv[i + 1].split("=", 1)[0]: argv[i + 1].split("=", 1)[1] for i, a in enumerate(argv) if a == "-f"}

    def test_within_cap_posts_success(self):
        result, run = self.post()
        self.assertEqual(result, "success")
        self.assertEqual((self.fields(run)["state"], self.fields(run)["context"]), ("success", "mac-ops/size"))
        # gatekeep never posts on a dry run
        self.assertIn("if not a.dry_run:\n                post_size_status(", (ROOT / "coordinator/bin/coordq").read_text())

    def test_over_cap_posts_failure(self):
        # With the 300-line cap equal to the re-cut line (Shyam 2026-12-02), over_cap without whole means too many files.
        result, run = self.post({"size": "over_cap", "lines": 183, "files": 4, "whole": False})
        self.assertEqual(result, "failure")
        self.assertIn("183 code lines", self.fields(run)["description"])

    def test_gate_whole_overrides_including_recut_sized_prs(self):
        for n, event in enumerate(({"size": "over_cap", "lines": 383, "files": 3, "whole": True},
                                   {"size": "over_cap", "lines": 400, "files": 5, "whole": True})):
            event = {**event, "number": 20 + n}
            result, run = self.post(event)
            self.assertEqual((result, "gate:whole override" in self.fields(run)["description"]), ("success", True), event)

    def test_failed_or_timed_out_post_returns_none_and_logs(self):
        with patch("sys.stderr") as err:
            self.assertIsNone(self.post(rc=1)[0])
            with patch.object(self.q.gh_gateway, "run", side_effect=subprocess.TimeoutExpired("gh", 15)):
                self.assertIsNone(self.q.post_size_status("shyamsivakumar/mac-ops", HEAD, dict(self.EVENT)))
        self.assertTrue(any("not confirmed" in str(c) for c in err.write.call_args_list))

    def test_refused_events_post_nothing(self):
        refused = ({"size": "ok", "lines": None}, {"size": "ok", "lines": True, "files": 1, "whole": False},
                   {"size": "huge", "lines": 1, "files": 1, "whole": False},
                   {"size": "over_cap", "lines": 383, "files": 3, "whole": "false"},
                   {"size": "ok", "lines": 383, "files": 3, "whole": False},
                   {"size": "recut", "lines": 40, "files": 2, "whole": False}, {"number": None})
        for event in refused:
            with self.subTest(event=event):
                result, run = self.post(event)
                self.assertEqual((result, run.call_count), (None, 0))  # no GitHub call
        for repo, head in (("shyamsivakumar/strategy-replay-workbench", HEAD), ("shyamsivakumar/mac-ops", "abc")):
            self.assertEqual(self.post(repo=repo, head=head)[0], None)

    def test_mismatched_reply_is_not_confirmed(self):
        for reply in ({}, {"state": "failure", "context": "mac-ops/size"}, {"state": "success", "context": "other"}):
            self.assertIsNone(self.post(reply=reply)[0], reply)


    def test_repost_skips_unchanged_head_and_state(self):
        with self.q.Lock(True):
            queue = self.q.load()
            queue.setdefault("sizeStatuses", {})["20"] = [HEAD, "success"]
            self.q.save(queue)
        result, run = self.post()
        self.assertEqual((result, run.call_count), ("success", 0))

    def test_repost_when_head_or_state_changes(self):
        with self.q.Lock(True):
            queue = self.q.load()
            queue.setdefault("sizeStatuses", {})["20"] = [HEAD, "failure"]
            self.q.save(queue)
        result, run = self.post()
        self.assertEqual((result, run.call_count), ("success", 1))
        self.assertEqual(self.q.load()["sizeStatuses"]["20"], [HEAD, "success"])
        other = "b" * 40
        result, run = self.post(head=other)
        self.assertEqual((result, run.call_count), ("success", 1))
        self.assertEqual(self.q.load()["sizeStatuses"]["20"], [other, "success"])

    def test_failed_post_does_not_record_sizeStatuses(self):
        self.assertIsNone(self.post(rc=1)[0])
        self.assertNotIn("20", (self.q.load().get("sizeStatuses") or {}))

if __name__ == "__main__":
    unittest.main()
