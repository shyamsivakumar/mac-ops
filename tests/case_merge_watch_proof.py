"""Proof: merge_watch journals each merge once; coverage reports window stats."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
TESTS = ROOT / "tests"


def load(name, folder=BIN):
    path = folder / f"{name}.py"
    loader = SourceFileLoader(f"{name}_under_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    sys.path.insert(0, str(BIN))
    try:
        loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


class MergeWatchProof(unittest.TestCase):
    def setUp(self):
        self.mw = load("merge_watch")
        self.jc = load("journal_coverage_proof", folder=TESTS)
        self.tmp = tempfile.TemporaryDirectory()
        self.jdir = Path(self.tmp.name) / "journal"
        self.jdir.mkdir()
        self.state = Path(self.tmp.name) / "cursors.json"
        self.env = {"COORD_JOURNAL_DIR": str(self.jdir)}
        self.repo = "o/demo"
        self.now = time.time()
        self.merged_at = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 3600)
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _write_rows(self, rows):
        path = self.jdir / time.strftime("events-%Y-%m.jsonl", time.gmtime(self.now))
        with open(path, "w") as fh:
            fh.writelines(json.dumps(row) + "\n" for row in rows)

    def _gh(self, prs):
        payload = json.dumps(prs)

        def run(cmd, capture_output=True, text=True, timeout=60):
            self.assertEqual(cmd[0], "gh")
            self.assertIn("pr", cmd)
            self.assertIn("list", cmd)
            self.assertNotIn("merge", cmd[1:])
            return subprocess.CompletedProcess(cmd, 0, payload, "")

        return run

    def test_idempotent_and_skips_lane_journaled(self):
        head = "a" * 40
        prs = [
            {
                "number": 7,
                "headRefOid": head,
                "body": "Refs #42\n",
                "mergedAt": self.merged_at,
                "mergedBy": {"login": "shyamsivakumar", "is_bot": False},
            },
            {
                "number": 8,
                "headRefOid": "b" * 40,
                "body": "Refs #43\n",
                "mergedAt": self.merged_at,
                "mergedBy": {"login": "shyamsivakumar", "is_bot": False},
            },
        ]
        self._write_rows(
            [
                {
                    "ts": self.now - 100,
                    "event": "merged",
                    "actor": "lane",
                    "repo": self.repo,
                    "pr": 7,
                    "head": head,
                },
                {
                    "ts": self.now - 90,
                    "event": "gate_verdict",
                    "actor": "lane",
                    "repo": self.repo,
                    "pr": 8,
                    "head": "b" * 40,
                    "data": {"verdict": "PASS"},
                },
            ]
        )
        repos = {self.repo: {"builtBy": "harness"}}
        with mock.patch.dict(os.environ, self.env, clear=False):
            n1 = self.mw.run_watch(
                state_path=str(self.state),
                lookback_days=3,
                now=self.now,
                run=self._gh(prs),
                repos=repos,
            )
            n2 = self.mw.run_watch(
                state_path=str(self.state),
                lookback_days=3,
                now=self.now,
                run=self._gh(prs),
                repos=repos,
            )
            rows = list(self.mw.journal.recent_rows(self.now))
        self.assertEqual(n1, 1)
        self.assertEqual(n2, 0)
        merged = [r for r in rows if r.get("event") == "merged" and r.get("pr") == 8]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["actor"], "merge_watch")
        self.assertEqual(merged[0]["ticket"], 43)
        self.assertEqual((merged[0].get("data") or {}).get("verdict"), "PASS")
        self.assertEqual((merged[0].get("data") or {}).get("path"), "lane")
        self.assertEqual(
            sum(1 for r in rows if r.get("event") == "merged" and r.get("pr") == 7), 1
        )

    def test_unreadable_repo_skips_without_moving_cursor(self):
        self._write_rows([])
        cursor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 86400))
        self.state.write_text(json.dumps({self.repo: cursor}))

        def boom(cmd, capture_output=True, text=True, timeout=60):
            return subprocess.CompletedProcess(cmd, 1, "", "API rate limit")

        with mock.patch.dict(os.environ, self.env, clear=False):
            n = self.mw.run_watch(
                state_path=str(self.state),
                lookback_days=3,
                now=self.now,
                run=boom,
                repos={self.repo: {}},
            )
        self.assertEqual(n, 0)
        self.assertEqual(json.loads(self.state.read_text())[self.repo], cursor)

    def test_coverage_json_counts(self):
        head = "c" * 40
        self._write_rows(
            [
                {
                    "ts": self.now - 10,
                    "event": "merged",
                    "actor": "lane",
                    "repo": self.repo,
                    "pr": 1,
                    "head": head,
                },
                {
                    "ts": self.now - 9,
                    "event": "merged_outside_lane",
                    "actor": "lane",
                    "repo": self.repo,
                    "pr": 2,
                    "head": "d" * 40,
                },
                {
                    "ts": self.now - 8,
                    "event": "launched",
                    "actor": "coordq",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-1",
                    "item": 5,
                },
                {
                    "ts": self.now - 7,
                    "event": "attempt_ended",
                    "actor": "ticket",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-1",
                },
                {
                    "ts": self.now - 6,
                    "event": "assigned",
                    "actor": "ticket",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-1",
                    "item": 5,
                },
                {
                    "ts": self.now - 5,
                    "event": "launched",
                    "actor": "coordq",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-2",
                    "item": 6,
                },
            ]
        )
        prs = [
            {"number": 1, "mergedAt": self.merged_at},
            {"number": 2, "mergedAt": self.merged_at},
            {"number": 3, "mergedAt": self.merged_at},
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            report = self.jc.summarize(
                days=3, now=self.now, run=self._gh(prs), repos=[self.repo]
            )
        entry = report["repos"][self.repo]
        self.assertEqual(entry["github_merges"], 3)
        self.assertEqual(entry["merged_rows"], 1)
        self.assertEqual(entry["any_merge_rows"], 2)
        self.assertEqual(entry["launches"], 2)
        self.assertEqual(entry["launches_with_end"], 1)  # T-1 only, not bare ticket
        self.assertEqual(entry["launches_with_claim"], 1)  # item 5 only
        self.assertTrue(report["since"].endswith("Z"))
        self.assertIn("github_merges", report["total"])

    def test_outside_lane_path_not_lane(self):
        prior = [{"event": "merged_outside_lane", "actor": "lane"}]
        self.assertEqual(
            self.mw.classify_path(
                prior, {"login": "shyamsivakumar", "is_bot": False}, {}
            ),
            "human",
        )
        self.assertEqual(
            self.mw.classify_path(
                prior,
                {"login": "shyamsivakumar", "is_bot": False},
                {"builtBy": "harness"},
            ),
            "harness",
        )
        self.assertNotEqual(
            self.mw.classify_path(prior, {"login": "bot", "is_bot": True}, {}),
            "lane",
        )
        head = "e" * 40
        self._write_rows(
            [
                {
                    "ts": self.now - 50,
                    "event": "merged_outside_lane",
                    "actor": "lane",
                    "repo": self.repo,
                    "pr": 9,
                    "head": head,
                }
            ]
        )
        prs = [
            {
                "number": 9,
                "headRefOid": head,
                "body": "Refs #99\n",
                "mergedAt": self.merged_at,
                "mergedBy": {"login": "shyamsivakumar", "is_bot": False},
            }
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            self.mw.run_watch(
                state_path=str(self.state),
                lookback_days=3,
                now=self.now,
                run=self._gh(prs),
                repos={self.repo: {}},
            )
            rows = list(self.mw.journal.recent_rows(self.now))
        written = [r for r in rows if r.get("event") == "merged" and r.get("pr") == 9]
        self.assertEqual(len(written), 1)
        self.assertEqual((written[0].get("data") or {}).get("path"), "human")

    def test_coverage_rolling_window_and_gh_error_keeps_launches(self):
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 4 * 86400))
        self._write_rows(
            [
                {
                    "ts": self.now - 8,
                    "event": "launched",
                    "actor": "coordq",
                    "repo": self.repo,
                    "ticket": 1,
                    "thread": "T-keep",
                    "item": 7,
                }
            ]
        )
        prs = [
            {"number": 10, "mergedAt": old},
            {"number": 11, "mergedAt": self.merged_at},
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            report = self.jc.summarize(
                days=3, now=self.now, run=self._gh(prs), repos=[self.repo]
            )
            self.assertEqual(report["repos"][self.repo]["github_merges"], 1)

            def boom(cmd, capture_output=True, text=True, timeout=60):
                return subprocess.CompletedProcess(cmd, 1, "", "API rate limit")

            bad = self.jc.summarize(days=3, now=self.now, run=boom, repos=[self.repo])
        self.assertIsNone(bad["repos"][self.repo]["github_merges"])
        self.assertEqual(bad["repos"][self.repo]["launches"], 1)
        self.assertEqual(bad["total"]["launches"], 1)

    def test_stale_cursor_keeps_merges_older_than_lookback(self):
        # Cursor from 10d ago; PR merged 5d ago is older than 3d floor but must still journal.
        old_cursor = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 10 * 86400)
        )
        mid = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 5 * 86400))
        self.state.write_text(json.dumps({self.repo: old_cursor}))
        self._write_rows([])
        head = "f" * 40
        prs = [
            {
                "number": 50,
                "headRefOid": head,
                "body": "Refs #50\n",
                "mergedAt": mid,
                "mergedBy": {"login": "shyamsivakumar", "is_bot": False},
            }
        ]
        with mock.patch.dict(os.environ, self.env, clear=False):
            n = self.mw.run_watch(
                state_path=str(self.state),
                lookback_days=3,
                now=self.now,
                run=self._gh(prs),
                repos={self.repo: {}},
            )
            rows = list(self.mw.journal.recent_rows(self.now))
        self.assertEqual(n, 1)
        self.assertEqual(
            sum(1 for r in rows if r.get("event") == "merged" and r.get("pr") == 50), 1
        )

    def test_emit_merged_once_dedupes_under_lock(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            fields = {"path": "human", "merged_at": self.merged_at}
            a = self.mw.emit_merged_once(self.repo, 77, "g" * 40, 77, fields, self.now)
            # Lane settlement after watcher must share journal.emit dedupe boundary.
            lane = self.mw.journal.emit(
                "merged", "lane", repo=self.repo, pr=77, head="g" * 40, ticket=77, path="lane"
            )
            b = self.mw.emit_merged_once(self.repo, 77, "g" * 40, 77, fields, self.now)
            rows = [
                r
                for r in self.mw.journal.recent_rows(self.now)
                if r.get("event") == "merged" and r.get("pr") == 77
            ]
        self.assertIsNotNone(a)
        self.assertIsNone(lane)
        self.assertIsNone(b)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get("actor"), "merge_watch")

    def test_launch_end_not_shared_across_threads_or_repos(self):
        other = "o/other"
        self._write_rows(
            [
                {
                    "ts": self.now - 10,
                    "event": "launched",
                    "actor": "coordq",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-a",
                    "item": 5,
                },
                {
                    "ts": self.now - 9,
                    "event": "launched",
                    "actor": "coordq",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-b",
                    "item": 5,
                },
                {
                    "ts": self.now - 8,
                    "event": "attempt_ended",
                    "actor": "ticket",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-a",
                    "item": 5,
                },
                {
                    "ts": self.now - 7,
                    "event": "assigned",
                    "actor": "ticket",
                    "repo": self.repo,
                    "ticket": 9,
                    "thread": "T-a",
                    "item": 5,
                },
                {
                    "ts": self.now - 6.5,
                    "event": "launched",
                    "actor": "coordq",
                    "repo": other,
                    "ticket": 1,
                    "item": 5,
                },
                {
                    "ts": self.now - 6,
                    "event": "attempt_ended",
                    "actor": "ticket",
                    "repo": self.repo,
                    "ticket": 9,
                    "item": 5,
                },
            ]
        )
        with mock.patch.dict(os.environ, self.env, clear=False):
            report = self.jc.summarize(
                days=3, now=self.now, run=self._gh([]), repos=[self.repo, other]
            )
        self.assertEqual(report["repos"][self.repo]["launches"], 2)
        self.assertEqual(report["repos"][self.repo]["launches_with_end"], 1)
        self.assertEqual(report["repos"][self.repo]["launches_with_claim"], 1)
        # Item-only end on self.repo must not credit other repo's same item.
        self.assertEqual(report["repos"][other]["launches"], 1)
        self.assertEqual(report["repos"][other]["launches_with_end"], 0)

    def test_emit_merged_dedupes_across_month_rollover(self):
        # Watcher writes in prior month; lane settles after UTC month rollover.
        import calendar
        y, m = time.gmtime(self.now)[:2]
        first = calendar.timegm((y, m, 1, 0, 0, 0))
        prev_now = first - 3600
        with mock.patch.dict(os.environ, self.env, clear=False):
            with mock.patch.object(self.mw.journal.time, "time", return_value=prev_now):
                a = self.mw.journal.emit(
                    "merged", "merge_watch", repo=self.repo, pr=88, head="h" * 40, ticket=88
                )
            with mock.patch.object(self.mw.journal.time, "time", return_value=self.now):
                lane = self.mw.journal.emit(
                    "merged", "lane", repo=self.repo, pr=88, head="h" * 40, ticket=88, path="lane"
                )
            rows = [
                r
                for r in self.mw.journal.recent_rows(self.now)
                if r.get("event") == "merged" and r.get("pr") == 88
            ]
        self.assertIsNotNone(a)
        self.assertIsNone(lane)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get("actor"), "merge_watch")


    def test_failed_emit_holds_cursor_despite_newer_merge(self):
        # Only PR 101 fails; PR 102 writes. Cursor must hold, then retry journals both.
        cursor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 10 * 86400))
        self.state.write_text(json.dumps({self.repo: cursor}))
        self._write_rows([])
        older = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 5 * 86400))
        newer = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 2 * 86400))
        prs = [
            {
                "number": 101,
                "headRefOid": "a" * 40,
                "body": "Refs #101\n",
                "mergedAt": older,
                "mergedBy": {"login": "shyamsivakumar", "is_bot": False},
            },
            {
                "number": 102,
                "headRefOid": "b" * 40,
                "body": "Refs #102\n",
                "mergedAt": newer,
                "mergedBy": {"login": "shyamsivakumar", "is_bot": False},
            },
        ]
        real_emit = self.mw.emit_merged_once

        def emit_only_102(repo, number, head, ticket, fields, now=None):
            if number == 101:
                return None
            return real_emit(repo, number, head, ticket, fields, now)

        with mock.patch.dict(os.environ, self.env, clear=False):
            with mock.patch.object(self.mw, "emit_merged_once", side_effect=emit_only_102):
                n1 = self.mw.run_watch(
                    state_path=str(self.state),
                    lookback_days=3,
                    now=self.now,
                    run=self._gh(prs),
                    repos={self.repo: {}},
                )
            self.assertEqual(n1, 1)
            self.assertEqual(json.loads(self.state.read_text())[self.repo], cursor)
            rows1 = [
                r
                for r in self.mw.journal.recent_rows(self.now)
                if r.get("event") == "merged" and r.get("pr") in (101, 102)
            ]
            self.assertEqual({r.get("pr") for r in rows1}, {102})
            n2 = self.mw.run_watch(
                state_path=str(self.state),
                lookback_days=3,
                now=self.now,
                run=self._gh(prs),
                repos={self.repo: {}},
            )
            rows2 = [
                r
                for r in self.mw.journal.recent_rows(self.now)
                if r.get("event") == "merged" and r.get("pr") in (101, 102)
            ]
        self.assertEqual(n2, 1)
        self.assertEqual(
            sorted(r.get("pr") for r in rows2),
            [101, 102],
        )
        self.assertEqual(sum(1 for r in rows2 if r.get("pr") == 101), 1)
        self.assertEqual(sum(1 for r in rows2 if r.get("pr") == 102), 1)
        self.assertEqual(json.loads(self.state.read_text())[self.repo], newer)

    def test_runtime_size_within_cap(self):
        root = ROOT
        mw = (root / "coordinator/bin/merge_watch.py").read_text().splitlines()
        jc = (root / "tests/journal_coverage_proof.py").read_text().splitlines()
        # Binding count matches gate: new-file lines + journal insert/delete churn.
        ns = subprocess.check_output(
            ["git", "diff", "--numstat", "origin/main", "--", "coordinator/bin/journal.py"],
            cwd=str(root),
            text=True,
        ).split()
        ins, dele = (int(ns[0]), int(ns[1])) if ns else (0, 0)
        self.assertLessEqual(len(mw) + len(jc) + ins + dele, 150)

if __name__ == "__main__":
    unittest.main()
