"""Proof tests for MO-1500: event-driven supervisor from journal rows."""
import calendar
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SUP_PATH = ROOT / "coordinator/bin/supervisor.py"

NOW = float(calendar.timegm((2026, 12, 15, 12, 0, 0)))


def load_supervisor():
    loader = SourceFileLoader("supervisor_mo1500_proof", str(SUP_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def row(ts, event, **fields):
    base = {"v": 1, "ts": float(ts), "event": event, "actor": "test",
            "repo": None, "ticket": None, "pr": None, "head": None, "item": None,
            "attempt": None, "kind": None, "model": None, "arm": None, "data": {}}
    data = fields.pop("data", {}) or {}
    base.update(fields)
    base["data"] = {**(base.get("data") or {}), **data}
    return base


class SupervisorEventsProof(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mo1500-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.journal = root / "journal"
        self.journal.mkdir()
        self.cursor = root / "cursor.json"
        self.queue = root / "decision-queue.json"
        self.env = {
            "COORD_JOURNAL_DIR": str(self.journal),
            "COORD_SUPERVISOR_CURSOR": str(self.cursor),
            "COORD_DECISION_QUEUE": str(self.queue),
            "COORD_INBOX_HOOK": "off",
        }
        self.sup = load_supervisor()
        self.enqueued = []

    def enqueue(self, item, **kwargs):
        self.enqueued.append(item)
        return {"status": "queued", "item": dict(item)}

    def write_journal(self, lines, name="events-2026-12.jsonl"):
        path = self.journal / name
        with open(path, "ab") as fh:
            for line in lines:
                if isinstance(line, bytes):
                    fh.write(line if line.endswith(b"\n") else line + b"\n")
                else:
                    fh.write((line if line.endswith("\n") else line + "\n").encode())

    def test_merged_and_closed_yields_done(self):
        rows = [
            row(10, "merged", repo="o/r", pr=7, head="a" * 40),
            row(11, "ticket_closed", repo="o/r", pr=7, ticket=3, head="a" * 40, data={"merge": "m" * 40}),
        ]
        got = self.sup.next_steps(rows, now=12, enqueue=self.enqueue, stuck_limit=9999)
        self.assertEqual(got, [{"subject": "pr:o/r#7", "decision": "done"}])

    def test_three_identical_fix_sends_on_one_head_yields_stuck(self):
        head = "b" * 40
        rows = [row(ts, "fix_sent", repo="o/r", pr=8, head=head) for ts in (20, 21, 22)]
        got = self.sup.next_steps(rows, now=23, enqueue=self.enqueue, stuck_limit=9999)
        self.assertEqual(got, [{"subject": "pr:o/r#8", "decision": "stuck"}])

    def test_empty_window_yields_nothing(self):
        self.assertEqual(self.sup.next_steps([], now=1, enqueue=self.enqueue), [])

    def test_blocked_on_shyam_enqueues_irreversible_ask(self):
        rows = [row(30, "merge_held", repo="o/r", pr=9, data={"reason": "prompt hold"})]
        got = self.sup.next_steps(rows, now=31, enqueue=self.enqueue, stuck_limit=9999)
        self.assertEqual(got, [{"subject": "pr:o/r#9", "decision": "blocked_on_shyam"}])
        self.assertEqual(self.enqueued[0]["category"], "merge_hold")
        self.assertEqual(self.enqueued[0]["default"], "hold")

    def test_next_when_ready_ticket_and_free_capacity(self):
        rows = [row(40, "ticket_opened", repo="o/r", ticket=4)]
        got = self.sup.next_steps(rows, now=41, enqueue=self.enqueue, stuck_limit=9999, free_capacity=1)
        self.assertEqual(got, [{"subject": "ticket:o/r#4", "decision": "next"}])
        none = self.sup.next_steps(rows, now=41, enqueue=self.enqueue, stuck_limit=9999, free_capacity=0)
        self.assertEqual(none, [{"subject": "ticket:o/r#4", "decision": "nothing"}])

    def test_unreadable_rows_skipped_cursor_only_past_read(self):
        good = json.dumps(row(50, "merged", repo="o/r", pr=10, head="c" * 40), separators=(",", ":"))
        self.write_journal([b"{not-json\n", good.encode(), b"\n", b"{also-bad\n"])
        with mock.patch.dict(os.environ, self.env):
            rows, unreadable, state = self.sup.read_since({"files": {}, "unreadable": 0}, now=NOW)
        self.assertEqual(unreadable, 2)
        self.assertEqual([r["event"] for r in rows], ["merged"])
        self.assertEqual(state["files"]["events-2026-12.jsonl"], (self.journal / "events-2026-12.jsonl").stat().st_size)
        # Incomplete trailing line is not consumed.
        with open(self.journal / "events-2026-12.jsonl", "ab") as fh:
            fh.write(b"{\"ts\":51,\"event\":\"fix_sent\"")
        with mock.patch.dict(os.environ, self.env):
            rows2, unread2, state2 = self.sup.read_since(state, now=NOW)
        self.assertEqual(rows2, [])
        self.assertEqual(unread2, 0)
        self.assertEqual(state2["files"]["events-2026-12.jsonl"], state["files"]["events-2026-12.jsonl"])

    def test_once_does_not_decide_same_row_twice_and_wakes_nothing_when_idle(self):
        good = json.dumps(row(60, "merged", repo="o/r", pr=11, head="d" * 40), separators=(",", ":")) + "\n"
        self.write_journal([good])
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("no shell")), \
                mock.patch.object(self.sup.journal, "recent_rows", return_value=[]), \
                mock.patch.object(self.sup, "learned_stuck_limit", return_value=9999.0):
            out1 = io.StringIO()
            with redirect_stdout(out1), redirect_stderr(io.StringIO()):
                code1 = self.sup.main(["--once", "--cursor", str(self.cursor), "--now", str(NOW)])
            self.assertEqual(code1, 0)
            payload = json.loads(out1.getvalue())
            self.assertEqual(payload["decisions"], [{"subject": "pr:o/r#11", "decision": "done"}])
            out2 = io.StringIO()
            with redirect_stdout(out2), redirect_stderr(io.StringIO()):
                code2 = self.sup.main(["--once", "--cursor", str(self.cursor), "--now", str(NOW)])
            self.assertEqual(code2, 0)
            self.assertEqual(out2.getvalue(), "", "second --once must print nothing (no wake)")


if __name__ == "__main__":
    unittest.main()
