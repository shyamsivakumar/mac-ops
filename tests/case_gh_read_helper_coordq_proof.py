import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

BIN = Path(__file__).resolve().parents[1] / "coordinator" / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import gh_gateway

PULL = "repos/example/project/pulls/7"
OPEN_PULLS = "repos/example/project/pulls?state=open&per_page=100"
COMMENTS = "repos/example/project/issues/7/comments?per_page=100"
PROBE = ["gh", "api", "rate_limit"]


class CoordqGhReadProof(unittest.TestCase):
    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        scratch = Path(fixtures.enter_context(tempfile.TemporaryDirectory()))
        env = {"COORDINATOR_GH_CACHE": "0", "COORDINATOR_GH_FLOOR": "1500"}
        fixtures.enter_context(patch.dict("os.environ", env))
        fixtures.enter_context(patch.multiple(gh_gateway, _RUNNER=None, _ETAG_DIR=None,
                                              _REMAINING={}, USAGE_LOG=scratch / "usage.jsonl"))
        fixtures.enter_context(patch.object(gh_gateway, "quota_key", return_value="fixture"))
        self.coordq = runpy.run_path(str(BIN / "coordq"))
        self.read = self.coordq["gh_json"]
        self.runner = Mock(return_value=subprocess.CompletedProcess([], 0, "[]", ""))
        gh_gateway.set_runner(lambda: self.runner)

    def test_single_object_uses_shared_json_reader(self):
        pull = {"number": 7}
        with patch.object(gh_gateway, "read_json", return_value=pull) as reader:
            self.assertEqual(self.read(PULL, optional=False, fresh=True), [pull])
        reader.assert_called_once_with(["api", PULL], timeout=40, optional=False, fresh=True)
        self.runner.assert_not_called()

    def test_open_pulls_read_fresh_and_flatten_multiple_pages(self):
        pulls = [{"number": 7}, {"number": 8}]
        self.runner.return_value = subprocess.CompletedProcess([], 0, json.dumps([[pulls[0]], [], [pulls[1]]]), "")
        with patch.object(gh_gateway, "cached", return_value='[[{"number": 6}]]') as cached:
            self.assertEqual(self.read(OPEN_PULLS, optional=False), pulls)
        cached.assert_not_called()
        self.assertEqual(self.runner.call_args.args[0], ["gh", "api", "--paginate", "--slurp", OPEN_PULLS])
        self.assertEqual(self.runner.call_args.kwargs["timeout"], 40)

    def test_optional_reads_stop_at_the_floor_and_required_reads_run(self):
        quota = {"resources": {"core": {"remaining": 1499}, "graphql": {"remaining": 5000}}}
        self.runner.side_effect = [subprocess.CompletedProcess(PROBE, 0, json.dumps(quota), ""),
                                   subprocess.CompletedProcess([], 0, '{"number": 7}', "")]
        with self.assertRaises(gh_gateway.ApiBudgetExhausted):
            self.read(PULL)
        self.assertEqual([call.args[0] for call in self.runner.call_args_list], [PROBE])
        self.assertEqual(self.read(PULL, optional=False), [{"number": 7}])
        self.assertEqual([call.args[0] for call in self.runner.call_args_list], [PROBE, ["gh", "api", PULL]])

    def test_http_failure_rejects_partial_pages_and_preserves_404(self):
        stderr = "gh: Not Found (HTTP 404)"
        self.runner.return_value = subprocess.CompletedProcess([], 1, '[[{"id": 1}]]', stderr)
        with self.assertRaises(self.coordq["GhReadError"]) as failure:
            self.read(COMMENTS, optional=False)
        self.assertEqual(failure.exception.stderr, stderr)
        self.assertEqual(self.coordq["unreadable_ticket_reason"](failure.exception, 7, "", ""),
                         "issue #7 does not exist")

    def test_malformed_json_preserves_decode_error(self):
        self.runner.return_value = subprocess.CompletedProcess([], 0, "{broken", "")
        with self.assertRaises(json.JSONDecodeError):
            self.read(COMMENTS, optional=False)

    def test_stalled_or_missing_process_preserves_failure_type(self):
        for error in (subprocess.TimeoutExpired("gh", 40), FileNotFoundError("gh")):
            with self.subTest(error=type(error).__name__):
                self.runner.side_effect = error
                with self.assertRaises(type(error)):
                    self.read(COMMENTS, optional=False)
