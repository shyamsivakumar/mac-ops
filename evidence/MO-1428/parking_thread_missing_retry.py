"""Parking step: structured thread_not_found retries once, then rewrites.

Refs #1275 / #1266. A transient read failure still refuses the lot.
`overnight` is a script without a .py suffix, so it is loaded by path.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OVERNIGHT = ROOT / "coordinator" / "overnight" / "overnight"

# Stub prints structured absence on stdout (RepoError keeps it) and exits 1.
STUB_MISSING = r"""#!/usr/bin/env python3
import json, os, sys
tool = sys.argv[2] if len(sys.argv) > 2 else ""
log = os.environ.get("T3_CALLS", "")
if log:
    open(log, "a").write(tool + "\n")
if tool != "t3_thread_read":
    print("stub refuses " + tool, file=sys.stderr)
    sys.exit(1)
payload = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
thread = payload.get("threadId") or ""
mode = os.environ.get("T3_FAIL_MODE", "missing")
if mode == "missing":
    print(json.dumps({"code": "thread_not_found", "threadId": thread}))
    sys.exit(1)
if mode == "timeout":
    print("stub t3mcp: timed out reading " + thread, file=sys.stderr)
    sys.exit(1)
if mode == "substring":
    # Plain text that mentions the words must NOT count as structured absence.
    print("error: maybe thread_not_found after truncating", file=sys.stderr)
    sys.exit(1)
print(json.dumps({"thread": {"threadId": thread, "status": "completed"}, "items": []}))
"""

overnight = None


def load_overnight():
    global overnight
    if overnight is not None:
        return overnight
    loader = SourceFileLoader("overnight_parking_missing", str(OVERNIGHT))
    spec = importlib.util.spec_from_loader("overnight_parking_missing", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    overnight = module
    return module


def park_env(work: Path, mode: str) -> dict:
    bin_dir = work / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "t3mcp"
    stub.write_text(STUB_MISSING)
    stub.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["OVERNIGHT_T3MCP"] = str(stub)
    env["T3_CALLS"] = str(work / "t3-calls.log")
    env["T3_FAIL_MODE"] = mode
    return env


def run_park(env: dict, fixture: Path, records: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(OVERNIGHT),
            "park",
            "--fixture",
            str(fixture),
            "--root",
            str(records),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


class ThreadRecordMissingTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_overnight()

    def test_structured_code_counts(self):
        self.assertTrue(
            self.mod.thread_record_missing(
                json.dumps({"code": "thread_not_found", "threadId": "T-x"})
            )
        )

    def test_substring_alone_does_not_count(self):
        self.assertFalse(
            self.mod.thread_record_missing(
                "error: maybe thread_not_found after truncating"
            )
        )

    def test_wrapped_stderr_tail_still_counts(self):
        # overnight wraps the failed call; the code object may sit in the tail.
        msg = (
            't3mcp call t3_thread_read {"threadId":"T-x"} failed (1): '
            '{"code":"thread_not_found"}'
        )
        self.assertTrue(self.mod.thread_record_missing(msg))


class ParkingMissingRetryTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix="park-missing-")
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.records = self.root / "records"
        (self.records / "inbox").mkdir(parents=True)
        # Leave an old lot entry so a refuse path can keep it; a rewrite
        # on confirmed absence replaces it with an empty lot.
        (self.records / "inbox" / "parking-lot.md").write_text(
            "# Parking lot\n\n## old · keep-until-rewrite\n\n"
        )
        self.fixture = self.root / "fixture.json"
        self.fixture.write_text(
            json.dumps(
                {
                    "thread": "mcp:launch:01a22b08",  # a T3 thread; T- ids are Amp threads read through Amp since #1298
                    "repo": "shyamsivakumar/mac-ops",
                    "key": "MO-1428",
                    "number": 1275,
                    "title": "parking missing retry",
                }
            )
        )

    def test_confirmed_missing_writes_lot_and_snag(self):
        env = park_env(self.root, "missing")
        result = run_park(env, self.fixture, self.records)
        combined = (result.stdout or "") + (result.stderr or "")
        self.assertEqual(
            result.returncode,
            0,
            f"expected exit 0 after confirmed absence; got {result.returncode}: {combined}",
        )
        self.assertNotRegex(combined, r"REFUSED: the parking lot")
        lot = (self.records / "inbox" / "parking-lot.md").read_text()
        snag = (self.records / "inbox" / "snag-log.md").read_text()
        self.assertIn("Parking lot", lot)
        self.assertNotIn("keep-until-rewrite", lot)
        self.assertIn("thread_not_found", snag)
        self.assertIn("still absent", snag.lower())
        self.assertIn("thread missing after retry", combined.lower())
        calls = (self.root / "t3-calls.log").read_text().strip().splitlines()
        self.assertEqual(calls.count("t3_thread_read"), 2)

    def test_transient_timeout_still_refuses(self):
        env = park_env(self.root, "timeout")
        result = run_park(env, self.fixture, self.records)
        combined = (result.stdout or "") + (result.stderr or "")
        self.assertNotEqual(result.returncode, 0)
        self.assertRegex(combined, r"REFUSED: the parking lot was not written")
        lot = (self.records / "inbox" / "parking-lot.md").read_text()
        self.assertIn("keep-until-rewrite", lot)
        calls = (self.root / "t3-calls.log").read_text().strip().splitlines()
        self.assertEqual(calls.count("t3_thread_read"), 1)

    def test_substring_false_positive_still_refuses(self):
        env = park_env(self.root, "substring")
        result = run_park(env, self.fixture, self.records)
        combined = (result.stdout or "") + (result.stderr or "")
        self.assertNotEqual(result.returncode, 0)
        self.assertRegex(combined, r"REFUSED: the parking lot")
        self.assertRegex(combined, r"thread_not_found")
        lot = (self.records / "inbox" / "parking-lot.md").read_text()
        self.assertIn("keep-until-rewrite", lot)


if __name__ == "__main__":
    unittest.main()
