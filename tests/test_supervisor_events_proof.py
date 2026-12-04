"""Proof tests for MO-1500: event-driven supervisor from journal rows."""
import calendar
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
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
        subj = item.get("subject")
        if any(e.get("subject") == subj for e in self.enqueued):
            return {"status": "duplicate", "item": dict(item)}
        self.enqueued.append(item)
        return {"status": "queued", "item": dict(item)}

    def write_journal(self, lines, name="events-2026-12.jsonl"):
        path = self.journal / name
        with open(path, "ab") as fh:
            for line in lines:
                raw = line if isinstance(line, bytes) else line.encode()
                fh.write(raw if raw.endswith(b"\n") else raw + b"\n")

    def once(self, **kwargs):
        args = ["--once", "--cursor", str(self.cursor), "--now", str(kwargs.get("now", NOW))]
        if "capacity" in kwargs:
            args += ["--capacity", str(kwargs["capacity"])]
        if "stuck_limit" in kwargs:
            args += ["--stuck-limit", str(kwargs["stuck_limit"])]
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("no shell")), \
                mock.patch.object(self.sup.journal, "recent_rows", return_value=[]), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = self.sup.main(args)
        return code, out.getvalue()

    def test_merged_and_closed_yields_done(self):
        rows = [
            row(10, "merged", repo="o/r", pr=7, head="a" * 40),
            row(11, "ticket_closed", repo="o/r", pr=7, ticket=3, head="a" * 40, data={"merge": "m" * 40}),
        ]
        got = self.sup.next_steps(rows, now=12, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(got, [{"subject": "pr:o/r#7", "decision": "done"}])

    def test_merged_alone_is_not_done_until_closed(self):
        mem = {}
        first = self.sup.next_steps(
            [row(10, "merged", repo="o/r", pr=7, head="a" * 40)],
            now=11, enqueue=self.enqueue, stuck_limit=9999, memory=mem)
        self.assertEqual(first, [{"subject": "pr:o/r#7", "decision": "nothing"}])
        self.assertTrue(mem["pr:o/r#7"]["merged"])
        second = self.sup.next_steps(
            [row(12, "ticket_closed", repo="o/r", pr=7, ticket=3)],
            now=13, enqueue=self.enqueue, stuck_limit=9999, memory=mem)
        self.assertEqual(second, [{"subject": "pr:o/r#7", "decision": "done"}])

    def test_three_identical_fix_sends_on_one_head_yields_stuck(self):
        head = "b" * 40
        rows = [row(ts, "fix_sent", repo="o/r", pr=8, head=head) for ts in (20, 21, 22)]
        got = self.sup.next_steps(rows, now=23, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(got, [{"subject": "pr:o/r#8", "decision": "stuck"}])

    def test_split_fix_sends_across_wakes_reach_stuck(self):
        head = "b" * 40
        for i in range(3):
            self.write_journal([json.dumps(row(NOW + i, "fix_sent", repo="o/r", pr=8, head=head), separators=(",", ":"))])
            code, text = self.once(now=NOW + i + 0.5, stuck_limit=9999)
            self.assertEqual(code, 0)
            if i < 2:
                self.assertEqual(text, "", f"wake {i + 1} must stay quiet")
            else:
                self.assertEqual(json.loads(text)["decisions"], [{"subject": "pr:o/r#8", "decision": "stuck"}])

    def test_quiet_stall_after_cursor_advances_yields_stuck(self):
        self.write_journal([json.dumps(row(NOW, "fix_sent", repo="o/r", pr=9, head="c" * 40), separators=(",", ":"))])
        code, text = self.once(now=NOW + 1, stuck_limit=50)
        self.assertEqual(code, 0)
        self.assertEqual(text, "")
        code2, text2 = self.once(now=NOW + 100, stuck_limit=50)
        self.assertEqual(code2, 0)
        self.assertEqual(json.loads(text2)["decisions"], [{"subject": "pr:o/r#9", "decision": "stuck"}])
        code3, text3 = self.once(now=NOW + 200, stuck_limit=50)
        self.assertEqual(code3, 0)
        self.assertEqual(text3, "", "repeat idle wake must not re-emit stuck")

    def test_empty_window_yields_nothing(self):
        self.assertEqual(self.sup.next_steps([], now=1, enqueue=self.enqueue, memory={}), [])

    def test_blocked_on_shyam_enqueues_irreversible_ask(self):
        rows = [row(30, "merge_held", repo="o/r", pr=9, data={"reason": "prompt hold"})]
        got = self.sup.next_steps(rows, now=31, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(got, [{"subject": "pr:o/r#9", "decision": "blocked_on_shyam"}])
        self.assertEqual(self.enqueued[0]["category"], "merge_hold")
        self.assertEqual(self.enqueued[0]["default"], "hold")

    def test_next_when_ready_ticket_and_free_capacity(self):
        rows = [row(40, "ticket_opened", repo="o/r", ticket=4)]
        got = self.sup.next_steps(rows, now=41, enqueue=self.enqueue, stuck_limit=9999, free_capacity=1, memory={})
        self.assertEqual(got, [{"subject": "ticket:o/r#4", "decision": "next"}])
        none = self.sup.next_steps(rows, now=41, enqueue=self.enqueue, stuck_limit=9999, free_capacity=0, memory={})
        self.assertEqual(none, [{"subject": "ticket:o/r#4", "decision": "nothing"}])

    def test_opened_then_started_is_not_next(self):
        rows = [
            row(40, "ticket_opened", repo="o/r", ticket=4),
            row(41, "ticket_started", repo="o/r", ticket=4),
        ]
        got = self.sup.next_steps(rows, now=42, enqueue=self.enqueue, stuck_limit=9999, free_capacity=1, memory={})
        self.assertEqual(got, [{"subject": "ticket:o/r#4", "decision": "nothing"}])

    def test_unreadable_rows_skipped_cursor_only_past_read(self):
        good = json.dumps(row(50, "merged", repo="o/r", pr=10, head="c" * 40), separators=(",", ":"))
        self.write_journal([b"{not-json\n", good.encode(), b"\n", b"{also-bad\n"])
        with mock.patch.dict(os.environ, self.env):
            rows, unreadable, state = self.sup.read_since({"files": {}, "unreadable": 0}, now=NOW)
        self.assertEqual(unreadable, 2)
        self.assertEqual([r["event"] for r in rows], ["merged"])
        self.assertEqual(state["files"]["events-2026-12.jsonl"], (self.journal / "events-2026-12.jsonl").stat().st_size)
        with open(self.journal / "events-2026-12.jsonl", "ab") as fh:
            fh.write(b"{\"ts\":51,\"event\":\"fix_sent\"")
        with mock.patch.dict(os.environ, self.env):
            rows2, unread2, state2 = self.sup.read_since(state, now=NOW)
        self.assertEqual(rows2, [])
        self.assertEqual(unread2, 0)
        self.assertEqual(state2["files"]["events-2026-12.jsonl"], state["files"]["events-2026-12.jsonl"])

    def test_once_does_not_decide_same_row_twice_and_wakes_nothing_when_idle(self):
        self.write_journal([
            json.dumps(row(NOW, "merged", repo="o/r", pr=11, head="d" * 40), separators=(",", ":")),
            json.dumps(row(NOW + 1, "ticket_closed", repo="o/r", pr=11, ticket=5), separators=(",", ":")),
        ])
        code1, text1 = self.once(now=NOW)
        self.assertEqual(code1, 0)
        self.assertEqual(json.loads(text1)["decisions"], [{"subject": "pr:o/r#11", "decision": "done"}])
        code2, text2 = self.once(now=NOW)
        self.assertEqual(code2, 0)
        self.assertEqual(text2, "", "second --once must print nothing (no wake)")

    def test_overlapping_once_decides_row_only_once(self):
        self.write_journal([
            json.dumps(row(NOW, "merged", repo="o/r", pr=12, head="e" * 40), separators=(",", ":")),
            json.dumps(row(NOW + 1, "ticket_closed", repo="o/r", pr=12, ticket=6), separators=(",", ":")),
        ])
        barrier = threading.Barrier(2)
        results = []

        def worker():
            barrier.wait(timeout=5)
            results.append(self.sup.run_once(path=str(self.cursor), now=NOW, stuck_limit=9999))

        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(self.sup.journal, "recent_rows", return_value=[]), \
                ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: worker(), range(2)))
        actionable = [[d for d in decisions if d["decision"] != "nothing"] for decisions, _ in results]
        decided = [a for a in actionable if a]
        self.assertEqual(len(decided), 1, actionable)
        self.assertEqual(decided[0], [{"subject": "pr:o/r#12", "decision": "done"}])
        self.assertEqual(sum(1 for a in actionable if not a), 1)

    def test_partial_merged_alone_is_not_done(self):
        got = self.sup.next_steps(
            [row(10, "partial_merged", repo="o/r", pr=7, head="a" * 40)],
            now=11, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(got, [{"subject": "pr:o/r#7", "decision": "nothing"}])

    def test_intervening_progress_resets_fix_streak(self):
        head = "b" * 40
        rows = [
            row(20, "fix_sent", repo="o/r", pr=8, head=head),
            row(21, "fix_sent", repo="o/r", pr=8, head=head),
            row(22, "attempt_started", repo="o/r", pr=8, head=head),
            row(23, "fix_sent", repo="o/r", pr=8, head=head),
        ]
        got = self.sup.next_steps(rows, now=24, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(got, [{"subject": "pr:o/r#8", "decision": "nothing"}])

    def test_overflow_timestamp_is_skipped_and_counted(self):
        huge = json.dumps({"ts": 10 ** 400, "event": "fix_sent", "repo": "o/r", "pr": 1, "head": "c" * 40}, separators=(",", ":"))
        good = json.dumps(row(NOW, "merged", repo="o/r", pr=13, head="d" * 40), separators=(",", ":"))
        close = json.dumps(row(NOW + 1, "ticket_closed", repo="o/r", pr=13, ticket=7), separators=(",", ":"))
        self.write_journal([huge, good, close])
        with mock.patch.dict(os.environ, self.env):
            rows, unreadable, state = self.sup.read_since({"files": {}, "unreadable": 0}, now=NOW)
        self.assertEqual(unreadable, 1)
        self.assertEqual([r["event"] for r in rows], ["merged", "ticket_closed"])
        # Cursor advanced past the huge row so retries continue.
        self.assertGreater(state["files"]["events-2026-12.jsonl"], 0)

    def test_corrupt_cursor_errors_without_reset(self):
        self.cursor.write_text("{not-json", encoding="utf-8")
        before = self.cursor.read_text(encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env),                 mock.patch.object(subprocess, "run", side_effect=AssertionError("no shell")),                 mock.patch.object(self.sup.journal, "recent_rows", return_value=[]),                 redirect_stdout(out), redirect_stderr(err):
            code = self.sup.main(["--once", "--cursor", str(self.cursor), "--now", str(NOW)])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(self.cursor.read_text(encoding="utf-8"), before)
        self.assertIn("cursor unreadable", err.getvalue())

    def test_duplicate_enqueue_is_idempotent(self):
        rows = [row(30, "merge_held", repo="o/r", pr=9, data={"reason": "prompt hold"})]
        first = self.sup.next_steps(rows, now=31, enqueue=self.enqueue, stuck_limit=9999, memory={})
        second = self.sup.next_steps(rows, now=32, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(first, [{"subject": "pr:o/r#9", "decision": "blocked_on_shyam"}])
        self.assertEqual(second, [{"subject": "pr:o/r#9", "decision": "nothing"}])
        self.assertEqual(len(self.enqueued), 1)


    def test_approval_wait_started_for_shyam_enqueues(self):
        rows = [row(35, "approval_wait_started", data={"wait_id": "mo-approval", "owner": "shyam"})]
        got = self.sup.next_steps(rows, now=36, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(got, [{"subject": "item:mo-approval", "decision": "blocked_on_shyam"}])
        self.assertEqual(self.enqueued[0]["subject"], "mo-approval")
        self.assertEqual(self.enqueued[0]["category"], "merge_hold")

    def test_progress_after_three_fixes_clears_stuck(self):
        head, mem = "b" * 40, {}
        stuck = self.sup.next_steps(
            [row(ts, "fix_sent", repo="o/r", pr=8, head=head) for ts in (20, 21, 22)],
            now=23, enqueue=self.enqueue, stuck_limit=9999, memory=mem)
        self.assertEqual(stuck, [{"subject": "pr:o/r#8", "decision": "stuck"}])
        for ev in ("pr_new_head", "attempt_started"):
            mem2 = dict(mem)
            mem2["pr:o/r#8"] = dict(mem["pr:o/r#8"])
            got = self.sup.next_steps(
                [row(30, ev, repo="o/r", pr=8, head="c" * 40)],
                now=31, enqueue=self.enqueue, stuck_limit=9999, memory=mem2)
            self.assertEqual(got, [{"subject": "pr:o/r#8", "decision": "nothing"}], ev)
            self.assertEqual(mem2["pr:o/r#8"]["fix_count"], 0, ev)
            self.assertFalse(mem2["pr:o/r#8"].get("stuck_reported"), ev)

    def test_multiple_asks_in_one_batch_all_enqueue(self):
        rows = [
            row(40, "merge_held", repo="o/r", pr=9, data={"reason": "prompt hold"}),
            row(41, "approval_wait_started", repo="o/r", pr=9,
                data={"wait_id": "mo-approval-9", "owner": "shyam"}),
        ]
        got = self.sup.next_steps(rows, now=42, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(got, [{"subject": "pr:o/r#9", "decision": "blocked_on_shyam"}])
        self.assertEqual({e["subject"] for e in self.enqueued}, {"merge_hold:o/r#9", "mo-approval-9"})
        again = self.sup.next_steps(rows, now=43, enqueue=self.enqueue, stuck_limit=9999, memory={})
        self.assertEqual(again, [{"subject": "pr:o/r#9", "decision": "nothing"}])
        self.assertEqual(len(self.enqueued), 2)



def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_after_launch_proof,
        case_attempt_end_proof,
        case_attempt_every_launch_proof,
        case_attempts_skip_held_proof,
        case_dead_run_recovery_proof,
        case_dead_run_settles_proof,
        case_early_end_events_proof,
        case_early_end_signal_proof,
        case_lease_stuck_failover_proof,
        case_shift_context_cfg_proof,
        case_shift_context_run_pass_proof,
        case_status_in_pi_proof,
        case_status_line_proof,
        case_supervisor_acts_proof,
        case_supervisor_claim_holds_proof,
        case_supervisor_progress_cut_proof,
        case_wait_graph_deadlock,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "SupervisorDomainTests",
        [
            case_after_launch_proof,
            case_attempt_end_proof,
            case_attempt_every_launch_proof,
            case_attempts_skip_held_proof,
            case_dead_run_recovery_proof,
            case_dead_run_settles_proof,
            case_early_end_events_proof,
            case_early_end_signal_proof,
            case_lease_stuck_failover_proof,
            case_shift_context_cfg_proof,
            case_shift_context_run_pass_proof,
            case_status_in_pi_proof,
            case_status_line_proof,
            case_supervisor_acts_proof,
            case_supervisor_claim_holds_proof,
            case_supervisor_progress_cut_proof,
            case_wait_graph_deadlock,
        ],
        groups=12,
    )(loader, standard_tests, pattern)


if __name__ == "__main__":
    unittest.main()
