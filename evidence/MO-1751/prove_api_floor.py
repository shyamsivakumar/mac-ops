import argparse
import datetime
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import test_gatekeep_retry_limit as fixture
from tests.test_gatekeep_retry_limit import load_coordq


class FloorPriorityTest(unittest.TestCase):
    def test_gatekeep_reads_only_receipted_pr_below_floor(self):
        q = load_coordq()
        gh, repo = q.gh_gateway, q.GATE_TRUST_REPO
        base = f"repos/{repo}/pulls"
        board = base + "?state=open&per_page=100"
        prs = [dict(number=n, draft=False, head={"sha": str(n) * 40}) for n in (1, 2)]
        receipts = {f"gate:{repo}#1:{'1' * 40}": "gate"}
        reads = []
        failed = base + "/3"
        snapshots = [[dict(prs[0], number=3), *prs]]
        receipts[f"gate:{repo}#3:{'1' * 40}"] = "failed-gate"

        def read(endpoint, **kwargs):
            gh.guard_floor()
            reads.append(endpoint)
            if endpoint == failed:
                raise q.GhReadError(endpoint, "fixture failed")
            if endpoint == board:
                return prs
            return prs[:1] if endpoint == base + "/1" else []

        with tempfile.TemporaryDirectory() as tmp, patch.multiple(
            q, DIR=tmp, lane_ledger=dict, gh_json=read, load_receipts=lambda: receipts,
            gate_request=Mock(return_value=None), gate_prompt_state=Mock(),
        ), patch.multiple(
            gh, cached_login=Mock(return_value="owner"), cached=Mock(return_value=json.dumps(snapshots)),
            priority=Mock(side_effect=lambda argv, **kwargs: int(argv[-1].endswith("/1"))),
            remaining_or_none=Mock(return_value={"core": 1400, "graphql": 5000}),
        ), patch.object(q, "read_live_login", return_value="owner"):
            config = Path(tmp, "config.json")
            config.write_text(json.dumps({"repos": {repo: {}}}))
            args = argparse.Namespace(config=config, dry_run=True)
            q.cmd_gatekeep(args)
            self.assertNotIn(board, reads)
            with self.assertRaises(gh.ApiBudgetExhausted):
                read(board)
            gh.remaining_or_none.return_value["core"] = 1500
            q.cmd_gatekeep(args)
            self.assertEqual(reads[:2], [failed, base + "/1"])
            self.assertIn(board, reads)
            self.assertEqual(q.gate_request.call_count, 3)

            # A stale hint may name a PR whose new head has no receipt.
            prs[0]["head"] = {"sha": "b" * 40}
            gh.remaining_or_none.return_value["core"] = 1400
            q.cmd_gatekeep(args)
            self.assertEqual(q.gate_request.call_count, 3)

            reads.clear()
            gh.remaining_or_none.return_value["core"] = 1400
            gh.priority.side_effect = None
            gh.priority.return_value = 0
            q.cmd_gatekeep(args)
            self.assertEqual(reads, [])

    def test_local_receipts_survive_missing_list_and_failed_status(self):
        q = load_coordq()
        gh, repo = q.gh_gateway, q.GATE_TRUST_REPO
        pulls = f"repos/{repo}/pulls"
        prs = [dict(number=n, draft=False, head={"sha": str(n) * 40}) for n in (1, 2)]
        heads = {f"gate:{repo}#{n}:{str(n) * 40}": n for n in (1, 2)}
        receipts = {key: str(n) for key, n in heads.items()}
        queue = dict(gatedHeads=heads, started=[{"id": 1}, {"id": 2}])
        checked = []

        def read(endpoint, **kwargs):
            gh.guard_floor()
            if endpoint in (pulls + "/1", pulls + "/2"):
                self.assertTrue(kwargs["fresh"])
                return [prs[int(endpoint[-1]) - 1]]
            for n in (1, 2):
                if endpoint == f"repos/{repo}/commits/{str(n) * 40}/statuses?per_page=100":
                    checked.append(n)
                    if n == 1:
                        raise q.GhReadError(endpoint, "503")
                    return [{"context": "srw/agent-check", "state": "success"}]
            self.fail(f"unexpected read {endpoint}")

        with tempfile.TemporaryDirectory() as tmp, patch.multiple(
            q, DIR=tmp, lane_ledger=dict, gh_json=read, load=lambda: queue,
            load_receipts=lambda: receipts, gate_request=Mock(return_value=None),
            read_live_login=Mock(return_value="owner"),
        ), patch.multiple(
            gh, cached_login=Mock(return_value="owner"), cached=Mock(return_value=None),
            priority=Mock(side_effect=lambda argv, **kwargs: int(argv[-1].endswith("/1"))),
            remaining_or_none=Mock(return_value={"core": 1400, "graphql": 5000}),
        ):
            config = Path(tmp) / "gate.json"
            config.write_text(json.dumps({"repos": {repo: {"macPublisher": True}}}))
            q.cmd_gatekeep(argparse.Namespace(config=config, dry_run=True))
            self.assertEqual(checked, [1, 2])
            self.assertEqual(q.gate_request.call_count, 1)

    def test_receipted_gate_retries_at_1400(self):
        fixture.setUpModule()
        self.addCleanup(fixture.tearDownModule)
        probe = fixture.FirstRetryTest("test_a_legacy_head_is_retried")
        probe.setUp()
        self.addCleanup(probe.doCleanups)
        probe.pr["changed_files"] = 0
        q, gh, original = fixture.coordq, fixture.coordq.gh_gateway, fixture.coordq.gh_json
        reads = []

        def paid_read(endpoint, **kwargs):
            gh.guard_floor()
            reads.append((endpoint, kwargs))
            return [probe.pr] if endpoint == "repos/o/r/pulls/7" else original(endpoint)

        def snapshot(argv, *, allow_stale=False):
            return json.dumps([[probe.pr]]) if allow_stale else None

        with patch.multiple(q, gh_json=paid_read, merge_mode=Mock(return_value="lane")), patch.multiple(
            gh, remaining_or_none=Mock(return_value={"core": 1400, "graphql": 5000}),
            priority=Mock(side_effect=lambda argv, **kw: int(argv[-1].endswith("/1"))),
            cached=snapshot,
        ):
            probe.test_a_legacy_head_is_retried()
        self.assertIn(("repos/o/r/pulls/7", {"fresh": True}), reads)
        state = probe.read_queue()["gatedHeads"][probe.key]
        print(f"core=1400: gate items={len(probe.gate_items())}; retry count={state['retries']}")

    def test_ranking_joins_exact_heads_and_falls_back_for_unreadable_input(self):
        q = load_coordq()
        gh = q.gh_gateway
        pull = ["gh", "api", "repos/example/repo/pulls/1"]
        board = pull[:-1] + ["repos/example/repo/pulls"]
        head = "a" * 40
        journal_rows = [
            dict(event="gate_queued", actor="gatekeep", repo="example/repo", pr=1, head=head, ts=100),
            dict(event="gate_queued", actor="gatekeep", repo="example/repo", pr=2, head=head, ts=200),
            dict(event="merged", actor="merge_watch", repo="example/repo", pr=1, head=head, ts=110),
            dict(event="merged", actor="merge_watch", repo="example/repo", pr=2, head="b" * 40, ts=210),
        ]
        with tempfile.TemporaryDirectory() as tmp, patch.object(q.journal, "recent_rows", return_value=journal_rows):
            log = Path(tmp) / "usage.jsonl"
            entries = [
                dict(caller="coordq", ts=95, route=gh.route(pull)),
                dict(caller="coordq", ts=96, route=gh.route(pull)),
                dict(caller="coordq", ts=98, route=gh.route(board), cost=0),
                dict(caller="coordq", ts=199, route=gh.route(board)),
            ]
            log.write_text("{\n" + "".join(json.dumps(row) + "\n" for row in entries))
            with patch.multiple(gh, USAGE_LOG=log, _CALLER="coordq"), patch.object(gh.time, "time", return_value=300):
                self.assertEqual(gh.priority(pull), 1)
                self.assertEqual(gh.priority(board), 0)
            with patch.object(gh, "USAGE_LOG", Path(tmp)):
                self.assertEqual(gh.priority(pull, caller_name="coordq", now=300), 0)


def replay():
    q = load_coordq()
    gh = q.gh_gateway
    window = datetime.datetime.fromisoformat("2026-12-03T21:00:00+03:00")
    board = ["gh", "api", "repos/shyamsivakumar/mac-ops/pulls"]
    cutoff = window.timestamp()
    gh.USAGE_LOG = Path.home() / "Library/Logs/coordinator/gh-usage.jsonl"
    os.environ["COORD_JOURNAL_DIR"] = str(Path.home() / ".local/state/coordinator/journal")
    target_score = gh.priority([*board[:-1], board[-1] + "/1754"], caller_name="coordq", now=cutoff)
    board_score = gh.priority(board, caller_name="coordq", now=cutoff)
    logs = Path.home() / "Code/coordinator/queue"
    pattern = re.compile(r"gatekeep skipped: below the API floor (\d+) \{'core': (\d+), 'graphql': (\d+)\}")
    print(f"Training through {window.isoformat()}: targeted PR score={target_score}, board scan score={board_score}")
    for source in ("dispatch.log", "gatekeep.log"):
        with (logs / source).open(errors="replace") as lines:
            samples = [match.groups() for line in lines if line.startswith("2026-12-03 21:")
                       and (match := pattern.search(line))]
        skipped = sum(gh.below_floor(int(floor), remaining={"core": int(core), "graphql": int(graphql)})
                      for floor, core, graphql in samples)
        admitted = skipped if target_score > board_score else 0
        print(f"{source}: historical below-floor skips={skipped}; targeted read eligible={admitted}")
    settled = [row for row in q.journal.recent_rows(cutoff + 3600)
               if isinstance(row, dict) and row.get("event") == "merged"
               and cutoff <= row["ts"] < cutoff + 3600 and row["repo"] == q.GATE_TRUST_REPO]
    print(f"Journal merge records in hour={len(settled)} (record timestamps)")


if __name__ == "__main__":
    replay()
