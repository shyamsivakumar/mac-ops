import argparse
import json
import tempfile
import time
import unittest
from pathlib import Path
from runpy import run_path
from unittest.mock import Mock, patch

from tests.test_gatekeep_retry_limit import load_coordq

FloorPriorityTest = run_path(str(Path(__file__).resolve().parents[1] / "evidence/MO-1751/prove_api_floor.py"))[
    "FloorPriorityTest"
]


class ReceiptDiscoveryTest(unittest.TestCase):
    def run_below_floor(self, q, *, receipts, heads, rows, gate_request, cached=None, repo=None, runs=1):
        gh, repo = q.gh_gateway, repo or q.GATE_TRUST_REPO
        reads = []

        def read(endpoint, **kwargs):
            gh.guard_floor()
            reads.append(endpoint)
            number = int(endpoint.rsplit("/", 1)[1])
            return [dict(number=number, draft=False, head={"sha": str(number) * 40})]

        with tempfile.TemporaryDirectory() as tmp, patch.multiple(
            q, DIR=tmp, lane_ledger=dict, gh_json=read, load_receipts=lambda: receipts,
            load=lambda: {"gatedHeads": heads}, gate_request=gate_request, gate_prompt_state=Mock(),
        ), patch.multiple(
            gh, cached_login=Mock(return_value="owner"), cached=Mock(return_value=cached),
            priority=Mock(side_effect=lambda argv, **kwargs: int(argv[-1].rsplit("/", 1)[1].isdigit())),
            remaining_or_none=Mock(return_value={"core": 1400, "graphql": 5000}),
        ), patch.object(q.journal, "recent_rows", return_value=rows), patch.object(q, "read_live_login") as live:
            config = Path(tmp, "config.json")
            config.write_text(json.dumps({"repos": {repo: {}}}))
            for _ in range(runs):
                q.cmd_gatekeep(argparse.Namespace(config=config, dry_run=True))
        return reads, live

    def test_cold_cache_reads_recorded_recent_receipts(self):
        q = load_coordq()
        repo = q.GATE_TRUST_REPO
        now = time.time()
        receipts = {f"gate:{repo}#{n}:{str(n) * 40}": "gate" for n in (3, 4, 5, 6)}
        heads = {f"gate:{repo}#6:{'a' * 40}": {}}
        rows = [dict(repo=repo, pr=5, event="gate_queued", ts=now - 60),
                dict(repo=repo, pr=6, event="gate_queued", ts=now - 60),
                dict(repo=repo, pr=4, event="gate_queued", ts=now - 120),
                dict(repo=repo, pr=4, event="merged", ts=now - 60),
                dict(repo=repo, pr=3, event="gate_queued", ts=now - 90000)]
        request = Mock(return_value=None)
        reads, _ = self.run_below_floor(q, receipts=receipts, heads=heads, rows=rows, gate_request=request)
        base = f"repos/{repo}/pulls"
        self.assertEqual(sorted(reads), [f"{base}/5", f"{base}/6"])
        self.assertEqual(sorted(call.args[1]["number"] for call in request.call_args_list), [5, 6])

    def test_one_failing_receipted_pr_does_not_stop_the_others(self):
        q = load_coordq()
        repo = q.GATE_TRUST_REPO
        now = time.time()
        receipts = {f"gate:{repo}#{n}:{str(n) * 40}": "gate" for n in (5, 6)}
        rows = [dict(repo=repo, pr=n, event="gate_queued", ts=now - 60) for n in (5, 6)]
        request = Mock(side_effect=[q.GhReadError("repos/x", "fixture failed"), None])
        self.run_below_floor(q, receipts=receipts, heads={}, rows=rows, gate_request=request)
        self.assertEqual(request.call_count, 2)

    def test_gatekeep_pass_makes_no_live_login_read(self):
        q = load_coordq()
        repo = q.GATE_TRUST_REPO
        now = time.time()
        receipts = {f"gate:{repo}#5:{'5' * 40}": "gate"}
        rows = [dict(repo=repo, pr=5, event="gate_queued", ts=now - 60)]
        request = Mock(return_value=None)
        _, live = self.run_below_floor(q, receipts=receipts, heads={}, rows=rows, gate_request=request, runs=2)
        live.assert_not_called()
        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            self.assertEqual(call.args[5], "owner")
