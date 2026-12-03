import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/bin"))
import route


START = datetime(2026, 12, 2, 22, 34, 49, 121000, tzinfo=timezone.utc)
REFS = "refs/t3/orchestration-v2/checkpoints/fixture/ordinal"


def entry(model, provider="codex"):
    return {"id": model, "vendor": "openai", "selection": {"instanceId": provider, "model": model}}


class EarlyEndSignalProof(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.worktree = root / "worktree"
        self.db = root / "runs.sqlite"
        environment = patch.dict(os.environ, {"T3_STATE_DB": str(self.db)})
        environment.start()
        self.addCleanup(environment.stop)
        self.con = sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.con.executescript("""
            CREATE TABLE orchestration_v2_projection_runs (
                thread_id TEXT, ordinal INTEGER, run_id TEXT, status TEXT,
                requested_at TEXT, completed_at TEXT, payload_json TEXT, provider_instance_id TEXT);
            CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, payload_json TEXT);
            CREATE TABLE orchestration_v2_projection_checkpoints (
                checkpoint_id TEXT, thread_id TEXT, run_id TEXT, scope_id TEXT,
                app_run_ordinal INTEGER, ordinal_within_scope INTEGER, status TEXT, payload_json TEXT);
        """)
        subprocess.run(["git", "init", "-q", str(self.worktree)], check=True)
        tree = self.git("mktree", input="")
        self.base = self.git("commit-tree", tree, "-m", "base")
        self.new_head = self.git("commit-tree", tree, "-p", self.base, "-m", "new commit")
        for name, parent in (("base", self.base), ("equal", self.base), ("changed", self.new_head)):
            checkpoint = self.git("commit-tree", tree, "-p", parent, "-m", name + " snapshot")
            self.git("update-ref", f"{REFS}/{name}", checkpoint)
        self.rows = []

    def git(self, *args, **kwargs):
        command = ["git", "-C", str(self.worktree), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test"]
        return subprocess.run([*command, *args], check=True, text=True, capture_output=True, **kwargs).stdout.strip()

    def completed(self, model, seconds, *, kind="build", task="standard", ref="equal",
                  observed=None, started_at=None, launch_offset=-2, status="completed", selection=None):
        n = len(self.rows) // 2
        thread, attempt = f"thread-{n}", f"attempt-{n}"
        elapsed = seconds if observed is None else observed
        launch, seen = START.timestamp() + launch_offset, START.timestamp() + elapsed + 3
        self.rows.extend([
            {"event": "attempt_started", "attempt": attempt, "kind": kind, "model": model,
             "ts": launch, "data": {"taskType": task, "provider": "codex", "started": launch}},
            {"event": "attempt_ended", "attempt": attempt, "thread": thread,
             "ts": seen, "data": {"outcome": status, "seconds": elapsed}},
        ])
        if selection is None:
            selection = {"model": model, "instanceId": "codex"}
        with self.con:
            self.con.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?, ?)",
                             (thread, json.dumps({"worktreePath": str(self.worktree)})))
            self.con.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?, 1, ?, 'completed', ?, ?, ?, ?)",
                             (thread, attempt, (START - timedelta(seconds=1)).isoformat(),
                              (START + timedelta(seconds=seconds)).isoformat(),
                              json.dumps({"startedAt": started_at or START.isoformat(), "checkpointId": attempt,
                                          "modelSelection": selection}), selection.get("instanceId")))
            for ordinal, checkpoint, run_id, suffix in ((0, thread, None, "base"), (1, attempt, attempt, ref)):
                self.con.execute("INSERT INTO orchestration_v2_projection_checkpoints VALUES (?, ?, ?, ?, ?, ?, 'ready', ?)",
                                 (checkpoint, thread, run_id, thread, ordinal or None, ordinal,
                                  json.dumps({"ref": f"{REFS}/{suffix}"})))

    def pick(self, *models, task="standard", why=None):
        return route.choose(task, [entry(model) for model in models], self.rows, now=START.timestamp(), why=why)["id"]

    def test_repeated_early_ends_lose_to_completed_builder(self):
        self.completed("early", 30)
        self.completed("early", 45)
        self.completed("steady", 300)
        self.assertEqual(self.pick("early", "steady"), "steady")
        self.assertEqual(self.pick("steady", "early"), "steady")
        why = {}
        self.pick("early", why=why)
        self.assertEqual((why["observations"], why["completed"], why["early_ends"]), (2, 0, 2))

    def test_known_early_end_loses_to_unobserved_route(self):
        self.completed("early", 30)
        self.assertEqual(self.pick("early", "unobserved"), "unobserved")

    def test_route_with_completions_beats_a_route_with_only_failures(self):
        self.completed("mixed", 45)
        self.completed("mixed", 300)
        self.completed("failed", 30, status="failed")
        self.assertEqual(self.pick("failed", "mixed"), "mixed")

    def test_fallback_gets_early_end_even_when_start_names_refused_model(self):
        selection = {"instanceId": "claudeAgent", "model": "provider/fallback"}
        self.completed("requested", 30, selection=selection)
        self.completed("requested", 300)
        why = {}
        self.pick("requested", why=why)
        self.assertEqual((why["observations"], why["completed"], why["early_ends"]), (1, 1, 0))
        route.choose("standard", [entry("fallback", "claudeAgent")], self.rows, now=START.timestamp(), why=why)
        self.assertEqual((why["observations"], why["completed"], why["early_ends"]), (1, 0, 1))

    def test_fast_commit_and_exact_duration_boundary_remain_completed(self):
        self.completed("builder", 30, ref="changed")
        self.completed("builder", 180)
        why = {}
        self.pick("builder", why=why)
        self.assertEqual((why["completed"], why["early_ends"]), (2, 0))

    def test_run_clock_and_checkpoints_survive_late_observation_and_head_move(self):
        self.completed("early", 30, observed=240)
        self.git("update-ref", "HEAD", self.new_head)
        why = {}
        self.pick("early", why=why)
        self.assertEqual((why["completed"], why["early_ends"]), (0, 1))

    def test_unreadable_run_store_preserves_existing_signal(self):
        self.completed("early", 30)
        self.completed("steady", 300)
        missing = self.db.with_name("missing.sqlite")
        with patch.dict(os.environ, {"T3_STATE_DB": str(missing)}):
            self.assertEqual(self.pick("early", "steady"), "early")
        self.assertFalse(missing.exists())

    def test_missing_checkpoint_does_not_hide_other_early_end(self):
        self.completed("early", 30, ref="missing")
        self.completed("early", 45)
        why = {}
        self.pick("early", why=why)
        self.assertEqual((why["completed"], why["early_ends"]), (1, 1))

    def test_git_timeout_preserves_existing_signal(self):
        self.completed("early", 30)
        self.completed("steady", 300)
        with patch.object(route.subprocess, "check_output", side_effect=subprocess.TimeoutExpired("git", 0.25)):
            self.assertEqual(self.pick("early", "steady"), "early")

    def test_malformed_run_and_stale_attempt_window_stay_unclassified(self):
        self.completed("builder", 30, started_at="invalid")
        self.completed("builder", 30, launch_offset=0)
        self.completed("builder", 30, selection={})
        why = {}
        self.pick("builder", why=why)
        self.assertEqual((why["completed"], why["early_ends"]), (3, 0))

    def test_review_and_terminal_failure_keep_original_signal(self):
        self.completed("reviewer", 30, kind="gate", task="review")
        self.completed("builder", 30, status="failed")
        for model, task, completed in (("reviewer", "review", 1), ("builder", "standard", 0)):
            with self.subTest(model=model):
                why = {}
                self.pick(model, task=task, why=why)
                self.assertEqual((why["completed"], why["early_ends"]), (completed, 0))
