"""Proof tests for Stage 2 W8-2 (MO-2067): scorecard Slice B consolidation into Tier-0 core_status."""
from __future__ import annotations

import argparse
import ast
from contextlib import redirect_stdout
import importlib.util
from importlib.machinery import SourceFileLoader
import inspect
import io
import json
import math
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


def load_scorecard(module_name: str = "scorecard_slice_b_under_test"):
    loader = SourceFileLoader(module_name, str(SCORECARD_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


scorecard = load_scorecard()

REEXPORTED_CONSTANTS = (
    "INTERIM_P",
    "FINAL_P",
    "SLOWER_LIMIT",
    "BOOTSTRAP_DRAWS",
    "NAME_FIELD",
    "DEFAULT_TARGET",
    "SETTLE_DAYS",
)

REEXPORTED_PRIVATE_HELPERS = (
    "_num",
    "_eligible_build_ids",
    "_mean_or_none",
)

THIN_DELEGATED_WRAPPERS = (
    "experiment_side",
    "arm_outcomes",
    "cohort",
    "pass_rate",
    "bootstrap_p",
    "decide",
    "median_wait",
    "dominates",
    "quota_report",
)

EXTRACTED_CORE_HELPERS = (
    "format_pareto_report",
    "evaluate_look",
    "propose_models_reorder",
    "format_quota_report",
)

ALL_SLICE_B_FUNCTIONS = (
    *REEXPORTED_PRIVATE_HELPERS,
    *THIN_DELEGATED_WRAPPERS,
    *EXTRACTED_CORE_HELPERS,
)


class ScorecardSliceBDelegationAndPurityProof(unittest.TestCase):
    def test_reexports_thin_wrappers_and_no_duplicated_bodies(self) -> None:
        self.assertIs(getattr(scorecard, "core_status", None), core_status)
        for name in (*REEXPORTED_CONSTANTS, *REEXPORTED_PRIVATE_HELPERS):
            with self.subTest(reexport=name):
                self.assertIs(getattr(scorecard, name), getattr(core_status, name))
        for name in ALL_SLICE_B_FUNCTIONS:
            with self.subTest(core_callable=name):
                self.assertTrue(callable(getattr(core_status, name, None)))

        source = SCORECARD_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(SCORECARD_PATH), feature_version=(3, 9))
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            set(top_funcs).isdisjoint(REEXPORTED_PRIVATE_HELPERS),
            f"private helpers must not remain duplicated in scorecard: {sorted(set(top_funcs) & set(REEXPORTED_PRIVATE_HELPERS))}",
        )
        self.assertTrue(
            set(top_funcs).isdisjoint(EXTRACTED_CORE_HELPERS),
            f"extracted helpers must not remain duplicated in scorecard: {sorted(set(top_funcs) & set(EXTRACTED_CORE_HELPERS))}",
        )

        # Every thin wrapper must be a single `return core_status.<name>(...)` statement.
        for name in THIN_DELEGATED_WRAPPERS:
            with self.subTest(wrapper=name):
                fn_node = top_funcs[name]
                self.assertEqual(len(fn_node.body), 1, f"{name} must stay a 1-statement delegation wrapper")
                stmt = fn_node.body[0]
                self.assertIsInstance(stmt, ast.Return)
                assert isinstance(stmt, ast.Return)
                self.assertIsInstance(stmt.value, ast.Call)
                assert isinstance(stmt.value, ast.Call)
                self.assertIsInstance(stmt.value.func, ast.Attribute)
                assert isinstance(stmt.value.func, ast.Attribute)
                self.assertIsInstance(stmt.value.func.value, ast.Name)
                assert isinstance(stmt.value.func.value, ast.Name)
                self.assertEqual(stmt.value.func.value.id, "core_status")
                self.assertEqual(stmt.value.func.attr, name)

        expected_delegations = {
            "cmd_pareto": {"core_status.format_pareto_report"},
            "look": {"core_status.evaluate_look"},
            "cmd_quota": {"core_status.propose_models_reorder", "core_status.format_quota_report"},
        }
        for caller, expected in expected_delegations.items():
            called: set[str] = set()
            for node in ast.walk(top_funcs[caller]):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    called.add(f"{node.func.value.id}.{node.func.attr}")
            for callee in expected:
                with self.subTest(caller=caller, callee=callee):
                    self.assertIn(callee, called)

        # Signatures preserved on scorecard wrappers.
        self.assertEqual(list(inspect.signature(scorecard.arm_outcomes).parameters), ["rows", "name", "side"])
        self.assertEqual(list(inspect.signature(scorecard.bootstrap_p).parameters), ["control", "treatment", "seed"])
        self.assertEqual(inspect.signature(scorecard.bootstrap_p).parameters["seed"].default, 7)
        self.assertEqual(list(inspect.signature(scorecard.quota_report).parameters), ["runs", "models_cfg", "noise", "min_wins"])
        self.assertEqual(inspect.signature(scorecard.quota_report).parameters["noise"].default, 0.10)
        self.assertEqual(inspect.signature(scorecard.quota_report).parameters["min_wins"].default, 2)

    def test_core_status_slice_b_is_pure_py39_backend_and_writer_free(self) -> None:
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
        for name in ALL_SLICE_B_FUNCTIONS:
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


class ScorecardSliceBFunctionalProof(unittest.TestCase):
    def test_cohort_analysis_bootstrap_decide_pareto_and_evaluate_look(self) -> None:
        base = 1_760_000_000.0
        rows = [
            {"event": "assigned", "repo": "o/r", "ticket": 1, "ts": base, "arm": "control", "data": {"experiment": "exp1", "cluster": "c1"}},
            {"event": "assigned", "repo": "o/r", "ticket": 2, "ts": base + 10, "data": {"experiment": "exp1", "arm": "treatment", "cluster": "c2"}},
            {"event": "assigned", "repo": "o/r", "ticket": 3, "ts": base + 20, "data": {"gate_experiment": "gexp", "gate_arm": "control"}},
            {"event": "gate_verdict", "repo": "o/r", "ticket": 1, "ts": base + 50, "data": {"verdict": "FAIL"}},
            {"event": "gate_verdict", "repo": "o/r", "ticket": 2, "ts": base + 60, "data": {"verdict": "PASS"}},
            {"event": "merged", "repo": "o/r", "ticket": 1, "pr": 101, "ts": base + 1000},
            {"event": "merged", "repo": "o/r", "ticket": 2, "pr": 102, "ts": base + 1100},
        ]
        self.assertEqual(core_status.experiment_side(rows, "exp1"), "builder")
        self.assertEqual(core_status.experiment_side(rows, "gexp"), "gate")
        self.assertEqual(core_status.experiment_side(rows, "missing"), "builder")

        outcomes = core_status.arm_outcomes(rows, "exp1", "builder")
        self.assertEqual(
            outcomes,
            [
                (base, "control", "c1", False, 1000.0, ("o/r", 1)),
                (base + 10, "treatment", "c2", True, 1090.0, ("o/r", 2)),
            ],
        )
        gate_outcomes = core_status.arm_outcomes(rows, "gexp", "gate")
        self.assertEqual(gate_outcomes, [(base + 20, "control", "o/r#3", False, None, ("o/r", 3))])

        arms = core_status.cohort(outcomes, 2)
        self.assertEqual(arms, {"control": {"c1": [(False, 1000.0)]}, "treatment": {"c2": [(True, 1090.0)]}})
        self.assertEqual(core_status.pass_rate(arms["control"].values()), 0.0)
        self.assertEqual(core_status.pass_rate(arms["treatment"].values()), 1.0)
        self.assertEqual(core_status.median_wait(arms["control"].values()), 1000.0)
        self.assertIsNone(core_status.median_wait([[(True, None)]]))

        # Strong separation yields tiny p; identical clusters yield p == 1.0.
        ctrl_big = [[(False, 10.0)] for _ in range(12)]
        trt_big = [[(True, 10.0)] for _ in range(12)]
        p_sep = core_status.bootstrap_p(ctrl_big, trt_big, seed=7)
        self.assertEqual(p_sep, core_status.bootstrap_p(ctrl_big, trt_big, seed=7))
        self.assertLess(p_sep, 0.001)
        self.assertEqual(core_status.bootstrap_p(ctrl_big, ctrl_big, seed=7), 1.0)

        self.assertEqual(core_status.decide(0.001, -0.2, True, False), "control wins")
        self.assertEqual(core_status.decide(0.001, 0.2, True, False), "treatment wins")
        self.assertEqual(core_status.decide(0.001, 0.2, False, False), "continue")
        self.assertEqual(core_status.decide(0.001, 0.2, None, True), "no difference")
        self.assertEqual(core_status.decide(0.02, 0.2, True, False), "continue")
        self.assertEqual(core_status.decide(0.02, 0.2, True, True), "treatment wins")
        self.assertEqual(core_status.decide(0.001, 0.0, True, True), "no difference")

        # Pareto dominance and formatting.
        best = {"tickets": 5, "quality": 0.9, "cost": 1000.0, "latency": 3600.0}
        worse = {"tickets": 5, "quality": 0.8, "cost": 1200.0, "latency": 7200.0}
        partial = {"tickets": 5, "quality": 0.95, "cost": None, "latency": None}
        self.assertTrue(core_status.dominates(best, worse))
        self.assertFalse(core_status.dominates(best, best))
        self.assertFalse(core_status.dominates(best, partial))

        pareto_lines = core_status.format_pareto_report({"control": worse, "treatment": best})
        self.assertIn("dominated by treatment", pareto_lines[1])
        self.assertIn("on the front", pareto_lines[2])
        partial_lines = core_status.format_pareto_report({"control": partial})
        self.assertIn("not comparable (cost, latency unknown)", partial_lines[1])

        # evaluate_look: unsettled vs settled vs slower vs missing merges.
        early_lines, early_dec = core_status.evaluate_look(rows, outcomes, "exp1", "builder", "interim", 2, now=base + 100)
        self.assertEqual(len(early_lines), 1)
        self.assertTrue(early_dec.startswith("continue (interim cohort settles at "))

        settled_now = base + 10 + core_status.SETTLE_DAYS * 86400 + 1
        settled_lines, settled_dec = core_status.evaluate_look(rows, outcomes, "exp1", "builder", "final", 2, now=settled_now)
        self.assertEqual(settled_dec, "treatment wins")
        self.assertTrue(any("non-inferior" in ln for ln in settled_lines))

        slower_rows = [dict(r, ts=base + 5000) if r.get("event") == "merged" and r.get("ticket") == 2 else r for r in rows]
        slower_lines, slower_dec = core_status.evaluate_look(slower_rows, outcomes, "exp1", "builder", "final", 2, now=settled_now)
        self.assertEqual(slower_dec, "no difference")
        self.assertTrue(any("more than 15% slower" in ln for ln in slower_lines))

        no_merge_rows = [r for r in rows if r["event"] != "merged"]
        no_merge_lines, _ = core_status.evaluate_look(no_merge_rows, outcomes, "exp1", "builder", "final", 2, now=settled_now)
        self.assertTrue(any("time to merge: not enough merges" in ln for ln in no_merge_lines))

        one_arm_lines, one_arm_dec = core_status.evaluate_look(
            [r for r in rows if r.get("ticket") == 1], outcomes, "exp1", "builder", "interim", 2, now=settled_now
        )
        self.assertEqual(len(one_arm_lines), 1)
        self.assertEqual(one_arm_dec, "continue")

    def test_quota_helpers_report_reorder_and_formatting(self) -> None:
        self.assertEqual(core_status._num(3), 3.0)
        self.assertIsNone(core_status._num(True))
        self.assertIsNone(core_status._num(math.inf))
        self.assertIsNone(core_status._num("3"))
        self.assertEqual(core_status._mean_or_none([1.0, 3.0]), 2.0)
        self.assertIsNone(core_status._mean_or_none([]))
        self.assertIsNone(core_status._mean_or_none([1.0, None]))

        models_cfg = {
            "build": [
                {"id": "m-base", "leads": ["standard"]},
                {"id": "m-fast"},
                {"id": "m-special", "only": ["hard"]},
            ]
        }
        self.assertEqual(core_status._eligible_build_ids(models_cfg["build"], "standard"), ["m-base", "m-fast"])
        self.assertEqual(core_status._eligible_build_ids(models_cfg["build"], "hard"), ["m-base", "m-fast", "m-special"])

        with self.assertRaises(ValueError):
            core_status.quota_report([], models_cfg, min_wins=1)

        run1 = {
            "id": "r1",
            "results": [
                {"card_type": "standard", "model": "m-base", "pass_rate": 0.80, "cost_per_correct": 1.0, "quota_used": 1.0},
                {"card_type": "standard", "model": "m-fast", "pass_rate": 0.82, "cost_per_correct": 0.5, "quota_used": 0.5},
                {"card_type": "standard", "model": "m-special", "pass_rate": 0.99, "cost_per_correct": 0.1, "quota_used": 0.1},
            ],
        }
        # Exact duplicate of run1 with reversed results order must deduplicate.
        run1_dup = {"id": "r1", "results": list(reversed(run1["results"]))}
        run2 = {
            "id": "r2",
            "results": [
                {"card_type": "standard", "model": "m-base", "pass_rate": 0.78, "cost_per_correct": 1.1, "quota_used": 1.0},
                {"card_type": "standard", "model": "m-fast", "pass_rate": 0.80, "cost_per_correct": 0.4, "quota_used": 0.5},
                {"card_type": "hard", "model": "m-base", "pass_rate": None, "cost_per_correct": None, "quota_used": 0},
            ],
        }
        res = core_status.quota_report([run1, run1_dup, run2], models_cfg, noise=0.10, min_wins=2)
        self.assertEqual(res["distinct_runs"], 2)
        self.assertEqual(len(res["proposals"]), 1)
        self.assertEqual(res["proposals"][0]["proposed_leader"], "m-fast")
        self.assertEqual(res["proposals"][0]["current_leader"], "m-base")
        by_key = {(r["card_type"], r["model"]): r for r in res["rows"]}
        self.assertEqual(by_key[("standard", "m-fast")]["status"], "PROPOSE_REORDER")
        self.assertEqual(by_key[("standard", "m-base")]["status"], "LEADER")
        self.assertEqual(by_key[("standard", "m-special")]["clear_wins"], 0)

        reordered = core_status.propose_models_reorder(models_cfg, res["proposals"])
        self.assertEqual(models_cfg["build"][0].get("leads"), ["standard"])  # original untouched
        self.assertNotIn("leads", reordered["build"][0])
        self.assertEqual(reordered["build"][1]["leads"], ["standard"])
        self.assertTrue(reordered["_proposed_for_shyam_review"])

        rendered = core_status.format_quota_report(res)
        self.assertIn("UNVERIFIED", rendered)
        self.assertIn("decision: PROPOSE_REORDER standard: m-base -> m-fast (2/2 clear wins)", rendered)

        hold_res = core_status.quota_report([run1], models_cfg, noise=0.10, min_wins=2)
        self.assertEqual(hold_res["proposals"], [])
        self.assertIn("decision: HOLD_ORDER (no challenger beat leader on >= 2 runs)", core_status.format_quota_report(hold_res))


class ScorecardSliceBMonkeypatchAndParityProof(unittest.TestCase):
    def test_monkeypatch_seams_preserved_across_scorecard_orchestrators(self) -> None:
        # arm_outcomes respects scorecard.first_gate_verdicts seam.
        with patch.object(scorecard, "first_gate_verdicts", return_value=({("o/r", 1): 10.0}, {("o/r", 1): "PASS"})) as fgv_spy:
            out = scorecard.arm_outcomes(
                [{"event": "assigned", "repo": "o/r", "ticket": 1, "ts": 10.0, "arm": "control", "data": {"experiment": "e1"}}],
                "e1",
                "builder",
            )
        fgv_spy.assert_called_once()
        self.assertEqual(out, [(10.0, "control", "o/r#1", True, None, ("o/r", 1))])

        # look respects cohort/arm_outcomes/pass_rate/bootstrap_p/median_wait/decide seams on scorecard.
        tickets = [(100.0, "control", "c1", False, 10.0, ("o/r", 1)), (110.0, "treatment", "c2", True, 11.0, ("o/r", 2))]
        buf = io.StringIO()
        with patch.object(scorecard, "arm_outcomes", return_value=tickets) as ao_spy, \
             patch.object(scorecard, "cohort", return_value={"control": {"c1": [(False, 10.0)]}, "treatment": {"c2": [(True, 11.0)]}}) as coh_spy, \
             patch.object(scorecard, "pass_rate", side_effect=[1.0, 0.0, 0.0, 1.0]) as pr_spy, \
             patch.object(scorecard, "bootstrap_p", return_value=0.001) as bp_spy, \
             patch.object(scorecard, "median_wait", side_effect=[11.0, 10.0]) as mw_spy, \
             patch.object(scorecard, "decide", return_value="patched-decision") as dec_spy, \
             redirect_stdout(buf):
            decision = scorecard.look([], tickets, argparse.Namespace(experiment="e1"), "builder", "final", 2, now=999_999_999.0, cutoff=200.0)
        self.assertEqual(decision, "patched-decision")
        ao_spy.assert_called_once()
        coh_spy.assert_called_once()
        self.assertEqual(pr_spy.call_count, 4)
        bp_spy.assert_called_once()
        self.assertEqual(mw_spy.call_count, 2)
        dec_spy.assert_called_once()

        # cmd_pareto respects scorecard.dominates seam.
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            (jdir / "events-2026-11.jsonl").write_text(
                "\n".join([
                    json.dumps({"ts": 100, "event": "assigned", "repo": "o/r", "ticket": 1, "arm": "control", "data": {"experiment": "e1"}}),
                    json.dumps({"ts": 110, "event": "assigned", "repo": "o/r", "ticket": 2, "arm": "treatment", "data": {"experiment": "e1"}}),
                ]) + "\n",
                encoding="utf-8",
            )
            pbuf = io.StringIO()
            with patch.object(scorecard, "load_cost_sources", return_value=None), \
                 patch.object(scorecard, "dominates", return_value=False) as dom_spy, \
                 redirect_stdout(pbuf):
                scorecard.cmd_pareto(argparse.Namespace(experiment="e1", journal_dir=str(jdir)))
            self.assertEqual(dom_spy.call_count, 2)
            self.assertIn("control:", pbuf.getvalue())
            self.assertIn("treatment:", pbuf.getvalue())

        # cmd_quota respects scorecard.quota_report seam and delegates formatting.
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "models.json"
            rpath = Path(tmp) / "run.json"
            mpath.write_text(json.dumps({"build": [{"id": "m1"}]}), encoding="utf-8")
            rpath.write_text(json.dumps({"id": "r1", "results": []}), encoding="utf-8")
            fake_res = {
                "rows": [{"card_type": "standard", "model": "m1", "runs": 1, "clear_wins": 0, "status": "LEADER", "pass_rate": 0.5, "cost_per_correct": None, "pass_rate_per_quota": None}],
                "proposals": [], "noise": 0.1, "min_wins": 2, "distinct_runs": 1,
            }
            qbuf = io.StringIO()
            with patch.object(scorecard, "quota_report", return_value=fake_res) as qr_spy, redirect_stdout(qbuf):
                scorecard.cmd_quota(argparse.Namespace(runs=[str(rpath)], models=str(mpath), propose_out=None, noise=0.1, min_wins=2, json=False))
            qr_spy.assert_called_once()
            self.assertIn("UNVERIFIED", qbuf.getvalue())
            self.assertIn("decision: HOLD_ORDER", qbuf.getvalue())

    def test_script_source_file_loader_runpy_and_quota_cli_parity(self) -> None:
        reexports_expr = repr((*REEXPORTED_CONSTANTS, *REEXPORTED_PRIVATE_HELPERS))
        wrappers_expr = repr(THIN_DELEGATED_WRAPPERS)
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        with tempfile.TemporaryDirectory() as scratch:
            for label, probe, extra_env in (
                (
                    "ok-loader",
                    "import importlib.util, sys; "
                    "from importlib.machinery import SourceFileLoader; "
                    f"assert {str(BIN_DIR)!r} not in sys.path; "
                    f"loader = SourceFileLoader('scorecard_b_direct', {str(SCORECARD_PATH)!r}); "
                    "spec = importlib.util.spec_from_loader(loader.name, loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "import core_status; "
                    "assert mod.core_status is core_status; "
                    f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {reexports_expr}); "
                    f"assert all(callable(getattr(mod, n)) for n in {wrappers_expr}); "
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
                    f"assert all(ns[n] is getattr(core_status, n) for n in {reexports_expr}); "
                    f"assert all(callable(ns[n]) for n in {wrappers_expr}); "
                    "print('ok-runpy')",
                    {},
                ),
                (
                    "ok-script",
                    "import core_status, importlib.util; "
                    "from importlib.machinery import SourceFileLoader; "
                    f"loader = SourceFileLoader('scorecard_b_script', {str(SCORECARD_PATH)!r}); "
                    "spec = importlib.util.spec_from_loader(loader.name, loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "assert mod.core_status is core_status; "
                    f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {reexports_expr}); "
                    f"assert all(callable(getattr(mod, n)) for n in {wrappers_expr}); "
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

            models_path = Path(scratch) / "models.json"
            models_path.write_text(json.dumps({"build": [{"id": "m1", "leads": ["standard"]}, {"id": "m2"}]}), encoding="utf-8")
            run1_path = Path(scratch) / "run1.json"
            run2_path = Path(scratch) / "run2.json"
            run1_path.write_text(json.dumps({"id": "1", "results": [
                {"card_type": "standard", "model": "m1", "pass_rate": 0.7, "cost_per_correct": 1.0, "quota_used": 1.0},
                {"card_type": "standard", "model": "m2", "pass_rate": 0.8, "cost_per_correct": 0.5, "quota_used": 0.5},
            ]}), encoding="utf-8")
            run2_path.write_text(json.dumps({"id": "2", "results": [
                {"card_type": "standard", "model": "m1", "pass_rate": 0.7, "cost_per_correct": 1.0, "quota_used": 1.0},
                {"card_type": "standard", "model": "m2", "pass_rate": 0.8, "cost_per_correct": 0.5, "quota_used": 0.5},
            ]}), encoding="utf-8")
            propose_path = Path(scratch) / "proposed.json"
            cli = subprocess.run(
                [
                    sys.executable, "-B", str(SCORECARD_PATH),
                    "quota", "--runs", str(run1_path), str(run2_path),
                    "--models", str(models_path), "--propose-out", str(propose_path),
                ],
                cwd=scratch, env=clean_env,
                capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
            )
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertIn("PROPOSE_REORDER standard: m1 -> m2 (2/2 clear wins)", cli.stdout)
            proposed = json.loads(propose_path.read_text(encoding="utf-8"))
            self.assertTrue(proposed["_proposed_for_shyam_review"])
            self.assertEqual(proposed["build"][1]["leads"], ["standard"])


if __name__ == "__main__":
    unittest.main()
