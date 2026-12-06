"""Proof tests for Tier-0/1 GitHub and merge-watch core module (coordinator/bin/core_gh.py)."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from coordinator.bin import core_gh, core_store
from scripts import mac_ops_fast_check, part_map_check

ROOT = Path(__file__).resolve().parents[1]


class CoreGhPrimitivesProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.jdir = self.root / "journal"
        self.jdir.mkdir()
        self.state = self.root / "state" / "cursors.json"
        self.repo = "o/demo"
        self.now = time.time()
        self.merged_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 3600))
        self.env = {"COORD_JOURNAL_DIR": str(self.jdir), "COORD_INBOX_HOOK": "off"}

    def _gh(self, prs: list[dict[str, object]]) -> object:
        payload = json.dumps(prs)

        def run(cmd: list[str], capture_output: bool = True, text: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
            self.assertEqual(cmd[:5], ["gh", "pr", "list", "-R", self.repo])
            self.assertIn("--state", cmd)
            self.assertNotIn("merge", cmd[1:])
            return subprocess.CompletedProcess(cmd, 0, payload, "")

        return run

    def _write_rows(self, rows: list[dict[str, object]]) -> None:
        path = self.jdir / time.strftime("events-%Y-%m.jsonl", time.gmtime(self.now))
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_watched_repos_reads_config_and_handles_errors(self) -> None:
        cfg = self.root / "tickets.json"
        cfg.write_text(json.dumps({"repos": {"o/one": {"builtBy": "harness"}}}), encoding="utf-8")
        repos = core_gh.watched_repos(cfg)
        self.assertEqual(repos["o/one"], {"builtBy": "harness"})
        self.assertIn("shyamsivakumar/sams-llm-wiki", repos)

        for label, setup in (
            ("missing", lambda p: p.unlink(missing_ok=True)),
            ("corrupt", lambda p: p.write_text("{", encoding="utf-8")),
            ("non_dict", lambda p: p.write_text("[]", encoding="utf-8")),
        ):
            with self.subTest(case=label):
                setup(cfg)
                err = StringIO()
                with redirect_stderr(err):
                    fallback = core_gh.watched_repos(cfg)
                self.assertEqual(fallback, {"shyamsivakumar/sams-llm-wiki": {}})
                self.assertIn("tickets unreadable", err.getvalue())

    def test_gh_merged_parses_and_wraps_failures(self) -> None:
        seen_cmds: list[list[str]] = []

        def ok_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            seen_cmds.append(cmd)
            self.assertEqual(kwargs, {"capture_output": True, "text": True, "timeout": 60})
            return subprocess.CompletedProcess(cmd, 0, json.dumps([{"number": 12}]), "")

        rows = core_gh.gh_merged(self.repo, "2026-12-01", fields="number,mergedAt", run=ok_run)
        self.assertEqual(rows, [{"number": 12}])
        self.assertEqual(seen_cmds[0], [
            "gh", "pr", "list", "-R", self.repo, "--state", "merged",
            "--search", "merged:>=2026-12-01", "--limit", str(core_gh.LIMIT), "--json", "number,mergedAt",
        ])

        def fail_rc(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 1, "", "rate limit\n")

        def fail_os(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            raise OSError("gh missing")

        def fail_timeout(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(cmd, 60)

        def bad_json(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 0, "{", "")

        def non_list(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 0, '{"a": 1}', "")

        for runner, pattern in (
            (fail_rc, "rate limit"),
            (fail_os, "gh missing"),
            (fail_timeout, "timed out"),
            (bad_json, "bad json"),
            (non_list, "did not return a list"),
        ):
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(RuntimeError, pattern):
                    core_gh.gh_merged(self.repo, "2026-12-01", run=runner)

    def test_classify_path_covers_all_paths(self) -> None:
        self.assertEqual(core_gh.classify_path([{"event": "gate_verdict", "actor": "lane"}], None, {}), "lane")
        self.assertEqual(core_gh.classify_path([{"event": "merged_outside_lane", "actor": "lane"}],
                                               {"login": "shyam", "is_bot": False}, {}), "human")
        self.assertEqual(core_gh.classify_path([], {"login": "shyam", "is_bot": False}, {"builtBy": "harness"}), "harness")
        self.assertEqual(core_gh.classify_path([{"event": "other", "actor": "harness"}], None, None), "harness")
        self.assertEqual(core_gh.classify_path([], {"login": "bot", "is_bot": True}, {}), "outside")
        self.assertEqual(core_gh.classify_path([], None, {}), "outside")

    def test_emit_merged_once_dedupes_under_journal_lock(self) -> None:
        fields = {"path": "human", "merged_at": self.merged_at}
        with patch.dict(os.environ, self.env, clear=False):
            first = core_gh.emit_merged_once(self.repo, 77, "a" * 40, 12, fields, self.now)
            second = core_gh.emit_merged_once(self.repo, 77, "a" * 40, 12, fields, self.now)
        self.assertIsInstance(first, dict)
        self.assertIsNone(second)
        assert first is not None
        self.assertEqual(first["event"], "merged")
        self.assertEqual(first["actor"], "merge_watch")
        self.assertEqual(first["pr"], 77)
        self.assertEqual(first["ticket"], 12)

    def test_run_watch_advances_cursor_atomically_and_is_idempotent(self) -> None:
        prs = [
            {"number": 7, "headRefOid": "a" * 40, "body": "Refs #42\n", "mergedAt": self.merged_at,
             "mergedBy": {"login": "shyam", "is_bot": False}},
            {"number": 8, "headRefOid": "b" * 40, "body": "Refs #43\n", "mergedAt": self.merged_at,
             "mergedBy": {"login": "shyam", "is_bot": False}},
        ]
        self._write_rows([
            {"ts": self.now - 100, "event": "merged", "actor": "lane", "repo": self.repo, "pr": 7, "head": "a" * 40},
            {"ts": self.now - 90, "event": "gate_verdict", "actor": "lane", "repo": self.repo, "pr": 8,
             "head": "b" * 40, "data": {"verdict": "PASS"}},
        ])
        with patch.dict(os.environ, self.env, clear=False), \
                patch.object(core_store, "atomic_write_text", wraps=core_store.atomic_write_text) as atomic_write, \
                redirect_stdout(StringIO()):
            n1 = core_gh.run_watch(state_path=self.state, lookback_days=3, now=self.now,
                                   run=self._gh(prs), repos={self.repo: {"builtBy": "harness"}})
            n2 = core_gh.run_watch(state_path=self.state, lookback_days=3, now=self.now,
                                   run=self._gh(prs), repos={self.repo: {"builtBy": "harness"}})
            rows = list(core_gh.journal.recent_rows(self.now))
        self.assertEqual((n1, n2), (1, 0))
        self.assertEqual(atomic_write.call_count, 2)
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8")), {self.repo: self.merged_at})
        merged8 = [r for r in rows if r.get("event") == "merged" and r.get("pr") == 8]
        self.assertEqual(len(merged8), 1)
        self.assertEqual(merged8[0]["ticket"], 43)
        self.assertEqual(merged8[0]["data"]["verdict"], "PASS")
        self.assertEqual(merged8[0]["data"]["path"], "lane")

    def test_run_watch_holds_cursor_on_emit_failure_and_supports_hooks_and_dry_run(self) -> None:
        cursor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 10 * 86400))
        older = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 5 * 86400))
        newer = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 2 * 86400))
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({self.repo: cursor}), encoding="utf-8")
        self._write_rows([])
        prs = [
            {"number": 101, "headRefOid": "a" * 40, "body": "Refs #101", "mergedAt": older,
             "mergedBy": {"login": "shyam", "is_bot": False}},
            {"number": 102, "headRefOid": "b" * 40, "body": "Refs #102", "mergedAt": newer,
             "mergedBy": {"login": "shyam", "is_bot": False}},
        ]
        emit_calls: list[int] = []

        def emit_only_102(repo: str, number: int, head: str, ticket: int | None, fields: dict[str, object]) -> dict[str, object] | None:
            emit_calls.append(number)
            if number == 101:
                return None
            return core_gh.emit_merged_once(repo, number, head, ticket, fields)

        fetch_hook = Mock(return_value=prs)
        load_hook = Mock(return_value={self.repo: {}})
        with patch.dict(os.environ, self.env, clear=False), redirect_stdout(StringIO()):
            dry = core_gh.run_watch(state_path=self.state, dry_run=True, now=self.now,
                                    emit=emit_only_102, fetch_merged=fetch_hook, load_repos=load_hook)
            self.assertEqual(dry, 2)
            self.assertEqual(emit_calls, [])
            self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))[self.repo], cursor)

            n1 = core_gh.run_watch(state_path=self.state, now=self.now,
                                   emit=emit_only_102, fetch_merged=fetch_hook, load_repos=load_hook)
            self.assertEqual(n1, 1)
            self.assertEqual(emit_calls, [101, 102])
            self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))[self.repo], cursor)

            n2 = core_gh.run_watch(state_path=self.state, now=self.now,
                                   fetch_merged=fetch_hook, load_repos=load_hook)
            self.assertEqual(n2, 1)
            self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))[self.repo], newer)

    def test_run_watch_holds_cursor_on_fetch_error_and_truncation(self) -> None:
        cursor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 86400))
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({self.repo: cursor}), encoding="utf-8")
        self._write_rows([])

        def boom(repo: str, since_day: str, run: object = None) -> list[dict[str, object]]:
            raise RuntimeError("API unavailable")

        truncated = [{"number": i, "headRefOid": f"{i:040x}", "body": "", "mergedAt": self.merged_at,
                      "mergedBy": {"login": "shyam", "is_bot": False}} for i in range(1, core_gh.LIMIT + 1)]
        with patch.dict(os.environ, self.env, clear=False), redirect_stdout(StringIO()), redirect_stderr(StringIO()) as err:
            self.assertEqual(core_gh.run_watch(state_path=self.state, now=self.now,
                                               repos={self.repo: {}}, fetch_merged=boom), 0)
            self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))[self.repo], cursor)

            wrote = core_gh.run_watch(state_path=self.state, now=self.now, repos={self.repo: {}},
                                      fetch_merged=lambda r, s, run=None: truncated,
                                      emit=lambda *a: {"event": "merged"})
            self.assertEqual(wrote, core_gh.LIMIT)
            self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))[self.repo], cursor)
        self.assertIn("skip o/demo: API unavailable", err.getvalue())
        self.assertIn("truncated at 300, cursor held", err.getvalue())

    def test_post_merge_watch_detects_regressions_and_ignores_invalid_rows(self) -> None:
        merge = {"sha": "b" * 40, "parent": "a" * 40, "ts": 10}
        healthy = {k: True for k in core_gh._REQUIRED_HEALTH_TICKS}
        before = {"event": "merge_health_tick", "ts": 9, "head": merge["parent"], "data": healthy}

        for signal, required in core_gh._REQUIRED_HEALTH_TICKS.items():
            with self.subTest(signal=signal):
                failing = {**healthy, signal: False}
                t1 = {"event": "merge_health_tick", "ts": 11, "head": merge["sha"], "data": failing}
                t2 = {"event": "merge_health_tick", "ts": 12, "head": merge["sha"], "data": failing}
                expected = [{"merge": merge["sha"], "signal": signal, "before": True, "after": False}]
                self.assertEqual(core_gh.post_merge_watch([before, t1], merge), expected if required == 1 else [])
                self.assertEqual(core_gh.post_merge_watch(["bad", before, t2, t1], merge), expected)

        self.assertEqual(core_gh.post_merge_watch([before], {"sha": "b" * 40, "parent": "a" * 40, "ts": True}), [])
        self.assertEqual(core_gh.post_merge_watch([before], "not-a-dict"), [])
        self.assertEqual(core_gh.post_merge_watch([before, {"event": "merge_health_tick", "ts": 11,
                                                            "head": "c" * 40, "data": {"selftest": False}}], merge), [])

    def test_revert_merge_delegates_to_gh_gateway(self) -> None:
        with patch.object(core_gh.gh_gateway, "revert_merge", return_value=True) as mocked:
            ok = core_gh.revert_merge("shyamsivakumar/mac-ops", "a" * 40, signal="selftest",
                                      before=True, after=False, observed_head="b" * 40)
        self.assertTrue(ok)
        mocked.assert_called_once_with("shyamsivakumar/mac-ops", "a" * 40, signal="selftest",
                                       before=True, after=False, observed_head="b" * 40)

    def test_merge_watch_main_parses_args_and_env(self) -> None:
        out = StringIO()
        with patch.dict(os.environ, {"COORD_MERGE_WATCH_STATE": str(self.state)}, clear=False), \
                patch.object(core_gh, "run_watch", return_value=3) as mock_watch, \
                redirect_stdout(out):
            rc = core_gh.merge_watch_main(["--lookback-days", "5.5", "--dry-run"])
        self.assertEqual(rc, 0)
        mock_watch.assert_called_once_with(state_path=str(self.state), lookback_days=5.5, dry_run=True)
        self.assertIn("merge_watch: wrote 3 merged row(s)", out.getvalue())

    def test_script_mode_import_and_registry_wiring(self) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT / "coordinator" / "bin")}
        probe = subprocess.run(
            [sys.executable, "-c",
             "import core_gh; assert core_gh.LIMIT == 300 and callable(core_gh.run_watch) "
             "and callable(core_gh.revert_merge) and callable(core_gh.merge_watch_main)"],
            cwd=str(self.root), env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertIn("coordinator/bin/core_gh.py", mac_ops_fast_check.MYPY_TARGETS)
        self.assertIn("coordinator/bin/core_gh.py", part_map_check.ADDITIONAL_FILES["Schedule"])


if __name__ == "__main__":
    unittest.main()
