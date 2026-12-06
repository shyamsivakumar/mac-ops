"""Proof tests for Stage 2 W6-5: tick_health Slice C consolidation into Tier-0 core_stall."""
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

from coordinator.bin import core_stall, tick_health
from scripts import design_matrix, part_map_check
from tests import case_core_names_no_backend

BIN_DIR = ROOT / "coordinator" / "bin"
CORE_PATH = BIN_DIR / "core_stall.py"
TICK_HEALTH_PATH = BIN_DIR / "tick_health.py"

DELEGATED_CONSTANTS = (
    "READ_LIMIT",
    "READ_TIMEOUT",
    "READ_DEADLINE",
)
SLICE_C_CONSTANTS = DELEGATED_CONSTANTS + (
    "STALE_LOG_WINDOW_S",
    "DRIFT_CACHE_TTL_S",
    "MERGE_HEALTH_WINDOW_S",
    "MERGE_HEALTH_LOOKBACK_S",
    "MERGE_HEALTH_SAMPLES",
    "SELFTEST_REPLAY_BUDGET_S",
    "SELFTEST_REPLAY_STEP_S",
)
SLICE_C_FUNCTIONS = (
    "extract_hold_reason",
    "build_drift_report",
    "pr_read_timeout",
    "learner_tick_recorded",
    "top_unchecked_lever",
    "should_notify_learner",
    "learner_board_args",
    "parse_selftest_failure",
    "selftest_replay_sandbox",
    "classify_selftest_replay",
    "heal_merges_enabled",
    "validate_install_receipt",
    "prepare_merge_health",
    "advance_merge_health",
    "merge_health_attribution_args",
    "merge_health_card_id",
    "merge_health_review_card",
    "apply_merge_health_repair",
)


class TickHealthSliceCAstAndIdentityProof(unittest.TestCase):
    def test_constants_and_helpers_delegate_to_core_stall(self) -> None:
        self.assertIs(getattr(tick_health, "core_stall", None), core_stall)
        for name in DELEGATED_CONSTANTS:
            with self.subTest(constant=name):
                self.assertEqual(getattr(tick_health, name), getattr(core_stall, name))
        for name in SLICE_C_CONSTANTS:
            with self.subTest(core_constant=name):
                self.assertTrue(hasattr(core_stall, name))
        for name in SLICE_C_FUNCTIONS:
            with self.subTest(helper=name):
                self.assertTrue(callable(getattr(core_stall, name, None)))

    def test_tick_health_wires_slice_c_helpers_with_no_duplicate_defs(self) -> None:
        source = TICK_HEALTH_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(TICK_HEALTH_PATH), feature_version=(3, 9))
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            set(top_funcs).isdisjoint(SLICE_C_FUNCTIONS),
            f"duplicated local defs in tick_health.py: {sorted(set(top_funcs) & set(SLICE_C_FUNCTIONS))}",
        )
        expected_calls = {
            "tick_hold_reason": {"core_stall.extract_hold_reason"},
            "drift_alarm": {"core_stall.build_drift_report"},
            "pr_state_reader": {"core_stall.pr_read_timeout"},
            "learner_record": {"core_stall.learner_tick_recorded"},
            "learner_notification": {"core_stall.top_unchecked_lever", "core_stall.learner_board_args"},
            "refusal_alarm": {"core_stall.should_notify_learner"},
            "attribute_selftest_failure": {
                "core_stall.parse_selftest_failure",
                "core_stall.selftest_replay_sandbox",
                "core_stall.classify_selftest_replay",
            },
            "scheduled_merge_health": {"core_stall.heal_merges_enabled"},
            "_scheduled_merge_health": {
                "core_stall.validate_install_receipt",
                "core_stall.prepare_merge_health",
                "core_stall.advance_merge_health",
                "core_stall.merge_health_attribution_args",
                "core_stall.apply_merge_health_repair",
                "core_stall.merge_health_review_card",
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

    def test_slice_c_helpers_in_core_stall_are_pure_py39_and_backend_free(self) -> None:
        source = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_PATH), feature_version=(3, 9))
        funcs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        forbidden_names = {"os", "glob", "open", "subprocess", "journal", "sys", "time"}
        for name in SLICE_C_FUNCTIONS:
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


class TickHealthSliceCBehaviorProof(unittest.TestCase):
    def test_hold_drift_and_pr_read_timeout(self) -> None:
        self.assertEqual(
            core_stall.extract_hold_reason({"dev.coordinator.tick": {"reason": "line1\nline2"}}, "dev.coordinator.tick"),
            "line1 line2",
        )
        for bad in (None, [], {}, {"dev.coordinator.tick": "bad"}, {"dev.coordinator.tick": {"reason": 7}}):
            self.assertIsNone(core_stall.extract_hold_reason(bad, "dev.coordinator.tick"))

        report = core_stall.build_drift_report(
            {"in_sync": False, "differs": ["a.py"], "config_key_drift": ["k"], "unsourced_code": [], "extra": 1},
            1234.5,
        )
        self.assertEqual(
            report,
            {"checked": 1234.5, "in_sync": False, "differs": ["a.py"], "config_key_drift": ["k"], "unsourced_code": []},
        )

        self.assertEqual(core_stall.pr_read_timeout(0, 0.0), 10)
        self.assertEqual(core_stall.pr_read_timeout(5, 25.0), 5.0)
        self.assertEqual(core_stall.pr_read_timeout(5, 29.8), 1)
        self.assertIsNone(core_stall.pr_read_timeout(10, 1.0))
        self.assertIsNone(core_stall.pr_read_timeout(0, 30.0))

    def test_learner_helpers(self) -> None:
        rows = [
            {"event": "other", "data": {"boundary": 1800}},
            {"event": "learner_tick", "data": "bad"},
            {"event": "learner_tick", "data": {"boundary": 1800, "findings": [{"query": "top_lever", "checked": None, "lever": "x"}]}},
        ]
        self.assertTrue(core_stall.learner_tick_recorded(rows, 1800))
        self.assertFalse(core_stall.learner_tick_recorded(rows, 3600))

        checked = [{"query": "top_lever", "checked": "2026-12-01"}]
        unchecked = [{"query": "other", "checked": None}, {"query": "top_lever", "checked": None, "lever": "split"}]
        self.assertIsNone(core_stall.top_unchecked_lever(checked))
        self.assertEqual(core_stall.top_unchecked_lever(unchecked), {"query": "top_lever", "checked": None, "lever": "split"})

        self.assertTrue(core_stall.should_notify_learner([], rows))
        self.assertFalse(core_stall.should_notify_learner(checked, [{"event": "learner_tick", "data": {"findings": checked}}]))
        self.assertTrue(core_stall.should_notify_learner(unchecked, []))

        self.assertEqual(core_stall.learner_board_args(""), ("remove", "learner-fast-speed"))
        action, payload = core_stall.learner_board_args("try split")
        self.assertEqual(action, "raise")
        self.assertEqual(
            json.loads(payload),
            {"id": "learner-fast-speed", "owner": "shyam", "group": "Coordinator", "kind": "info", "title": "try split"},
        )

    def test_selftest_replay_helpers(self) -> None:
        base, head = "a" * 40, "b" * 40
        self.assertEqual(core_stall.parse_selftest_failure(base, head, "FAIL board-1: broken"), "board-1")
        for b, h, f in (
            (base, base, "FAIL board: x"),
            ("short", head, "FAIL board: x"),
            (base.upper(), head, "FAIL board: x"),
            (base, head, "PASS board"),
            (base, head, "FAIL board: line1\nline2"),
            (base, head, None),
        ):
            self.assertIsNone(core_stall.parse_selftest_failure(b, h, f))

        env, profile = core_stall.selftest_replay_sandbox("/Users/test", "/tmp/scratch", "/tmp/scratch/checkout")
        self.assertEqual(env["HOME"], "/tmp/scratch")
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")
        self.assertIn("(deny network*)", profile)
        self.assertIn('"/Users/test"', profile)
        self.assertIn('(deny file-write* (subpath "/tmp/scratch/checkout"))', profile)

        self.assertEqual(core_stall.classify_selftest_replay("PASS board\n", 0, "board", "FAIL board: err"), "pass")
        self.assertEqual(core_stall.classify_selftest_replay("FAIL board: err\n", 1, "board", "FAIL board: err"), "fail")
        for out, rc in (
            ("FAIL board: other\n", 1),
            ("FAIL board: err\n", 0),
            ("PASS board\nFAIL board: err\n", 1),
            ("PASS board\n", 2),
            ("unrelated\n", 0),
        ):
            self.assertEqual(core_stall.classify_selftest_replay(out, rc, "board", "FAIL board: err"), "invalid")

    def test_merge_health_state_machine_helpers(self) -> None:
        base, head = "a" * 40, "b" * 40
        self.assertTrue(core_stall.heal_merges_enabled({}, "o/r"))
        self.assertFalse(core_stall.heal_merges_enabled({"repos": {"o/r": {"healMerges": False}}}, "o/r"))
        with self.assertRaises(ValueError):
            core_stall.heal_merges_enabled({"repos": {"o/r": {"healMerges": "yes"}}}, "o/r")

        self.assertEqual(
            core_stall.validate_install_receipt({"source_sha": head, "checkout": "/repo", "installed_at": 100}, 200.0),
            (head, "/repo", 100.0),
        )
        for bad_receipt in (
            None,
            {"source_sha": "short", "checkout": "/repo", "installed_at": 100},
            {"source_sha": head, "checkout": "relative", "installed_at": 100},
            {"source_sha": head, "checkout": "/repo", "installed_at": True},
            {"source_sha": head, "checkout": "/repo", "installed_at": 0},
            {"source_sha": head, "checkout": "/repo", "installed_at": 201},
        ):
            with self.assertRaises(ValueError):
                core_stall.validate_install_receipt(bad_receipt, 200.0)

        self.assertIsNone(core_stall.prepare_merge_health({"last": {"ts": 500, "head": head}}, head, 100, 500))
        ctx = core_stall.prepare_merge_health(
            {
                "last": {"ts": 100, "head": base, "data": {"selftest": False}},
                "green": base,
                "samples": [{"ts": 90}],
                "reported": ["load"],
            },
            head,
            150,
            200,
        )
        assert ctx is not None
        self.assertFalse(ctx["same_head"])
        self.assertTrue(ctx["need_selftest"])
        self.assertEqual(ctx["samples"], [])
        self.assertEqual(ctx["cutoff"], 150)

        sample = {"ts": 200, "head": head, "data": {"selftest": False}}
        step = core_stall.advance_merge_health(ctx, sample, head=head, selftest="FAIL", failure="FAIL board: boom")
        self.assertIsNotNone(step["watch"])
        before, window = step["watch"]
        self.assertTrue(before["data"]["selftest"])
        self.assertEqual(window, {"sha": head, "parent": base, "ts": 200})
        self.assertEqual(step["updated"]["green"], base)
        self.assertEqual(step["updated"]["window_green"], base)

        self.assertEqual(
            core_stall.merge_health_attribution_args(
                {"signal": "selftest"}, baseline_head=base, window_green=base, failure="FAIL board: boom", probe={"ok": 1},
            ),
            (base, "FAIL board: boom", False),
        )
        self.assertEqual(
            core_stall.merge_health_attribution_args(
                {"signal": "journal_writes"}, baseline_head=base, window_green=base, failure=None, probe=None,
            ),
            (base, "FAIL journal-write: missing receipt", True),
        )
        self.assertEqual(
            core_stall.merge_health_attribution_args(
                {"signal": "journal_writes"}, baseline_head=base, window_green=base, failure=None, probe={"spooled": True},
            ),
            (base, "FAIL journal-write: spooled receipt", True),
        )
        self.assertIsNone(
            core_stall.merge_health_attribution_args(
                {"signal": "load"}, baseline_head=base, window_green=base, failure=None, probe=None,
            )
        )

        ident, signals, card = core_stall.merge_health_review_card(head, [{"signal": "load"}, {"signal": "gate_runs"}])
        self.assertEqual(ident, f"merge-health-{head[:12]}-MO-1741")
        self.assertEqual(signals, "load, gate_runs")
        self.assertEqual(card["id"], ident)
        self.assertEqual(card["why"], "load, gate_runs")

        updated_ok: dict[str, object] = {"repair": {"merge": base, "observed_head": head, "signal": "selftest"}, "healed": None}
        remove_id, regs = core_stall.apply_merge_health_repair(
            updated_ok, {"merge": base, "observed_head": head, "signal": "selftest"},
            head=head, reconciling=True, reverted=True, regressions=[],
        )
        self.assertEqual(remove_id, ident)
        self.assertIsNone(updated_ok["repair"])
        self.assertEqual(updated_ok["healed"], head)
        self.assertEqual(regs, [])

        updated_fail: dict[str, object] = {"repair": {"merge": base, "observed_head": head, "signal": "selftest"}, "healed": None}
        remove_id, regs = core_stall.apply_merge_health_repair(
            updated_fail, {"merge": base, "observed_head": head, "signal": "selftest"},
            head=head, reconciling=True, reverted=False, regressions=[],
        )
        self.assertIsNone(remove_id)
        self.assertIsNone(updated_fail["repair"])
        self.assertEqual(regs, [{"signal": "selftest"}])

    def test_monkeypatch_seams_in_tick_health(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            holds_path = Path(home) / ".coordinator/job-holds.json"
            holds_path.parent.mkdir(parents=True)
            holds_path.write_text(json.dumps({tick_health.TICK_JOB: {"reason": "paused"}}))
            with patch.object(tick_health.Path, "home", return_value=Path(home)), \
                 patch.object(tick_health.core_stall, "extract_hold_reason", return_value="patched-hold") as hold_spy:
                self.assertEqual(tick_health.tick_hold_reason(), "patched-hold")
            hold_spy.assert_called_once()

        with patch.object(tick_health.core_stall, "parse_selftest_failure", return_value=None) as parse_spy:
            self.assertIsNone(tick_health.attribute_selftest_failure("/tmp", "a" * 40, "b" * 40, "FAIL board: x"))
        parse_spy.assert_called_once()

        with patch.dict(os.environ, {"XPC_SERVICE_NAME": tick_health.TICK_JOB}), \
             patch.object(tick_health.tickets_config, "load", return_value={}), \
             patch.object(tick_health.core_stall, "heal_merges_enabled", return_value=False) as heal_spy:
            tick_health.scheduled_merge_health(lambda *a: [], lambda *a, **kw: False, lambda *a: "")
        heal_spy.assert_called_once()

        with patch.object(tick_health, "learner_notice", return_value="patched notice"), \
             patch.object(tick_health.core_stall, "learner_board_args", return_value=("remove", "c1")) as board_spy, \
             patch.object(tick_health.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run_spy:
            self.assertEqual(tick_health.learner_notification([]), "")
        board_spy.assert_called_once_with("patched notice")
        self.assertEqual(run_spy.call_args.args[0][-2:], ["remove", "c1"])


class TickHealthSliceCImportAndDesignMatrixProof(unittest.TestCase):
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
                f"loader = SourceFileLoader('tick_health_direct_c', {str(TICK_HEALTH_PATH)!r}); "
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
