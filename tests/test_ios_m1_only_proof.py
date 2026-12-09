"""iOS simulators and iOS builds run only on the M1 (Shyam 2026-12-07).

On a non-M1 host heavy refuses, in any folder: simctl boot, xcodebuild aimed at an iOS SDK or simulator,
expo run:ios, and Detox or Maestro e2e runs. macOS builds and simulator reads still run.
"""
import contextlib
from datetime import datetime, timezone
import fcntl
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import heavy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("ios_heavy_proof", ROOT / "evidence/MO-1673/ios_heavy_proof.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
Base = next(v for v in vars(base).values() if isinstance(v, type) and issubclass(v, unittest.TestCase) and hasattr(v, "invoke"))


class IosM1Only(Base):
    def invoke(self, argv, checkout, chip):
        # Keep the M1-only proof independent of the laptop switch / M1 port override and iOS lock.
        with patch.object(heavy, "_m4_ios_override_allows", return_value=False), patch.object(
            heavy, "_hold_laptop_ios_lock",
        ):
            return super().invoke(argv, checkout, chip)

    REFUSED = (
        ["xcrun", "simctl", "boot", "iPhone 18 Pro Max"],
        ["xcodebuild", "-sdk", "iphonesimulator", "build"],
        ["xcodebuild", "-destination", "platform=iOS Simulator,name=iPhone 18", "test"],
        ["npx", "expo", "run:ios"],
        ["detox", "test"],
        ["maestro", "test", "flow.yaml"],
        ["npx", "detox", "build"],
    )

    def test_m4_refuses_ios_work_in_any_folder(self):
        for argv in self.REFUSED:
            with self.subTest(argv=argv):
                code, err, admission, launch = self.invoke(argv, self.other, "Apple M4 Pro")
                self.assertNotEqual(code, 0)
                self.assertIn("iOS builds run on the M1", err)
                self.assertEqual((admission, launch), (0, 0))

    def test_m1_runs_the_same_ios_work(self):
        for argv in self.REFUSED:
            with self.subTest(argv=argv):
                self.assertEqual(self.invoke(argv, self.other, "Apple M1 Pro"), (0, "", 1, 1))

    def test_m4_still_runs_macos_builds_and_simulator_reads(self):
        for argv in (["xcodebuild", "-scheme", "MacApp", "build"], ["xcrun", "simctl", "list"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.invoke(argv, self.other, "Apple M4 Pro"), (0, "", 1, 1))


del Base

from scripts import emit_m1_health


class EmitM1HealthTests(unittest.TestCase):
    def test_parse_probe_output_valid_fallback_and_errors(self):
        parsed = emit_m1_health.parse_probe_output(
            json.dumps({"loadavg": "{ 6.04 11.39 20.24 }", "ncpu": "10", "heavy_cap": 2, "heavy_live": 1})
        )
        self.assertEqual(parsed, {"load": 6.04, "cpus": 10, "heavy_live": 1, "heavy_cap": 2, "heavy_free": 1})

        fallback = emit_m1_health.parse_probe_output(
            json.dumps({"loadavg": "14.25 10.0 8.0", "ncpu": 10, "heavy_cap": None, "heavy_live": 3})
        )
        self.assertEqual(fallback, {"load": 14.25, "cpus": 10, "heavy_live": 3, "heavy_cap": 2, "heavy_free": 0})

        for bad in ("", "not-json", json.dumps({"loadavg": "", "ncpu": "10", "heavy_live": 0})):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    emit_m1_health.parse_probe_output(bad)

    def test_dry_run_writes_nothing_and_prints_valid_row(self):
        proc = subprocess.CompletedProcess(
            args=["ssh"],
            returncode=0,
            stdout=json.dumps({"loadavg": "{ 5.50 6.10 7.20 }", "ncpu": "10", "heavy_cap": 2, "heavy_live": 0}),
            stderr="",
        )
        with tempfile.TemporaryDirectory() as td:
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with patch.object(emit_m1_health.subprocess, "run", return_value=proc):
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = emit_m1_health.main(["--dry-run", "--journal-dir", td, "--admission-load", "12.0"])
            self.assertEqual(rc, 0)
            self.assertEqual(err_buf.getvalue(), "")
            self.assertEqual(list(Path(td).iterdir()), [])
            row = json.loads(out_buf.getvalue().strip())
            self.assertEqual(row["v"], 1)
            self.assertEqual(row["event"], "runner_health")
            self.assertEqual(row["actor"], "m1-health")
            self.assertEqual(
                row["data"],
                {
                    "runner": "m1",
                    "load": 5.5,
                    "cpus": 10,
                    "admission_load": 12.0,
                    "overloaded": False,
                    "heavy_live": 0,
                    "heavy_cap": 2,
                    "heavy_free": 2,
                    "available": True,
                },
            )

    def test_ssh_failures_emit_fail_closed_row(self):
        with patch.object(
            emit_m1_health.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["ssh"], timeout=10),
        ):
            row, warn = emit_m1_health.probe_m1(now=1796841528.0)
        self.assertFalse(row["data"]["available"])
        self.assertEqual(row["data"]["reason"], "ssh_timeout_10s")
        self.assertIn("ssh_timeout_10s", warn or "")
        self.assertNotIn("Traceback", warn or "")

        fail_proc = subprocess.CompletedProcess(
            args=["ssh"],
            returncode=255,
            stdout="",
            stderr="ssh: connect to host m1 port 22: Operation timed out\n",
        )
        with tempfile.TemporaryDirectory() as td:
            err_buf = io.StringIO()
            with patch.object(emit_m1_health.subprocess, "run", return_value=fail_proc):
                with contextlib.redirect_stderr(err_buf):
                    rc = emit_m1_health.main(["--journal-dir", td])
            self.assertEqual(rc, 0)
            self.assertIn("ssh_rc_255", err_buf.getvalue())
            files = list(Path(td).glob("events-*.jsonl"))
            self.assertEqual(len(files), 1)
            saved = json.loads(files[0].read_text(encoding="utf-8").strip())
            self.assertFalse(saved["data"]["available"])
            self.assertTrue(saved["data"]["reason"].startswith("ssh_rc_255:"))

        bad_proc = subprocess.CompletedProcess(args=["ssh"], returncode=0, stdout="corrupt", stderr="")
        with patch.object(emit_m1_health.subprocess, "run", return_value=bad_proc):
            row_bad, warn_bad = emit_m1_health.probe_m1(now=1796841528.0)
        self.assertFalse(row_bad["data"]["available"])
        self.assertTrue(row_bad["data"]["reason"].startswith("parse_error:"))
        self.assertIsNotNone(warn_bad)

        ws_proc = subprocess.CompletedProcess(args=["ssh"], returncode=255, stdout="", stderr="   \n\t ")
        with patch.object(emit_m1_health.subprocess, "run", return_value=ws_proc):
            row_ws, warn_ws = emit_m1_health.probe_m1(now=1796841528.0)
        self.assertFalse(row_ws["data"]["available"])
        self.assertEqual(row_ws["data"]["reason"], "ssh_rc_255: exit_255")
        self.assertIn("ssh_rc_255", warn_ws or "")

    def test_atomic_journal_append_uses_utc_month_and_flock(self):
        ts = datetime(2026, 12, 9, 18, 30, 0, tzinfo=timezone.utc).timestamp()
        r1 = emit_m1_health.build_health_row(
            ts, {"load": 4.2, "cpus": 10, "heavy_live": 0, "heavy_cap": 2, "heavy_free": 2}, 12.0
        )
        r2 = emit_m1_health.build_unhealthy_row(ts + 30, "ssh_timeout_10s")
        locks = []
        orig_flock = fcntl.flock

        def spy_flock(fd, op):
            locks.append(op)
            return orig_flock(fd, op)

        with tempfile.TemporaryDirectory() as td:
            jdir = Path(td)
            with patch.object(emit_m1_health.fcntl, "flock", side_effect=spy_flock):
                p1 = emit_m1_health.append_journal_row(jdir, r1)
                p2 = emit_m1_health.append_journal_row(jdir, r2)
            self.assertEqual(p1, p2)
            self.assertEqual(p1.name, "events-2026-12.jsonl")
            self.assertEqual(locks, [fcntl.LOCK_EX, fcntl.LOCK_UN, fcntl.LOCK_EX, fcntl.LOCK_UN])
            lines = p1.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[0])["data"]["cpus"], 10)
            self.assertFalse(json.loads(lines[1])["data"]["available"])

if __name__ == "__main__":
    unittest.main()
