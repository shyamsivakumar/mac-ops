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
                                     "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}):
            cls.q = load_coordq()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    EVENT = {"size": "ok", "lines": 40, "files": 2, "whole": False, "number": 20}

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
        self.assertEqual(run.call_args.args[0][:5], ["gh", "api", "-X", "POST", f"repos/shyamsivakumar/mac-ops/statuses/{HEAD}"])
        self.assertEqual(self.fields(run)["state"], "success")
        self.assertEqual(self.fields(run)["context"], "mac-ops/size")

    def test_over_cap_posts_failure(self):
        result, run = self.post({"size": "over_cap", "lines": 183, "files": 3, "whole": False})
        self.assertEqual(result, "failure")
        self.assertIn("183 code lines", self.fields(run)["description"])

    def test_recut_posts_failure(self):
        result, _ = self.post({"size": "recut", "lines": 400, "files": 5, "whole": False})
        self.assertEqual(result, "failure")

    def test_gate_whole_overrides(self):
        result, run = self.post({"size": "over_cap", "lines": 183, "files": 3, "whole": True})
        self.assertEqual(result, "success")
        self.assertIn("gate:whole override", self.fields(run)["description"])

    def test_other_repo_and_bad_head_post_nothing(self):
        for repo, head in (("shyamsivakumar/strategy-replay-workbench", HEAD), ("shyamsivakumar/mac-ops", "abc")):
            result, run = self.post({"size": "ok", "lines": 1, "files": 1, "whole": False, "number": 20}, repo=repo, head=head)
            self.assertIsNone(result)
            run.assert_not_called()

    def test_failed_post_returns_none_and_logs(self):
        with patch("sys.stderr") as err:
            result, _ = self.post({"size": "ok", "lines": 1, "files": 1, "whole": False, "number": 20}, rc=1)
        self.assertIsNone(result)
        self.assertTrue(any("not confirmed" in str(c) for c in err.write.call_args_list))

    def test_timeout_returns_none(self):
        with patch.object(self.q.gh_gateway, "run", side_effect=subprocess.TimeoutExpired("gh", 40)):
            self.assertIsNone(self.q.post_size_status("shyamsivakumar/mac-ops", HEAD, {"size": "ok", "lines": 1, "files": 1, "whole": False, "number": 20}))

    def test_unreadable_verdicts_post_nothing(self):
        bad = ({"size": "ok", "lines": None}, {"size": "ok", "lines": -1, "files": 1, "whole": False},
               {"size": "ok", "lines": True, "files": 1, "whole": False},
               {"size": "huge", "lines": 1, "files": 1, "whole": False},
               {"size": "over_cap", "lines": 183, "files": 3, "whole": "false"},
               {"size": "over_cap", "lines": 183, "files": 3, "whole": False, "number": None})
        for event in bad:
            result, run = self.post(event)
            self.assertIsNone(result, event)
            run.assert_not_called()

    def test_mismatched_reply_is_not_confirmed(self):
        for reply in ({}, {"state": "failure", "context": "mac-ops/size"}, {"state": "success", "context": "other"}):
            result, _ = self.post({"size": "ok", "lines": 1, "files": 1, "whole": False, "number": 20}, reply=reply)
            self.assertIsNone(result, reply)

    def test_class_that_disagrees_with_counts_posts_nothing(self):
        for event in ({"size": "ok", "lines": 183, "files": 3, "whole": False},
                      {"size": "over_cap", "lines": 40, "files": 2, "whole": False},
                      {"size": "recut", "lines": 183, "files": 3, "whole": False}):
            result, run = self.post(event)
            self.assertIsNone(result, event)
            run.assert_not_called()

    def test_event_without_pr_number_posts_nothing(self):
        for number in (None, "20", 20.0):
            result, run = self.post({"number": number})
            self.assertIsNone(result)
            run.assert_not_called()

    def test_description_names_the_pr(self):
        _, run = self.post()
        self.assertTrue(self.fields(run)["description"].startswith("PR #20:"))

    def test_dry_run_guard_in_gatekeep(self):
        src = (ROOT / "coordinator/bin/coordq").read_text()
        self.assertIn("if not a.dry_run:\n                post_size_status(", src)


if __name__ == "__main__":
    unittest.main()
