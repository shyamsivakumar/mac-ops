"""Proof tests for MO-1411 (DEC-1): decision records in journal and coordq."""

import argparse
import calendar
from contextlib import redirect_stderr
import importlib.util
from importlib.machinery import SourceFileLoader
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
COORDQ_PATH = ROOT / "coordinator/bin/coordq"
JOURNAL_PATH = ROOT / "coordinator/bin/journal.py"


def load_module(name, path):
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def utc_ts(year, month, day, hour=12, minute=0, second=0):
    return float(calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0)))


class DecisionRecordProofTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mo1411-decision-")
        self.addCleanup(self.tmp.cleanup)
        self.journal_dir = Path(self.tmp.name) / "journal"
        self.journal_dir.mkdir()
        self.decisions_path = Path(self.tmp.name) / "decisions.json"
        self.decisions_path.write_text(json.dumps({"items": []}))
        self.env = {
            "COORD_JOURNAL_DIR": str(self.journal_dir),
            "COORDINATOR_DECISIONS": str(self.decisions_path),
            "COORD_INBOX_HOOK": "off",
        }
        self.journal = load_module("journal_mo1411_proof", JOURNAL_PATH)

    def _write_board(self, items):
        self.decisions_path.write_text(json.dumps({"items": items}))

    def _run_coordq_cli(self, *args):
        env = os.environ.copy()
        env.update(self.env)
        return subprocess.run(
            [sys.executable, str(COORDQ_PATH), *args],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def _load_coordq(self):
        bin_dir = str(ROOT / "coordinator/bin")
        overnight_dir = str(ROOT / "coordinator/overnight")
        for path in (overnight_dir, bin_dir):
            if path not in sys.path:
                sys.path.insert(0, path)
        mod = load_module("coordq_mo1411_proof", COORDQ_PATH)
        mod.DECISIONS_PATH = str(self.decisions_path)
        return mod

    def test_yes_round_trips_through_real_coordq_answer_path(self):
        self._write_board([
            {
                "id": "dec-1-go",
                "group": "release/merge",
                "title": "Approve DEC-1 decision records?",
                "options": [
                    {"label": "yes", "recommended": True},
                    {"label": "no"},
                ],
            }
        ])
        sync = self._run_coordq_cli("decision", "sync")
        self.assertEqual(sync.returncode, 0, sync.stderr)

        before = time.time()
        answered = self._run_coordq_cli("decision", "answered", "dec-1-go=yes")
        after = time.time()
        self.assertEqual(answered.returncode, 0, answered.stderr)

        with mock.patch.dict(os.environ, self.env):
            rec = self.journal.latest_decision("dec-1-go")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["subject"], "dec-1-go")
        self.assertEqual(rec["answer"], "yes")
        self.assertEqual(rec["by"], "shyam")
        self.assertEqual(rec["source"], "coordq")
        self.assertGreaterEqual(rec["time"], before - 1.0)
        self.assertLessEqual(rec["time"], after + 1.0)
        self.assertEqual(rec["ts"], rec["time"])

        # Clearing the card still emits decision_cleared and leaves latest_decision intact.
        self._write_board([])
        cleared = self._run_coordq_cli("decision", "sync")
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        rows = [
            json.loads(line)
            for p in sorted(self.journal_dir.glob("events-*.jsonl"))
            for line in p.read_text().splitlines()
            if line.strip()
        ]
        events = [r["event"] for r in rows]
        self.assertIn("decision_shown", events)
        self.assertIn("decision_answered", events)
        self.assertIn("decision", events)
        self.assertIn("decision_cleared", events)

    def test_later_answer_wins_and_unrelated_subject_is_untouched(self):
        self._write_board([
            {"id": "subj-a", "group": "ops", "title": "A", "options": [{"label": "yes"}, {"label": "no"}]},
            {"id": "subj-b", "group": "ops", "title": "B", "options": [{"label": "hold"}, {"label": "go"}]},
        ])
        self.assertEqual(self._run_coordq_cli("decision", "sync").returncode, 0)
        self.assertEqual(self._run_coordq_cli("decision", "answered", "subj-a=yes", "subj-b=hold").returncode, 0)

        with mock.patch.dict(os.environ, self.env):
            first_a = self.journal.latest_decision("subj-a")
            first_b = self.journal.latest_decision("subj-b")
        self.assertEqual(first_a["answer"], "yes")
        self.assertEqual(first_b["answer"], "hold")

        # Clear subj-a, re-show it, and answer differently.
        self._write_board([
            {"id": "subj-b", "group": "ops", "title": "B", "options": [{"label": "hold"}, {"label": "go"}]},
        ])
        self.assertEqual(self._run_coordq_cli("decision", "sync").returncode, 0)
        self._write_board([
            {"id": "subj-a", "group": "ops", "title": "A again", "options": [{"label": "yes"}, {"label": "no"}]},
            {"id": "subj-b", "group": "ops", "title": "B", "options": [{"label": "hold"}, {"label": "go"}]},
        ])
        self.assertEqual(self._run_coordq_cli("decision", "sync").returncode, 0)
        self.assertEqual(self._run_coordq_cli("decision", "answered", "subj-a=no").returncode, 0)

        with mock.patch.dict(os.environ, self.env):
            second_a = self.journal.latest_decision("subj-a")
            still_b = self.journal.latest_decision("subj-b")
            missing = self.journal.latest_decision("subj-c")
            prefix = self.journal.latest_decision("subj")
        self.assertEqual(second_a["answer"], "no")
        self.assertGreaterEqual(second_a["time"], first_a["time"])
        self.assertEqual(still_b["answer"], "hold")
        self.assertEqual(still_b["time"], first_b["time"])
        self.assertIsNone(missing)
        self.assertIsNone(prefix)

    def test_two_month_window_reads_prev_and_curr_month_only(self):
        jan_now = utc_ts(2027, 1, 1, 0, 5, 0)
        dec_ts = utc_ts(2026, 12, 31, 23, 55, 0)
        nov_ts = utc_ts(2026, 11, 30, 12, 0, 0)

        with mock.patch.dict(os.environ, self.env):
            with mock.patch.object(self.journal.time, "time", return_value=nov_ts):
                self.journal.record_decision("too-old", "yes", "shyam", "coordq")
            with mock.patch.object(self.journal.time, "time", return_value=dec_ts):
                self.journal.record_decision("cross-year", "yes", "shyam", "coordq")
                self.journal.record_decision("overridden", "yes", "shyam", "coordq")

            # Prev month (2026-12) is visible from 2027-01 even before 2027-01 file exists.
            self.assertIsNone(self.journal.latest_decision("too-old", now=jan_now))
            cross = self.journal.latest_decision("cross-year", now=jan_now)
            self.assertIsNotNone(cross)
            self.assertEqual(cross["answer"], "yes")
            self.assertEqual(cross["time"], dec_ts)

            # Current month (2027-01) overrides previous month (2026-12).
            with mock.patch.object(self.journal.time, "time", return_value=jan_now):
                self.journal.record_decision("overridden", "no", "shyam", "coordq")
            over = self.journal.latest_decision("overridden", now=jan_now)
            self.assertEqual(over["answer"], "no")
            self.assertEqual(over["time"], jan_now)

    def test_unwritable_journal_and_partial_failure_keep_answer_path_running(self):
        self._write_board([
            {"id": "ro-card", "group": "ops", "title": "RO", "options": [{"label": "yes"}]},
            {"id": "partial-1", "group": "ops", "title": "P1", "options": [{"label": "yes"}]},
            {"id": "partial-2", "group": "ops", "title": "P2", "options": [{"label": "go"}]},
        ])
        self.assertEqual(self._run_coordq_cli("decision", "sync").returncode, 0)

        coordq = self._load_coordq()
        with mock.patch.dict(os.environ, self.env):
            # Full write failure: journal file cannot be opened for append.
            err = StringIO()
            with mock.patch.object(coordq.journal.os, "open", side_effect=PermissionError("read-only")), \
                    redirect_stderr(err):
                coordq.cmd_decision(argparse.Namespace(action="answered", ids=["ro-card=yes"]))
            self.assertIn("decision_answered not written", err.getvalue())
            self.assertIn("decision not written", err.getvalue())
            self.assertIsNone(coordq.journal.latest_decision("ro-card"))

            # Partial failure: decision_answered writes, first record_decision write fails,
            # second item still completes cleanly.
            real_open = coordq.journal.os.open
            calls = {"n": 0}

            def fail_second_write(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("ENOSPC")
                return real_open(*args, **kwargs)

            err2 = StringIO()
            with mock.patch.object(coordq.journal.os, "open", side_effect=fail_second_write), \
                    redirect_stderr(err2):
                coordq.cmd_decision(argparse.Namespace(action="answered", ids=["partial-1=yes", "partial-2=go"]))
            self.assertIn("decision not written: ENOSPC", err2.getvalue())
            self.assertIsNone(coordq.journal.latest_decision("partial-1"))
            p2 = coordq.journal.latest_decision("partial-2")
            self.assertIsNotNone(p2)
            self.assertEqual(p2["answer"], "go")

    def test_unreadable_current_month_fails_safe_without_stale_prev_month(self):
        jan_now = utc_ts(2027, 1, 2, 12, 0, 0)
        dec_ts = utc_ts(2026, 12, 20, 12, 0, 0)
        with mock.patch.dict(os.environ, self.env):
            with mock.patch.object(self.journal.time, "time", return_value=dec_ts):
                self.journal.record_decision("stale-risk", "yes", "shyam", "coordq")
            jan_file = Path(self.journal.journal_path(jan_now))
            jan_file.write_text("")
            real_open = open

            def deny_jan(path, *args, **kwargs):
                if str(path) == str(jan_file):
                    raise PermissionError("denied")
                return real_open(path, *args, **kwargs)

            err = StringIO()
            with mock.patch("builtins.open", side_effect=deny_jan), redirect_stderr(err):
                got = self.journal.latest_decision("stale-risk", now=jan_now)
            self.assertIsNone(got)
            self.assertIn("decision not read", err.getvalue())

    def test_mid_wait_expiry_and_duplicate_answer_do_not_record_wrong_state(self):
        self._write_board([
            {"id": "exp-card", "group": "ops", "title": "Expire me", "options": [{"label": "yes"}]},
            {"id": "once-card", "group": "ops", "title": "Once", "options": [{"label": "yes"}, {"label": "no"}]},
        ])
        self.assertEqual(self._run_coordq_cli("decision", "sync").returncode, 0)

        # Mid-wait state change: exp-card leaves board and expires before answer arrives.
        self._write_board([
            {"id": "once-card", "group": "ops", "title": "Once", "options": [{"label": "yes"}, {"label": "no"}]},
        ])
        self.assertEqual(self._run_coordq_cli("decision", "sync").returncode, 0)
        self.assertEqual(self._run_coordq_cli("decision", "answered", "exp-card=yes", "once-card=yes", "once-card=no").returncode, 0)
        # Stale second answer without re-showing must not overwrite.
        self.assertEqual(self._run_coordq_cli("decision", "answered", "once-card=no").returncode, 0)

        with mock.patch.dict(os.environ, self.env):
            self.assertIsNone(self.journal.latest_decision("exp-card"))
            once = self.journal.latest_decision("once-card")
            self.assertIsNotNone(once)
            self.assertEqual(once["answer"], "yes")

    def test_exact_subject_whitespace_does_not_collide(self):
        with mock.patch.dict(os.environ, self.env):
            self.journal.record_decision("card", "no", "shyam", "coordq")
            self.journal.record_decision(" card", "yes", "shyam", "coordq")
            self.assertEqual(self.journal.latest_decision("card")["answer"], "no")
            self.assertEqual(self.journal.latest_decision(" card")["answer"], "yes")
            self.assertIsNone(self.journal.latest_decision("card "))

    def test_bad_inputs_and_malformed_journal_lines(self):
        self._write_board([
            {"id": "no-choice", "group": "ops", "title": "No choice", "options": [{"label": "yes"}]},
        ])
        self.assertEqual(self._run_coordq_cli("decision", "sync").returncode, 0)
        # Answering without =choice or with whitespace choice writes no decision record.
        self.assertEqual(self._run_coordq_cli("decision", "answered", "no-choice", "=yes", "unknown=yes").returncode, 0)

        with mock.patch.dict(os.environ, self.env):
            self.assertIsNone(self.journal.latest_decision("no-choice"))
            self.assertIsNone(self.journal.latest_decision(""))
            self.assertIsNone(self.journal.latest_decision("   "))
            self.assertIsNone(self.journal.latest_decision(None))
            self.assertIsNone(self.journal.latest_decision(123))

            err = StringIO()
            with redirect_stderr(err):
                self.assertIsNone(self.journal.record_decision("", "yes", "shyam", "coordq"))
                self.assertIsNone(self.journal.record_decision("   ", "yes", "shyam", "coordq"))
                self.assertIsNone(self.journal.record_decision(None, "yes", "shyam", "coordq"))
                self.assertIsNone(self.journal.record_decision("s", "", "shyam", "coordq"))
                self.assertIsNone(self.journal.record_decision("s", "yes", "", "coordq"))
                self.assertIsNone(self.journal.record_decision("s", "yes", "shyam", ""))
            self.assertIn("invalid subject", err.getvalue())
            self.assertIn("invalid answer", err.getvalue())
            self.assertIn("invalid by", err.getvalue())
            self.assertIn("invalid source", err.getvalue())

            # Valid decision followed by corrupted / malformed rows is still readable.
            self.journal.record_decision("clean-sub", "yes", "shyam", "coordq")
            path = Path(self.journal.journal_path(time.time()))
            with open(path, "a") as fh:
                fh.write("not json at all\n")
                fh.write('["list-not-dict"]\n')
                fh.write('{"event":"decision","ts":true,"data":{"subject":"clean-sub","answer":"bad","by":"x","source":"y"}}\n')
                fh.write('{"event":"decision","ts":NaN,"data":{"subject":"clean-sub","answer":"bad","by":"x","source":"y"}}\n')
                fh.write(f'{{"event":"decision","ts":{10**400},"data":{{"subject":"other-sub","answer":"bad","by":"x","source":"y"}}}}\n')
                fh.write('{"event":"decision","ts":9999999999,"data":{"subject":"clean-sub","answer":"","by":"x","source":"y"}}\n')
            got = self.journal.latest_decision("clean-sub")
            self.assertIsNotNone(got)
            self.assertEqual(got["answer"], "yes")

    def test_multi_value_answered_and_no_external_side_effects(self):
        self._write_board([
            {"id": "m-1", "group": "ops", "title": "M1", "options": [{"label": "yes"}]},
            {"id": "m-2", "group": "ops", "title": "M2", "options": [{"label": "mode=fast"}]},
            {"id": "m-3", "group": "ops", "title": "M3", "options": [{"label": "defer"}]},
            {"id": "m-untouched", "group": "ops", "title": "M4", "options": [{"label": "yes"}]},
        ])
        coordq = self._load_coordq()
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(coordq.subprocess, "run", side_effect=AssertionError("must not shell out")), \
                mock.patch.object(coordq.subprocess, "Popen", side_effect=AssertionError("must not shell out")), \
                mock.patch.object(coordq.subprocess, "check_output", side_effect=AssertionError("must not shell out")):
            coordq.cmd_decision(argparse.Namespace(action="sync", ids=[]))
            coordq.cmd_decision(argparse.Namespace(
                action="answered",
                ids=["m-1=yes", "m-2=mode=fast", "m-3=defer", "m-ghost=yes"],
                by="shyam",
            ))
            self.assertEqual(coordq.journal.latest_decision("m-1")["answer"], "yes")
            self.assertEqual(coordq.journal.latest_decision("m-2")["answer"], "mode=fast")
            self.assertEqual(coordq.journal.latest_decision("m-3")["answer"], "defer")
            self.assertIsNone(coordq.journal.latest_decision("m-ghost"))
            self.assertIsNone(coordq.journal.latest_decision("m-untouched"))


if __name__ == "__main__":
    unittest.main()
