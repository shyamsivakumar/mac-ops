"""Proof tests for Stage 2 P2.3d: tick_health Slice 2b consolidation into core_status."""
from __future__ import annotations

import ast
from datetime import datetime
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

from coordinator.bin import core_status, tick_health
from coordinator.bin import coord_logs
from scripts import design_matrix, part_map_check
from tests import case_core_names_no_backend

BIN_DIR = ROOT / "coordinator" / "bin"
CORE_PATH = BIN_DIR / "core_status.py"
TICK_HEALTH_PATH = BIN_DIR / "tick_health.py"

DELEGATED_CONSTANTS = (
    "REFUSAL_WINDOW",
    "REFUSAL_HISTORY",
    "DRIVE_HEADER",
    "DRIVE_START",
    "DRIVE_LOAD",
    "DRIVE_PR",
    "DISPATCH_REFUSAL",
    "REFUSAL_REF",
    "REFUSAL_EVENTS",
)
DELEGATED_FUNCTIONS = (
    "redact",
    "drive_refusals",
    "dispatch_refusals",
    "refusal_spikes",
)
EXTRACTED_HELPERS = (
    "format_refusal_alerts",
    "format_stale_log_alarm",
    "format_drift_alarm",
    "parse_pr_state_response",
    "valid_pr_key",
    "classify_pr_state",
    "parse_selftest_output",
    "merge_health_pending",
)
ALL_SLICE_2B_FUNCTIONS = DELEGATED_FUNCTIONS + EXTRACTED_HELPERS
DELEGATED_SYMBOLS = DELEGATED_CONSTANTS + DELEGATED_FUNCTIONS


class TickHealthSlice2bAstAndIdentityProof(unittest.TestCase):
    def test_symbols_delegate_identically_to_core_status(self) -> None:
        self.assertIs(getattr(tick_health, "core_status", None), core_status)
        for name in DELEGATED_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertIs(getattr(tick_health, name), getattr(core_status, name))
        for name in EXTRACTED_HELPERS:
            with self.subTest(helper=name):
                self.assertTrue(callable(getattr(core_status, name, None)))

    def test_tick_health_has_no_duplicate_local_defs_and_wires_helpers(self) -> None:
        source = TICK_HEALTH_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(TICK_HEALTH_PATH), feature_version=(3, 9))
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            set(top_funcs).isdisjoint(ALL_SLICE_2B_FUNCTIONS),
            f"duplicated local defs remain in tick_health.py: {sorted(set(top_funcs) & set(ALL_SLICE_2B_FUNCTIONS))}",
        )
        expected_calls = {
            "stale_log_alarm": {"core_status.format_stale_log_alarm"},
            "drift_alarm": {"core_status.format_drift_alarm"},
            "pr_state_reader": {
                "core_status.parse_pr_state_response",
                "core_status.valid_pr_key",
                "core_status.classify_pr_state",
            },
            "refusal_alarm": {
                "drive_refusals",
                "dispatch_refusals",
                "refusal_spikes",
                "core_status.format_refusal_alerts",
            },
            "_merge_selftest": {"core_status.parse_selftest_output"},
            "_scheduled_merge_health": {"core_status.merge_health_pending"},
        }
        for caller, callees in expected_calls.items():
            called: set[str] = set()
            for node in ast.walk(top_funcs[caller]):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name):
                        called.add(node.func.id)
                    elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                        called.add(f"{node.func.value.id}.{node.func.attr}")
            for callee in callees:
                with self.subTest(caller=caller, callee=callee):
                    self.assertIn(callee, called)

    def test_slice_2b_helpers_in_core_status_are_pure_py39_and_backend_free(self) -> None:
        source = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_PATH), feature_version=(3, 9))
        funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        forbidden = {"os", "glob", "open", "subprocess", "Path", "journal", "sys"}
        for name in ALL_SLICE_2B_FUNCTIONS:
            with self.subTest(helper=name):
                self.assertIn(name, funcs)
                names_used = {n.id for n in ast.walk(funcs[name]) if isinstance(n, ast.Name)}
                self.assertTrue(
                    names_used.isdisjoint(forbidden),
                    f"{name} references forbidden I/O name: {sorted(names_used & forbidden)}",
                )
        matches = [
            f"{lineno}: {m.group(0)}"
            for lineno, line in enumerate(source.splitlines(), 1)
            if (m := case_core_names_no_backend.BACKEND.search(line))
        ]
        self.assertEqual(matches, [], f"backend names in core_status.py: {matches}")
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])


class TickHealthSlice2bRefusalAndRedactionProof(unittest.TestCase):
    def test_redact_matches_coord_logs_on_secrets_and_benign_text(self) -> None:
        samples = (
            "plain refusal reason",
            "failed with ghp_1234567890abcdefghij12345",
            "token github_pat_abcdefghijklmnopqrstuvwxyz123",
            "key sk-abcdefghijklmnopqrstuvwxyz1234",
            "aws AKIAIOSFODNN7EXAMPLE here",
            "Authorization: Bearer abcdefghijklmnop",
            "api_key=supersecretvalue123 done",
        )
        for text in samples:
            with self.subTest(text=text):
                self.assertEqual(core_status.redact(text), coord_logs.redact(text))
                if text != "plain refusal reason":
                    self.assertIn("[redacted]", core_status.redact(text))

    def test_drive_and_dispatch_refusals_and_spike_formatting(self) -> None:
        now = datetime(2026, 12, 4, 0, 0, 20).timestamp()
        drive_lines = [
            "=== 22:00:00",
            "ticket #100: refused: older than cutoff",
            "=== 23:59:50",
            "load 1.2: starting up to 4 live builders; 2 live",
            "ticket #1709: waiting (refused: bad key api_key=secret123)",
            "#1729 cf97c490: PASS -> merge 1 X Pull request shyamsivakumar/mac-ops#1729 is not mergeable: dirty tree.",
            "=== 00:00:10",
            "#1745 00e26e88: no gate -> nothing queued",
            "#1746 00e26e88: PASS -> merge 0",
        ]
        rows = core_status.drive_refusals(drive_lines, captured_at=now, cutoff=now - 1800)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["event"], "builder_capacity")
        self.assertEqual(rows[0]["data"], {"max": 4, "live": 2})
        self.assertEqual(rows[1]["ticket"], 1709)
        self.assertEqual(rows[1]["data"]["reason"], "bad key [redacted]")
        self.assertEqual(rows[2]["pr"], 1729)
        self.assertEqual(rows[2]["data"]["reason"], "dirty tree.")
        self.assertEqual(rows[3]["pr"], 1745)
        self.assertEqual(rows[3]["data"]["reason"], "nothing queued")
        self.assertEqual(rows[3]["row_id"], f"drive.log:{int(now - 10)}:0")

        stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
        dispatch_lines = [
            "noise",
            "2026-02-31 00:00:00 refill refused o/r#9: refused: invalid date",
            f"{stamp} refill refused o/r#12: gate refused: token=abcdef123456",
        ]
        parsed_dispatch = list(core_status.dispatch_refusals(dispatch_lines))
        self.assertEqual(len(parsed_dispatch), 1)
        self.assertEqual(parsed_dispatch[0]["ticket"], "12")
        self.assertEqual(parsed_dispatch[0]["data"]["reason"], "[redacted]")

        spike_rows = [
            None,
            {"ts": True, "repo": "o/r", "event": "refused", "ticket": 1, "data": {"reason": "bad"}},
            {"ts": now + 10, "repo": "o/r", "event": "refused", "ticket": 2, "data": {"reason": "bad"}},
            {"ts": now - 10, "repo": "o/r", "event": "refused", "ticket": 3, "data": {"reason": "bad\x00"}},
            *[
                {
                    "ts": now - 60, "repo": "o/r", "event": "refused", "ticket": n,
                    "data": {"reason": f"needs exactly one stage label, found {n}."},
                }
                for n in range(1, 5)
            ],
        ]
        alerts = core_status.refusal_spikes(spike_rows, now=now)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["reason"], "needs exactly one stage label")
        self.assertEqual(alerts[0]["window_count"], 4)
        self.assertEqual(
            core_status.format_refusal_alerts(alerts),
            ["ALARM: refusal spike: needs exactly one stage label (4 in 30 min, 4 in episode): o/r#1, o/r#2, o/r#3, o/r#4"],
        )


class TickHealthSlice2bAlarmPrAndMergeHealthProof(unittest.TestCase):
    def test_stale_log_and_drift_alarm_formatters(self) -> None:
        self.assertEqual(
            core_status.format_stale_log_alarm(9000, hold_reason="maintenance", job="dev.coordinator.tick"),
            "held: dev.coordinator.tick (maintenance)",
        )
        self.assertEqual(core_status.format_stale_log_alarm(65 * 60), "")
        self.assertEqual(
            core_status.format_stale_log_alarm(70 * 60, launchctl=(0, "  path = /tmp/a.plist\n", "")),
            "ALARM: tick.log age 70.0 minutes; path = /tmp/a.plist",
        )
        self.assertEqual(
            core_status.format_stale_log_alarm(None, launchctl=(113, "", "Could not find service")),
            "ALARM: tick.log age unavailable (missing or unreadable); launchd job is unloaded",
        )
        self.assertEqual(
            core_status.format_stale_log_alarm(None, launchctl=None),
            "ALARM: tick.log age unavailable (missing or unreadable); launchd state unavailable",
        )

        report = {
            "differs": [f"/a/b/f{i}.py" for i in range(6)],
            "config_key_drift": [f"k{i}" for i in range(6)],
            "unsourced_code": [f"u{i}.py" for i in range(6)],
        }
        self.assertEqual(core_status.format_drift_alarm(report, "/repo", 1000.0, 2799.0), "")
        msg = core_status.format_drift_alarm(report, "/repo", 1000.0, 2860.0)
        self.assertEqual(
            msg,
            "ALARM: installed coordinator differs from /repo for 31 minutes: "
            "f0.py, f1.py, f2.py, f3.py, f4.py, k0, k1, k2, k3, k4, u0.py, u1.py, u2.py, u3.py, u4.py",
        )

    def test_pr_state_helpers_and_selftest_and_pending(self) -> None:
        self.assertEqual(
            core_status.parse_pr_state_response(json.dumps({"state": "open", "head": {"sha": "AbC"}})),
            ("AbC", "open"),
        )
        for bad in (None, 123, "not json", "[]", "{}", '{"state":"draft","head":{"sha":"a"}}', '{"state":"open","head":{"sha":""}}'):
            self.assertIsNone(core_status.parse_pr_state_response(bad))

        self.assertTrue(core_status.valid_pr_key("owner/repo", 7))
        for bad_repo, bad_pr in (("o/..", 1), ("./r", 1), ("a b/c", 1), ("o/r", True), ("o/r", "7"), (7, 1)):
            self.assertFalse(core_status.valid_pr_key(bad_repo, bad_pr))

        self.assertEqual(core_status.classify_pr_state(None, "abc"), "unknown")
        self.assertEqual(core_status.classify_pr_state(("abc", "closed"), "abc"), "stale")
        self.assertEqual(core_status.classify_pr_state(("abc", "open"), "def"), "stale")
        self.assertEqual(core_status.classify_pr_state(("AbC", "open"), "abc"), "live")
        self.assertEqual(core_status.classify_pr_state(("abc", "open"), None), "live")

        expected = ("board", "journal")
        self.assertEqual(core_status.parse_selftest_output(0, "PASS board\nPASS journal\n", expected), ("PASS", None))
        self.assertEqual(core_status.parse_selftest_output(0, "PASS board\nPASS board\n", expected), (None, None))
        self.assertEqual(core_status.parse_selftest_output(1, "PASS board\nFAIL journal: bad\n", expected), ("FAIL", "FAIL journal: bad"))
        self.assertEqual(core_status.parse_selftest_output(1, "PASS board\n", expected), (None, None))
        self.assertEqual(core_status.parse_selftest_output(2, "FAIL board: x\n", expected), (None, None))

        rows = [
            {"event": "gate_queued", "repo": "o/r", "pr": 1, "head": "h1"},
            {"event": "dropped", "kind": "build", "repo": "o/r", "pr": 1, "head": "h1", "item": "t0"},
            {"event": "enqueued", "kind": "build", "item": "t1"},
            {"event": "launched", "kind": "build", "item": "t1"},
        ]
        self.assertEqual(core_status.merge_health_pending(rows), {"gate_runs": True, "builder_starts": False})
        self.assertEqual(core_status.merge_health_pending(rows, unreadable=True), {})
        rows.append({"event": "dropped", "kind": "gate", "repo": "o/r", "pr": 1, "head": "h1"})
        rows.append({"event": "enqueued", "kind": "build", "item": "t2"})
        self.assertEqual(core_status.merge_health_pending(rows), {"gate_runs": False, "builder_starts": True})

    def test_monkeypatch_seams_in_tick_health(self) -> None:
        with patch.object(tick_health, "tick_hold_reason", return_value="paused"), \
             patch.object(tick_health.core_status, "format_stale_log_alarm", return_value="patched-stale") as spy:
            self.assertEqual(tick_health.stale_log_alarm(), "patched-stale")
        spy.assert_called_once()

        with patch.object(tick_health.hourly_selftest, "resolve_executable", return_value=(Path("/bin/true"), None)), \
             patch.object(tick_health.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="ok", stderr="")), \
             patch.object(tick_health.core_status, "parse_selftest_output", return_value=("PASS", None)) as selftest_spy:
            self.assertEqual(tick_health._merge_selftest(), ("PASS", None))
        selftest_spy.assert_called_once()

        with tempfile.TemporaryDirectory() as home, \
             patch.dict(os.environ, {"HOME": home, "COORDQ_DIR": home, "COORD_JOURNAL_DIR": home, "COORD_REFUSAL_SPIKES": "on"}), \
             patch.object(tick_health, "refusal_spikes", return_value=[{"reason": "r", "window_count": 1, "count": 1, "window_tickets": ["o/r#1"]}]) as spikes_spy, \
             patch.object(tick_health.core_status, "format_refusal_alerts", return_value=["patched-refusal"]) as refusal_spy:
            self.assertEqual(tick_health.refusal_alarm(now=1000.0), "patched-refusal")
        spikes_spy.assert_called_once()
        refusal_spy.assert_called_once()


class TickHealthSlice2bImportAndDesignMatrixProof(unittest.TestCase):
    def test_design_matrix_clean_downward_edge_and_part_map(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/tick_health.py")), 5)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_status.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/tick_health.py"), Path("coordinator/bin/core_status.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/tick_health.py -> coordinator/bin/core_status.py", findings)
        self.assertEqual(part_map_check.main([]), 0)

    def test_package_script_and_source_file_loader_import_modes(self) -> None:
        symbols_expr = repr(DELEGATED_SYMBOLS)
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        for label, probe, extra_env in (
            (
                "ok-pkg",
                "from coordinator.bin import core_status, tick_health; "
                "assert tick_health.core_status is core_status; "
                f"assert all(getattr(tick_health, n) is getattr(core_status, n) for n in {symbols_expr}); "
                "print('ok-pkg')",
                {},
            ),
            (
                "ok-script",
                "import core_status, tick_health; "
                "assert tick_health.core_status is core_status; "
                f"assert all(getattr(tick_health, n) is getattr(core_status, n) for n in {symbols_expr}); "
                "print('ok-script')",
                {"PYTHONPATH": str(BIN_DIR)},
            ),
            (
                "ok-loader",
                "import importlib.util, sys; "
                "from importlib.machinery import SourceFileLoader; "
                f"assert {str(BIN_DIR)!r} not in sys.path; "
                f"loader = SourceFileLoader('tick_health_direct_2b', {str(TICK_HEALTH_PATH)!r}); "
                "spec = importlib.util.spec_from_loader(loader.name, loader); "
                "mod = importlib.util.module_from_spec(spec); "
                "loader.exec_module(mod); "
                "import core_status; "
                "assert mod.core_status is core_status; "
                f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {symbols_expr}); "
                "print('ok-loader')",
                {},
            ),
        ):
            with self.subTest(mode=label):
                res = subprocess.run(
                    [sys.executable, "-B", "-c", probe],
                    cwd=str(ROOT), env={**clean_env, **extra_env},
                    capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), label)


if __name__ == "__main__":
    unittest.main()
