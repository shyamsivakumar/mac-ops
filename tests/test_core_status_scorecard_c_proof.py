"""Proof tests for Stage 2 W9-2 (MO-2077): scorecard Slice C pure report helpers in Tier-0 core_status."""
from __future__ import annotations

import ast
from datetime import date as Date, datetime, timedelta
import importlib.util
from importlib.machinery import SourceFileLoader
import inspect
import json
import os
from pathlib import Path
import sqlite3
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


def load_scorecard(module_name: str = "scorecard_slice_c_under_test"):
    loader = SourceFileLoader(module_name, str(SCORECARD_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


scorecard = load_scorecard()

SLICE_C_FUNCTIONS = (
    "ticket_receipt_threads",
    "summarize_ticket_costs",
    "baseline_medians",
    "build_report",
)

REEXPORTED_MOVED_SYMBOLS = (
    "coverage_state",
    "data_of",
    "local_hour",
    "metric",
    "percentile",
    "pick",
    "spread",
    "show",
    "unknown",
)


class ScorecardSliceCDelegationAndPurityProof(unittest.TestCase):
    def test_delegation_no_duplicate_bodies_and_preserved_signatures(self) -> None:
        self.assertIs(getattr(scorecard, "core_status", None), core_status)
        self.assertEqual(
            core_status.REPORT_SECTIONS,
            ("headline", "guardrails", "cost", "flow", "machine", "board"),
        )
        for name in SLICE_C_FUNCTIONS:
            with self.subTest(core_callable=name):
                self.assertTrue(callable(getattr(core_status, name, None)))
        for name in REEXPORTED_MOVED_SYMBOLS:
            with self.subTest(reexport=name):
                self.assertIs(getattr(scorecard, name), getattr(core_status, name))

        source = SCORECARD_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(SCORECARD_PATH), feature_version=(3, 9))
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            set(top_funcs).isdisjoint(SLICE_C_FUNCTIONS),
            f"extracted Slice C helpers must not be duplicated in scorecard: {sorted(set(top_funcs) & set(SLICE_C_FUNCTIONS))}",
        )

        expected_delegations = {
            "ticket_costs": {"core_status.ticket_receipt_threads", "core_status.summarize_ticket_costs"},
            "build": {"core_status.build_report"},
            "baseline": {"core_status.baseline_medians"},
        }
        for caller, expected in expected_delegations.items():
            called: set[str] = set()
            for node in ast.walk(top_funcs[caller]):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    called.add(f"{node.func.value.id}.{node.func.attr}")
            for callee in expected:
                with self.subTest(caller=caller, callee=callee):
                    self.assertIn(callee, called)

        self.assertEqual(
            list(inspect.signature(scorecard.ticket_costs).parameters),
            ["accepted", "receipts", "journal_rows", "db_path"],
        )
        build_sig = inspect.signature(scorecard.build)
        self.assertEqual(
            list(build_sig.parameters),
            ["day", "live", "backfill", "bad_lines", "github", "window_closed", "repos", "cost_sources"],
        )
        self.assertIsNone(build_sig.parameters["cost_sources"].default)
        self.assertEqual(
            list(inspect.signature(scorecard.baseline).parameters),
            ["out_dir", "day", "days"],
        )

    def test_core_status_slice_c_is_pure_py39_backend_and_writer_free(self) -> None:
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
        for name in SLICE_C_FUNCTIONS:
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

        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_status.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/scorecard")), 6)
        rows = design_matrix.measure(ROOT)
        self.assertEqual([r for r in rows if r[0] == "writer" and r[1] == Path("coordinator/bin/core_status.py")], [])
        self.assertEqual(part_map_check.main([]), 0)


class ScorecardSliceCFunctionalProof(unittest.TestCase):
    def test_ticket_receipt_threads_direct_and_pr_linked_receipts(self) -> None:
        accepted = [("o/r", 10), ("o/r", 11), ("x/y", 5)]
        journal_rows = [
            {"repo": "o/r", "ticket": 10, "pr": 100},
            {"repo": "o/r", "ticket": 10, "pr": 101},
            {"repo": "o/r", "ticket": 99, "pr": 100},
            {"repo": "x/y", "ticket": 5, "pr": 200},
            {"repo": "o/r", "ticket": None, "pr": 300},
            {"repo": "o/r", "ticket": 11, "pr": None},
        ]
        receipts = {
            "ticket:o/r#10:a1": "th-b1",
            "ticket:o/r#10:a2": "th-b2",
            "ticket:o/r#99:a1": "th-other",
            "gate:o/r#100:abcdef01": "th-g1",
            "fix:o/r#101:01234567": "th-f1",
            "gate:o/r#999:abcdef01": "th-unlinked",
            "gate:x/y#200:deadbeef": "th-xy-g",
            "fix:x/y#100:deadbeef": "th-wrong-repo",
            "unrelated:o/r#10:a1": "th-ignored",
            "ticket:o/r#10:bad": "th-bad-attempt",
        }
        got = core_status.ticket_receipt_threads(accepted, receipts, journal_rows)
        self.assertEqual(
            got,
            {
                ("o/r", 10): {"th-b1", "th-b2", "th-g1", "th-f1"},
                ("x/y", 5): {"th-xy-g"},
            },
        )
        self.assertEqual(core_status.ticket_receipt_threads([], receipts, journal_rows), {})

    def test_summarize_ticket_costs_spread_unpriced_and_no_usage_edge_cases(self) -> None:
        accepted = [("o/r", 1), ("o/r", 2), ("o/r", 3), ("o/r", 4)]
        threads = {
            ("o/r", 1): {"th-1a", "th-1b"},
            ("o/r", 2): {"th-2"},
            ("o/r", 3): {"th-missing"},
        }
        usage = {
            "th-1a": {"tokens": 1000, "billed": 1.25},
            "th-1b": {"tokens": 500, "billed": 0.0},
            "th-2": {"tokens": 3000, "billed": 0.0},
        }
        summary = core_status.summarize_ticket_costs(accepted, threads, usage)
        self.assertEqual(summary["tickets"], 4)
        self.assertEqual(summary["no_usage_tickets"], 2)
        self.assertEqual(summary["unpriced_threads"], 3)
        self.assertEqual(summary["tokens"], {"total": 4500, "median": 2250.0, "p90": 3000})
        self.assertEqual(summary["dollars"], {"total": 1.25, "median": 1.25, "p90": 1.25, "tickets": 1})

        empty = core_status.summarize_ticket_costs([], {}, {})
        self.assertEqual(
            empty,
            {
                "tickets": 0,
                "no_usage_tickets": 0,
                "tokens": {"total": None, "median": None, "p90": None},
                "dollars": {"total": None, "median": None, "p90": None, "tickets": 0},
                "unpriced_threads": 0,
            },
        )

    def test_baseline_medians_aggregates_ok_numeric_metrics_only(self) -> None:
        reports = [
            {
                "headline": {"accepted_tickets": core_status.metric(4)},
                "guardrails": {"lead_time": core_status.metric({"p50_minutes": 10.0})},
                "cost": {"human_touches": core_status.metric(2)},
                "flow": {"merges_journal": core_status.metric(3), "launches": core_status.unknown("missing")},
                "machine": {"minutes_over_cap": core_status.metric(1.5)},
                "board": {"alarms_raised": core_status.metric(0), "alarms_open_at_end": core_status.metric(["a"])},
                "reconcile": core_status.metric(99),
            },
            {
                "headline": {"accepted_tickets": core_status.metric(10)},
                "cost": {"human_touches": core_status.unknown("gh error")},
                "flow": {"merges_journal": core_status.metric(5)},
                "machine": {"minutes_over_cap": core_status.metric(3.5)},
                "board": {"alarms_raised": core_status.metric(2)},
            },
            {
                "headline": {"accepted_tickets": core_status.metric(6)},
                "flow": {"merges_journal": core_status.metric(9)},
            },
        ]
        got = core_status.baseline_medians(reports)
        self.assertEqual(
            got,
            {
                "headline.accepted_tickets": {"median": 6, "days": 3},
                "cost.human_touches": {"median": 2, "days": 1},
                "flow.merges_journal": {"median": 5, "days": 3},
                "machine.minutes_over_cap": {"median": 2.5, "days": 2},
                "board.alarms_raised": {"median": 1.0, "days": 2},
            },
        )
        self.assertEqual(core_status.baseline_medians([]), {})

    def test_build_report_full_coverage_all_sections_and_metrics(self) -> None:
        day = Date(2026, 11, 19)
        start, end = core_status.day_bounds(day)
        closed_iso = datetime.fromtimestamp(start + 7200, core_status.TZ).isoformat()
        revert_iso = datetime.fromtimestamp(start + 10800, core_status.TZ).isoformat()
        live = [
            # Prior-day seed events ensure full journal coverage + carried slot state.
            {"ts": start - 3600, "event": "ticket_started", "repo": "o/r", "ticket": 1},
            {"ts": start - 1800, "event": "slots", "data": {"occupied": 5, "cap": 4, "over_cap": True}},
            # Accepted ticket #1 (with ticket_started -> 90m lead time)
            {"ts": start + 1800, "event": "ticket_closed", "repo": "o/r", "ticket": 1},
            # Accepted ticket #2 (no ticket_started -> counted in accepted, omitted from lead_time)
            {"ts": start + 2400, "event": "ticket_closed", "repo": "o/r", "ticket": 2},
            # Ticket #3 closed then restarted -> NOT accepted
            {"ts": start + 3000, "event": "ticket_closed", "repo": "o/r", "ticket": 3},
            {"ts": start + 3600, "event": "ticket_started", "repo": "o/r", "ticket": 3},
            # Assigned + gate flow
            {"ts": start + 100, "event": "assigned", "repo": "o/r", "ticket": 1},
            {"ts": start + 200, "event": "assigned", "repo": "o/r", "ticket": 2},
            {"ts": start + 500, "event": "launched", "kind": "build", "repo": "o/r", "ticket": 1},
            {"ts": start + 600, "event": "launched", "kind": "gate", "repo": "o/r", "pr": 10, "head": "aaa"},
            {"ts": start + 700, "event": "launched", "kind": "gate", "repo": "o/r", "pr": 10, "head": "aaa"},
            {"ts": start + 800, "event": "gate_verdict", "repo": "o/r", "ticket": 1, "pr": 10, "data": {"verdict": "PASS"}},
            {"ts": start + 850, "event": "gate_verdict", "repo": "o/r", "ticket": 2, "pr": 11, "data": {"verdict": "FAIL"}},
            {"ts": start + 900, "event": "fix_sent", "repo": "o/r", "pr": 11},
            {"ts": start + 950, "event": "round_cap", "repo": "o/r", "pr": 11},
            {"ts": start + 960, "event": "round_cap", "repo": "o/r", "pr": 11},
            {"ts": start + 1000, "event": "launch_failed", "repo": "o/r", "ticket": 2},
            {"ts": start + 1100, "event": "dropped", "repo": "o/r", "ticket": 2},
            {"ts": start + 1200, "event": "merged", "repo": "o/r", "pr": 10},
            {"ts": start + 1250, "event": "merged_outside_lane", "repo": "o/r", "pr": 12},
            # Slots drop below cap at start + 600 (10 minutes over cap from carried state)
            {"ts": start + 600, "event": "slots", "data": {"occupied": 2, "cap": 4, "over_cap": False}},
            # Alarms: a1 raised & withdrawn, a2 raised and remains open
            {"ts": start + 1500, "event": "alarm_raised", "data": {"alarm": "a1"}},
            {"ts": start + 1600, "event": "alarm_withdrawn", "data": {"alarm": "a1"}},
            {"ts": start + 1700, "event": "alarm_raised", "data": {"alarm": "a2"}},
        ]
        github = {
            "merged": {
                "o/r": [
                    {"number": 10, "title": "Add widget", "body": "Fixes #1", "closedAt": closed_iso},
                    {"number": 12, "title": "Manual hotfix", "body": "", "closedAt": closed_iso},
                ]
            },
            "closed": {
                "o/r": [
                    {"number": 1, "title": "T1", "closedAt": closed_iso},
                    {"number": 77, "title": "Hand closed", "closedAt": closed_iso},
                ]
            },
            "reverts": {
                "o/r": [
                    {"number": 20, "title": 'Revert "Add widget"', "body": "Reverts #10", "closedAt": revert_iso}
                ]
            },
            "fixes": {},
            "reopened": {},
            "tickets": {},
            "calls": 6,
        }
        seen_accepted: list[list[tuple[str, int]]] = []

        def fake_cost(acc):
            seen_accepted.append(list(acc))
            return {"tickets": len(acc), "no_usage_tickets": 0, "tokens": {"total": 100, "median": 50, "p90": 50}, "dollars": {"total": None, "median": None, "p90": None, "tickets": 0}, "unpriced_threads": 0}

        report = core_status.build_report(
            day, live, [], 2, github, True, ["o/r"], now=end + 100, cost_fn=fake_cost,
        )
        self.assertEqual(seen_accepted, [[("o/r", 1), ("o/r", 2)]])
        self.assertEqual(report["date"], "2026-11-19")
        self.assertEqual(report["repos"], 1)
        self.assertEqual(report["github_calls"], 6)
        self.assertEqual(report["coverage"]["state"], "full")
        self.assertEqual(report["coverage"]["unreadable_lines"], 2)
        self.assertEqual(report["headline"]["accepted_tickets"]["value"], 2)
        self.assertEqual(report["headline"]["accepted_tickets"]["items"], ["o/r#1", "o/r#2"])
        self.assertEqual(report["guardrails"]["lead_time"]["value"], {"p50_minutes": 90.0, "p90_minutes": 90.0, "tickets": 1})
        self.assertIn("1 accepted tickets had no ticket_started event", report["guardrails"]["lead_time"]["why"])
        self.assertEqual(report["guardrails"]["change_failure"]["value"]["reverted"], ["o/r#10"])
        self.assertEqual(report["guardrails"]["change_failure"]["value"]["escaped"], 1)
        self.assertEqual(report["guardrails"]["change_failure"]["value"]["kinds"], {"o/r#10": "revert"})
        self.assertEqual(report["cost"]["human_touches"]["value"], 2)
        self.assertEqual(report["cost"]["human_touches"]["merges"], ["o/r#12"])
        self.assertEqual(report["cost"]["human_touches"]["closes"], ["o/r#77"])
        self.assertEqual(report["cost"]["per_ticket"]["status"], "ok")
        self.assertEqual(report["cost"]["per_ticket"]["value"]["tickets"], 2)
        self.assertEqual(report["flow"]["merges_github"]["value"], 2)
        self.assertEqual(report["flow"]["merges_journal"]["value"], 1)
        self.assertEqual(report["flow"]["launches"]["value"], 3)
        self.assertEqual(report["flow"]["launches_per_accepted"]["value"], 1.5)
        self.assertEqual(report["flow"]["gate_launches_per_merge"]["value"], 2.0)
        self.assertEqual(report["flow"]["gate_heads"]["value"], 1)
        self.assertEqual(report["flow"]["duplicate_gate_heads"]["value"], 1)
        self.assertEqual(report["flow"]["fix_rounds"]["value"], 1)
        self.assertEqual(report["flow"]["prs_at_round_cap"]["value"], 1)
        self.assertEqual(report["flow"]["launch_failures"]["value"], 1)
        self.assertEqual(report["flow"]["dropped"]["value"], 1)
        self.assertEqual(report["flow"]["verdict_mix"]["value"], {"PASS": 1, "FAIL": 1, "SPLIT": 0})
        self.assertEqual(report["flow"]["assigned"]["value"], 2)
        self.assertEqual(report["flow"]["first_gate_pass"]["value"], 0.5)
        self.assertEqual(report["machine"]["peak_concurrent_threads"]["value"], 5)
        self.assertEqual(report["machine"]["peak_concurrent_threads"]["cap"], 4)
        self.assertEqual(report["machine"]["minutes_over_cap"]["value"], 10.0)
        self.assertEqual(report["board"]["alarms_raised"]["value"], 2)
        self.assertEqual(report["board"]["alarms_withdrawn"]["value"], 1)
        self.assertEqual(report["board"]["alarms_open_at_end"]["value"], ["a2"])
        self.assertEqual(report["reconcile"]["value"]["github_merges"], 2)
        self.assertEqual(report["reconcile"]["value"]["matched"], 2)
        self.assertEqual(report["reconcile"]["value"]["ratio"], 1.0)
        self.assertEqual(report["reconcile"]["value"]["on_github_not_in_journal"], [])
        self.assertEqual(report["reconcile"]["value"]["in_journal_not_on_github"], [])
        self.assertEqual(report["unknown_metrics"], ["guardrails.audit_disagreement"])

    def test_build_report_uncovered_partial_backfill_and_github_error_branches(self) -> None:
        day = Date(2026, 11, 19)
        start, end = core_status.day_bounds(day)

        # 1. No journal + backfill slots + GitHub error + open window
        backfill = [
            {"ts": start + 100, "event": "launched", "data": {}},
            {"ts": start + 200, "event": "slots", "data": {"occupied": 6, "cap": 4, "line": 9, "reading": "drain at cap n/m"}},
        ]
        rep_bf = core_status.build_report(day, [], backfill, 0, {"error": "rate limited", "calls": 3}, False, ["o/r"])
        self.assertEqual(rep_bf["coverage"]["state"], "none")
        self.assertIsNone(rep_bf["coverage"]["journal_first_event"])
        self.assertEqual(rep_bf["flow"]["launches"]["value"], 1)
        self.assertEqual(rep_bf["flow"]["launches"]["why"], "from dispatch.log backfill")
        self.assertEqual(rep_bf["machine"]["peak_concurrent_threads"]["value"], 6)
        self.assertEqual(rep_bf["machine"]["minutes_over_cap"]["status"], "unknown")
        self.assertIn("1 readings above the cap", rep_bf["machine"]["minutes_over_cap"]["why"])
        self.assertEqual(rep_bf["guardrails"]["change_failure"]["why"], "window open")
        self.assertEqual(rep_bf["reconcile"]["status"], "unknown")
        self.assertEqual(rep_bf["reconcile"]["why"], "rate limited")
        self.assertEqual(rep_bf["cost"]["per_ticket"]["status"], "unknown")
        self.assertEqual(rep_bf["unknown_metrics"][-1], "reconcile")

        # 2. Partial journal (starts mid-day) + no backfill + GitHub ok
        partial_live = [{"ts": start + 3 * 3600, "event": "assigned", "repo": "o/r", "ticket": 1}]
        gh_empty = {"merged": {"o/r": []}, "closed": {"o/r": []}, "reverts": {}, "fixes": {}, "reopened": {}, "tickets": {}, "calls": 1}
        rep_partial = core_status.build_report(day, partial_live, [], 0, gh_empty, True, ["o/r"])
        self.assertEqual(rep_partial["coverage"]["state"], "partial")
        self.assertIn("journal started 03:00 into the day", rep_partial["headline"]["accepted_tickets"]["why"])
        self.assertIn("and no backfill", rep_partial["flow"]["launches"]["why"])
        self.assertIn("and no backfill", rep_partial["machine"]["peak_concurrent_threads"]["why"])
        self.assertIsNone(rep_partial["reconcile"]["value"]["ratio"])

        # 3. Journal starts on a later day -> none coverage with start date message
        future_live = [{"ts": end + 3600, "event": "assigned", "repo": "o/r", "ticket": 1}]
        rep_future = core_status.build_report(day, future_live, [], 0, gh_empty, True, ["o/r"])
        self.assertEqual(rep_future["coverage"]["state"], "none")
        self.assertIn("no journal on 2026-11-19 (it starts 2026-11-20)", rep_future["headline"]["accepted_tickets"]["why"])

        # 4. Covered day with no slots, no assigned, no accepted, no lane merges, and GitHub error
        covered_empty = [{"ts": start - 60, "event": "heartbeat"}]
        rep_empty = core_status.build_report(day, covered_empty, [], 0, {"error": "offline", "calls": 1}, True, ["o/r"])
        self.assertEqual(rep_empty["coverage"]["state"], "full")
        self.assertEqual(rep_empty["guardrails"]["lead_time"]["why"], "no accepted ticket with a ticket_started event")
        self.assertEqual(rep_empty["guardrails"]["change_failure"]["why"], "offline")
        self.assertEqual(rep_empty["cost"]["human_touches"]["why"], "offline")
        self.assertEqual(rep_empty["flow"]["launches_per_accepted"]["why"], "no accepted ticket")
        self.assertEqual(rep_empty["flow"]["gate_launches_per_merge"]["why"], "no lane merge")
        self.assertEqual(rep_empty["flow"]["first_gate_pass"]["why"], "no assigned event")
        self.assertEqual(rep_empty["machine"]["peak_concurrent_threads"]["why"], "no slots event in the journal yet")


class ScorecardSliceCIntegrationAndCompatibilityProof(unittest.TestCase):
    def test_scorecard_ticket_costs_build_and_baseline_end_to_end_and_seams(self) -> None:
        day = Date(2026, 11, 19)
        start, end = core_status.day_bounds(day)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Build minimal read-only SQLite fixture + session JSONL for scorecard.ticket_costs
            session_file = tmp_path / "session.jsonl"
            session_file.write_text(
                "\n".join([
                    json.dumps({"message": {"role": "assistant", "usage": {"input": 400, "output": 100, "cost": {"total": 0.42}}}}),
                    json.dumps({"message": {"role": "user", "usage": {"input": 9999}}}),
                ]) + "\n",
                encoding="utf-8",
            )
            db_path = tmp_path / "state.sqlite"
            conn = sqlite3.connect(str(db_path))
            conn.execute("create table orchestration_v2_projection_provider_threads (thread_id text, driver text, payload_json text)")
            conn.execute(
                "insert into orchestration_v2_projection_provider_threads values (?, 'pi', ?)",
                ("th-1", json.dumps({"nativeThreadRef": {"nativeId": str(session_file)}})),
            )
            conn.commit()
            conn.close()

            receipts = {"ticket:o/r#1:a1": "th-1", "gate:o/r#50:deadbeef": "th-2"}
            journal_rows = [{"ts": start + 10, "event": "merged", "repo": "o/r", "ticket": 1, "pr": 50}]
            costs = scorecard.ticket_costs([("o/r", 1)], receipts, journal_rows, str(db_path))
            self.assertEqual(costs["tickets"], 1)
            self.assertEqual(costs["no_usage_tickets"], 0)
            self.assertEqual(costs["unpriced_threads"], 1)
            self.assertEqual(costs["tokens"]["total"], 500)
            self.assertEqual(costs["dollars"]["total"], 0.42)

            # scorecard.build preserves exact legacy missing-cost message and delegates seams.
            live = [
                {"ts": start - 60, "event": "slots", "data": {"occupied": 3, "cap": 2, "over_cap": True}},
                {"ts": start + 60, "event": "ticket_closed", "repo": "o/r", "ticket": 1},
            ]
            gh = {"merged": {"o/r": []}, "closed": {"o/r": []}, "reverts": {}, "fixes": {}, "reopened": {}, "tickets": {}, "calls": 0}
            rep_no_cost = scorecard.build(day, live, [], 0, gh, True, ["o/r"], cost_sources=None)
            self.assertEqual(rep_no_cost["cost"]["per_ticket"]["status"], "unknown")
            self.assertIn("database unreadable", rep_no_cost["cost"]["per_ticket"]["why"])

            with patch.object(scorecard, "today_ts", return_value=start + 120) as now_spy, \
                 patch.object(scorecard, "ticket_costs", return_value={"tickets": 1, "no_usage_tickets": 0, "tokens": {"total": 500, "median": 500, "p90": 500}, "dollars": {"total": 0.42, "median": 0.42, "p90": 0.42, "tickets": 1}, "unpriced_threads": 0}) as cost_spy:
                rep_with_cost = scorecard.build(day, live, [], 0, gh, True, ["o/r"], cost_sources=(receipts, str(db_path)))
            now_spy.assert_called_once()
            cost_spy.assert_called_once_with([("o/r", 1)], receipts, live, str(db_path))
            self.assertEqual(rep_with_cost["machine"]["minutes_over_cap"]["value"], 2.0)
            self.assertEqual(rep_with_cost["cost"]["per_ticket"]["value"]["tokens"]["total"], 500)

            # scorecard.baseline reads prior days, skips corrupt/missing files, and matches core_status.baseline_medians.
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            r1 = {"headline": {"accepted_tickets": core_status.metric(2)}}
            r2 = {"headline": {"accepted_tickets": core_status.metric(8)}}
            (out_dir / f"{day - timedelta(days=1)}.json").write_text(json.dumps(r1), encoding="utf-8")
            (out_dir / f"{day - timedelta(days=2)}.json").write_text("{not-json", encoding="utf-8")
            (out_dir / f"{day - timedelta(days=3)}.json").write_text(json.dumps(r2), encoding="utf-8")
            self.assertEqual(scorecard.baseline(str(out_dir), day, 4), core_status.baseline_medians([r1, r2]))

    def test_loader_runpy_and_cli_report_with_baseline_parity(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        with tempfile.TemporaryDirectory() as scratch:
            for label, probe in (
                (
                    "ok-loader",
                    "import importlib.util, sys; "
                    "from importlib.machinery import SourceFileLoader; "
                    f"assert {str(BIN_DIR)!r} not in sys.path; "
                    f"loader = SourceFileLoader('scorecard_c_direct', {str(SCORECARD_PATH)!r}); "
                    "spec = importlib.util.spec_from_loader(loader.name, loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "import core_status; "
                    "assert mod.core_status is core_status; "
                    "assert hasattr(core_status, 'build_report') and hasattr(core_status, 'baseline_medians'); "
                    "print('ok-loader')",
                ),
                (
                    "ok-runpy",
                    "import runpy, sys; "
                    f"assert {str(BIN_DIR)!r} not in sys.path; "
                    f"ns = runpy.run_path({str(SCORECARD_PATH)!r}); "
                    "import core_status; "
                    "assert ns['core_status'] is core_status; "
                    "assert callable(ns['build']) and callable(ns['baseline']) and callable(ns['ticket_costs']); "
                    "print('ok-runpy')",
                ),
            ):
                with self.subTest(mode=label):
                    res = subprocess.run(
                        [sys.executable, "-B", "-c", probe],
                        cwd=scratch, env=clean_env,
                        capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(res.stdout.strip(), label)

            jdir = Path(scratch) / "journal"
            odir = Path(scratch) / "out"
            jdir.mkdir()
            odir.mkdir()
            day = Date(2026, 11, 19)
            start, _ = core_status.day_bounds(day)
            (jdir / "events-2026-11.jsonl").write_text(
                "\n".join([
                    json.dumps({"ts": start - 120, "event": "ticket_started", "repo": "o/r", "ticket": 1}),
                    json.dumps({"ts": start + 300, "event": "ticket_closed", "repo": "o/r", "ticket": 1}),
                ]) + "\n",
                encoding="utf-8",
            )
            (odir / "2026-11-18.json").write_text(
                json.dumps({"headline": {"accepted_tickets": core_status.metric(5)}}),
                encoding="utf-8",
            )
            cli = subprocess.run(
                [
                    sys.executable, "-B", str(SCORECARD_PATH),
                    "--date", "2026-11-19", "--no-github", "--json",
                    "--journal-dir", str(jdir), "--out-dir", str(odir),
                ],
                cwd=scratch, env=clean_env,
                capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
            )
            self.assertEqual(cli.returncode, 0, cli.stderr)
            payload = json.loads(cli.stdout)
            self.assertEqual(payload["headline"]["accepted_tickets"]["value"], 1)
            self.assertEqual(payload["baseline"], {"headline.accepted_tickets": {"median": 5, "days": 1}})
            self.assertEqual(json.loads((odir / "2026-11-19.json").read_text(encoding="utf-8")), payload)


if __name__ == "__main__":
    unittest.main()
