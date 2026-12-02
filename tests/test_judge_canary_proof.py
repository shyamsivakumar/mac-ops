import collections
import contextlib
import datetime
import importlib
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator" / folder) for folder in ("bin", "overnight")]
canary = importlib.import_module("judge_canary")
lane = importlib.import_module("lane_driver")
watch = importlib.import_module("lane_watch")
route_module = importlib.import_module("route")
read_rows = importlib.import_module("lane_verdict").read_rows
FIXTURE = ROOT / "tests/fixtures/canary/seeds.json"
DAY = "2026-12-02"
SELECTION = {"instanceId": "codex", "model": "gpt-example"}
ROUTE = {"id": "sample-sub", "selection": SELECTION}


class JudgeCanaryProof(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.seeds = json.loads(FIXTURE.read_bytes())
        self.known = {seed["pr"]: seed["known"] for seed in self.seeds}
        self.replies = dict(self.known)
        self.owner = self.root / "owner.json"
        self.calls = []
        for change in (
            patch.dict(os.environ, COORD_JOURNAL_DIR=self.scratch.name, COORD_INBOX_HOOK="off",
                       COORDINATOR_OWNER_BOARD=str(self.owner)),
            patch.object(lane.alarms, "DECISIONS_PATH", str(self.root / "decisions.json")),
            patch.object(lane.journal, "installation_receipt", return_value={}),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.journal = Path(lane.journal.journal_path(time.time()))

    def transport(self, command, *, input=None, **_kwargs):
        if command[:2] == ["git", "-C"]:
            self.calls.append(("git", command))
            return json.dumps(self.seeds).encode()
        self.assertEqual(command[:2], [lane.COORDQ, "t3"])
        tool, args = command[2], json.loads(input)
        self.calls.append((tool, args))
        if tool == "t3_thread_launch":
            seed = next(seed for seed in self.seeds if seed["ticket_text"] in args["message"])
            self.assertIn(seed["diff"], args["message"])
            self.assertEqual(args["modelSelection"], SELECTION)
            self.assertTrue(args["scratch"])
            self.assertEqual(args["clientRequestId"].split(":")[2], seed["known"])
            self.assertNotIn("projectId", args)
            self.assertNotIn("known", args)
            return json.dumps({"threadId": str(seed["pr"]), "runId": f"run-{seed['pr']}"}).encode()
        pr = int(args["threadId"])
        run = f"run-{pr}"
        status = {"runId": run, "status": "completed", "timedOut": False}
        if tool == "t3_thread_wait":
            self.assertEqual(args["runId"], run)
            if self.replies[pr] == "timeout":
                raise subprocess.TimeoutExpired(command, 1)
            return json.dumps(status).encode()
        if tool == "t3_thread_read":
            answer = self.replies[pr]
            if answer == "unreadable":
                raise OSError("thread unavailable")
            latest = "another-run" if answer == "changed" else run
            text = f"VERDICT: {answer if answer != 'changed' else 'PASS'}"
            return json.dumps({"thread": {"latestRunId": latest}, "items": [
                {"type": "assistant_message", "position": 2, "text": text},
                {"type": "assistant_message", "position": 1, "text": "VERDICT: SPLIT"},
            ]}).encode()
        self.assertIn(tool, ("t3_thread_interrupt", "t3_thread_organize"))
        return b"{}"

    def run_canary(self, expected, day=DAY):
        out = io.StringIO()
        with patch.object(route_module, "available", return_value=ROUTE) as route, \
                patch.object(lane.subprocess, "check_output", side_effect=self.transport), \
                contextlib.redirect_stdout(out):
            failed = watch.run_judge_canary(day)
        if route.called:
            args, kwargs = route.call_args
            self.assertEqual(args, ("review", "review"))
            self.assertTrue(kwargs["allow"](ROUTE))
            self.assertFalse(kwargs["allow"]({"id": "sample-api"}))
        self.assertIn(f"CANARY {day} {expected}", out.getvalue())
        self.assertEqual(failed, "skipped=0" not in expected)

    def events(self, event):
        rows = (row for path in self.root.glob("events-*.jsonl") for row in read_rows(path))
        return [row for row in rows if row and row["event"] == event]

    def test_six_pinned_seeds_keep_label_and_merge_provenance(self):
        self.assertEqual(collections.Counter(self.known.values()), {"FAIL": 3, "PASS": 3})
        self.assertEqual(len(self.seeds), 6)
        for seed in self.seeds:
            self.assertIn("diff --git", seed["diff"])
            self.assertRegex(seed["base"], r"^[0-9a-f]{40}$")
            if seed["known"] == "FAIL":
                self.assertEqual(seed["source"]["event"], "gate_finding_label")
                self.assertIn(seed["source"]["mode"], ("LOGIC_STATE", "LOGIC_WRONG_RESULT"))
                self.assertGreater(seed["source"]["finding_index"], 0)
            else:
                self.assertEqual(seed["source"]["event"], "merged")
                self.assertTrue(seed["source"]["gate_thread"])

    def test_matches_then_one_persistent_alarm_on_known_bad_pass(self):
        self.run_canary("checked=6 skipped=0 alarms=0")
        self.assertFalse(self.owner.exists())
        self.assertEqual(len(self.events("canary_verdict")), 6)
        self.replies[1430] = "PASS"
        self.run_canary("checked=6 skipped=0 alarms=1")
        alarm, = json.loads(self.owner.read_text())["items"]
        for expected in ("#1430", "gpt-example", "codex", "expected FAIL", "returned PASS"):
            self.assertIn(expected, alarm["title"])
        self.owner.unlink()
        self.journal.rename(self.root / "events-2000-01.jsonl")
        self.run_canary("checked=6 skipped=0 alarms=0", day="2026-12-03")
        self.assertFalse(self.owner.exists())
        self.assertEqual(len(self.events("alarm_raised")), 1)
        self.assertEqual(len(self.events("canary_verdict")), 18)
        self.assertFalse(self.events("gate_queued"))
        self.assertFalse(self.events("gate_verdict"))

    def test_partial_results_skip_unreadable_thread_bad_verdict_and_run_change(self):
        self.journal.write_text("corrupt journal row\n")
        pr1, pr2, pr3, pr4 = list(self.replies)[:4]
        self.replies.update({pr1: "unreadable", pr2: "changed", pr3: "SPLIT", pr4: "timeout"})
        self.run_canary("checked=2 skipped=5 alarms=0")
        self.assertEqual({row["pr"] for row in self.events("canary_verdict")}, set(self.replies) - {pr1, pr2, pr3, pr4})
        self.assertEqual([args["threadId"] for tool, args in self.calls if tool == "t3_thread_interrupt"], [str(pr4)])
        self.assertEqual(len([tool for tool, _ in self.calls if tool == "t3_thread_organize"]), 6)

    def test_unreadable_journal_fails_closed(self):
        self.journal.touch()
        read = Path.read_bytes

        def deny_journal(path):
            if path == self.journal:
                raise PermissionError("journal unavailable")
            return read(path)

        with patch.object(Path, "read_bytes", deny_journal):
            self.run_canary("checked=0 skipped=6 alarms=0")
        self.assertEqual(self.calls, [])
        self.assertFalse(self.owner.exists())

    def test_bad_seed_is_skipped_and_failed_alarm_can_be_recovered(self):
        self.replies[1430] = "PASS"
        read = Path.read_bytes

        def bad_fixture(path):
            if path == FIXTURE:
                return json.dumps([*self.seeds, {"pr": "bad"}]).encode()
            return read(path)

        with patch.object(Path, "read_bytes", bad_fixture), patch.object(lane, "publish_decision", return_value="failed"):
            self.run_canary("checked=6 skipped=2 alarms=0")
        self.assertFalse(self.events("alarm_raised"))
        self.run_canary("checked=6 skipped=0 alarms=1")
        self.assertEqual(len(self.events("alarm_raised")), 1)

    def test_installed_script_reads_pinned_fixture(self):
        install = {"source_sha": "a" * 40, "checkout": "/source/mac-ops"}
        with patch.object(watch, "__file__", str(self.root / "bin" / "lane_watch.py")), \
                patch.object(lane.journal, "installation_receipt", return_value=install):
            self.run_canary("checked=6 skipped=0 alarms=0")
        self.assertIn(("git", [
            "git", "-C", install["checkout"], "show", f"{install['source_sha']}:tests/fixtures/canary/seeds.json",
        ]), self.calls)

    def test_public_cli_runs_the_same_worker_as_the_scheduler(self):
        with patch.object(sys, "argv", [canary.__file__, "run", "--day", DAY]), \
                patch.object(os, "execv") as invoke:
            runpy.run_path(canary.__file__, run_name="__main__")
        invoke.assert_called_once_with(sys.executable, [
            sys.executable, str(ROOT / "coordinator/overnight/lane_watch.py"), DAY,
        ])

    def test_daily_scorecard_schedules_once_with_an_existing_report(self):
        (self.root / f"{DAY}.json").touch()
        ledger = {}
        with patch.multiple(lane, SCORECARD_DIR=self.scratch.name, SCORECARD_LOG=str(self.root / "scorecard.log"),
                            DRY=False), patch.object(lane, "local_datetime") as clock, \
                patch.object(lane.subprocess, "Popen") as start, contextlib.redirect_stdout(io.StringIO()):
            clock.now.return_value = datetime.datetime(2026, 12, 3, 0, 10)
            lane.daily_scorecard(ledger)
            lane.daily_scorecard(ledger)
        start.assert_called_once()
        executable, runner, day = start.call_args.args[0]
        self.assertEqual((executable, day), (sys.executable, DAY))
        self.assertTrue(runner.endswith("/coordinator/overnight/lane_watch.py"))


if __name__ == "__main__":
    unittest.main()
