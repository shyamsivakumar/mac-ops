"""Proof tests for Stage 2 W7-4 (MO-2059): scorecard Slice A consolidation into Tier-0 core_status."""
from __future__ import annotations

import argparse
import ast
from contextlib import redirect_stdout
from datetime import date as Date
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BIN_DIR = ROOT / "coordinator" / "bin"
CORE_PATH = BIN_DIR / "core_status.py"
SCORECARD_PATH = BIN_DIR / "scorecard"

if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import core_status  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402


def load_scorecard(module_name: str = "scorecard_slice_a_under_test"):
    loader = SourceFileLoader(module_name, str(SCORECARD_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


scorecard = load_scorecard()

MOVED_CONSTANTS = (
    "TZ",
    "REVERT_DAYS",
)

MOVED_FUNCTIONS = (
    "metric",
    "unknown",
    "day_bounds",
    "local_hour",
    "ref",
    "clean_rows",
    "data_of",
    "first_gate_verdicts",
    "first_gate_pass",
    "span",
    "iso_ts",
    "reverted_merges",
    "escaped_merges",
    "percentile",
    "spread",
    "slot_peak",
    "minutes_over_cap",
    "alarms_open",
    "pick",
    "coverage_state",
    "iso_time",
    "show",
    "summary",
)

KEPT_SCORECARD_DEFS = (
    "read_events",
    "load_journal",
    "fetch_github",
    "thread_usage",
    "ticket_costs",
    "build",
    "experiment_side",
    "arm_outcomes",
    "cohort",
    "pass_rate",
    "bootstrap_p",
    "decide",
    "median_wait",
    "cmd_compare",
    "arm_axes",
    "dominates",
    "cmd_pareto",
    "look",
    "today_ts",
    "baseline",
    "configured_repos",
    "load_cost_sources",
    "cmd_report",
    "backfill_rows",
    "backfill_row",
    "merge_rows",
    "cmd_backfill",
    "quota_report",
    "cmd_quota",
    "main",
)


class ScorecardSliceADelegationAndPurityProof(unittest.TestCase):
    def test_scorecard_delegates_all_slice_a_symbols_without_duplicates(self) -> None:
        self.assertIs(getattr(scorecard, "core_status", None), core_status)
        for name in (*MOVED_CONSTANTS, *MOVED_FUNCTIONS):
            with self.subTest(symbol=name):
                self.assertIs(getattr(scorecard, name), getattr(core_status, name))
        for name in MOVED_FUNCTIONS:
            with self.subTest(callable_symbol=name):
                self.assertTrue(callable(getattr(core_status, name)))

        source = SCORECARD_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(SCORECARD_PATH), feature_version=(3, 9))
        top_funcs = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            top_funcs.isdisjoint(MOVED_FUNCTIONS),
            f"duplicated local defs remain in scorecard: {sorted(top_funcs & set(MOVED_FUNCTIONS))}",
        )
        for kept in KEPT_SCORECARD_DEFS:
            self.assertIn(kept, top_funcs, f"scorecard must keep {kept}")

    def test_core_status_slice_a_is_pure_py39_backend_and_writer_free(self) -> None:
        source = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_PATH), feature_version=(3, 9))
        funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        forbidden_names = {
            "os", "glob", "open", "subprocess", "Path", "journal",
            "sys", "fcntl", "sqlite3", "gh_gateway", "time",
        }
        for name in MOVED_FUNCTIONS:
            with self.subTest(helper=name):
                self.assertIn(name, funcs)
                used = {n.id for n in ast.walk(funcs[name]) if isinstance(n, ast.Name)}
                self.assertTrue(
                    used.isdisjoint(forbidden_names),
                    f"{name} references forbidden name: {sorted(used & forbidden_names)}",
                )

        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 core_status must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden_modules = {
            "subprocess", "urllib", "http", "socket", "requests",
            "sqlite3", "gh_gateway", "journal", "scorecard", "coordq",
        }
        self.assertFalse(imported & forbidden_modules, f"forbidden imports: {sorted(imported & forbidden_modules)}")

        backend_hits = [
            f"{lineno}: {m.group(0)}"
            for lineno, line in enumerate(source.splitlines(), 1)
            if (m := case_core_names_no_backend.BACKEND.search(line))
        ]
        self.assertEqual(backend_hits, [], f"backend names in core_status.py: {backend_hits}")
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])

    def test_design_matrix_tier_direction_and_part_map_clean(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_status.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/scorecard")), 6)
        rows = design_matrix.measure(ROOT)
        self.assertIn(
            ("import", Path("coordinator/bin/scorecard"), Path("coordinator/bin/core_status.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/scorecard -> coordinator/bin/core_status.py", findings)
        core_writers = [
            row for row in rows
            if row[0] == "writer" and row[1] == Path("coordinator/bin/core_status.py")
        ]
        self.assertEqual(core_writers, [], f"core_status.py must not write shared state: {core_writers}")
        self.assertEqual(part_map_check.main([]), 0)


class ScorecardSliceAFunctionalProof(unittest.TestCase):
    def test_metric_unknown_ref_data_of_and_show(self) -> None:
        self.assertEqual(
            core_status.metric(5, "ok", items=["a/b#1"]),
            {"value": 5, "status": "ok", "why": "ok", "items": ["a/b#1"]},
        )
        self.assertEqual(
            core_status.unknown("missing"),
            {"value": None, "status": "unknown", "why": "missing"},
        )
        self.assertEqual(core_status.ref("o/r", 42), "o/r#42")
        self.assertEqual(core_status.data_of({"data": {"x": 1}}), {"x": 1})
        self.assertEqual(core_status.data_of({"data": None}), {})
        self.assertEqual(core_status.data_of({}), {})
        self.assertEqual(core_status.show({"a": 1, "b": [2]}), '{"a":1,"b":[2]}')
        self.assertEqual(core_status.show([1, 2]), "[1,2]")
        self.assertEqual(core_status.show(3.5), "3.5")

    def test_time_helpers_including_dst_day_bounds(self) -> None:
        start, end = core_status.day_bounds(Date(2026, 11, 19))
        self.assertEqual(end - start, 24 * 3600)
        dst_start, dst_end = core_status.day_bounds(Date(2026, 11, 1))
        self.assertEqual(dst_end - dst_start, 25 * 3600)
        self.assertEqual(core_status.local_hour(start + 3600), "2026-11-19 01")
        self.assertEqual(core_status.iso_time(start + 3660), "2026-11-19T01:01-08:00")
        self.assertEqual(
            core_status.span(start, end),
            "2026-11-19T00:00:00-08:00..2026-11-20T00:00:00-08:00",
        )
        self.assertEqual(
            core_status.iso_ts("2026-11-19T00:00:00Z"),
            core_status.iso_ts("2026-11-19T00:00:00+00:00"),
        )

    def test_clean_rows_filters_synthetic_heads_and_deduplicates(self) -> None:
        rows = [
            {"event": "merged", "repo": "o/r", "pr": 1, "head": "a" * 40, "ts": 1},
            {"event": "merged", "repo": "o/r", "pr": 2, "head": "abcd" * 10, "ts": 2},
            {"event": "merged", "repo": "o/r", "pr": 2, "head": "abcd" * 10, "ts": 3},
            {"event": "assigned", "repo": "o/r", "pr": None, "ts": 4},
            {"event": "assigned", "repo": "o/r", "pr": None, "ts": 4},
            {"event": "assigned", "repo": "o/r", "pr": None, "ts": 5},
        ]
        cleaned = core_status.clean_rows(rows)
        self.assertEqual([r["ts"] for r in cleaned], [2, 4, 5])

    def test_first_gate_verdicts_and_pass_rate(self) -> None:
        rows = [
            {"event": "assigned", "repo": "o/r", "ticket": 1, "ts": 100},
            {"event": "assigned", "repo": "o/r", "ticket": 2, "ts": 150},
            {"event": "assigned", "repo": "o/r", "ticket": 3, "ts": 250},
            {"event": "gate_verdict", "repo": "o/r", "ticket": 1, "ts": 90, "data": {"verdict": "FAIL"}},
            {"event": "merged", "repo": "o/r", "ticket": 1, "pr": 10, "ts": 130},
            {"event": "gate_verdict", "repo": "o/r", "pr": 10, "ts": 120, "data": {"verdict": "PASS"}},
            {"event": "gate_verdict", "repo": "o/r", "ticket": 1, "ts": 125, "data": {"verdict": "FAIL"}},
            {"event": "gate_verdict", "repo": "o/r", "ticket": 2, "ts": 160, "data": {"verdict": "FAIL"}},
        ]
        assigned, first = core_status.first_gate_verdicts(rows, 100, 200)
        self.assertEqual(assigned, {("o/r", 1): 100, ("o/r", 2): 150})
        self.assertEqual(first, {("o/r", 1): "PASS", ("o/r", 2): "FAIL"})
        self.assertEqual(core_status.first_gate_pass(rows, 100, 200), 0.5)
        self.assertIsNone(core_status.first_gate_pass(rows, 500, 600))

    def test_reverted_and_escaped_merges_precedence_and_windows(self) -> None:
        merged = {
            "o/r": [
                {"number": 10, "title": "Add widget", "body": "Closes #100", "closedAt": "2026-11-10T10:00:00Z"},
                {"number": 11, "title": "Fix parser", "body": "Refs #101", "closedAt": "2026-11-10T10:00:00Z"},
                {"number": 12, "title": "Tune cache", "body": "Fixes #102", "closedAt": "2026-11-10T10:00:00Z"},
                {"number": 13, "title": "Clean PR", "body": "Fixes #103", "closedAt": "2026-11-10T10:00:00Z"},
            ]
        }
        reverts = {
            "o/r": [
                {"number": 20, "title": 'Revert "Add widget"', "body": "", "closedAt": "2026-11-12T10:00:00Z"},
                {"number": 21, "title": "Undo late", "body": "Reverts #13", "closedAt": "2026-11-25T10:00:00Z"},
            ]
        }
        fixes = {
            "o/r": [
                {"number": 10, "body": "Fixes #10", "createdAt": "2026-11-10T11:00:00Z", "closedAt": "2026-11-10T12:00:00Z"},
                {"number": 22, "body": "Follow-up to #11", "createdAt": "2026-11-10T12:00:00Z", "closedAt": "2026-11-11T10:00:00Z"},
                {"number": 23, "body": "Fixes #102", "createdAt": "2026-11-12T00:00:00Z", "closedAt": "2026-11-13T00:00:00Z"},
            ]
        }
        reopened = {
            "o/r": [
                {"number": 100, "at": "2026-11-12T10:00:00Z"},
                {"number": 102, "at": "2026-11-11T00:00:00Z"},
            ]
        }
        closed_tickets = {"o/r": [{"number": 102, "closedAt": "2026-11-10T10:05:00Z"}]}

        self.assertEqual(core_status.reverted_merges(merged, reverts), ["o/r#10"])
        self.assertEqual(
            core_status.escaped_merges(merged, reverts, fixes, reopened, closed_tickets),
            {"o/r#10": "revert", "o/r#11": "fix", "o/r#12": "reopen"},
        )

    def test_percentile_spread_slots_cap_alarms_pick_and_coverage(self) -> None:
        self.assertEqual(core_status.percentile([10, 20, 30, 40], 0.5), 20)
        self.assertEqual(core_status.percentile([10, 20, 30, 40], 0.9), 40)
        self.assertEqual(core_status.spread([], 2), {"total": None, "median": None, "p90": None})
        self.assertEqual(core_status.spread([1.11, 2.22, 3.33], 1), {"total": 6.7, "median": 2.2, "p90": 3.3})

        self.assertEqual(core_status.slot_peak([]), (None, []))
        peak, lines = core_status.slot_peak([
            {"data": {"live": 2, "reserved": 1}},
            {"data": {"occupied": 4, "line": 10, "reading": "cap 4/4"}},
            {"data": {"occupied": 4, "line": 12, "reading": "cap 4/4"}},
            {"data": {"occupied": 4, "line": 13, "reading": "cap 4/4"}},
            {"data": {"occupied": 4, "line": 14, "reading": "cap 4/4"}},
            {"data": {"occupied": 4, "line": 15, "reading": "cap 4/4"}},
            {"data": {"occupied": 4, "line": 16, "reading": "cap 4/4"}},
        ])
        self.assertEqual(peak, 4)
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], "dispatch.log:10 (cap 4/4)")

        history = [
            {"ts": 900, "data": {"over_cap": True}},
            {"ts": 1120, "data": {"over_cap": False}},
            {"ts": 1180, "data": {"over_cap": True}},
        ]
        self.assertEqual(core_status.minutes_over_cap(history, 1000, 1300), 4.0)

        events = [
            {"ts": 10, "event": "alarm_raised", "data": {"alarm": "a"}},
            {"ts": 20, "event": "alarm_raised", "data": {"alarm": "b"}},
            {"ts": 30, "event": "alarm_withdrawn", "data": {"alarm": "a"}},
            {"ts": 100, "event": "alarm_raised", "data": {"alarm": "late"}},
        ]
        self.assertEqual(core_status.alarms_open(events, 100), ["b"])

        live_day = [{"event": "launched", "id": 1}]
        backfill_day = [{"event": "launched", "id": 2}]
        self.assertEqual(core_status.pick(True, live_day, backfill_day, "launched"), (live_day, "journal"))
        self.assertEqual(core_status.pick(False, live_day, backfill_day, "launched"), (backfill_day, "backfill"))

        self.assertEqual(core_status.coverage_state(None, 100, 200, 0, 0), "none")
        self.assertEqual(core_status.coverage_state(200, 100, 200, 10, 10), "none")
        self.assertEqual(core_status.coverage_state(100, 100, 200, None, None), "full")
        self.assertEqual(core_status.coverage_state(120, 100, 200, 0, 0), "partial")
        self.assertEqual(core_status.coverage_state(120, 100, 200, 19, 20), "full")
        self.assertEqual(core_status.coverage_state(120, 100, 200, 18, 20), "partial")
        with self.assertRaises(TypeError):
            core_status.coverage_state(100, 100, 200, None, 10)

    def test_summary_formatting_unknown_ok_and_reconcile_branches(self) -> None:
        report = {
            "date": "2026-11-19",
            "timezone": "America/Los_Angeles",
            "coverage": {"state": "full"},
            "github_calls": 4,
            "baseline": {"headline.accepted_tickets": {"median": 3, "days": 7}},
            "headline": {"accepted_tickets": core_status.metric(5, "ok")},
            "guardrails": {"change_failure": core_status.unknown("window open")},
            "cost": {"human_touches": core_status.metric(0, "ok")},
            "flow": {"verdict_mix": core_status.metric({"PASS": 2}, "ok")},
            "machine": {},
            "board": {},
            "reconcile": core_status.metric({
                "github_merges": 2,
                "matched": 2,
                "ratio": None,
                "on_github_not_in_journal": [],
                "in_journal_not_on_github": [],
            }),
            "unknown_metrics": ["guardrails.change_failure"],
        }
        rendered = core_status.summary(report)
        self.assertIn("Factory scorecard 2026-11-19 (America/Los_Angeles), journal coverage full, 4 GitHub calls", rendered)
        self.assertIn("  accepted_tickets: 5  (baseline median 3 over 7 days)", rendered)
        self.assertIn("  change_failure: unknown (window open)", rendered)
        self.assertIn('  verdict_mix: {"PASS":2}', rendered)
        self.assertIn("  GitHub merges 2, matched to a journal merge 2 (ratio n/a)", rendered)
        self.assertIn("unknown metrics (1): guardrails.change_failure", rendered)

        report_unk_rec = {**report, "reconcile": core_status.unknown("skipped")}
        self.assertIn("[reconcile]\n  unknown (skipped)", core_status.summary(report_unk_rec))


class ScorecardMonkeypatchAndImportParityProof(unittest.TestCase):
    def test_monkeypatch_seams_on_scorecard_intercept_orchestrators(self) -> None:
        day = Date(2026, 11, 19)
        start, _ = core_status.day_bounds(day)
        live = [
            {"event": "assigned", "repo": "o/r", "ticket": 1, "ts": start - 60},
            {"event": "assigned", "repo": "o/r", "ticket": 2, "ts": start + 60},
            {"event": "slots", "ts": start + 120, "data": {"occupied": 2, "cap": 4, "over_cap": False}},
        ]
        github = {"merged": {"o/r": []}, "closed": {"o/r": []}, "reverts": {}, "fixes": {}, "reopened": {}, "tickets": {}, "calls": 1}
        with patch.object(scorecard, "reverted_merges", return_value=["o/r#9"]) as rev_spy, \
             patch.object(scorecard, "escaped_merges", return_value={"o/r#9": "revert"}) as esc_spy, \
             patch.object(scorecard, "slot_peak", return_value=(7, ["dispatch.log:1 (x)"])) as peak_spy, \
             patch.object(scorecard, "minutes_over_cap", return_value=12.5) as cap_spy, \
             patch.object(scorecard, "alarms_open", return_value=["disk"]) as alarm_spy, \
             patch.object(scorecard, "first_gate_pass", return_value=0.75) as pass_spy:
            report = scorecard.build(day, live, [], 0, github, True, ["o/r"], cost_sources=None)

        rev_spy.assert_called_once()
        esc_spy.assert_called_once()
        peak_spy.assert_called_once()
        cap_spy.assert_called_once()
        alarm_spy.assert_called_once()
        pass_spy.assert_called_once()
        self.assertEqual(report["guardrails"]["change_failure"]["value"]["reverted"], ["o/r#9"])
        self.assertEqual(report["machine"]["peak_concurrent_threads"]["value"], 7)
        self.assertEqual(report["machine"]["minutes_over_cap"]["value"], 12.5)
        self.assertEqual(report["board"]["alarms_open_at_end"]["value"], ["disk"])
        self.assertEqual(report["flow"]["first_gate_pass"]["value"], 0.75)

        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            odir = Path(tmp) / "out"
            args = argparse.Namespace(
                date="2026-11-19", baseline_days=7, json=False, no_github=True,
                journal_dir=str(jdir), out_dir=str(odir),
            )
            buf = io.StringIO()
            with patch.object(scorecard, "configured_repos", return_value=["o/r"]), \
                 patch.object(scorecard, "load_cost_sources", return_value=None), \
                 patch.object(scorecard, "summary", return_value="patched-summary") as sum_spy, \
                 redirect_stdout(buf):
                scorecard.cmd_report(args)
            sum_spy.assert_called_once()
            self.assertEqual(buf.getvalue().strip(), "patched-summary")

        with patch.object(scorecard, "first_gate_verdicts", return_value=({("o/r", 1): 10}, {("o/r", 1): "PASS"})) as fgv_spy:
            rows = [{"event": "assigned", "repo": "o/r", "ticket": 1, "ts": 10, "arm": "control", "data": {"experiment": "e1"}}]
            out = scorecard.arm_outcomes(rows, "e1", "builder")
        fgv_spy.assert_called_once()
        self.assertEqual(out, [(10, "control", "o/r#1", True, None, ("o/r", 1))])

    def test_script_source_file_loader_runpy_and_cli_parity(self) -> None:
        symbols_expr = repr((*MOVED_CONSTANTS, *MOVED_FUNCTIONS))
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        with tempfile.TemporaryDirectory() as scratch:
            for label, probe, extra_env in (
                (
                    "ok-loader",
                    "import importlib.util, sys; "
                    "from importlib.machinery import SourceFileLoader; "
                    f"assert {str(BIN_DIR)!r} not in sys.path; "
                    f"loader = SourceFileLoader('scorecard_direct', {str(SCORECARD_PATH)!r}); "
                    "spec = importlib.util.spec_from_loader(loader.name, loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "import core_status; "
                    "assert mod.core_status is core_status; "
                    f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {symbols_expr}); "
                    "print('ok-loader')",
                    {},
                ),
                (
                    "ok-runpy",
                    "import runpy, sys; "
                    f"assert {str(BIN_DIR)!r} not in sys.path; "
                    f"ns = runpy.run_path({str(SCORECARD_PATH)!r}); "
                    "import core_status; "
                    "assert ns['core_status'] is core_status; "
                    f"assert all(ns[n] is getattr(core_status, n) for n in {symbols_expr}); "
                    "print('ok-runpy')",
                    {},
                ),
                (
                    "ok-script",
                    "import core_status, importlib.util; "
                    "from importlib.machinery import SourceFileLoader; "
                    f"loader = SourceFileLoader('scorecard_script', {str(SCORECARD_PATH)!r}); "
                    "spec = importlib.util.spec_from_loader(loader.name, loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "assert mod.core_status is core_status; "
                    f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {symbols_expr}); "
                    "print('ok-script')",
                    {"PYTHONPATH": str(BIN_DIR)},
                ),
            ):
                with self.subTest(mode=label):
                    res = subprocess.run(
                        [sys.executable, "-B", "-c", probe],
                        cwd=scratch, env={**clean_env, **extra_env},
                        capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(res.stdout.strip(), label)

            jdir = Path(scratch) / "journal"
            jdir.mkdir()
            odir = Path(scratch) / "out"
            cli = subprocess.run(
                [
                    sys.executable, "-B", str(SCORECARD_PATH),
                    "--date", "2026-11-19", "--no-github",
                    "--journal-dir", str(jdir), "--out-dir", str(odir), "--json",
                ],
                cwd=scratch, env=clean_env,
                capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
            )
            self.assertEqual(cli.returncode, 0, cli.stderr)
            parsed = json.loads(cli.stdout)
            self.assertEqual(parsed["date"], "2026-11-19")
            self.assertEqual(parsed["coverage"]["state"], "none")
            self.assertTrue((odir / "2026-11-19.json").is_file())


if __name__ == "__main__":
    unittest.main()
