import ast
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "coordinator/bin/status_line.py"


def load_status_line():
    loader = SourceFileLoader("status_line_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def write_jsonl(path, rows):
    with open(path, "wb") as fh:
        for row in rows:
            if isinstance(row, bytes):
                fh.write(row + b"\n")
            elif isinstance(row, str):
                fh.write((row + "\n").encode("utf-8"))
            else:
                fh.write((json.dumps(row) + "\n").encode("utf-8"))


class StatusLineProofTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_status_line()
        self.now = 1796169600.0  # 2026-12-02T00:00:00Z

    def test_empty_and_missing_journal_print_zeros(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()
            missing_dir = Path(tmp) / "does-not-exist"
            missing_blocked = Path(tmp) / "providers-blocked.json"
            expected = {
                "merges": 0,
                "open_prs_at_gate": 0,
                "round_cap_prs": 0,
                "stalled_attempts": 0,
                "blocked_providers": 0,
                "oldest_waiting_on_shyam": None,
                "unreadable_lines": 0,
            }
            for jdir in (empty_dir, missing_dir):
                got = self.mod.summarize(str(jdir), str(missing_blocked), now=self.now)
                self.assertEqual(got, expected)
                line = self.mod.format_line(got)
                self.assertEqual(
                    line,
                    "merges=0 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0",
                )
                self.assertNotIn("\n", line)

    def test_hand_built_journal_all_fields_and_json_parity(self):
        now = self.now
        rows = [
            # Outside 24h window -> ignored
            {"ts": now - 90000, "event": "merged", "repo": "o/r", "pr": 1},
            {"ts": now - 90000, "event": "gate_queued", "repo": "o/r", "pr": 2, "head": "aaa"},
            {"ts": now - 90000, "event": "decision_shown", "item": "too-old"},
            # Merges: 2 distinct PRs (one duplicated across merged + merged_outside_lane)
            {"ts": now - 7200, "event": "merged", "repo": "o/r", "pr": 10},
            {"ts": now - 7100, "event": "merged_outside_lane", "repo": "o/r", "pr": 10},
            {"ts": now - 3600, "event": "merged_outside_lane", "repo": "o/r", "pr": 11},
            # Gate: PR 20 open; PR 21 closed by verdict; PR 22 cleared by merge
            {"ts": now - 3000, "event": "gate_queued", "repo": "o/r", "pr": 20, "head": "h20"},
            {"ts": now - 2900, "event": "gate_queued", "repo": "o/r", "pr": 21, "head": "h21"},
            {"ts": now - 2800, "event": "gate_verdict", "repo": "o/r", "pr": 21, "head": "h21", "data": {"verdict": "FAIL"}},
            {"ts": now - 2700, "event": "gate_queued", "repo": "o/r", "pr": 22, "head": "h22"},
            {"ts": now - 2600, "event": "merged", "repo": "o/r", "pr": 22},
            # Round cap: PR 30 stays capped; PR 31 waived; PR 32 merged
            {"ts": now - 2500, "event": "round_cap", "repo": "o/r", "pr": 30},
            {"ts": now - 2400, "event": "round_cap", "repo": "o/r", "pr": 31},
            {"ts": now - 2300, "event": "gate_cap_waived", "repo": "o/r", "pr": 31},
            {"ts": now - 2200, "event": "round_cap", "repo": "o/r", "pr": 32},
            {"ts": now - 2100, "event": "merged", "repo": "o/r", "pr": 32},
            # Stalled attempts:
            # tk 100 started 150m ago, never ended -> stalled (aged)
            {"ts": now - 9000, "event": "ticket_started", "repo": "o/r", "ticket": 100},
            # tk 101 started 10m ago -> active, not stalled
            {"ts": now - 600, "event": "ticket_started", "repo": "o/r", "ticket": 101},
            # tk 102 started 160m ago, closed -> not stalled
            {"ts": now - 9600, "event": "ticket_started", "repo": "o/r", "ticket": 102},
            {"ts": now - 5000, "event": "ticket_closed", "repo": "o/r", "ticket": 102},
            # tk 103 stopped due to stall -> stalled (explicit)
            {"ts": now - 8000, "event": "card_stopped", "repo": "o/r", "ticket": 103, "data": {"reason": "stall: no progress for 122 min"}},
            # tk 104 attempt_ended cut -> stalled (explicit)
            {"ts": now - 4000, "event": "attempt_ended", "repo": "o/r", "ticket": 104, "data": {"status": "cut"}},
            # Waiting on Shyam:
            # non-shyam approval wait ignored
            {"ts": now - 7000, "event": "approval_wait_started", "data": {"wait_id": "other-owner", "owner": "bot"}},
            # w-oldest ended -> cleared
            {"ts": now - 6000, "event": "approval_wait_started", "data": {"wait_id": "w-ended", "owner": "shyam"}},
            {"ts": now - 5000, "event": "approval_wait_ended", "data": {"wait_id": "w-ended"}},
            # dec-oldest open 90m ago (with newline to prove sanitization)
            {"ts": now - 5400, "event": "decision_shown", "item": "dec-oldest\nline2"},
            # w-newer open 20m ago
            {"ts": now - 1200, "event": "approval_wait_started", "data": {"wait_id": "w-newer", "owner": "shyam"}},
        ]
        blocked = {
            "blocked": {
                "manual:one": {"reason": "manual"},
                "quota:expired-still-blocked": {"expires_at": now - 100, "reason": "quota"},
                "cool:active": {"cooldown": True, "expires_at": now + 300},
                "cool:expired-epoch": {"cooldown": True, "expires_at": now - 10},
                "cool:expired-iso": {"cooldown": True, "until": "2026-12-01T23:00:00.1234567Z"},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            write_jsonl(jdir / "events-2026-12.jsonl", rows)
            bfile = Path(tmp) / "providers-blocked.json"
            bfile.write_text(json.dumps(blocked))

            # CLI text run
            res_text = subprocess.run(
                [sys.executable, str(SCRIPT), "--journal-dir", str(jdir), "--blocked-file", str(bfile), "--now", str(now)],
                capture_output=True, text=True, check=True,
            )
            # CLI --json run
            res_json = subprocess.run(
                [sys.executable, str(SCRIPT), "--json", "--journal-dir", str(jdir), "--blocked-file", str(bfile), "--now", str(now)],
                capture_output=True, text=True, check=True,
            )
            payload = json.loads(res_json.stdout)
            self.assertEqual(payload, {
                "merges": 4,  # PR 10, 11, 22, 32
                "open_prs_at_gate": 1,  # PR 20
                "round_cap_prs": 1,  # PR 30
                "stalled_attempts": 3,  # tk 100 (aged), 103 (card_stopped), 104 (cut)
                "blocked_providers": 3,  # manual, quota, active cooldown
                "oldest_waiting_on_shyam": {"id": "dec-oldest line2", "age_minutes": 90},
                "unreadable_lines": 0,
            })
            lines = res_text.stdout.splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(
                lines[0],
                "merges=4 gate=1 round_cap=1 stalled=3 blocked=3 waiting_shyam=dec-oldest line2(1h30m) unreadable=0",
            )

    def test_mid_wait_state_changes(self):
        now = self.now
        rows = [
            # Stale gate_verdict on head h1 must not clear newer gate_queued on h2
            {"ts": now - 1000, "event": "gate_queued", "repo": "o/r", "pr": 50, "head": "h1"},
            {"ts": now - 900, "event": "gate_queued", "repo": "o/r", "pr": 50, "head": "h2"},
            {"ts": now - 800, "event": "gate_verdict", "repo": "o/r", "pr": 50, "head": "h1", "data": {"verdict": "FAIL"}},
            # Stale gate_verdict(PASS) on head a1 must not clear round_cap on head b2; matching PASS clears PR 52
            {"ts": now - 1000, "event": "round_cap", "repo": "o/r", "pr": 51, "head": "b2"},
            {"ts": now - 800, "event": "gate_verdict", "repo": "o/r", "pr": 51, "head": "a1", "data": {"verdict": "PASS"}},
            {"ts": now - 1000, "event": "round_cap", "repo": "o/r", "pr": 52, "head": "c1"},
            {"ts": now - 800, "event": "gate_verdict", "repo": "o/r", "pr": 52, "head": "c1", "data": {"verdict": "PASS"}},
            # partial_merged alone counts once; merged + partial_merged on same PR still counts once
            {"ts": now - 700, "event": "partial_merged", "repo": "o/r", "pr": 60},
            {"ts": now - 690, "event": "merged", "repo": "o/r", "pr": 61},
            {"ts": now - 680, "event": "partial_merged", "repo": "o/r", "pr": 61},
            # Stalled attempt restarted by fresh ticket_started clears stall
            {"ts": now - 4000, "event": "card_stopped", "repo": "o/r", "ticket": 200, "data": {"reason": "stall: 125m"}},
            {"ts": now - 300, "event": "ticket_started", "repo": "o/r", "ticket": 200},
            # Oldest wait closes mid-window -> second oldest becomes oldest
            {"ts": now - 3600, "event": "decision_shown", "item": "first"},
            {"ts": now - 1800, "event": "decision_shown", "item": "second"},
            {"ts": now - 600, "event": "decision_answered", "item": "first"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            write_jsonl(jdir / "events-2026-12.jsonl", rows)
            got = self.mod.summarize(str(jdir), str(Path(tmp) / "none.json"), now=now)
            self.assertEqual(got["open_prs_at_gate"], 1)
            self.assertEqual(got["round_cap_prs"], 1)
            self.assertEqual(got["merges"], 2)
            self.assertEqual(got["stalled_attempts"], 0)
            self.assertEqual(got["oldest_waiting_on_shyam"], {"id": "second", "age_minutes": 30})

    def test_bad_inputs_counted_never_fatal_and_bad_cli_exits_nonzero(self):
        now = self.now
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            write_jsonl(jdir / "events-2026-12.jsonl", [
                b"{not-json",
                b"\xff\xfe invalid utf8",
                b"[" * 3000 + b"]" * 3000,
                "[1, 2, 3]",
                {"ts": True, "event": "merged"},
                {"ts": "bad", "event": "merged"},
                {"ts": now - 10, "event": ""},
                "",  # blank line is ignored, not unreadable
                {"ts": now - 10, "event": "merged", "repo": "o/r", "pr": 99},
            ])
            bad_blocked = Path(tmp) / "providers-blocked.json"
            bad_blocked.write_text("{broken json")
            err = io.StringIO()
            with redirect_stderr(err):
                got = self.mod.summarize(str(jdir), str(bad_blocked), now=now)
            self.assertEqual(got["merges"], 1)
            self.assertEqual(got["blocked_providers"], 0)
            self.assertEqual(got["unreadable_lines"], 7)
            self.assertIn("provider block file unreadable", err.getvalue())
            self.assertIn("unreadable=7", self.mod.format_line(got))

            # Bad CLI numeric options exit 2 with one stderr line, no traceback
            for bad_args in (["--hours", "0"], ["--hours", "-1"], ["--stall-minutes", "-5"], ["--now", "nan"]):
                proc = subprocess.run([sys.executable, str(SCRIPT), *bad_args], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 2)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(len(proc.stderr.strip().splitlines()), 1)

    def test_partial_failure_unreadable_file_and_multi_month_span(self):
        # 2026-12-01T06:00:00Z -> 24h window spans 2026-11 and 2026-12; 2026-10 must be skipped
        now = 1796104800.0
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            # Oct file with bad line must be skipped (outside month range)
            write_jsonl(jdir / "events-2026-10.jsonl", [b"{ignored-old-month"])
            write_jsonl(jdir / "events-2026-11.jsonl", [
                {"ts": now - 72000, "event": "merged", "repo": "o/r", "pr": 1},
                {"ts": now - 72000, "event": "decision_shown", "item": "nov-wait"},
            ])
            write_jsonl(jdir / "events-2026-12.jsonl", [
                {"ts": now - 3600, "event": "merged", "repo": "o/r", "pr": 2},
                {"ts": now - 1800, "event": "decision_shown", "item": "dec-wait"},
            ])
            unreadable_file = jdir / "events-extra.jsonl"
            unreadable_file.write_text('{"ts": 1}\n')
            os.chmod(unreadable_file, 0)
            try:
                got = self.mod.summarize(str(jdir), str(Path(tmp) / "none.json"), now=now)
            finally:
                os.chmod(unreadable_file, stat.S_IRUSR | stat.S_IWUSR)
            self.assertEqual(got["merges"], 2)
            self.assertEqual(got["oldest_waiting_on_shyam"], {"id": "nov-wait", "age_minutes": 1200})
            self.assertEqual(got["unreadable_lines"], 1)

    def test_no_writes_no_gh_no_model_and_fast_on_large_journal(self):
        # Static check: no subprocess or network modules imported
        tree = ast.parse(SCRIPT.read_bytes(), filename=str(SCRIPT))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(imported.isdisjoint({"subprocess", "urllib", "http", "socket", "requests"}))

        now = self.now
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            jfile = jdir / "events-2026-12.jsonl"
            rows = [{"ts": now - (i % 80000), "event": "slots", "data": {"live": 2}} for i in range(5000)]
            rows.append({"ts": now - 60, "event": "merged", "repo": "o/r", "pr": 7})
            write_jsonl(jfile, rows)
            bfile = Path(tmp) / "providers-blocked.json"
            bfile.write_text(json.dumps({"blocked": {"p:m": {"reason": "manual"}}}))

            # Poison PATH with fake gh that records if invoked
            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            marker = Path(tmp) / "gh-called"
            gh = fake_bin / "gh"
            gh.write_text(f"#!/bin/sh\necho called > {marker}\nexit 99\n")
            os.chmod(gh, 0o755)

            before_files = sorted(p.name for p in jdir.iterdir())
            before_jbytes = jfile.read_bytes()
            before_bbytes = bfile.read_bytes()

            env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                   "COORD_JOURNAL_DIR": str(jdir), "COORDQ_DIR": str(tmp)}
            t0 = time.monotonic()
            proc = subprocess.run([sys.executable, str(SCRIPT), "--now", str(now)],
                                  env=env, capture_output=True, text=True, check=True)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 2.0)
            self.assertFalse(marker.exists())
            self.assertEqual(sorted(p.name for p in jdir.iterdir()), before_files)
            self.assertEqual(jfile.read_bytes(), before_jbytes)
            self.assertEqual(bfile.read_bytes(), before_bbytes)
            self.assertIn("merges=1", proc.stdout)
            self.assertIn("blocked=1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
