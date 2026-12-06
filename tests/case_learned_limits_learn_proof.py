import contextlib
import csv
import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests import policy_gym_proof as policy_gym


DEV = dt.datetime(2026, 11, 25, 8, tzinfo=dt.timezone.utc)
HELD = DEV + dt.timedelta(days=1)
INCUMBENT = {
    "model_silence_seconds": 600,
    "tool_silence_seconds": 3000,
    "wall_cap_seconds": 8100,
    "warn_seconds": 600,
    "resume_gap_seconds": 60,
}
LIMITS = {"model_turn": 361, "full_check": 241, "unittest": 37, "git": 16, "build": 121}


class LearnedLimitsProofTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.policy = self.root / "policy.json"
        self.policy.write_text(json.dumps(INCUMBENT))
        self.history = self.root / "history.jsonl"
        self.runs, self.items = [], []

    def add_run(self, name, start, events, tail=1, status="completed", key="MO-1"):
        elapsed = 0
        for gap, kind, prefix, outcome, *lead in events:
            elapsed += lead[0] if lead else 0
            began = start + dt.timedelta(seconds=elapsed)
            elapsed += gap
            updated = start + dt.timedelta(seconds=elapsed)
            self.items.append([f"run:{name}", kind, outcome, updated.isoformat(), prefix, began.isoformat()])
        end = start + dt.timedelta(seconds=elapsed + tail)
        self.runs.append([f"run:{name}", "", "", "", status, start.isoformat(), end.isoformat(), key, ""])

    def fixture(self, *, dev_runs=100, healthy_tail=1, short_git=False):
        def command(seconds, prefix, outcome="completed", lead=0):
            return seconds, "command_execution", prefix, outcome, lead

        model = (20, "reasoning", "", "completed")
        for index in range(dev_runs):
            self.add_run(f"dev{index}", DEV, [
                model, command(200, "timeout 900 bash scripts/check.sh", lead=300),
                command(30, "python3 -m unittest"),
                command(15 if index == 99 else 10, "git status"),
                command(100, "heavy xcodebuild build"),
                *([command(1, "gh pr view")] * 100 if index == 0 else []),
            ])
        self.add_run("old-hang", DEV, [command(690, "git status", "interrupted")],
                     status="interrupted", key="MO-2")
        self.add_run("restart", DEV + dt.timedelta(minutes=20), [], tail=120, key="MO-2")
        self.add_run("healthy", HELD, [model, command(200, "bash scripts/check.sh", lead=300),
                                       command(healthy_tail, "git status")], tail=0)
        self.add_run("full-hang", HELD, [model, command(3600, "bash scripts/check.sh", "interrupted")],
                     tail=0, status="interrupted")
        self.add_run("gh-hang", HELD, [model, command(3600, "gh pr view", "interrupted")],
                     tail=0, status="interrupted")
        if short_git:
            self.add_run("short", HELD, [command(90, "git status")], tail=0)
            self.items.append(["run:short", "run_interrupt_request", "completed",
                               (HELD + dt.timedelta(hours=3)).isoformat(), ""])
        for name, rows in (("runs.csv", self.runs), ("items.csv", self.items)):
            with (self.root / name).open("w", newline="") as target:
                csv.writer(target).writerows(rows)
        (self.root / "caps.log").write_text("- cap hit replay | t3 | interrupted | run:old-hang | 11.5 min\n")

    def cli(self, *args, history=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = policy_gym.main(["--learn", "--data", str(self.root),
                                  "--incumbent", str(self.policy),
                                  "--history", str(history or self.history), *args])
        return rc, out.getvalue(), err.getvalue()

    def test_accepts_multiple_kinds_and_leaves_sparse_kind_on_incumbent(self):
        self.fixture()
        before = self.policy.read_bytes()
        rc, out, err = self.cli()
        self.assertEqual(rc, 0, err)
        self.assertIn("ACCEPT", out)
        self.assertEqual(self.policy.read_bytes(), before)
        self.assertFalse(self.history.exists())

        rc, out, err = self.cli("--gate")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("healthy runs killed=0", out)
        self.assertIn("median hang detection=50.00 min (2/2 detected)", out)
        self.assertIn("median hang detection=27.01 min (2/2 detected)", out)
        self.assertEqual(json.loads(self.policy.read_text()), {**INCUMBENT, "learned": LIMITS})
        row = json.loads(self.history.read_text())
        self.assertTrue(row["accepted"])
        self.assertEqual(row["learned"], LIMITS)
        self.assertLess(row["after_metric"], row["before_metric"])

    def test_effective_incumbent_prevents_repeat_and_regression(self):
        self.fixture()
        self.assertEqual(self.cli("--gate")[0], 0)
        self.assertEqual(self.cli("--gate")[0], 1)
        self.assertEqual(json.loads(self.history.read_text().splitlines()[-1])["version"], 1)
        stronger = json.loads(self.policy.read_text())
        stronger["learned"].update(full_check=201, gh=2000)
        self.policy.write_text(json.dumps(stronger))
        before = self.policy.read_bytes()
        rc, out, err = self.cli("--gate")
        self.assertEqual(rc, 1, err)
        self.assertIn("REJECT", out)
        self.assertEqual(self.policy.read_bytes(), before)
        row = json.loads(self.history.read_text().splitlines()[-1])
        self.assertEqual(row["version"], 1)
        self.assertEqual(row["learned"]["gh"], 2000)
        self.assertGreater(row["after_metric"], row["before_metric"])

    def test_incumbent_change_during_gate_leaves_new_policy_and_no_row(self):
        self.fixture()
        updated_policy = json.dumps({**INCUMBENT, "learned": {"full_check": 201}})
        record = policy_gym.record_history

        def install_new_incumbent(*args, **kwargs):
            self.policy.write_text(updated_policy)
            return record(*args, **kwargs)

        with mock.patch.object(policy_gym, "record_history", side_effect=install_new_incumbent):
            rc, _, err = self.cli("--gate")
        self.assertEqual(rc, 1)
        self.assertIn("incumbent changed during replay", err)
        self.assertEqual(self.policy.read_text(), updated_policy)
        self.assertEqual(self.history.read_text(), "")

    def test_rejects_short_healthy_run_despite_late_interrupt_record(self):
        self.fixture(short_git=True)
        rc, out, err = self.cli("--gate")
        self.assertEqual(rc, 1, err)
        self.assertIn("healthy runs killed=1", out)
        self.assertNotIn("learned", json.loads(self.policy.read_text()))

    def test_intervals_assign_thinking_before_git_to_model(self):
        start = DEV.timestamp()
        command_start = (DEV + dt.timedelta(seconds=350)).isoformat()
        events = [(start + 10, "reasoning", "completed"),
                  (start + 351, "command_execution", "completed", "git status", command_start),
                  (start + 355, "reasoning", "completed")]
        self.assertEqual(policy_gym.timed_gaps(events, start, start + 355), [
            (start, 10, "model_turn"), (start + 10, 340, "model_turn"),
            (start + 350, 1, "git"), (start + 351, 4, "model_turn"),
        ])

    def test_missing_or_invalid_tool_timing_preserves_policy_and_journal(self):
        self.fixture()
        before = self.policy.read_bytes()
        items = self.root / "items.csv"
        corruptions = [
            (-1, "", "start"), (-1, "malformed", "start"),
            (-1, (HELD + dt.timedelta(hours=2)).isoformat(), "start"),
            (3, "malformed", "update"),
        ]
        for field, value, name in corruptions:
            with self.subTest(timestamp=name, value=value):
                rows = [row.copy() for row in self.items]
                rows[1][field] = value
                with items.open("w", newline="") as target:
                    csv.writer(target).writerows(rows)
                rc, _, err = self.cli("--gate")
                self.assertEqual(rc, 1)
                self.assertIn(f"requires a valid tool {name} timestamp", err)
                self.assertEqual(self.policy.read_bytes(), before)
                self.assertFalse(self.history.exists())

    def test_invalidated_archived_promotion_is_absent(self):
        root = Path(policy_gym.__file__).resolve().parents[1]
        bad = {"gh": 341, "git": 604, "model_turn": 748}
        self.assertNotEqual(json.loads((root / "policy/turn_cap.json").read_text()).get("learned"), bad)
        rows = (root / "policy/history.jsonl").read_text().splitlines()
        self.assertFalse(any(row.get("accepted") and row.get("learned") == bad for row in map(json.loads, rows)))

    def test_rejects_cutting_a_healthy_command_at_run_end(self):
        self.fixture(healthy_tail=90)
        before = self.policy.read_bytes()
        rc, out, err = self.cli("--gate")
        self.assertEqual(rc, 1, err)
        self.assertIn("healthy runs killed=1", out)
        self.assertIn("REJECT", out)
        self.assertEqual(self.policy.read_bytes(), before)
        row = json.loads(self.history.read_text())
        self.assertFalse(row["accepted"])
        self.assertLess(row["after_metric"], row["before_metric"])
        self.assertEqual(row["learned"], LIMITS)

    def test_insufficient_history_and_missing_data_fail_closed(self):
        before = self.policy.read_bytes()
        rc, _, err = self.cli("--gate")
        self.assertEqual(rc, 1)
        self.assertIn("missing replay file", err)
        self.assertFalse(self.history.exists())

        self.fixture(dev_runs=99)
        rc, out, err = self.cli("--gate")
        self.assertEqual(rc, 1, err)
        self.assertIn("{} -> REJECT", out)
        self.assertEqual(self.policy.read_bytes(), before)
        self.assertFalse(json.loads(self.history.read_text())["accepted"])

    def test_history_write_failure_preserves_policy(self):
        self.fixture()
        before = self.policy.read_bytes()
        before_files = set(self.root.iterdir())
        rc, _, err = self.cli("--gate", history=self.root)
        self.assertEqual(rc, 1)
        self.assertIn("policy_gym:", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.policy.read_bytes(), before)
        self.assertEqual(set(self.root.iterdir()), before_files)
