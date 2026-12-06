"""Proof tests for Stage 2 P2.3c: tick_health Slice 2a consolidation into core_status."""
from __future__ import annotations

import ast
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_status, tick_health
from scripts import design_matrix, part_map_check
from tests import case_core_names_no_backend

BIN_DIR = ROOT / "coordinator" / "bin"
CORE_PATH = BIN_DIR / "core_status.py"
TICK_HEALTH_PATH = BIN_DIR / "tick_health.py"

DELEGATED_CONSTANTS = (
    "HOLD_REASONS",
    "MERGED",
    "STOP_DAYS",
    "TICK_RUN_S",
    "TICK_LINE",
)
DELEGATED_FUNCTIONS = (
    "job_exit_alarms",
    "limit",
    "rows_by_pr",
    "held_alarm",
    "idle_alarm",
    "finished_ticks",
    "merge_health_signals",
)
DELEGATED_SYMBOLS = DELEGATED_CONSTANTS + DELEGATED_FUNCTIONS


class TickHealthSlice2aAstAndIdentityProof(unittest.TestCase):
    def test_symbols_delegate_identically_to_core_status(self) -> None:
        self.assertIs(getattr(tick_health, "core_status", None), core_status)
        for name in DELEGATED_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertIs(getattr(tick_health, name), getattr(core_status, name))

    def test_tick_health_has_no_duplicate_local_defs_for_slice_2a(self) -> None:
        source = TICK_HEALTH_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(TICK_HEALTH_PATH), feature_version=(3, 9))
        top_defs = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            top_defs.isdisjoint(DELEGATED_FUNCTIONS),
            f"duplicated local defs remain in tick_health.py: {sorted(top_defs & set(DELEGATED_FUNCTIONS))}",
        )
        mht = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "merge_health_tick"
        )
        called = {
            node.func.id
            for node in ast.walk(mht)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        self.assertIn("merge_health_signals", called)

    def test_slice_2a_helpers_in_core_status_are_pure_py39_and_backend_free(self) -> None:
        source = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_PATH), feature_version=(3, 9))
        funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        for name in DELEGATED_FUNCTIONS:
            with self.subTest(helper=name):
                self.assertIn(name, funcs)
                names_used = {
                    n.id for n in ast.walk(funcs[name]) if isinstance(n, ast.Name)
                }
                self.assertTrue(
                    names_used.isdisjoint({"os", "glob", "open", "subprocess", "Path", "journal", "sys"}),
                    f"{name} references forbidden I/O name: {sorted(names_used)}",
                )
        matches = [
            f"{lineno}: {m.group(0)}"
            for lineno, line in enumerate(source.splitlines(), 1)
            if (m := case_core_names_no_backend.BACKEND.search(line))
        ]
        self.assertEqual(matches, [], f"backend names in core_status.py: {matches}")
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])


class TickHealthSlice2aBehaviorProof(unittest.TestCase):
    def test_job_exit_alarms_edge_cases(self) -> None:
        listing = "\n".join([
            "PID\tStatus\tLabel",
            "bad-line-no-tabs",
            "123\t-15\tdev.coordinator.running",
            "-\tnotanint\tdev.coordinator.badcode",
            "-\t0\tdev.coordinator.ok",
            "-\t78\tcom.shyam.exconfig",
            "-\t-9\tcom.apple.ignored",
            "-\t-15\tdev.coordinator.stopped",
            "0\t2\tcom.shyam.zero_pid",
        ])
        self.assertEqual(
            core_status.job_exit_alarms(listing),
            "ALARM: job dev.coordinator.stopped last exit -15\nALARM: job com.shyam.zero_pid last exit 2",
        )
        self.assertEqual(core_status.job_exit_alarms(""), "")

    def test_limit_and_rows_by_pr_edge_cases(self) -> None:
        self.assertEqual(core_status.limit("4.5", 6), 4.5)
        self.assertEqual(core_status.limit("4", 8, whole=True), 4)
        self.assertEqual(core_status.limit(4.0, 8, whole=True), 4)
        for bad in (None, "", "abc", 0, -2, float("nan"), float("inf"), float("-inf")):
            self.assertEqual(core_status.limit(bad, 6), 6)
            self.assertEqual(core_status.limit(bad, 8, whole=True), 8)
        self.assertEqual(core_status.limit(2.5, 8, whole=True), 8)

        rows = [
            "not-a-dict",
            None,
            {"ts": True, "repo": "o/r", "pr": 1},
            {"ts": float("nan"), "repo": "o/r", "pr": 1},
            {"ts": 10, "repo": 123, "pr": 1},
            {"ts": 10, "repo": "o/r", "pr": True},
            {"ts": 10, "repo": "o/r", "pr": "1"},
            {"ts": 20, "repo": "o/r", "pr": 5, "event": "b"},
            {"ts": 10, "repo": "o/r", "pr": 5, "event": "a"},
        ]
        grouped = core_status.rows_by_pr(rows)
        self.assertEqual(list(grouped.keys()), [("o/r", 5)])
        self.assertEqual([r["event"] for _, r in grouped[("o/r", 5)]], ["a", "b"])

    def test_held_alarm_and_idle_alarm_stop_rules(self) -> None:
        hour = 3600
        hold = {
            "ts": 0, "event": "merge_held", "repo": "o/r", "pr": 7,
            "head": "a" * 40, "data": {"reason": "loop code hold"},
        }
        self.assertIn("ALARM: o/r#7 held 7.0 h (loop code hold), no merge since",
                      core_status.held_alarm([hold], now=7 * hour, hours=6))
        self.assertEqual(core_status.held_alarm([hold], now=6 * hour, hours=6), "")
        self.assertEqual(core_status.held_alarm([hold], now=core_status.STOP_DAYS + 1, hours=6), "")
        self.assertEqual(
            core_status.held_alarm([hold], now=7 * hour, hours=6, state=lambda *a: "stale"),
            "",
        )
        self.assertIn(
            " (state not read)",
            core_status.held_alarm([hold], now=7 * hour, hours=6, state=lambda *a: "unknown"),
        )
        superseded = [hold, {"ts": 100, "event": "gate_queued", "repo": "o/r", "pr": 7, "head": "b" * 40}]
        self.assertEqual(core_status.held_alarm(superseded, now=7 * hour, hours=6), "")

        ticks = {100 * hour + n * 1800 for n in range(8)}
        now = max(ticks) + 60
        fail_row = {
            "ts": 50 * hour, "event": "gate_verdict", "repo": "o/r", "pr": 9,
            "head": "b" * 40, "data": {"verdict": "FAIL"},
        }
        self.assertEqual(
            core_status.idle_alarm([fail_row], ticks, now=now, count=8),
            "ALARM: 8 finished ticks did nothing; gate FAIL waiting on o/r#9",
        )
        self.assertEqual(
            core_status.idle_alarm([fail_row], ticks, now=now, count=8, state=lambda *a: "unknown"),
            "ALARM: 8 finished ticks did nothing; gate FAIL waiting on o/r#9 (state not read)",
        )
        self.assertEqual(
            core_status.idle_alarm([fail_row], ticks, now=now, count=8, state=lambda *a: "stale"),
            "",
        )
        via_tick_bool_ts = {"ts": True, "event": "launched", "data": {"via_tick": True}}
        self.assertIn("o/r#9", core_status.idle_alarm([fail_row, via_tick_bool_ts], ticks, now=now, count=8))
        via_tick_recent = {"ts": min(ticks) - 300, "event": "launched", "data": {"via_tick": True}}
        self.assertEqual(core_status.idle_alarm([fail_row, via_tick_recent], ticks, now=now, count=8), "")

    def test_finished_ticks_and_merge_health_signals_and_seams(self) -> None:
        log = (
            "2026-11-01 01:30 EDT | tick | exit=0 reply=a\n"
            "2026-11-01 01:30 EST | tick | exit=0 reply=b\n"
            "2026-11-01 02:00 EST | tick | exit=1 reply=err\n"
        )
        with patch.dict(os.environ, {"TZ": "America/New_York"}):
            time.tzset()
            got = core_status.finished_ticks(log)
        time.tzset()
        self.assertEqual(len(got), 2)
        self.assertEqual(got[1] - got[0], 3600.0)

        rows = (
            {"event": "gate_verdict"},
            {"event": "launched", "kind": "build", "thread": "run-1"},
        )
        self.assertEqual(
            core_status.merge_health_signals(
                rows, selftest="PASS", journal_write=True,
                pending={"gate_runs": True, "builder_starts": True}, load=2.9, cpu_count=4,
            ),
            {"selftest": True, "journal_writes": True, "load": True, "gate_runs": True, "builder_starts": True},
        )
        self.assertEqual(
            core_status.merge_health_signals(
                (), selftest="not-due", journal_write=False,
                pending={"gate_runs": False, "builder_starts": True}, load=3.0, cpu_count=4,
            ),
            {"selftest": "not-due", "journal_writes": False, "load": False, "gate_runs": "idle", "builder_starts": False},
        )
        self.assertEqual(
            core_status.merge_health_signals(
                "unreadable", selftest=123, journal_write=1, pending=None, load=True, cpu_count=0,
            ),
            {"selftest": None, "journal_writes": None, "load": None, "gate_runs": None, "builder_starts": None},
        )
        self.assertEqual(
            core_status.merge_health_signals(
                (), selftest="FAIL", journal_write=True, pending=None, load=math.nan, cpu_count=-2,
            )["load"],
            None,
        )

        sentinel = {"selftest": True, "journal_writes": True, "load": True, "gate_runs": "idle", "builder_starts": "idle"}
        with patch.object(tick_health, "merge_health_signals", return_value=sentinel) as spy, \
             patch.object(tick_health.time, "time", return_value=42.0):
            receipt = tick_health.merge_health_tick(
                (), head="a" * 40, selftest="PASS", journal_write=True, pending={}, load=0.1,
            )
        spy.assert_called_once()
        self.assertEqual(receipt, {"event": "merge_health_tick", "ts": 42.0, "head": "a" * 40, "data": sentinel})


class TickHealthImportAndDesignMatrixProof(unittest.TestCase):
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

        pkg_probe = (
            "from coordinator.bin import core_status, tick_health; "
            "assert tick_health.core_status is core_status; "
            f"assert all(getattr(tick_health, n) is getattr(core_status, n) for n in {symbols_expr}); "
            "print('ok-pkg')"
        )
        res_pkg = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT), env=clean_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_pkg.returncode, 0, res_pkg.stderr)
        self.assertEqual(res_pkg.stdout.strip(), "ok-pkg")

        script_probe = (
            "import core_status, tick_health; "
            "assert tick_health.core_status is core_status; "
            f"assert all(getattr(tick_health, n) is getattr(core_status, n) for n in {symbols_expr}); "
            "print('ok-script')"
        )
        res_script = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(ROOT), env={**clean_env, "PYTHONPATH": str(BIN_DIR)},
            capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_script.returncode, 0, res_script.stderr)
        self.assertEqual(res_script.stdout.strip(), "ok-script")

        loader_probe = (
            "import importlib.util, sys; "
            "from importlib.machinery import SourceFileLoader; "
            f"assert {str(BIN_DIR)!r} not in sys.path; "
            f"loader = SourceFileLoader('tick_health_direct', {str(TICK_HEALTH_PATH)!r}); "
            "spec = importlib.util.spec_from_loader(loader.name, loader); "
            "mod = importlib.util.module_from_spec(spec); "
            "loader.exec_module(mod); "
            "import core_status; "
            "assert mod.core_status is core_status; "
            f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {symbols_expr}); "
            "print('ok-loader')"
        )
        res_loader = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd=str(ROOT), env=clean_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_loader.returncode, 0, res_loader.stderr)
        self.assertEqual(res_loader.stdout.strip(), "ok-loader")


if __name__ == "__main__":
    unittest.main()
