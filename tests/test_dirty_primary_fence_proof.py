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
