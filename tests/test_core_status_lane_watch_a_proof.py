"""Proof tests for Stage 2 W5B-2: lane_watch Slice A consolidation into Tier-0 core_status."""
from __future__ import annotations

import ast
from contextlib import redirect_stdout
import importlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_status  # noqa: E402
from coordinator.overnight import lane_watch  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

BIN_DIR = ROOT / "coordinator" / "bin"
OVERNIGHT_DIR = ROOT / "coordinator" / "overnight"
CORE_PATH = BIN_DIR / "core_status.py"
LANE_WATCH_PATH = OVERNIGHT_DIR / "lane_watch.py"

DIRECT_FUNCTIONS = (
    "exit_status",
    "signal_status",
    "silence_alarm",
    "item_failure_summary",
    "parse_fault_signature",
)
SHIMMED_FUNCTIONS = (
    "launchd_state",
    "process_seconds",
    "watchdog_signal",
)
CORE_SLICE_A_FUNCTIONS = (
    "exit_status",
    "signal_status",
    "parse_launchd_state",
    "parse_etime",
    "silence_alarm",
    "watchdog_signal",
    "item_failure_summary",
    "parse_fault_signature",
)


class LaneWatchSliceAAstAndPurityProof(unittest.TestCase):
    def test_lane_watch_delegates_slice_a_and_removes_duplicates(self) -> None:
        self.assertIs(getattr(lane_watch, "core_status", None), core_status)
        for name in DIRECT_FUNCTIONS:
            with self.subTest(direct=name):
                self.assertIs(getattr(lane_watch, name), getattr(core_status, name))
        for name in CORE_SLICE_A_FUNCTIONS:
            with self.subTest(core_callable=name):
                self.assertTrue(callable(getattr(core_status, name, None)))

        source = LANE_WATCH_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(LANE_WATCH_PATH), feature_version=(3, 9))
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            set(top_funcs).isdisjoint(DIRECT_FUNCTIONS),
            f"duplicated local defs remain in lane_watch.py: {sorted(set(top_funcs) & set(DIRECT_FUNCTIONS))}",
        )
        for kept in (*SHIMMED_FUNCTIONS, "run_judge_canary"):
            self.assertIn(kept, top_funcs, f"lane_watch.py must keep {kept}")

        expected_attr_calls = {
            "launchd_state": "parse_launchd_state",
            "process_seconds": "parse_etime",
            "watchdog_signal": "watchdog_signal",
        }
        for caller, attr in expected_attr_calls.items():
            attrs = {
                node.func.attr
                for node in ast.walk(top_funcs[caller])
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            }
            self.assertIn(attr, attrs, f"{caller} must delegate to core.{attr}")

    def test_core_status_slice_a_is_pure_py39_backend_and_writer_free(self) -> None:
        source = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_PATH), feature_version=(3, 9))
        funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        self.assertNotIn("run_judge_canary", funcs)
        forbidden = {"os", "glob", "open", "subprocess", "Path", "journal", "sys", "fcntl"}
        for name in CORE_SLICE_A_FUNCTIONS:
            with self.subTest(helper=name):
                self.assertIn(name, funcs)
                names_used = {n.id for n in ast.walk(funcs[name]) if isinstance(n, ast.Name)}
                self.assertTrue(
                    names_used.isdisjoint(forbidden),
                    f"{name} references forbidden I/O name: {sorted(names_used & forbidden)}",
                )

        backend_hits = [
            f"{lineno}: {m.group(0)}"
            for lineno, line in enumerate(source.splitlines(), 1)
            if (m := case_core_names_no_backend.BACKEND.search(line))
        ]
        self.assertEqual(backend_hits, [], f"backend names in core_status.py: {backend_hits}")
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])

        writer_names = {
            method.split(".")[-1]
            for methods in design_matrix.WRITES.values()
            for method in methods.split()
        }
        self.assertTrue(
            set(funcs).isdisjoint(writer_names),
            f"core_status.py must not define writer functions: {sorted(set(funcs) & writer_names)}",
        )
        rows = design_matrix.measure()
        self.assertFalse(
            any(kind == "writer" and src == Path("coordinator/bin/core_status.py") for kind, src, _ in rows),
            "core_status.py must emit zero design_matrix writer edges",
        )


class LaneWatchSliceABehaviorProof(unittest.TestCase):
    def test_exit_and_signal_status_parsers(self) -> None:
        self.assertEqual(core_status.exit_status("0"), 0)
        self.assertEqual(core_status.exit_status("78: EX_CONFIG"), 78)
        self.assertEqual(core_status.exit_status("  -15 "), -15)
        self.assertIsNone(core_status.exit_status("(never exited)"))
        self.assertIsNone(core_status.exit_status(""))
        self.assertIsNone(core_status.exit_status(None))

        self.assertEqual(core_status.signal_status("9"), 9)
        self.assertEqual(core_status.signal_status("Killed: 9"), 9)
        self.assertEqual(core_status.signal_status("Terminated: 15"), 15)
        self.assertEqual(core_status.signal_status("none"), 0)
        self.assertEqual(core_status.signal_status(""), 0)
        self.assertEqual(core_status.signal_status(None), 0)

    def test_parse_launchd_state_and_etime(self) -> None:
        self.assertEqual(
            core_status.parse_launchd_state(113, "", 'Could not find service "dev.coordinator.tick"'),
            {"loaded": False},
        )
        self.assertEqual(
            core_status.parse_launchd_state(113, "Could not find service", ""),
            {"loaded": False},
        )
        self.assertIsNone(core_status.parse_launchd_state(1, "", "Operation not permitted"))

        stdout = "\n".join([
            "\tstate = running",
            "\tpid = 4321",
            "\truns = 17",
            "\tlast exit code = 78: EX_CONFIG",
            "\tlast terminating signal = Killed: 9",
        ])
        self.assertEqual(
            core_status.parse_launchd_state(0, stdout),
            {"loaded": True, "runs": 17, "exit_code": 78, "signal": 9, "running": True, "pid": 4321},
        )
        self.assertEqual(
            core_status.parse_launchd_state(0, "\tstate = not running\n"),
            {"loaded": True, "runs": 0, "exit_code": None, "signal": 0, "running": False, "pid": 0},
        )

        self.assertEqual(core_status.parse_etime("05:30"), 330)
        self.assertEqual(core_status.parse_etime("  01:02:03\n"), 3723)
        self.assertEqual(core_status.parse_etime("2-03:04:05"), 2 * 86400 + 3 * 3600 + 4 * 60 + 5)
        for bad in ("", "42", "1:2:3:4", "bad-01:02", "01:xx"):
            with self.subTest(bad_etime=bad):
                self.assertIsNone(core_status.parse_etime(bad))

    def test_silence_alarm_and_watchdog_signal_branches(self) -> None:
        self.assertEqual(core_status.silence_alarm("tick", 65, None), "tick silent no log (limit 65)")
        self.assertEqual(core_status.silence_alarm("tick", 65, 70.4), "tick silent 70 min (limit 65)")
        self.assertIsNone(core_status.silence_alarm("tick", 65, 65.0))
        self.assertIsNone(core_status.silence_alarm("tick", 65, 10.0))

        self.assertEqual(
            core_status.watchdog_signal("tick", 65, "dev.coordinator.tick", 80.0, None),
            ("log-age", "tick silent 80 min (limit 65)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 65, "dev.coordinator.tick", 1.0, {"loaded": False}),
            ("launchd", "tick stopped (launchd job dev.coordinator.tick is not loaded)"),
        )
        running = {"loaded": True, "running": True, "pid": 99, "signal": 9, "exit_code": 1}
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 20.0, running, elapsed_reader=None),
            ("log-age", "tick silent 20 min (limit 10)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 20.0, running, elapsed_reader=lambda _p: None),
            ("log-age", "tick silent 20 min (limit 10)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 20.0, running, elapsed_reader=lambda _p: 600),
            ("launchd", None),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 20.0, running, elapsed_reader=lambda _p: 660),
            ("launchd", "tick stuck (running 11 min, limit 10)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 20.0, {"loaded": True, "running": True, "pid": 0}),
            ("log-age", "tick silent 20 min (limit 10)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 1.0, {"loaded": True, "running": False, "signal": 9, "exit_code": 0}),
            ("launchd", "tick killed (last terminating signal 9)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 1.0, {"loaded": True, "running": False, "signal": 0, "exit_code": 2}),
            ("launchd", "tick failing (last exit code 2)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 15.0, {"loaded": True, "running": False, "signal": 0, "exit_code": None}),
            ("log-age", "tick silent 15 min (limit 10)"),
        )
        self.assertEqual(
            core_status.watchdog_signal("tick", 10, "lbl", 999.0, {"loaded": True, "running": False, "signal": 0, "exit_code": 0}),
            ("launchd", None),
        )

    def test_item_failure_summary_and_parse_fault_signature(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            zero = core_status.item_failure_summary({})
            three = core_status.item_failure_summary({"_item_failures": 3})
        self.assertEqual((zero, three), (0, 3))
        self.assertEqual(buf.getvalue().splitlines(), ["ITEM SUMMARY failures=0", "ITEM SUMMARY failures=3"])

        self.assertIsNone(core_status.parse_fault_signature(None))
        self.assertIsNone(core_status.parse_fault_signature(""))
        self.assertIsNone(core_status.parse_fault_signature("Fault:\nmerge_failed\n"))
        self.assertIsNone(core_status.parse_fault_signature("Fault:\r\nmerge_failed\r\n"))
        self.assertIsNone(core_status.parse_fault_signature("Fault:   \t\r\nround_cap\r\n"))
        self.assertIsNone(core_status.parse_fault_signature("Fault: ``\n"))
        self.assertEqual(core_status.parse_fault_signature("  Fault:\tround_cap  \nother"), "round_cap")
        self.assertEqual(core_status.parse_fault_signature("## Goal\r\nFault: round_cap\r\n"), "round_cap")
        self.assertEqual(
            core_status.parse_fault_signature("Fault signature: `close_failed check=scope` \r\n"),
            "close_failed check=scope",
        )


class LaneWatchSliceAImportRebindAndMatrixProof(unittest.TestCase):
    def test_design_matrix_downward_edge_and_part_map(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/overnight/lane_watch.py")), 3)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_status.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/overnight/lane_watch.py"), Path("coordinator/bin/core_status.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/overnight/lane_watch.py -> coordinator/bin/core_status.py", findings)
        self.assertEqual(part_map_check.main([]), 0)

    def test_import_modes_package_script_flat_and_source_file_loader(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        direct_expr = repr(DIRECT_FUNCTIONS)

        # 1. Package import
        pkg_probe = (
            "from coordinator.bin import core_status; "
            "from coordinator.overnight import lane_watch; "
            "assert lane_watch.core_status is core_status; "
            f"assert all(getattr(lane_watch, n) is getattr(core_status, n) for n in {direct_expr}); "
            "assert lane_watch.watchdog_signal('t', 10, 'l', 5.0, {'loaded': True, 'running': True, 'pid': 7}, elapsed_reader=lambda _: 120) == ('launchd', None); "
            "print('ok-pkg')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT), env=clean_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "ok-pkg")

        # 2. Script import with PYTHONPATH=coordinator/bin:coordinator/overnight
        script_probe = (
            "import core_status, lane_watch; "
            "assert lane_watch.core_status is core_status; "
            f"assert all(getattr(lane_watch, n) is getattr(core_status, n) for n in {direct_expr}); "
            "print('ok-script')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(ROOT),
            env={**clean_env, "PYTHONPATH": f"{BIN_DIR}{os.pathsep}{OVERNIGHT_DIR}"},
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "ok-script")

        # 3. Flat ~/.local/bin/-style layout (no coordinator/ parent tree)
        with tempfile.TemporaryDirectory() as tmp:
            flat = Path(tmp) / "bin"
            flat.mkdir()
            shutil.copy2(CORE_PATH, flat / "core_status.py")
            shutil.copy2(LANE_WATCH_PATH, flat / "lane_watch.py")
            flat_probe = (
                "import core_status, lane_watch; "
                "assert lane_watch.core_status is core_status; "
                f"assert all(getattr(lane_watch, n) is getattr(core_status, n) for n in {direct_expr}); "
                "assert lane_watch.parse_fault_signature('Fault: `sig_x`') == 'sig_x'; "
                "print('ok-flat')"
            )
            res = subprocess.run(
                [sys.executable, "-B", "-c", flat_probe],
                cwd=str(flat), env={**clean_env, "PYTHONPATH": str(flat)},
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "ok-flat")

        # 4. SourceFileLoader with clean sys.path
        loader_probe = (
            "import importlib.machinery, importlib.util, sys; "
            f"assert {str(BIN_DIR)!r} not in sys.path; "
            f"loader = importlib.machinery.SourceFileLoader('lw_direct', {str(LANE_WATCH_PATH)!r}); "
            "spec = importlib.util.spec_from_loader(loader.name, loader); "
            "mod = importlib.util.module_from_spec(spec); "
            "loader.exec_module(mod); "
            "import core_status; "
            "assert mod.core_status is core_status; "
            f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {direct_expr}); "
            "print('ok-loader')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd="/tmp", env=clean_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "ok-loader")

    def test_lane_driver_rebound_shims_and_monkeypatch_seams(self) -> None:
        if str(OVERNIGHT_DIR) not in sys.path:
            sys.path.insert(0, str(OVERNIGHT_DIR))
        lane = importlib.import_module("lane_driver")
        script_core = importlib.import_module("core_status")

        for name in DIRECT_FUNCTIONS:
            with self.subTest(lane_driver_direct=name):
                self.assertIs(getattr(lane, name), getattr(script_core, name))

        self.assertEqual(lane.exit_status("78: EX_CONFIG"), 78)
        self.assertEqual(lane.signal_status("Killed: 9"), 9)
        self.assertEqual(lane.silence_alarm("tick", 65, None), "tick silent no log (limit 65)")
        self.assertEqual(lane.parse_fault_signature("Fault: `round_cap`"), "round_cap")

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(lane.item_failure_summary({"_item_failures": 2}), 2)
        self.assertEqual(buf.getvalue().strip(), "ITEM SUMMARY failures=2")

        running = {"loaded": True, "running": True, "pid": 555, "signal": 0, "exit_code": 0}
        with patch.object(lane, "process_seconds", return_value=720) as ps_spy:
            self.assertEqual(
                lane.watchdog_signal("lanes", 10, "dev.coordinator.lanes", 1.0, running),
                ("launchd", "lanes stuck (running 12 min, limit 10)"),
            )
        ps_spy.assert_called_once_with(555)

        fake_launchctl = subprocess.CompletedProcess([], 0, stdout="\tstate = not running\n\truns = 4\n\tlast exit code = 0\n", stderr="")
        with patch.object(lane.subprocess, "run", return_value=fake_launchctl):
            self.assertEqual(
                lane.launchd_state("dev.coordinator.tick"),
                {"loaded": True, "runs": 4, "exit_code": 0, "signal": 0, "running": False, "pid": 0},
            )
        fake_ps = subprocess.CompletedProcess([], 0, stdout="01:10:05\n", stderr="")
        with patch.object(lane.subprocess, "run", return_value=fake_ps):
            self.assertEqual(lane.process_seconds(555), 4205)


if __name__ == "__main__":
    unittest.main()
