import inspect
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "coordinator" / "tools"
sys.path.insert(0, str(BIN))
import close_check
import gh_gateway

TICKET = runpy.run_path(str(BIN / "ticket"))
REPO = "example/project"
FILES = ["api", f"repos/{REPO}/pulls/1/files?per_page=100&page=1"]
PAGES = ["api", "--paginate", "--slurp", f"repos/{REPO}/issues"]
PROBE = ["gh", "api", "rate_limit"]


class GhReadHelperProof(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.usage = Path(scratch.name) / "usage.jsonl"
        self.install(patch.dict("os.environ", {"COORDINATOR_GH_CACHE": "0", "COORDINATOR_GH_FLOOR": "1500"}))
        self.install(patch.multiple(gh_gateway, _RUNNER=None, _REMAINING={}, USAGE_LOG=self.usage))
        self.install(patch.object(gh_gateway, "quota_key", return_value="fixture"))
        self.quota = {"core": {"remaining": 1499}, "graphql": {"remaining": 5000}}
        self.stdout = "[]"
        self.stderr = ""
        self.returncode = 0
        self.runner = self.install(patch.object(subprocess, "run", side_effect=self.github))

    def install(self, fixture):
        self.addCleanup(fixture.stop)
        return fixture.start()

    def github(self, command, **kwargs):
        if command == PROBE:
            return subprocess.CompletedProcess(command, 0, json.dumps({"resources": self.quota}), "")
        self.assertEqual(command[0], "gh")
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, self.stderr)

    def test_optional_close_check_obeys_the_shared_floor(self):
        options = {"optional": True} if "optional" in inspect.signature(close_check.gh_json).parameters else {}
        with self.assertRaises(RuntimeError) as failure:
            close_check.gh_json(FILES, **options)
        self.assertEqual(failure.exception.kind, "budget")
        self.assertEqual([call.args[0] for call in self.runner.call_args_list], [PROBE])
        self.assertFalse(self.usage.exists())

    def test_required_close_read_still_runs_below_the_floor(self):
        self.stdout = '[{"filename": "a.py"}]'
        self.assertEqual(close_check.gh_json(FILES), [{"filename": "a.py"}])
        self.assertEqual(self.runner.call_args.args[0], ["gh", *FILES])
        self.assertEqual(self.runner.call_args.kwargs["timeout"], 60)
        row = json.loads(self.usage.read_text())
        self.assertEqual(row["resource"], "core")
        self.assertEqual(row.get("cost", 1), 1)

    def test_optional_cache_hit_and_fresh_read_use_the_same_floor(self):
        with patch.object(gh_gateway, "cached", return_value='[{"filename": "cached.py"}]'):
            self.assertEqual(close_check.gh_json(FILES, optional=True, fresh=False), [{"filename": "cached.py"}])
            self.runner.assert_not_called()
            with self.assertRaises(gh_gateway.GhError) as failure:
                close_check.gh_json(FILES, optional=True, fresh=True)
        self.assertEqual(failure.exception.kind, "budget")
        self.assertEqual(self.runner.call_args.args[0], PROBE)

    def test_gateway_classifies_failures_from_the_process(self):
        self.returncode = 1
        for message, kind in (("HTTP 403: secondary rate limit", "rate_limit"),
                              ("HTTP 401: Bad credentials", "auth"),
                              ("dial tcp: connection refused", "offline"),
                              ("HTTP 404: Not Found", "error")):
            with self.subTest(kind=kind):
                self.stderr = message
                with self.assertRaises(gh_gateway.GhError) as failure:
                    gh_gateway.read_json(FILES, timeout=40)
                self.assertEqual((failure.exception.kind, str(failure.exception)), (kind, message))

    def test_ticket_uses_the_same_error_for_malformed_json(self):
        self.stdout = "{broken"
        with self.assertRaises(gh_gateway.GhError) as failure:
            TICKET["gh_json"](PAGES)
        self.assertIs(TICKET["GhError"], gh_gateway.GhError)
        self.assertEqual(failure.exception.kind, "error")

    def test_failed_second_page_cannot_return_a_partial_success(self):
        self.stdout, self.stderr, self.returncode = '[[{"number": 1}]]', "HTTP 403: rate limit", 1
        with self.assertRaises(gh_gateway.GhError) as failure:
            TICKET["gh_json"](PAGES)
        self.assertEqual(failure.exception.kind, "rate_limit")
        self.assertEqual(len(self.usage.read_text().splitlines()), 2)

    def test_ticket_preserves_multiple_pages_and_raw_output(self):
        self.stdout = '[[{"number": 1}], [{"number": 2}]]'
        self.assertEqual(TICKET["gh_json"](PAGES), [[{"number": 1}], [{"number": 2}]])
        self.assertEqual(self.runner.call_args.kwargs["timeout"], 40)
        self.stdout = "plain text\n"
        self.assertEqual(TICKET["gh"](["api", "user", "--jq", ".login"]), self.stdout)

    def test_close_timeout_fails_the_paginated_read(self):
        self.runner.side_effect = subprocess.TimeoutExpired("gh", 60)
        changed, scope, error = close_check.fetch_files(REPO, 1, expected=1)
        self.assertEqual((changed, scope), ([], []))
        self.assertIn("timed out after 60s", error)
