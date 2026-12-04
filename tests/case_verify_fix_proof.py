"""Proof tests for coordinator/bin/verify_fix.py (MO-1412, VERIFY-1)."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))
import verify_fix as vf  # noqa: E402

BASE_TS = 1795600000.0  # 2026-11-25T... UTC


def _write_jsonl(path: Path, lines):
    with open(path, "w", encoding="utf-8") as fh:
        for line in lines:
            fh.write((line if isinstance(line, str) else json.dumps(line)) + "\n")


def _row(ts, event="close_failed", **data):
    return {"v": 1, "ts": ts, "event": event, "repo": "shyamsivakumar/mac-ops", "data": data}


def _fake_runner(responses=None):
    calls = []
    responses = list(responses or [])

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        rc, out, err = responses.pop(0) if responses else (0, "", "")
        return subprocess.CompletedProcess(cmd, rc, out, err)

    return run, calls


class VerifyFixProofTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.jdir = self.root / "journal"
        self.jdir.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_fixed_when_fault_stops_after_merge(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(BASE_TS - 36 * 3600, "close_failed", check="scope"),
            _row(BASE_TS - 24 * 3600, "close_failed", check="scope"),
            _row(BASE_TS - 12 * 3600, "close_failed", check="scope"),
            _row(BASE_TS + 6 * 3600, "close_failed", check="proof file"),
        ])
        ev, fields = vf.parse_signature("close_failed check=scope")
        res = vf.verify_fix(ev, fields, BASE_TS, sources=[str(self.jdir)], now=BASE_TS + 24 * 3600)
        self.assertEqual(res["verdict"], vf.FIXED)
        self.assertEqual(res["before_count"], 3)
        self.assertEqual(res["after_count"], 0)
        self.assertGreater(res["before_rate"], 0.0)
        self.assertEqual(res["after_rate"], 0.0)

    def test_not_fixed_when_rate_stays_same(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(BASE_TS - 48 * 3600, "round_cap", reviews=3),
            _row(BASE_TS - 24 * 3600, "round_cap", reviews=3),
            _row(BASE_TS - 6 * 3600, "round_cap", reviews=3),
            _row(BASE_TS + 6 * 3600, "round_cap", reviews=3),
            _row(BASE_TS + 24 * 3600, "round_cap", reviews=3),
            _row(BASE_TS + 48 * 3600, "round_cap", reviews=3),
        ])
        ev, fields = vf.parse_signature("round_cap")
        res = vf.verify_fix(ev, fields, BASE_TS, sources=[str(self.jdir)], now=BASE_TS + 72 * 3600)
        self.assertEqual(res["verdict"], vf.NOT_FIXED)
        self.assertEqual(res["before_count"], 3)
        self.assertEqual(res["after_count"], 3)
        self.assertEqual(res["before_rate"], res["after_rate"])

    def test_exact_unrounded_ratio_boundary_and_after_hours_in_comment(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        # 8 before, 2 after over equal 72h windows = exact 0.25 ratio -> fixed (no rounding flip)
        _write_jsonl(jfile, [
            *[_row(BASE_TS - (i + 1) * 3600, "round_cap") for i in range(8)],
            _row(BASE_TS + 10 * 3600, "round_cap"),
            _row(BASE_TS + 20 * 3600, "round_cap"),
        ])
        res = vf.verify_fix("round_cap", [], BASE_TS, sources=[str(self.jdir)], now=BASE_TS + 172 * 3600)
        self.assertEqual(res["verdict"], vf.FIXED)
        self.assertEqual(res["after_hours"], 72.0)

        # Add 1 more after event -> 3/8 > 0.25 -> not fixed; reopen comment uses 72.0h (after_hours), not 172.0h
        with open(jfile, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(_row(BASE_TS + 30 * 3600, "round_cap")) + "\n")
        res2 = vf.verify_fix("round_cap", [], BASE_TS, sources=[str(self.jdir)], now=BASE_TS + 172 * 3600)
        self.assertEqual(res2["verdict"], vf.NOT_FIXED)
        runner, calls = _fake_runner()
        comment = vf.reopen_ticket("shyamsivakumar/mac-ops", 950, res2, runner=runner)
        self.assertIn("After (72.0h): 3", comment)
        self.assertNotIn("172.0h", comment)
        self.assertEqual(len(calls), 1)

    def test_too_early_under_minimum_window_and_mid_wait_state_change(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(BASE_TS - 10 * 3600, "launch_failed", error="thread_not_found"),
            _row(BASE_TS - 4 * 3600, "launch_failed", error="thread_not_found"),
            _row(BASE_TS + 1 * 3600, "launch_failed", error="thread_not_found"),
        ])
        runner, calls = _fake_runner()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vf.main([
                "--ticket", "1266", "--merged-at", str(BASE_TS),
                "--signature", "launch_failed error~=thread_not_found",
                "--source", str(self.jdir), "--now", str(BASE_TS + 2 * 3600),
                "--reopen", "--json",
            ], runner=runner)
        self.assertEqual(rc, 0)
        first = json.loads(buf.getvalue())
        self.assertEqual(first["verdict"], vf.TOO_EARLY)
        self.assertFalse(first["reopened"])
        self.assertEqual(calls, [])

        with open(jfile, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(_row(BASE_TS + 10 * 3600, "launch_failed", error="thread_not_found")) + "\n")
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = vf.main([
                "--ticket", "1266", "--merged-at", str(BASE_TS),
                "--signature", "launch_failed error~=thread_not_found",
                "--source", str(self.jdir), "--now", str(BASE_TS + 24 * 3600),
                "--reopen", "--json",
            ], runner=runner)
        self.assertEqual(rc2, 0)
        second = json.loads(buf2.getvalue())
        self.assertEqual(second["verdict"], vf.NOT_FIXED)
        self.assertTrue(second["reopened"])
        self.assertEqual(len(calls), 1)
        cmd = calls[0][0]
        self.assertEqual(cmd[:5], ["gh", "issue", "reopen", "1266", "-R"])
        comment = cmd[cmd.index("--comment") + 1]
        self.assertIn("Before", comment)
        self.assertIn("After (24.0h): 2", comment)

    def test_report_only_without_reopen_writes_nothing(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(BASE_TS - 12 * 3600, "refused", reason="taskType missing"),
            _row(BASE_TS + 12 * 3600, "refused", reason="taskType missing"),
        ])
        runner, calls = _fake_runner()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vf.main([
                "--ticket", "999", "--merged-at", str(BASE_TS),
                "--event", "refused", "--field", "reason~=taskType",
                "--source", str(self.jdir), "--now", str(BASE_TS + 24 * 3600), "--json",
            ], runner=runner)
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["verdict"], vf.NOT_FIXED)
        self.assertFalse(out["reopened"])
        self.assertEqual(calls, [])

    def test_reopen_guardrails_reject_too_early_and_missing_numbers(self):
        runner, calls = _fake_runner()
        with self.assertRaises(ValueError):
            vf.reopen_ticket("shyamsivakumar/mac-ops", 10, {
                "verdict": vf.TOO_EARLY, "event": "round_cap", "fields": [],
                "window_hours": 72.0, "elapsed_hours": 2.0, "after_hours": 2.0,
                "before_count": 3, "before_rate": 1.0, "after_count": 0, "after_rate": 0.0,
                "reason": "too early", "bad_lines": 0,
            }, runner=runner)
        with self.assertRaises(ValueError):
            vf.reopen_ticket("shyamsivakumar/mac-ops", 10, {
                "verdict": vf.NOT_FIXED, "event": "round_cap", "fields": [],
                "window_hours": 72.0, "elapsed_hours": 24.0, "after_hours": 24.0,
                "before_count": None, "before_rate": 1.0, "after_count": 2, "after_rate": 2.0,
                "reason": "still firing", "bad_lines": 0,
            }, runner=runner)
        self.assertEqual(calls, [])

    def test_unreadable_lines_including_overflow_counted_and_skipped(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            "{broken json",
            "[]",
            json.dumps({"event": "round_cap", "ts": "nope"}),
            json.dumps({"event": "round_cap", "ts": True}),
            '{"event": "round_cap", "ts": ' + ("9" * 400) + "}",
            _row(BASE_TS - 24 * 3600, "round_cap"),
            _row(BASE_TS - 12 * 3600, "round_cap"),
        ])
        res = vf.verify_fix("round_cap", [], BASE_TS, sources=[str(self.jdir)], now=BASE_TS + 24 * 3600)
        self.assertEqual(res["bad_lines"], 5)
        self.assertEqual(res["read_errors"], [])
        self.assertEqual(res["verdict"], vf.FIXED)
        self.assertEqual(res["before_count"], 2)
        self.assertEqual(res["after_count"], 0)

    def test_partial_read_error_forces_too_early_never_not_fixed(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(BASE_TS - 10 * 3600, "round_cap"),
            _row(BASE_TS + 10 * 3600, "round_cap"),
            _row(BASE_TS + 20 * 3600, "round_cap"),
        ])
        missing = str(self.root / "does-not-exist.jsonl")
        runner, calls = _fake_runner()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vf.main([
                "--ticket", "950", "--merged-at", str(BASE_TS), "--signature", "round_cap",
                "--source", str(self.jdir), "--source", missing,
                "--now", str(BASE_TS + 30 * 3600), "--reopen", "--json",
            ], runner=runner)
        self.assertEqual(rc, 0)
        res = json.loads(buf.getvalue())
        self.assertEqual(res["verdict"], vf.TOO_EARLY)
        self.assertTrue(res["read_errors"])
        self.assertFalse(res["reopened"])
        self.assertEqual(calls, [])

        bad_file = self.jdir / "events-2026-12.jsonl"
        bad_file.write_bytes(b"\xff\xfe\x00invalid-utf8\n")
        res2 = vf.verify_fix("round_cap", [], BASE_TS, sources=[str(self.jdir)], now=BASE_TS + 30 * 3600)
        self.assertEqual(res2["verdict"], vf.TOO_EARLY)
        self.assertTrue(res2["read_errors"])

    def test_ticket_body_and_linked_pr_merged_at_lookup(self):
        merge_ts = vf.parse_ts("2026-11-25T10:00:00Z")
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(merge_ts - 12 * 3600, "close_failed", check="scope"),
            _row(merge_ts + 12 * 3600, "close_failed", check="scope"),
        ])
        issue_json = json.dumps({"body": "## Goal\nFix scope\nFault signature: close_failed data.check=scope\n"})
        prs_json = json.dumps([
            {"number": 980, "mergedAt": "2026-11-24T01:00:00Z", "body": "Refs #980 unrelated"},
            {"number": 984, "mergedAt": "2026-11-25T10:00:00Z", "body": "Refs #983\nFix scope"},
        ])
        runner, calls = _fake_runner([(0, issue_json, ""), (0, prs_json, ""), (0, "", "")])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vf.main([
                "--ticket", "983", "--source", str(self.jdir),
                "--now", str(merge_ts + 24 * 3600), "--reopen", "--json",
            ], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][0][:4], ["gh", "issue", "view", "983"])
        self.assertEqual(calls[1][0][:4], ["gh", "pr", "list", "-R"])
        self.assertEqual(calls[2][0][:4], ["gh", "issue", "reopen", "983"])

        # Manually closed ticket with no linked merged PR must fail and never reopen
        runner2, calls2 = _fake_runner([(0, issue_json, ""), (0, "[]", "")])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc2 = vf.main(["--ticket", "983", "--source", str(self.jdir), "--reopen"], runner=runner2)
        self.assertEqual(rc2, 1)
        self.assertIn("no merged PR found", err.getvalue())
        self.assertEqual(len(calls2), 2)

    def test_multi_value_sources_fields_and_batch(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(BASE_TS - 20 * 3600, "close_failed", check="scope"),
            _row(BASE_TS - 10 * 3600, "close_failed", check="scope"),
            _row(BASE_TS + 10 * 3600, "close_failed", check="scope"),
        ])
        inc_file = self.root / "incidents.jsonl"
        _write_jsonl(inc_file, [
            {"ts": BASE_TS - 24 * 3600, "cls": "CONTEXT_OVERFLOW", "src": "session"},
            {"ts": BASE_TS - 12 * 3600, "cls": "CONTEXT_OVERFLOW", "src": "session"},
        ])
        batch_file = self.root / "batch.json"
        batch_file.write_text(json.dumps([
            {"ticket": 983, "merged_at": BASE_TS, "signature": "close_failed check=scope repo=shyamsivakumar/mac-ops", "sources": [str(self.jdir)]},
            {"ticket": 1343, "merged_at": BASE_TS, "signature": "CONTEXT_OVERFLOW src=session", "sources": [str(inc_file)]},
            {"ticket": 1397, "merged_at": BASE_TS + 20 * 3600, "signature": "close_failed check=scope", "sources": [str(self.jdir)]},
        ]), encoding="utf-8")
        runner, calls = _fake_runner()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vf.main([
                "--batch", str(batch_file), "--now", str(BASE_TS + 24 * 3600),
                "--reopen", "--json",
            ], runner=runner)
        self.assertEqual(rc, 0)
        res = json.loads(buf.getvalue())
        self.assertEqual([r["verdict"] for r in res], [vf.NOT_FIXED, vf.FIXED, vf.TOO_EARLY])
        self.assertEqual([r["reopened"] for r in res], [True, False, False])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][3], "983")

    def test_fractional_ticket_in_batch_rejected_before_any_reopen(self):
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [_row(BASE_TS - 10 * 3600, "round_cap"), _row(BASE_TS + 10 * 3600, "round_cap")])
        batch_file = self.root / "bad_batch.json"
        batch_file.write_text(json.dumps([
            {"ticket": 950, "merged_at": BASE_TS, "signature": "round_cap", "sources": [str(self.jdir)]},
            {"ticket": 12.9, "merged_at": BASE_TS, "signature": "round_cap", "sources": [str(self.jdir)]},
        ]), encoding="utf-8")
        runner, calls = _fake_runner()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = vf.main(["--batch", str(batch_file), "--now", str(BASE_TS + 24 * 3600), "--reopen"], runner=runner)
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [])
        self.assertIn("invalid ticket number", err.getvalue())

    def test_bad_inputs_print_one_line_and_exit_nonzero(self):
        for argv in (
            ["--signature", "", "--merged-at", str(BASE_TS), "--source", str(self.jdir)],
            ["--signature", "bad event name!", "--merged-at", str(BASE_TS), "--source", str(self.jdir)],
            ["--signature", "round_cap", "--merged-at", "not-a-timestamp", "--source", str(self.jdir)],
            ["--signature", "round_cap", "--merged-at", str(BASE_TS), "--window-hours", "0", "--source", str(self.jdir)],
            ["--signature", "round_cap", "--merged-at", str(BASE_TS), "--window-hours", "1", "--min-window-hours", "12", "--source", str(self.jdir)],
            ["--signature", "round_cap", "--merged-at", str(BASE_TS), "--window-hours", "nan", "--source", str(self.jdir)],
            ["--repo", "bad repo; rm -rf", "--ticket", "1", "--signature", "round_cap", "--merged-at", str(BASE_TS), "--source", str(self.jdir), "--now", str(BASE_TS + 24 * 3600), "--reopen"],
        ):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = vf.main(argv, runner=_fake_runner()[0])
            self.assertEqual(rc, 1, f"expected failure for {argv}")
            lines = err.getvalue().strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertNotIn("Traceback", err.getvalue())

    def test_empty_directory_is_read_error_too_early(self):
        empty = self.root / "empty_journal"
        empty.mkdir()
        res = vf.verify_fix("round_cap", [], BASE_TS, sources=[str(empty)], now=BASE_TS + 24 * 3600)
        self.assertEqual(res["verdict"], vf.TOO_EARLY)
        self.assertTrue(res["read_errors"])


if __name__ == "__main__":
    unittest.main()
