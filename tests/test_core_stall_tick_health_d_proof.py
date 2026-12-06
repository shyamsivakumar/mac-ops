"""Proof tests for Stage 2 W9-4 (MO-2079): tick_health Slice D consolidation into Tier-0 core_stall."""
from __future__ import annotations

import ast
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

from coordinator.bin import core_stall, tick_health  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

BIN_DIR = ROOT / "coordinator" / "bin"
CORE_PATH = BIN_DIR / "core_stall.py"
TICK_HEALTH_PATH = BIN_DIR / "tick_health.py"

DELEGATED_CONSTANTS = (
    "TICK_JOB",
    "HEAL_REPO",
    "JOURNAL_PROBE",
    "DRIVE_LOG",
)
SLICE_D_CONSTANTS = DELEGATED_CONSTANTS + (
    "TICK_LOG_TAIL_BYTES",
    "REFUSAL_LOG_TAIL_BYTES",
    "SELFTEST_REPLAY_MAX_COMMITS",
    "LEARNER_NOTIFY_ALARM",
    "REFUSAL_JOURNAL_ALARM",
    "LEARNER_RECORD_ALARM",
    "HEALTH_REL_PATHS",
)
SLICE_D_FUNCTIONS = (
    "health_path",
    "build_journal_probe",
    "stale_log_probe_cmd",
    "drift_status_plan",
    "drift_report_in_sync",
    "stop_rules_journal_moments",
    "parse_stop_rules_journal_lines",
    "tail_offset",
    "decode_tail_lines",
    "refusal_alarm_modes",
    "refusal_log_sources",
    "board_command",
    "join_alarms",
    "unreadable_health_signals",
    "replay_revision_window",
    "selftest_replay_step_spec",
    "selftest_replay_step_timeout",
    "step_selftest_attribution",
    "probe_journal_durable",
    "merge_health_revert_kwargs",
    "should_raise_merge_health_review",
)


class TickHealthSliceDAstAndIdentityProof(unittest.TestCase):
    def test_constants_and_helpers_delegate_to_core_stall(self) -> None:
        self.assertIs(getattr(tick_health, "core_stall", None), core_stall)
        for name in DELEGATED_CONSTANTS:
            with self.subTest(constant=name):
                self.assertEqual(getattr(tick_health, name), getattr(core_stall, name))
        for name in SLICE_D_CONSTANTS:
            with self.subTest(core_constant=name):
                self.assertTrue(hasattr(core_stall, name))
        for name in SLICE_D_FUNCTIONS:
            with self.subTest(helper=name):
                self.assertTrue(callable(getattr(core_stall, name, None)))

    def test_tick_health_wires_slice_d_helpers_with_no_duplicate_defs(self) -> None:
        source = TICK_HEALTH_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(TICK_HEALTH_PATH), feature_version=(3, 9))
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            set(top_funcs).isdisjoint(SLICE_D_FUNCTIONS),
            f"duplicated local defs in tick_health.py: {sorted(set(top_funcs) & set(SLICE_D_FUNCTIONS))}",
        )
        expected_calls = {
            "tick_hold_reason": {"core_stall.health_path"},
            "stale_log_alarm": {"core_stall.health_path", "core_stall.stale_log_probe_cmd"},
            "drift_alarm": {
                "core_stall.health_path",
                "core_stall.drift_status_plan",
                "core_stall.drift_report_in_sync",
            },
            "journal_rows": {
                "core_stall.stop_rules_journal_moments",
                "core_stall.parse_stop_rules_journal_lines",
            },
            "stop_rules_alarm": {
                "core_stall.health_path",
                "core_stall.tail_offset",
                "core_stall.join_alarms",
            },
            "learner_notification": {"core_stall.board_command"},
            "refusal_alarm": {
                "core_stall.refusal_alarm_modes",
                "core_stall.refusal_log_sources",
                "core_stall.tail_offset",
                "core_stall.decode_tail_lines",
                "core_stall.join_alarms",
            },
            "tick_alarm": {"core_stall.join_alarms"},
            "merge_health_tick": {"core_stall.unreadable_health_signals"},
            "attribute_selftest_failure": {
                "core_stall.replay_revision_window",
                "core_stall.selftest_replay_step_timeout",
                "core_stall.selftest_replay_step_spec",
                "core_stall.step_selftest_attribution",
            },
            "scheduled_merge_health": {"core_stall.health_path"},
            "_scheduled_merge_health": {
                "core_stall.probe_journal_durable",
                "core_stall.merge_health_revert_kwargs",
                "core_stall.should_raise_merge_health_review",
            },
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

    def test_slice_d_helpers_in_core_stall_are_pure_py39_and_backend_free(self) -> None:
        source = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_PATH), feature_version=(3, 9))
        funcs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        forbidden_names = {"os", "glob", "open", "subprocess", "journal", "sys", "time"}
        for name in SLICE_D_FUNCTIONS:
            with self.subTest(helper=name):
                self.assertIn(name, funcs)
                names_used = {n.id for n in ast.walk(funcs[name]) if isinstance(n, ast.Name)}
                self.assertTrue(
                    names_used.isdisjoint(forbidden_names),
                    f"{name} references forbidden name: {sorted(names_used & forbidden_names)}",
                )
        matches = [
            f"{lineno}: {m.group(0)}"
            for lineno, line in enumerate(source.splitlines(), 1)
            if (m := case_core_names_no_backend.BACKEND.search(line))
        ]
        self.assertEqual(matches, [], f"backend names in core_stall.py: {matches}")
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])


class TickHealthSliceDBehaviorProof(unittest.TestCase):
    def test_paths_and_journal_probe_builder(self) -> None:
        home = Path("/tmp/fake-home")
        self.assertEqual(core_stall.health_path(home, "holds"), home / ".coordinator/job-holds.json")
        self.assertEqual(core_stall.health_path(home, "tick_log"), home / "Library/Logs/coordinator/tick.log")
        self.assertEqual(core_stall.health_path(home, "receipt"), home / ".local/state/mac-ops/coordinator-installation.json")
        self.assertEqual(core_stall.health_path(home, "drift_marker"), home / "Library/Logs/coordinator/install-drift.first-seen")
        self.assertEqual(core_stall.health_path(home, "drift_cache"), home / "Library/Logs/coordinator/install-drift.status.json")
        self.assertEqual(core_stall.health_path(home, "merge_health"), home / ".local/state/mac-ops/merge-health.json")
        self.assertEqual(core_stall.health_path(home, "queue_dir"), home / "Code/coordinator/queue")
        with self.assertRaises(KeyError):
            core_stall.health_path(home, "unknown")

        probe = core_stall.build_journal_probe("owner/custom")
        ast.parse(probe, feature_version=(3, 9))
        self.assertIn("repo='owner/custom'", probe)
        self.assertIn("PASS journal-write", probe)
        self.assertIn("FAIL journal-write: ", probe)
        self.assertEqual(core_stall.JOURNAL_PROBE, core_stall.build_journal_probe(core_stall.HEAL_REPO))

    def test_stale_log_and_drift_planning_helpers(self) -> None:
        self.assertIsNone(core_stall.stale_log_probe_cmd(9999.0, "maintenance", 501))
        self.assertIsNone(core_stall.stale_log_probe_cmd(core_stall.STALE_LOG_WINDOW_S, None, 501))
        self.assertEqual(
            core_stall.stale_log_probe_cmd(core_stall.STALE_LOG_WINDOW_S + 1, None, 501),
            ["launchctl", "print", "gui/501/dev.coordinator.tick"],
        )
        self.assertEqual(
            core_stall.stale_log_probe_cmd(None, None, 502, job="dev.custom.job"),
            ["launchctl", "print", "gui/502/dev.custom.job"],
        )

        report, cmd = core_stall.drift_status_plan(None, "/usr/bin/python3", "/repo", 1000.0)
        self.assertEqual(report, {"checked": 0})
        self.assertEqual(cmd, ["/usr/bin/python3", "/repo/install_coordinator.py", "status", "--no-smoke"])

        for bad_cache in ("{broken", "[]", '{"in_sync": true}'):
            report, cmd = core_stall.drift_status_plan(bad_cache, "/usr/bin/python3", "/repo", 1000.0)
            self.assertEqual(report, {"checked": 0})
            self.assertIsNotNone(cmd)

        fresh_cache = json.dumps({"checked": 500.0, "in_sync": True, "config_key_drift": []})
        report, cmd = core_stall.drift_status_plan(fresh_cache, "/usr/bin/python3", "/repo", 1099.0)
        self.assertIsNone(cmd)
        self.assertTrue(core_stall.drift_report_in_sync(report))

        report, cmd = core_stall.drift_status_plan(fresh_cache, "/usr/bin/python3", "/repo", 1100.0)
        self.assertIsNotNone(cmd)
        self.assertFalse(core_stall.drift_report_in_sync({"in_sync": False, "config_key_drift": []}))
        self.assertFalse(core_stall.drift_report_in_sync({"in_sync": True, "config_key_drift": ["k"]}))

    def test_stop_rules_tail_refusal_and_alarm_helpers(self) -> None:
        self.assertEqual(core_stall.stop_rules_journal_moments(1000000.0, 7 * 86400), (1000000.0, 1000000.0 - 8 * 86400))
        lines = [
            '{"pr":null,"event":"noise"}\n',
            '{"pr":null,"data":{"via_tick":true}}\n',
            '{"pr":7,"event":"merge_held"}\n',
            "not-json\n",
        ]
        self.assertEqual(
            list(core_stall.parse_stop_rules_journal_lines(lines)),
            [{"pr": None, "data": {"via_tick": True}}, {"pr": 7, "event": "merge_held"}],
        )

        self.assertEqual(core_stall.tail_offset(100, 262144), 0)
        self.assertEqual(core_stall.tail_offset(300000, 262144), 37856)
        raw = b"first\nsecond\n\xffthird\ntrailing"
        self.assertEqual(core_stall.decode_tail_lines(raw, offset=0), ["first", "second", "\ufffdthird"])
        self.assertEqual(core_stall.decode_tail_lines(raw, offset=10), ["second", "\ufffdthird"])

        self.assertEqual(core_stall.refusal_alarm_modes({}, scheduled=False), (True, False))
        self.assertEqual(core_stall.refusal_alarm_modes({}, scheduled=True), (True, True))
        self.assertEqual(core_stall.refusal_alarm_modes({"COORD_REFUSAL_SPIKES": "off"}, scheduled=True), (False, True))
        self.assertEqual(core_stall.refusal_alarm_modes({"COORD_REFUSAL_SPIKES": "off", "COORD_LEARNER": "off"}, scheduled=True), (False, False))

        self.assertEqual(
            core_stall.refusal_log_sources("/tmp/h", {}),
            (("drive", Path("/tmp/h/.local/state/harness-loop/drive.log")), ("dispatch", Path("/tmp/h/Code/coordinator/queue/dispatch.log"))),
        )
        self.assertEqual(
            core_stall.refusal_log_sources("/tmp/h", {"COORDQ_DIR": "/var/q"}, drive_log=Path("d.log")),
            (("drive", Path("/tmp/h/d.log")), ("dispatch", Path("/var/q/dispatch.log"))),
        )
        self.assertEqual(
            core_stall.board_command("/py", "/app/bin/tick_health.py", ("remove", "card-1")),
            ["/py", "/app/bin/board.py", "remove", "card-1"],
        )
        self.assertEqual(core_stall.join_alarms(["", None, "a", "", "b", None]), "a\nb")
        self.assertEqual(core_stall.join_alarms(["", None]), "")

    def test_merge_health_and_selftest_replay_helpers(self) -> None:
        self.assertEqual(
            core_stall.unreadable_health_signals({"selftest": None, "load": True, "gate_runs": None}, reported=["selftest"]),
            ["gate_runs"],
        )
        self.assertEqual(core_stall.replay_revision_window(["c3", "c2", "c1"], "c2"), ["c3", "c2"])
        self.assertIsNone(core_stall.replay_revision_window(["c3", "c2"], "c1"))

        argv, step_env = core_stall.selftest_replay_step_spec(
            "/py", "/scratch/checkout", "abc123", "(version 1)", {"PATH": "/usr/bin"}, "/scratch/abc123",
            run_journal_probe=False,
        )
        self.assertEqual(argv, ["/usr/bin/sandbox-exec", "-p", "(version 1)", "/py", "/scratch/checkout/coordinator/overnight/overnight", "selftest"])
        self.assertEqual(step_env["HOME"], "/scratch/abc123")
        self.assertEqual(step_env["COORDINATOR_TEST_ISOLATION_DIR"], "/scratch/abc123/isolation")

        probe_argv, _ = core_stall.selftest_replay_step_spec(
            "/py", "/scratch/checkout", "abc123", "(version 1)", {}, "/scratch/abc123",
            run_journal_probe=True, journal_probe="PROBE_BODY",
        )
        self.assertEqual(probe_argv, ["/usr/bin/sandbox-exec", "-p", "(version 1)", "/py", "-B", "-c", "PROBE_BODY", "abc123"])

        self.assertIsNone(core_stall.selftest_replay_step_timeout(100.0, 100.0))
        self.assertIsNone(core_stall.selftest_replay_step_timeout(100.0, 105.0))
        self.assertEqual(core_stall.selftest_replay_step_timeout(140.0, 100.0), 40.0)
        self.assertEqual(core_stall.selftest_replay_step_timeout(300.0, 100.0), core_stall.SELFTEST_REPLAY_STEP_S)

        self.assertEqual(core_stall.step_selftest_attribution("pass", "r1", "r2"), (True, "r2"))
        self.assertEqual(core_stall.step_selftest_attribution("fail", "r1", "r2"), (False, "r1"))
        self.assertEqual(core_stall.step_selftest_attribution("invalid", "r1", "r2"), (True, None))

        self.assertFalse(core_stall.probe_journal_durable(None))
        self.assertFalse(core_stall.probe_journal_durable({}))
        self.assertFalse(core_stall.probe_journal_durable({"spooled": True}))
        self.assertTrue(core_stall.probe_journal_durable({"spooled": False, "ts": 1}))
        self.assertTrue(core_stall.probe_journal_durable({"ts": 1}))

        self.assertEqual(
            core_stall.merge_health_revert_kwargs({"observed_head": "h1"}),
            {"signal": "selftest", "before": True, "after": False, "observed_head": "h1"},
        )
        self.assertEqual(
            core_stall.merge_health_revert_kwargs({"signal": "journal_writes", "observed_head": "h2"}),
            {"signal": "journal_writes", "before": True, "after": False, "observed_head": "h2"},
        )

        self.assertTrue(core_stall.should_raise_merge_health_review({"healed": None, "alarm": None}, [{"signal": "load"}], "h1"))
        self.assertFalse(core_stall.should_raise_merge_health_review({"healed": "h1", "alarm": None}, [{"signal": "load"}], "h1"))
        self.assertFalse(core_stall.should_raise_merge_health_review({"healed": None, "alarm": True}, [{"signal": "load"}], "h1"))
        self.assertFalse(core_stall.should_raise_merge_health_review({"healed": None, "alarm": None}, [], "h1"))

    def test_tick_health_delegation_and_monkeypatch_seams(self) -> None:
        with patch.object(tick_health, "tick_hold_reason", return_value=None), \
             patch.object(tick_health.core_stall, "stale_log_probe_cmd", return_value=None) as probe_spy, \
             patch.object(tick_health.core_status, "format_stale_log_alarm", return_value="ok-stale"):
            self.assertEqual(tick_health.stale_log_alarm(), "ok-stale")
        probe_spy.assert_called_once()

        with tempfile.TemporaryDirectory() as home:
            home_path = Path(home)
            receipt = core_stall.health_path(home_path, "receipt")
            receipt.parent.mkdir(parents=True)
            receipt.write_text(json.dumps({"checkout": str(home_path)}))
            with patch.object(tick_health.Path, "home", return_value=home_path), \
                 patch.object(tick_health.core_stall, "drift_status_plan", return_value=({"checked": 1, "in_sync": True}, None)) as plan_spy, \
                 patch.object(tick_health.core_stall, "drift_report_in_sync", return_value=True) as sync_spy:
                self.assertEqual(tick_health.drift_alarm(), "")
            plan_spy.assert_called_once()
            sync_spy.assert_called_once()

        with tempfile.TemporaryDirectory() as scratch:
            jpath = Path(scratch) / "events.jsonl"
            jpath.write_text('{"pr":null}\n{"pr":3,"event":"merge_held"}\n')
            with patch.object(tick_health.journal, "journal_path", return_value=str(jpath)), \
                 patch.object(tick_health.core_stall, "parse_stop_rules_journal_lines", wraps=core_stall.parse_stop_rules_journal_lines) as parse_spy:
                self.assertEqual(list(tick_health.journal_rows(1000.0)), [{"pr": 3, "event": "merge_held"}])
            parse_spy.assert_called_once()

        with patch.object(tick_health, "stale_log_alarm", return_value="a1"), \
             patch.object(tick_health, "job_exit_alarms", return_value=""), \
             patch.object(tick_health, "drift_alarm", return_value="a2"), \
             patch.object(tick_health, "stop_rules_alarm", return_value=""), \
             patch.object(tick_health, "refusal_alarm", return_value=""), \
             patch.object(tick_health.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")), \
             patch.object(tick_health.core_stall, "join_alarms", wraps=core_stall.join_alarms) as join_spy:
            self.assertEqual(tick_health.tick_alarm(), "a1\na2")
        join_spy.assert_called_once()

        with patch.object(tick_health, "learner_notice", return_value=""), \
             patch.object(tick_health.core_stall, "board_command", return_value=["/bin/false"]) as cmd_spy, \
             patch.object(tick_health.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            self.assertEqual(tick_health.learner_notification([]), core_stall.LEARNER_NOTIFY_ALARM)
        cmd_spy.assert_called_once()

        with patch.object(tick_health.core_stall, "refusal_alarm_modes", return_value=(False, False)) as modes_spy:
            self.assertEqual(tick_health.refusal_alarm(now=1000.0, scheduled=False), "")
        modes_spy.assert_called_once()

        with patch.object(tick_health, "merge_health_signals", return_value={"load": None}), \
             patch.object(tick_health.core_stall, "unreadable_health_signals", return_value=[]) as unread_spy, \
             patch.object(tick_health.time, "time", return_value=12.0):
            receipt = tick_health.merge_health_tick([], head="a" * 40, selftest="PASS", journal_write=True, pending={}, load=None)
        unread_spy.assert_called_once()
        self.assertEqual(receipt["ts"], 12.0)

        with tempfile.TemporaryDirectory() as checkout:
            with patch.object(tick_health.subprocess, "check_output", return_value="b" * 40 + "\n"), \
                 patch.object(tick_health.core_stall, "replay_revision_window", return_value=None) as win_spy:
                self.assertIsNone(tick_health.attribute_selftest_failure(checkout, "a" * 40, "b" * 40, "FAIL board: x"))
            win_spy.assert_called_once()


class TickHealthSliceDImportAndDesignMatrixProof(unittest.TestCase):
    def test_design_matrix_clean_downward_edge_and_part_map(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/tick_health.py")), 5)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_stall.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/tick_health.py"), Path("coordinator/bin/core_stall.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/tick_health.py -> coordinator/bin/core_stall.py", findings)
        self.assertEqual(part_map_check.main([]), 0)

    def test_package_script_and_source_file_loader_import_modes(self) -> None:
        constants_expr = repr(DELEGATED_CONSTANTS)
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        for label, probe, extra_env in (
            (
                "ok-pkg",
                "from coordinator.bin import core_stall, tick_health; "
                "assert tick_health.core_stall is core_stall; "
                f"assert all(getattr(tick_health, n) == getattr(core_stall, n) for n in {constants_expr}); "
                "print('ok-pkg')",
                {},
            ),
            (
                "ok-script",
                "import core_stall, tick_health; "
                "assert tick_health.core_stall is core_stall; "
                f"assert all(getattr(tick_health, n) == getattr(core_stall, n) for n in {constants_expr}); "
                "print('ok-script')",
                {"PYTHONPATH": str(BIN_DIR)},
            ),
            (
                "ok-loader",
                "import importlib.util, sys; "
                "from importlib.machinery import SourceFileLoader; "
                f"assert {str(BIN_DIR)!r} not in sys.path; "
                f"loader = SourceFileLoader('tick_health_direct_d', {str(TICK_HEALTH_PATH)!r}); "
                "spec = importlib.util.spec_from_loader(loader.name, loader); "
                "mod = importlib.util.module_from_spec(spec); "
                "loader.exec_module(mod); "
                "import core_stall; "
                "assert mod.core_stall is core_stall; "
                f"assert all(getattr(mod, n) == getattr(core_stall, n) for n in {constants_expr}); "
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
