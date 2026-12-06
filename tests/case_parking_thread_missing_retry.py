"""Parking step: structured thread_not_found retries once, then rewrites.

Tests the live `cmd_park` / `park_decisions` path (Refs #1275 / #1266).
A transient read failure still refuses the lot.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OVERNIGHT = ROOT / "coordinator" / "overnight" / "overnight"

# Stub prints structured absence on stdout (RepoError keeps it) and exits 1.
STUB_MISSING = r"""#!/usr/bin/env python3
import json, os, sys
tool = sys.argv[2] if len(sys.argv) > 2 else ""
log = os.environ.get("T3_CALLS", "")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(tool + "\n")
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

SAMPLE_ITEM = {
    "repo": "shyamsivakumar/mac-ops",
    "key": "MO-1428",
    "number": 1275,
    "title": "parking missing retry",
    # A T3 thread; T- ids are Amp threads read through Amp since #1298.
    "builder": {"threadId": "mcp:launch:01a22b08"},
}

_overnight = None


def load_overnight():
    global _overnight
    if _overnight is not None:
        return _overnight
    loader = SourceFileLoader("overnight_parking_missing", str(OVERNIGHT))
    spec = importlib.util.spec_from_loader("overnight_parking_missing", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    _overnight = module
    return module


def run_live_park(mod, work: Path, mode: str, records: Path) -> tuple[int, str]:
    bin_dir = work / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "t3mcp"
    stub.write_text(STUB_MISSING, encoding="utf-8")
    stub.chmod(0o755)
    calls_log = work / "t3-calls.log"
    emitted: list[str] = []
    env_updates = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "OVERNIGHT_T3MCP": str(stub),
        "T3_CALLS": str(calls_log),
        "T3_FAIL_MODE": mode,
    }
    args = argparse.Namespace(dry_run=False, root=str(records), deadline=60)
    with (
        mock.patch.dict(os.environ, env_updates),
        mock.patch.object(mod, "T3MCP", str(stub)),
        mock.patch.object(mod, "emit", side_effect=lambda line="", **_kw: emitted.append(str(line))),
        mock.patch.object(mod, "policy_snapshot", return_value={}),
        mock.patch.object(mod, "read_work_items", return_value=([dict(SAMPLE_ITEM)], {}, [], "")),
        mock.patch.object(mod, "read_queue_state", return_value={}),
        mock.patch.object(mod, "read_decisions", return_value=(None, [])),
    ):
        rc = mod.cmd_park(args)
    return rc, "\n".join(emitted)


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
        self.mod = load_overnight()
        self.work = tempfile.TemporaryDirectory(prefix="park-missing-")
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.records = self.root / "records"
        (self.records / "inbox").mkdir(parents=True)
        # Leave an old lot entry so a refuse path can keep it; a rewrite
        # on confirmed absence replaces it with an empty lot.
        (self.records / "inbox" / "parking-lot.md").write_text(
            "# Parking lot\n\n## old · keep-until-rewrite\n\n",
            encoding="utf-8",
        )

    def test_confirmed_missing_writes_lot_and_snag(self):
        rc, combined = run_live_park(self.mod, self.root, "missing", self.records)
        self.assertEqual(
            rc,
            0,
            f"expected exit 0 after confirmed absence; got {rc}: {combined}",
        )
        self.assertNotRegex(combined, r"REFUSED: the parking lot")
        lot = (self.records / "inbox" / "parking-lot.md").read_text(encoding="utf-8")
        snag = (self.records / "inbox" / "snag-log.md").read_text(encoding="utf-8")
        self.assertIn("Parking lot", lot)
        self.assertNotIn("keep-until-rewrite", lot)
        self.assertIn("thread_not_found", snag)
        self.assertIn("still absent", snag.lower())
        self.assertIn("missing thread", snag.lower())
        self.assertIn("0 parked, 1 problems", combined)
        calls = (self.root / "t3-calls.log").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(calls.count("t3_thread_read"), 2)

    def test_transient_timeout_still_refuses(self):
        rc, combined = run_live_park(self.mod, self.root, "timeout", self.records)
        self.assertNotEqual(rc, 0)
        self.assertRegex(combined, r"REFUSED: the parking lot was not written")
        lot = (self.records / "inbox" / "parking-lot.md").read_text(encoding="utf-8")
        self.assertIn("keep-until-rewrite", lot)
        calls = (self.root / "t3-calls.log").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(calls.count("t3_thread_read"), 1)

    def test_substring_false_positive_still_refuses(self):
        rc, combined = run_live_park(self.mod, self.root, "substring", self.records)
        self.assertNotEqual(rc, 0)
        self.assertRegex(combined, r"REFUSED: the parking lot")
        self.assertRegex(combined, r"thread_not_found")
        lot = (self.records / "inbox" / "parking-lot.md").read_text(encoding="utf-8")
        self.assertIn("keep-until-rewrite", lot)
        calls = (self.root / "t3-calls.log").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(calls.count("t3_thread_read"), 1)


if __name__ == "__main__":
    unittest.main()
