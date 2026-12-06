from __future__ import annotations

import ast
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_status
from scripts import mac_ops_fast_check, part_map_check

BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import status_line

NOW = 1796169600.0  # 2026-12-02T00:00:00Z
CORE_STATUS_MAX_LINES = 924


def write_jsonl(path: Path, rows: list[object]) -> None:
    with open(path, "wb") as fh:
        for row in rows:
            if isinstance(row, bytes):
                fh.write(row + b"\n")
            elif isinstance(row, str):
                fh.write((row + "\n").encode("utf-8"))
            else:
                fh.write((json.dumps(row) + "\n").encode("utf-8"))


class CoreStatusPurityAndRegistrationProof(unittest.TestCase):
    def test_tier0_purity_stdlib_only_no_forbidden_imports_and_py39_syntax(self) -> None:
        source_path = ROOT / "coordinator/bin/core_status.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(source_path), feature_version=(3, 9))
        self.assertLessEqual(
            len(source.splitlines()),
            CORE_STATUS_MAX_LINES,
            f"coordinator/bin/core_status.py exceeds {CORE_STATUS_MAX_LINES}-line bound",
        )
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "zip":
                self.assertFalse(any(kw.arg == "strict" for kw in node.keywords))
        forbidden = {"subprocess", "urllib", "http", "socket", "requests", "status_line", "journal", "coordq"}
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"cannot locate imported module {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import not allowed: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import not allowed: {name}")

    def test_script_mode_import_and_registrations(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        probe = (
            "import core_status; "
            "s = core_status.summarize(None, None, now=1796169600.0); "
            "print(core_status.format_line(s))"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT / "coordinator/bin"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            "merges=0 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0",
        )
        self.assertIn("coordinator/bin/core_status.py", mac_ops_fast_check.MYPY_TARGETS)
        self.assertIn("coordinator/bin/core_status.py", part_map_check.ADDITIONAL_FILES["Report"])
        self.assertEqual(part_map_check.main([]), 0)


class CoreStatusHelpersParityProof(unittest.TestCase):
    def test_constants_match_status_line(self) -> None:
        self.assertEqual(core_status.MONTH_FILE.pattern, status_line.MONTH_FILE.pattern)
        self.assertEqual(core_status.FRACTION.pattern, status_line.FRACTION.pattern)
        self.assertEqual(core_status.GATE_CLEARS, status_line.GATE_CLEARS)
        self.assertEqual(core_status.CAP_CLEARS, status_line.CAP_CLEARS)
        self.assertEqual(core_status.ATTEMPT_ENDS, status_line.ATTEMPT_ENDS)

    def test_finite_and_scalar_edge_cases(self) -> None:
        finite_cases: list[object] = [
            0, 42, -3.5, 1e308, 10**400, -10**400, True, False, None, "12",
            float("nan"), float("inf"), float("-inf"), [], {},
        ]
        for val in finite_cases:
            with self.subTest(finite=val):
                self.assertEqual(core_status._finite(val), status_line._finite(val))
        scalar_cases: list[object] = [
            0, 7, -1, "abc", "  hi  ", "", "   \t\n", True, False, None, 1.5, [], {},
        ]
        for val in scalar_cases:
            with self.subTest(scalar=val):
                self.assertEqual(core_status._scalar(val), status_line._scalar(val))

    def test_expiry_variants_and_parity(self) -> None:
        entries: list[object] = [
            None, "bad", {}, {"expires_at": NOW + 60}, {"expires_at": True},
            {"expires_at": float("nan")}, {"expires_at": float("inf")}, {"expires_at": "123"},
            {"until": ""}, {"until": 123}, {"until": "not-a-timestamp"},
            {"until": "2026-12-01T23:00:00Z"},
            {"until": "2026-12-01T23:00:00.123456789Z"},
            {"until": "2026-12-01T23:00:00.5Z"},
            {"until": "2026-12-01T23:00:00"},
            {"until": "2026-12-02T01:00:00+02:00"},
        ]
        for entry in entries:
            with self.subTest(entry=entry):
                got = core_status._expiry(entry)
                exp = status_line._expiry(entry)
                if math.isinf(exp):
                    self.assertTrue(math.isinf(got))
                else:
                    self.assertEqual(got, exp)

    def test_count_blocked_providers_edge_cases_and_parity(self) -> None:
        self.assertEqual(core_status.count_blocked_providers(None, NOW), 0)
        self.assertEqual(core_status.count_blocked_providers("", NOW), 0)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.json"
            self.assertEqual(core_status.count_blocked_providers(missing, NOW), 0)
            self.assertEqual(core_status.count_blocked_providers(str(missing), NOW), 0)

            valid = root / "blocked.json"
            payload = {
                "blocked": {
                    "manual:a": {"reason": "manual"},
                    "quota:b": {"expires_at": NOW - 50, "reason": "quota"},
                    "cool:active": {"cooldown": True, "expires_at": NOW + 1},
                    "cool:exact": {"cooldown": True, "expires_at": NOW},
                    "cool:expired-iso": {"cooldown": True, "until": "2026-12-01T23:59:59.9999999Z"},
                    "cool:bad-until": {"cooldown": True, "until": "invalid"},
                    "odd:non-dict": "raw-entry",
                }
            }
            valid.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(core_status.count_blocked_providers(valid, NOW), 5)
            self.assertEqual(
                core_status.count_blocked_providers(str(valid), NOW),
                status_line.count_blocked_providers(str(valid), NOW),
            )

            for name, raw, expected_msg in (
                ("broken.json", "{not json", "provider block file unreadable"),
                ("nan.json", '{"blocked": {"p": {"cooldown": true, "expires_at": NaN}}}', "provider block file unreadable"),
                ("inf.json", '{"blocked": {"p": {"cooldown": true, "expires_at": Infinity}}}', "provider block file unreadable"),
                ("list.json", "[]", "provider block file missing blocked object"),
                ("noblocked.json", '{"other": 1}', "provider block file missing blocked object"),
            ):
                p = root / name
                p.write_text(raw, encoding="utf-8")
                err_core, err_orig = io.StringIO(), io.StringIO()
                with redirect_stderr(err_core):
                    got = core_status.count_blocked_providers(str(p), NOW)
                with redirect_stderr(err_orig):
                    exp = status_line.count_blocked_providers(str(p), NOW)
                self.assertEqual((got, expected_msg in err_core.getvalue()), (exp, True))


class CoreStatusJournalSummarizeFormatProof(unittest.TestCase):
    def test_read_journal_bounds_filtering_sorting_and_unreadable(self) -> None:
        self.assertEqual(core_status.read_journal(None, NOW - 3600, NOW), ([], 0))
        self.assertEqual(core_status.read_journal("", NOW - 3600, NOW), ([], 0))
        now = 1796104800.0  # 2026-12-01T06:00:00Z -> 24h spans 2026-11..2026-12
        cutoff = now - 86400.0
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            write_jsonl(jdir / "events-2026-10.jsonl", [b"{ignored-old-month"])
            write_jsonl(jdir / "events-2026-11.jsonl", [
                {"ts": cutoff - 0.1, "event": "merged", "repo": "o/r", "pr": 1},
                {"ts": cutoff, "event": "merged", "repo": "o/r", "pr": 2},
                b"{broken",
                b"\xff\xfe",
                "[1, 2]",
                {"ts": True, "event": "merged"},
                {"ts": now - 10, "event": ""},
                "",
            ])
            write_jsonl(jdir / "events-2026-12.jsonl", [
                {"ts": now + 0.1, "event": "merged", "repo": "o/r", "pr": 4},
                {"ts": now, "event": "merged", "repo": "o/r", "pr": 3},
                {"ts": now - 500, "event": "ticket_started", "repo": "o/r", "ticket": 9},
            ])
            unreadable_file = jdir / "events-extra.jsonl"
            unreadable_file.write_text('{"ts": 1, "event": "x"}\n', encoding="utf-8")
            os.chmod(unreadable_file, 0)
            try:
                got_rows, got_bad = core_status.read_journal(jdir, cutoff, now)
                exp_rows, exp_bad = status_line.read_journal(str(jdir), cutoff, now)
            finally:
                os.chmod(unreadable_file, stat.S_IRUSR | stat.S_IWUSR)
            self.assertEqual((got_rows, got_bad), (exp_rows, exp_bad))
            self.assertEqual(got_bad, 6)  # 5 bad lines + 1 unreadable file
            self.assertEqual([r["ts"] for r in got_rows], [cutoff, now - 500, now])
            self.assertEqual(got_rows[0]["row_id"], "events-2026-11.jsonl:2")

    def test_summarize_comprehensive_parity_with_status_line(self) -> None:
        now = NOW
        rows: list[object] = [
            # Merges: deduplicated + anonymous row fallback + partial_merged
            {"ts": now - 7200, "event": "merged", "repo": "o/r", "pr": 10},
            {"ts": now - 7100, "event": "merged_outside_lane", "repo": "o/r", "pr": 10},
            {"ts": now - 7000, "event": "partial_merged", "repo": "o/r", "pr": 11},
            {"ts": now - 6900, "event": "merged"},  # no repo/pr -> row fallback
            # Gate + round_cap head matching & clearing
            {"ts": now - 3000, "event": "gate_queued", "repo": "o/r", "pr": 20, "head": "h2"},
            {"ts": now - 2900, "event": "gate_verdict", "repo": "o/r", "pr": 20, "head": "h1", "data": {"verdict": "FAIL"}},
            {"ts": now - 2800, "event": "gate_queued", "repo": "o/r", "pr": 21, "head": "h21"},
            {"ts": now - 2700, "event": "fix_sent", "repo": "o/r", "pr": 21},
            {"ts": now - 2600, "event": "round_cap", "repo": "o/r", "pr": 30, "head": "r2"},
            {"ts": now - 2500, "event": "gate_verdict", "repo": "o/r", "pr": 30, "head": "r1", "data": {"verdict": "PASS"}},
            {"ts": now - 2400, "event": "round_cap", "repo": "o/r", "pr": 31, "head": "r31"},
            {"ts": now - 2300, "event": "gate_verdict", "repo": "o/r", "pr": 31, "head": "r31", "data": {"verdict": "PASS"}},
            {"ts": now - 2200, "event": "round_cap", "repo": "o/r", "pr": 32},
            {"ts": now - 2100, "event": "gate_cap_waived", "repo": "o/r", "pr": 32},
            # Attempts & stalls
            {"ts": now - 9000, "event": "ticket_started", "repo": "o/r", "ticket": 100},  # aged
            {"ts": now - 8000, "event": "card_stopped", "repo": "o/r", "ticket": 101, "data": {"reason": "stall: idle"}},
            {"ts": now - 7900, "event": "attempt_ended", "repo": "o/r", "ticket": 101, "data": {"status": "ok"}},  # clears stall
            {"ts": now - 5000, "event": "attempt_ended", "repo": "o/r", "ticket": 102, "data": {"status": "cut"}},
            {"ts": now - 4000, "event": "attempt_ended", "repo": "o/r", "ticket": 103, "data": {"status": "stalled"}},
            {"ts": now - 3500, "event": "ticket_started", "repo": "o/r", "ticket": 103},  # restarted -> clears stall
            {"ts": now - 8500, "event": "ticket_started", "repo": "o/r", "ticket": 104},
            {"ts": now - 1000, "event": "ticket_abandoned", "repo": "o/r", "ticket": 104},
            # Waiting on Shyam: shared key takes earliest across approval + decision; tie-break by id
            {"ts": now - 6000, "event": "approval_wait_started", "data": {"wait_id": "bot-wait", "owner": "bot"}},
            {"ts": now - 5400, "event": "decision_shown", "item": "w-shared\tline"},
            {"ts": now - 3600, "event": "approval_wait_started", "data": {"wait_id": "w-shared\tline", "owner": "Shyam"}},
            {"ts": now - 5400, "event": "approval_wait_started", "data": {"wait_id": "a-tie"}},
            {"ts": now - 4800, "event": "decision_shown", "item": "gone"},
            {"ts": now - 1200, "event": "decision_expired", "item": "gone"},
            # Learner ticks: stale ignored, recent kept
            {"ts": now - 2000, "event": "learner_tick", "data": {"findings": [
                {"query": "top_lever", "lever": "stale", "frees": ["#1"]},
            ]}},
            {"ts": now - 300, "event": "learner_tick", "data": {"findings": [
                "not-a-dict",
                {"query": "top_lever", "lever": "unblock #99", "frees": ["#10", "#11"], "predicted": {"change": -2}},
                {"query": "top_lever", "checked": True, "score": 0.9},
                {"query": "liveness", "predicted": {"violations": 3}},
            ]}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            write_jsonl(jdir / "events-2026-12.jsonl", rows)
            bfile = Path(tmp) / "providers-blocked.json"
            bfile.write_text(json.dumps({"blocked": {"p:m": {"reason": "manual"}}}), encoding="utf-8")

            with patch.dict(os.environ, {"COORD_LEARNER": "on"}):
                got = core_status.summarize(jdir, bfile, now=now)
                exp = status_line.summarize(str(jdir), str(bfile), now=now)
            self.assertEqual(got, exp)
            self.assertEqual(got["merges"], 3)
            self.assertEqual(got["open_prs_at_gate"], 1)
            self.assertEqual(got["round_cap_prs"], 1)
            self.assertEqual(got["stalled_attempts"], 2)  # tk 100 (aged), tk 102 (cut)
            self.assertEqual(got["blocked_providers"], 1)
            self.assertEqual(got["oldest_waiting_on_shyam"], {"id": "a-tie", "age_minutes": 90})
            self.assertIn("learner_lever", got)
            self.assertIn("learner_score", got)
            self.assertEqual(got["learner_liveness"], {"violations": 3})
            self.assertEqual(core_status.format_line(got), status_line.format_line(exp))
            self.assertIn("learner=unblock #99 could free #10, #11. Expected 2 fewer idle builders while tickets are blocked", core_status.format_line(got))
            self.assertIn("liveness_violations=3", core_status.format_line(got))

            with patch.dict(os.environ, {"COORD_LEARNER": "off"}):
                got_off = core_status.summarize(jdir, bfile, now=now)
                exp_off = status_line.summarize(str(jdir), str(bfile), now=now)
            self.assertEqual(got_off, exp_off)
            self.assertNotIn("learner_lever", got_off)
            self.assertNotIn("learner_liveness", got_off)

    def test_learner_notice_and_format_line_variants(self) -> None:
        notice_cases: list[dict[str, object]] = [
            {},
            {"learner_lever": None},
            {"learner_lever": {"lever": 123, "frees": ["#1"]}},
            {"learner_lever": {"lever": "fix", "frees": "not-list"}},
            {"learner_lever": {"lever": "fix", "frees": [1, 2]}},
            {"learner_lever": {"lever": "fix\x00\nnow", "frees": ["#1", 2, "#3\t"], "predicted": {"change": -4}}},
            {"learner_lever": {"lever": "fix", "frees": ["#1"], "predicted": {"change": 0}}},
            {"learner_lever": {"lever": "fix", "frees": ["#1"], "predicted": {"change": 2}}},
            {"learner_lever": {"lever": "fix", "frees": ["#1"], "predicted": {"change": False}}},
            {"learner_lever": {"lever": "fix", "frees": ["#1"], "predicted": {"change": -1.5}}},
        ]
        for case in notice_cases:
            with self.subTest(notice_case=case):
                self.assertEqual(core_status.learner_notice(case), status_line.learner_notice(case))

        base: dict[str, object] = {
            "merges": 1, "open_prs_at_gate": 2, "round_cap_prs": 0,
            "stalled_attempts": 1, "blocked_providers": 0, "unreadable_lines": 0,
        }
        format_cases: list[dict[str, object]] = [
            {**base, "oldest_waiting_on_shyam": None},
            {**base, "oldest_waiting_on_shyam": {"id": "item-m", "age_minutes": 45}},
            {**base, "oldest_waiting_on_shyam": {"id": "item-h", "age_minutes": 120}},
            {**base, "oldest_waiting_on_shyam": {"id": "item-hm", "age_minutes": 135},
             "learner_liveness": {"violations": 2}},
            {**base, "oldest_waiting_on_shyam": None, "learner_liveness": {"other": 1}},
        ]
        for case in format_cases:
            with self.subTest(format_case=case):
                self.assertEqual(core_status.format_line(case), status_line.format_line(case))
        self.assertIn("waiting_shyam=item-m(45m)", core_status.format_line(format_cases[1]))
        self.assertIn("waiting_shyam=item-h(2h)", core_status.format_line(format_cases[2]))
        self.assertIn("waiting_shyam=item-hm(2h15m)", core_status.format_line(format_cases[3]))
        self.assertIn("liveness_violations=0", core_status.format_line(format_cases[4]))


if __name__ == "__main__":
    unittest.main()
