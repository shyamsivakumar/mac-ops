import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/overnight"))
import lane_driver as lane  # noqa: E402

REPO = "fixture/dirty-primary"
CANONICAL = "/Users/shyamsivakumar/Code/dirty-primary-fixture"


class DirtyPrimaryFenceProof(unittest.TestCase):
    def setUp(self):
        resources = contextlib.ExitStack()
        self.addCleanup(resources.close)
        self.root = Path(resources.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.remote = self.root / "remote.git"
        self.primary = self.root / "primary worktree"
        self.upstream = self.root / "upstream"
        self.decisions = self.root / "decisions.json"
        self.owner = self.root / "mac-ops-owner.json"
        self.journal = self.root / "journal"
        self.two_paths = ("blocking.txt", "with\nnewline.txt")
        self.commands = []
        self.failure = None
        self.before_merge = None
        self.git_run = subprocess.run
        self.git(self.root, "init", "--bare", "-b", "main", str(self.remote))
        self.git(self.root, "clone", str(self.remote), str(self.upstream))
        for name in (*self.two_paths, "local.txt"):
            (self.upstream / name).write_text("base\n")
        self.git(self.upstream, "add", ".")
        self.commit(self.upstream)
        self.git(self.upstream, "push", "origin", "main")
        self.git(self.root, "clone", str(self.remote), str(self.primary))
        self.base = self.git(self.primary, "rev-parse", "HEAD")
        self.target = self.update_remote(self.two_paths)
        isdir = os.path.isdir
        resources.enter_context(patch.object(lane.os.path, "isdir",
                                              side_effect=lambda path: path == CANONICAL or isdir(path)))
        resources.enter_context(patch.object(lane, "PATHS", {REPO: "dirty-primary-fixture"}))
        resources.enter_context(patch.object(lane, "LANE_REPOS", [REPO]))
        resources.enter_context(patch.object(lane, "CFG", {REPO: {"key": "FIX"}}))
        resources.enter_context(patch.object(lane, "DRY", False))
        resources.enter_context(patch.object(lane, "DECISIONS_PATH", self.decisions))
        resources.enter_context(patch.dict(os.environ, {
            "COORDINATOR_OWNER_BOARD": str(self.owner), "COORD_JOURNAL_DIR": str(self.journal)
        }))
        resources.enter_context(patch.object(subprocess, "run", side_effect=self.run_fixture_git))

    def git(self, cwd, *args):
        return self.git_run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                            timeout=20, text=True).stdout.strip()

    def commit(self, cwd):
        self.git(cwd, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-m", "fixture")

    def update_remote(self, names):
        for name in names:
            (self.upstream / name).write_text("incoming\n")
        self.git(self.upstream, "add", ".")
        self.commit(self.upstream)
        self.git(self.upstream, "push", "origin", "main")
        return self.git(self.upstream, "rev-parse", "HEAD")

    def run_fixture_git(self, command, **kwargs):
        self.assertEqual(command[:2], ["git", "-C"])
        self.assertIn(command[2], (CANONICAL, str(self.primary)))
        args = command[3:]
        self.commands.append(args)
        if self.failure and self.failure[0] in args:
            mode = self.failure[1]
            if mode == "timeout":
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            if mode == "malformed":
                return subprocess.CompletedProcess(command, 0, b"malformed", b"")
            raise subprocess.CalledProcessError(1, command)
        if self.before_merge and args[0] in ("merge", "pull"):
            self.before_merge()
        return self.git_run([*command[:2], str(self.primary), *args], **kwargs)

    def tick(self, ledger):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            lane.drift_ff(ledger)
        return out.getvalue()

    def edits(self, name, *, staged=False):
        (self.primary / name).write_text("local\n")
        if staged:
            self.git(self.primary, "add", "--", name)

    def cards(self):
        return json.loads(self.owner.read_text())["items"] if self.owner.exists() else []

    def mutations(self):
        return [args[0] for args in self.commands if args[0] in
                {"pull", "merge", "stash", "reset", "checkout", "clean"}]

    def test_overlapping_dirty_set_is_handled_once_across_passes(self):
        self.edits(self.two_paths[0], staged=True)
        self.edits(self.two_paths[1])
        ledger = {}
        first = self.tick(ledger)
        self.assertEqual((self.mutations(), ledger.get("_item_failures", 0)), ([], 0), first)
        self.assertEqual(len(first.splitlines()), 1)
        for name in self.two_paths:
            self.assertIn(repr(name), first)
            self.assertEqual((self.primary / name).read_text(), "local\n")
        self.assertEqual(self.git(self.primary, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(self.primary, "show", f":{self.two_paths[0]}"), "local")
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.cards()[0]["owner"], "t1j")
        self.assertFalse(self.decisions.exists())
        before = self.owner.read_bytes()
        self.tick({})
        self.assertEqual(self.owner.read_bytes(), before)
        raised = [row for journal in self.journal.glob("events-*.jsonl")
                  for row in map(json.loads, journal.read_text().splitlines())
                  if row["event"] == "alarm_raised"]
        self.assertEqual(len(raised), 1)

    def test_close_refresh_fetches_fresh_main_before_checking(self):
        self.edits(self.two_paths[0])
        with contextlib.redirect_stdout(io.StringIO()):
            lane.fast_forward_main(REPO)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.git(self.primary, "rev-parse", "HEAD"), self.base)

    def test_nonoverlapping_dirty_edit_is_preserved(self):
        self.edits("local.txt", staged=True)
        ledger = {}
        self.assertIn("main fast-forwarded", self.tick(ledger))
        self.assertEqual(ledger.get("_item_failures", 0), 0)
        self.assertEqual(self.git(self.primary, "rev-parse", "HEAD"), self.target)
        self.assertEqual(self.git(self.primary, "show", ":local.txt"), "local")
        self.assertEqual((self.primary / "local.txt").read_text(), "local\n")
        self.assertEqual(self.cards(), [])

    def test_clean_worktree_fast_forwards(self):
        self.assertIn("main fast-forwarded", self.tick({}))
        self.assertEqual(self.git(self.primary, "rev-parse", "HEAD"), self.target)
        self.assertEqual(self.cards(), [])

    def test_missing_status_and_diff_fail_closed(self):
        self.edits(self.two_paths[0])
        for command, label in (("status", "git status"), ("diff", "incoming diff")):
            for failure in ("exit", "timeout", "malformed"):
                with self.subTest(command=command, failure=failure):
                    self.failure = command, failure
                    ledger = {}
                    output = self.tick(ledger)
                    self.assertIn(f"could not read {label}", output)
                    self.assertEqual(len(output.splitlines()), 1)
                    self.assertEqual(ledger.get("_item_failures", 0), 0)
                    self.assertEqual(self.mutations(), [])
                    self.assertEqual(self.cards(), [])
                    self.assertEqual(self.git(self.primary, "rev-parse", "HEAD"), self.base)

    def test_failed_card_publication_can_recover_on_next_pass(self):
        self.edits(self.two_paths[0])
        with patch.object(lane.alarms, "route_update", return_value="failed"):
            self.assertIn("owner card could not be published", self.tick({}))
        self.assertEqual(self.cards(), [])
        self.tick({})
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.mutations(), [])

    def test_remote_update_during_apply_wait_uses_checked_commit(self):
        self.edits("local.txt")

        def publish_new_main():
            self.update_remote(("local.txt",))

        self.before_merge = publish_new_main
        ledger = {}
        self.assertIn("main fast-forwarded", self.tick(ledger))
        self.assertEqual(ledger.get("_item_failures", 0), 0)
        self.assertEqual(self.git(self.primary, "rev-parse", "HEAD"), self.target)
        self.assertEqual((self.primary / "local.txt").read_text(), "local\n")
        self.assertEqual(self.cards(), [])


class MainRefreshResilienceTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.journal = self.root / "journal"
        self.repo_a = "fixture/repo-a"
        self.repo_b = "fixture/repo-b"
        self.path_a = "/Users/shyamsivakumar/Code/fixture-a"
        self.path_b = "/Users/shyamsivakumar/Code/fixture-b"
        stack.enter_context(patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.journal)}))
        stack.enter_context(patch.object(lane, "PATHS", {self.repo_a: "fixture-a", self.repo_b: "fixture-b"}))
        stack.enter_context(patch.object(lane, "LANE_REPOS", [self.repo_a, self.repo_b]))
        stack.enter_context(patch.object(lane, "CFG", {
            self.repo_a: {"key": "FA", "build": "here"},
            self.repo_b: {"key": "FB", "build": "here"},
        }))
        stack.enter_context(patch.object(lane, "DRY", False))
        stack.enter_context(patch.object(lane.os.path, "isdir", return_value=True))
        stack.enter_context(patch.object(lane, "MAIN_REFRESH_FETCH_RETRIES", 1))
        stack.enter_context(patch.object(lane, "MAIN_REFRESH_FETCH_BACKOFF", 0.5))

    def _journal_events(self):
        return [
            json.loads(line)
            for path in sorted(self.journal.glob("events-*.jsonl"))
            for line in path.read_text().splitlines()
            if line.strip()
        ]

    def test_matching_ls_remote_skips_git_fetch_and_still_fast_forwards_local_main(self):
        local_main, origin_main = "1" * 40, "2" * 40
        calls, forwards = [], []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[3:] == ["rev-parse", "--verify", "refs/remotes/origin/main"]:
                return origin_main
            if cmd[3:] == ["ls-remote", "origin", "refs/heads/main"]:
                return f"{origin_main}\trefs/heads/main"
            if cmd[3:] == ["fetch", "origin", "main"]:
                raise AssertionError("fetch should be skipped when ls-remote matches origin/main")
            if cmd[3:] == ["rev-parse", "main", "origin/main"]:
                return f"{local_main} {origin_main}"
            if cmd[3:] == ["merge-base", "--is-ancestor", local_main, origin_main]:
                return ""
            raise AssertionError(f"unexpected cmd: {cmd}")

        ledger = {}
        with patch.object(lane, "LANE_REPOS", [self.repo_a]), \
             patch.object(lane, "PATHS", {self.repo_a: "fixture-a"}), \
             patch.object(lane, "run", side_effect=fake_run), \
             patch.object(lane, "fast_forward_main",
                          side_effect=lambda r, *, incoming: forwards.append((r, incoming)) or True), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            lane.drift_ff(ledger)

        self.assertEqual(ledger.get("_item_failures", 0), 0)
        self.assertEqual(forwards, [(self.repo_a, origin_main)])
        self.assertFalse(any(c[3:4] == ["fetch"] for c in calls))
        self.assertIn("main fast-forwarded", out.getvalue())

    def test_differing_ls_remote_runs_git_fetch(self):
        local_main, old_origin, new_origin = "1" * 40, "2" * 40, "3" * 40
        fetched = []
        forwards = []

        def fake_run(cmd, **kwargs):
            if cmd[3:] == ["rev-parse", "--verify", "refs/remotes/origin/main"]:
                return old_origin
            if cmd[3:] == ["ls-remote", "origin", "refs/heads/main"]:
                return f"{new_origin}\trefs/heads/main"
            if cmd[3:] == ["fetch", "origin", "main"]:
                fetched.append(cmd)
                return ""
            if cmd[3:] == ["rev-parse", "main", "origin/main"]:
                return f"{local_main} {new_origin}"
            if cmd[3:] == ["merge-base", "--is-ancestor", local_main, new_origin]:
                return ""
            raise AssertionError(f"unexpected cmd: {cmd}")

        ledger = {}
        with patch.object(lane, "LANE_REPOS", [self.repo_a]), \
             patch.object(lane, "PATHS", {self.repo_a: "fixture-a"}), \
             patch.object(lane, "run", side_effect=fake_run), \
             patch.object(lane, "fast_forward_main",
                          side_effect=lambda r, *, incoming: forwards.append((r, incoming)) or True), \
             contextlib.redirect_stdout(io.StringIO()):
            lane.drift_ff(ledger)

        self.assertEqual(len(fetched), 1)
        self.assertEqual(forwards, [(self.repo_a, new_origin)])
        self.assertEqual(ledger.get("_item_failures", 0), 0)

    def test_fetch_timeout_retries_once_and_succeeds(self):
        local_main, old_origin, new_origin = "1" * 40, "2" * 40, "3" * 40
        for exc_kind, exc_factory in (
            ("TimeoutExpired", lambda cmd: subprocess.TimeoutExpired(cmd, 120)),
            ("rc124", lambda cmd: subprocess.CalledProcessError(124, cmd)),
        ):
            with self.subTest(exc_kind=exc_kind):
                attempts = []
                forwards = []

                def fake_run(cmd, *, _attempts=attempts, _exc_factory=exc_factory, **kwargs):
                    if cmd[3:] == ["rev-parse", "--verify", "refs/remotes/origin/main"]:
                        return old_origin
                    if cmd[3:] == ["ls-remote", "origin", "refs/heads/main"]:
                        return f"{new_origin}\trefs/heads/main"
                    if cmd[3:] == ["fetch", "origin", "main"]:
                        _attempts.append(cmd)
                        if len(_attempts) == 1:
                            raise _exc_factory(cmd)
                        return ""
                    if cmd[3:] == ["rev-parse", "main", "origin/main"]:
                        return f"{local_main} {new_origin}"
                    if cmd[3:] == ["merge-base", "--is-ancestor", local_main, new_origin]:
                        return ""
                    raise AssertionError(f"unexpected cmd: {cmd}")

                ledger = {}
                with patch.object(lane, "LANE_REPOS", [self.repo_a]), \
                     patch.object(lane, "PATHS", {self.repo_a: "fixture-a"}), \
                     patch.object(lane, "run", side_effect=fake_run), \
                     patch.object(lane.time, "sleep") as sleep_mock, \
                     patch.object(lane, "fast_forward_main",
                                  side_effect=lambda r, *, incoming, _f=forwards: _f.append((r, incoming)) or True), \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    lane.drift_ff(ledger)

                self.assertEqual(len(attempts), 2)
                sleep_mock.assert_called_once_with(0.5)
                self.assertEqual(forwards, [(self.repo_a, new_origin)])
                self.assertEqual(ledger.get("_item_failures", 0), 0)
                self.assertNotIn("ITEM WARNING", out.getvalue())

    def test_persistent_fetch_timeout_is_isolated_and_does_not_fail_lane_pass(self):
        old_origin, new_origin = "1" * 40, "2" * 40
        fetch_counts = {self.path_a: 0, self.path_b: 0}
        forwards = []

        def fake_run(cmd, **kwargs):
            path = cmd[2]
            if cmd[3:] == ["rev-parse", "--verify", "refs/remotes/origin/main"]:
                return old_origin
            if cmd[3:] == ["ls-remote", "origin", "refs/heads/main"]:
                return f"{new_origin}\trefs/heads/main"
            if cmd[3:] == ["fetch", "origin", "main"]:
                fetch_counts[path] += 1
                if path == self.path_a:
                    raise subprocess.TimeoutExpired(cmd, 120)
                return ""
            if cmd[3:] == ["rev-parse", "main", "origin/main"]:
                return f"{old_origin} {new_origin}"
            if cmd[3:] == ["merge-base", "--is-ancestor", old_origin, new_origin]:
                return ""
            raise AssertionError(f"unexpected cmd: {cmd}")

        snapshot = {"tickets": [], "repos": {
            self.repo_a: {"prs": [], "issues": []},
            self.repo_b: {"prs": [], "issues": []},
        }}
        ledger = {}
        with patch.object(lane, "MERGE_REPOS", []), \
             patch.object(lane, "run", side_effect=fake_run), \
             patch.object(lane.time, "sleep") as sleep_mock, \
             patch.object(lane, "fast_forward_main",
                          side_effect=lambda r, *, incoming: forwards.append((r, incoming)) or True), \
             patch.object(lane, "watchdog"), \
             patch.object(lane, "board_snapshot", return_value=snapshot), \
             patch.object(lane, "busy", return_value=""), \
             patch.object(lane, "settle_merged_prs"), \
             patch.object(lane, "recover_dead_runs"), \
             patch.object(lane, "settle_idle_completed"), \
             patch.object(lane, "stall_receipts", return_value={}), \
             patch.object(lane, "check_experiments"), \
             patch.object(lane, "check_verify_fixes"), \
             patch.object(lane, "top_up_fixes"), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            lane.run_pass(ledger)

        output = out.getvalue()
        self.assertEqual(fetch_counts, {self.path_a: 2, self.path_b: 1})
        sleep_mock.assert_called_once_with(0.5)
        self.assertEqual(forwards, [(self.repo_b, new_origin)])
        self.assertEqual(ledger.get("_item_failures", 0), 0)
        self.assertIn(f"ITEM WARNING repo={self.repo_a} item=main-refresh", output)
        self.assertIn("ITEM SUMMARY failures=0", output)
        self.assertNotIn("ITEM ERROR", output)
        events = [row for row in self._journal_events() if row.get("event") == "main_refresh_fetch_timeout"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["repo"], self.repo_a)
        self.assertEqual(events[0]["item"], "main-refresh")

        with patch.object(lane, "DRY", True), \
             patch.object(lane, "LANE_REPOS", [self.repo_a]), \
             patch.object(lane, "PATHS", {self.repo_a: "fixture-a"}), \
             patch.object(lane, "run", side_effect=fake_run), \
             patch.object(lane.time, "sleep"), \
             contextlib.redirect_stdout(io.StringIO()):
            lane.drift_ff({})
        self.assertEqual(len([row for row in self._journal_events()
                              if row.get("event") == "main_refresh_fetch_timeout"]), 1)

    def test_non_timeout_git_fetch_error_still_surfaces_as_item_failure(self):
        old_origin, new_origin = "1" * 40, "2" * 40
        attempts = []

        def fake_run(cmd, **kwargs):
            if cmd[3:] == ["rev-parse", "--verify", "refs/remotes/origin/main"]:
                return old_origin
            if cmd[3:] == ["ls-remote", "origin", "refs/heads/main"]:
                return f"{new_origin}\trefs/heads/main"
            if cmd[3:] == ["fetch", "origin", "main"]:
                attempts.append(cmd)
                raise subprocess.CalledProcessError(128, cmd, stderr="fatal: corrupt repository")
            raise AssertionError(f"unexpected cmd: {cmd}")

        ledger = {}
        with patch.object(lane, "LANE_REPOS", [self.repo_a]), \
             patch.object(lane, "PATHS", {self.repo_a: "fixture-a"}), \
             patch.object(lane, "run", side_effect=fake_run), \
             patch.object(lane.time, "sleep") as sleep_mock, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            lane.drift_ff(ledger)

        self.assertEqual(len(attempts), 1)
        sleep_mock.assert_not_called()
        self.assertEqual(ledger.get("_item_failures", 0), 1)
        self.assertIn(f"ITEM ERROR repo={self.repo_a} item=main-refresh", out.getvalue())
