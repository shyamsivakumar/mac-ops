from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BIN_DIR = ROOT / "coordinator/bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

from coordinator.bin import core_scheduler, route  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests.case_core_names_no_backend import BACKEND  # noqa: E402

CORE_SCHEDULER_FILE = BIN_DIR / "core_scheduler.py"
ROUTE_FILE = BIN_DIR / "route.py"

SLICE_B_CORE_HELPERS = (
    "route_evidence",
    "score_route_candidate",
    "select_route",
    "router_shadow_enabled",
    "format_shadow_record",
    "select_reviewer",
    "select_available",
    "select_after_refusal",
)
ROUTE_DELEGATORS = {
    "evidence": "route_evidence",
    "choose": "select_route",
    "reviewer": "select_reviewer",
    "available": "select_available",
    "on_refusal": "select_after_refusal",
}
KEPT_IN_ROUTE = (
    "signals",
    "evidence",
    "choose",
    "shadow_default",
    "reviewer",
    "available",
    "on_refusal",
)
PROVIDER_TOKENS = re.compile(r"\b(?:amp|t3|claude|codex|orb|pi)\b", re.IGNORECASE)


def _entry(entry_id: str, vendor: str, instance: str, model: str) -> dict[str, object]:
    return {
        "id": entry_id,
        "vendor": vendor,
        "selection": {"instanceId": instance, "model": model},
    }


class CoreSchedulerRouteBDelegationAndPurityProof(unittest.TestCase):
    def test_route_delegates_slice_b_helpers_without_duplicate_logic(self) -> None:
        self.assertIs(route.core_scheduler, core_scheduler)
        source = ROUTE_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }

        for helper in SLICE_B_CORE_HELPERS:
            with self.subTest(core_helper=helper):
                self.assertTrue(hasattr(core_scheduler, helper), f"core_scheduler missing {helper}")

        for route_name, target_name in ROUTE_DELEGATORS.items():
            with self.subTest(delegator=route_name):
                node = top_defs.get(route_name)
                self.assertIsInstance(node, ast.FunctionDef)
                assert isinstance(node, ast.FunctionDef)
                self.assertEqual(len(node.body), 1, f"route.{route_name} should be a single-statement delegator")
                self.assertIsInstance(node.body[0], ast.Return)
                self.assertIn(f"core_scheduler.{target_name}(", ast.unparse(node))

        shadow_node = top_defs.get("shadow_default")
        self.assertIsInstance(shadow_node, ast.FunctionDef)
        assert isinstance(shadow_node, ast.FunctionDef)
        shadow_src = ast.unparse(shadow_node)
        self.assertIn("core_scheduler.router_shadow_enabled(", shadow_src)
        self.assertIn("core_scheduler.format_shadow_record(", shadow_src)
        self.assertNotIn("json.dumps", shadow_src)

        for name in KEPT_IN_ROUTE:
            with self.subTest(kept=name):
                self.assertIn(name, top_defs, f"route.py must keep {name}")
                self.assertFalse(hasattr(core_scheduler, name), f"core_scheduler must not define {name}")

        route_imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                route_imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                route_imports.add(node.module.split(".")[0])
        self.assertFalse(route_imports & {"re", "datetime", "email", "json", "collections"})

        self.assertFalse(hasattr(core_scheduler, "_placement_signals"))

    def test_core_scheduler_purity_zero_backend_tokens_zero_writers_and_tier0(self) -> None:
        source = CORE_SCHEDULER_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        defined_funcs: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defined_funcs.add(node.name)

        forbidden = {
            "subprocess", "sqlite3", "urllib", "http", "socket",
            "core_store", "core_policy", "quota", "models", "route", "coordq", "journal", "orb_dispatch",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")

        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"missing spec for {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import: {name}")

        for lineno, line in enumerate(source.splitlines(), start=1):
            self.assertIsNone(BACKEND.search(line), f"backend token at core_scheduler.py:{lineno}: {line}")

        slice_text = source[source.index("LISTS:"):]
        self.assertIsNone(
            PROVIDER_TOKENS.search(slice_text),
            f"provider token leaked into core_scheduler.py: {PROVIDER_TOKENS.findall(slice_text)}",
        )

        for state_name, methods in design_matrix.WRITES.items():
            self.assertNotIn(state_name, source, f"writer state leaked into core_scheduler.py: {state_name}")
            for method in methods.split():
                self.assertIsNone(
                    re.search(rf"\b{re.escape(method)}\b", source),
                    f"writer method leaked into core_scheduler.py: {method}",
                )
                self.assertNotIn(
                    method.split(".")[-1],
                    defined_funcs,
                    f"writer function defined in core_scheduler.py: {method}",
                )

        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_scheduler.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/route.py")), 1)
        rows = design_matrix.measure()
        self.assertIn(("import", Path("coordinator/bin/route.py"), Path("coordinator/bin/core_scheduler.py")), rows)
        findings = design_matrix.violations(rows)
        self.assertFalse(
            any("core_scheduler" in f for f in findings),
            f"unexpected core_scheduler design_matrix violations: {sorted(findings)}",
        )


class CoreSchedulerRouteBFunctionalProof(unittest.TestCase):
    def test_route_evidence_resets_capacity_gate_verdicts_and_early_ends(self) -> None:
        now = 1000.0
        rows = [
            None,
            {"event": "route_observed", "data": "bad"},
            {"kind": "reset", "provider": "prov-a", "at": 1050.0},
            {"kind": "reset", "provider": "prov-expired", "at": 1000.0},
            {"event": "provider_exhausted", "data": {"provider": "prov-b", "reset_at": 1010.0}},
            {"event": "route_observed", "data": {"provider": "prov-c", "demand": 4, "success": True}},
            {"event": "route_observed", "data": {"provider": "prov-c", "demand": 4, "success": False}},
            {"event": "route_observed", "data": {"provider": "prov-d", "demand": 1, "success": False}},
            {"event": "route_observed", "data": {"provider": "prov-e", "demand": 0, "success": True}},
            {"event": "attempt_started", "attempt": "a1", "kind": "build", "model": "ns/m1", "ts": 900.0,
             "data": {"taskType": "standard", "provider": "prov-c", "started": 901.0}},
            {"event": "attempt_ended", "attempt": "a1", "thread": "h1", "ts": 930.0,
             "data": {"outcome": "completed", "cost_usd": 1.5, "seconds": 29.0}},
            {"event": "attempt_started", "attempt": "a2", "kind": "build", "model": "ns/m2", "ts": 900.0,
             "data": {"taskType": "standard", "provider": "prov-c", "started": 900.0}},
            {"event": "attempt_ended", "attempt": "a2", "thread": "h2", "ts": 925.0,
             "data": {"outcome": "completed", "cost_usd": 2.0, "seconds": 25.0}},
            {"event": "gate_queued", "repo": "o/r", "pr": 1, "head": "sha1", "model": "ns/rev1", "kind": "gate",
             "provider": "prov-r", "ts": 950.0, "data": {}},
            {"event": "gate_verdict", "repo": "o/r", "pr": 1, "head": "sha1", "thread": "h-rev", "ts": 970.0,
             "data": {"verdict": "PASS", "builder_models": ["ns/m1"]}},
        ]

        # Legacy checkpoint branch: h1 same head -> early_end; h2 changed head -> stays completed.
        def fake_checkpoints(build_attempts: dict[str, list[tuple[float, float, list[float]]]], deadline: float, max_s: int) -> list[tuple[list[float], str, str, str, float, float]]:
            self.assertEqual(max_s, 180)
            out = []
            for handle, entries in build_attempts.items():
                for _, _, agg in entries:
                    out.append((agg, "/wt", "base", "same" if handle == "h1" else "diff", 0.0, 20.0))
            return out

        clock = iter([10.0, 10.1, 10.2])
        cap, resets, stats = core_scheduler.route_evidence(
            "standard",
            rows,
            now,
            first_run_checkpoints_fn=fake_checkpoints,
            same_checkpoint_head_fn=lambda path, init, final, timeout: final == "same",
            monotonic_fn=lambda: next(clock),
        )
        self.assertEqual(cap, {"prov-c": 3, "prov-d": 1})
        self.assertEqual(resets, {"prov-a", "prov-b"})
        self.assertEqual(stats[("prov-c", "m1")], [1, 0, 0, 1.5, 29.0, 1])
        self.assertEqual(stats[("prov-c", "m2")], [1, 0, 1, 2.0, 25.0, 0])

        # Review task_type picks up gate_queued + gate_verdict latency and verified count.
        _, _, rev_stats = core_scheduler.route_evidence("review", rows, now)
        self.assertEqual(rev_stats[("prov-r", "rev1")], [1, 1, 1, 0, 20.0, 0])
        # Build task_type picks up builder_models verdict from gate_verdict.
        _, _, build_stats = core_scheduler.route_evidence("build", rows, now)
        self.assertEqual(build_stats[(None, "m1")], [1, 1, 1, 0, 0, 0])

        # Runner-backed branch reads cost + early_end measurements and passes job_ended completions.
        runner_calls: list[dict[str, object]] = []

        class FakeRunner:
            def read(self, **kwargs: object) -> list[dict[str, object]]:
                runner_calls.append(kwargs)
                return [
                    {"cost_usd": 3.25, "head_before": "h0", "head_after": "h0", "seconds": 45},
                    {"cost_usd": 0.75, "head_before": "h0", "head_after": "h0", "seconds": 180},
                ]

        rows_with_done = [*rows, {"event": "job_ended", "data": {"job_id": "a1"}}]
        _, _, rstats = core_scheduler.route_evidence("standard", rows_with_done, now, runner=FakeRunner())
        self.assertEqual(len(runner_calls), 1)
        self.assertEqual(len(runner_calls[0]["completions"]), 1)  # type: ignore[arg-type]
        self.assertEqual(rstats[("prov-c", "m1")], [1, 0, 0, 3.25, 29.0, 1])
        self.assertEqual(rstats[("prov-c", "m2")], [1, 0, 1, 0.75, 25.0, 0])

        # Parity with route.evidence for pure inputs (no checkpoints).
        pure_rows = [
            {"event": "route_result", "kind": "standard", "model": "ns/m1",
             "data": {"provider": "prov-c", "verified": True, "cost_usd": 2.0, "seconds": 15.0}},
            {"kind": "reset", "provider": "prov-x", "at": now + 30},
        ]
        self.assertEqual(
            core_scheduler.route_evidence("standard", pure_rows, now),
            route.evidence("standard", pure_rows, now),
        )

    def test_score_route_candidate_and_select_route_ranking_and_filtering(self) -> None:
        e_fast = _entry("fast", "vend-a", "prov-a", "ns/m-fast")
        e_cheap = _entry("cheap", "vend-b", "prov-b", "ns/m-cheap")
        e_blocked = _entry("blk", "vend-c", "prov-c", "ns/m-blk")
        e_reset_vendor = _entry("rv", "vend-reset", "prov-d", "ns/m-rv")
        e_reset_inst = _entry("ri", "vend-e", "prov-reset", "ns/m-ri")

        # Score candidate directly with provider fallback (None, model) and explanation dict.
        stats = {
            ("prov-a", "m-fast"): [2, 1, 2, 4.0, 20.0, 0],
            (None, "m-cheap"): [2, 2, 2, 2.0, 40.0, 0],
        }
        capacity = {"prov-a": 2, "prov-b": 2}
        exp_a: dict[str, object] = {}
        exp_b: dict[str, object] = {}
        key_a = core_scheduler.score_route_candidate(
            e_fast, "standard", capacity, stats, active_counts={"prov-a:m-fast": 1}, explanation=exp_a,
        )
        key_b = core_scheduler.score_route_candidate(
            e_cheap, "standard", capacity, stats, active_counts={"prov-b:m-cheap": 0}, explanation=exp_b,
        )
        self.assertLess(key_b, key_a)
        self.assertEqual(exp_a["provider"], "prov-a")
        self.assertEqual(exp_a["provider_pressure"], 0.5)
        self.assertEqual(exp_a["active_on_route"], 1)
        self.assertEqual(exp_b["observations"], 2)
        self.assertEqual(exp_b["verified"], 2)

        # Saturated provider (pressure >= 1) loses to unsaturated candidate.
        key_b_sat = core_scheduler.score_route_candidate(
            e_cheap, "standard", capacity, stats, active_counts={"prov-b:other": 2},
        )
        self.assertTrue(key_b_sat[0])
        self.assertLess(key_a, key_b_sat)

        # select_route filters blocked, vendor reset, and instanceId reset, and populates why.
        rows = [
            {"event": "route_result", "kind": "standard", "model": "ns/m-fast",
             "data": {"provider": "prov-a", "verified": True, "cost_usd": 4.0, "seconds": 10.0}},
            {"event": "route_result", "kind": "standard", "model": "ns/m-cheap",
             "data": {"provider": "prov-b", "verified": True, "cost_usd": 1.0, "seconds": 20.0}},
            {"kind": "reset", "provider": "vend-reset", "at": 200.0},
            {"kind": "reset", "provider": "prov-reset", "at": 200.0},
        ]
        candidates = [e_fast, e_cheap, e_blocked, e_reset_vendor, e_reset_inst]
        why: dict[str, object] = {}
        picked = core_scheduler.select_route(
            "standard", candidates, rows, blocked={"prov-c:m-blk"}, now=100.0, why=why,
        )
        assert picked is not None
        self.assertEqual(picked["id"], "cheap")
        self.assertEqual(why["provider"], "prov-b")
        self.assertEqual(why["cost_usd"], 1.0)

        # Parity with route.choose.
        route_why: dict[str, object] = {}
        route_picked = route.choose(
            "standard", candidates, rows, blocked={"prov-c:m-blk"}, now=100.0, why=route_why,
        )
        self.assertEqual(route_picked, picked)
        self.assertEqual(route_why, why)

        # All filtered out -> returns None and leaves why empty.
        empty_why: dict[str, object] = {}
        self.assertIsNone(
            core_scheduler.select_route(
                "standard", [e_blocked, e_reset_vendor, e_reset_inst], rows,
                blocked={"prov-c:m-blk"}, now=100.0, why=empty_why,
            )
        )
        self.assertEqual(empty_why, {})

    def test_shadow_policy_record_formatting_and_selection_wrappers(self) -> None:
        self.assertTrue(core_scheduler.router_shadow_enabled({}))
        self.assertTrue(core_scheduler.router_shadow_enabled({"routerShadow": "on"}))
        self.assertFalse(core_scheduler.router_shadow_enabled({"routerShadow": "off"}))
        for bad in (None, [], "on", {"routerShadow": "maybe"}, {"routerShadow": True}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "routerShadow must be on or off"):
                core_scheduler.router_shadow_enabled(bad)

        e_def = _entry("def", "vend-d", "prov-d", "default")
        e_alt = _entry("alt", "vend-a", "prov-a", "ns/m-alt")
        rows = [
            {"event": "route_result", "kind": "standard", "model": "ns/m-alt",
             "data": {"provider": "prov-a", "verified": True, "cost_usd": 1.0, "seconds": 12.0}},
        ]
        line = core_scheduler.format_shadow_record(
            "standard",
            "default",
            rows,
            request_id="ticket:owner/repo#42:a1",
            candidates=[e_def, e_alt],
            blocked=set(),
            now=123.0,
            parse_request_id_fn=lambda rid: {"repo": "owner/repo", "ticket": 42},
        )
        self.assertTrue(line.endswith(b"\n"))
        rec = json.loads(line.decode("utf-8"))
        self.assertEqual(
            (rec["ts"], rec["ticket"], rec["task_type"], rec["chosen"], rec["would_pick"]),
            (123.0, "owner/repo#42", "standard", "default", "ns/m-alt"),
        )
        self.assertEqual(rec["why"]["provider"], "prov-a")

        # No eligible alternative -> would_pick is None with fallback outcome.
        none_line = core_scheduler.format_shadow_record(
            "standard", "default", [], candidates=[e_def], blocked=set(), now=123.0,
        )
        none_rec = json.loads(none_line.decode("utf-8"))
        self.assertIsNone(none_rec["would_pick"])
        self.assertEqual(none_rec["why"], {"outcome": "no eligible non-default model"})

        # NaN timestamp rejected via allow_nan=False.
        with self.assertRaises(ValueError):
            core_scheduler.format_shadow_record(
                "standard", "default", [], candidates=[e_def], blocked=set(), now=float("nan"),
            )

        # select_reviewer excludes single str or iterable of vendors, falls back to entries_fn("review").
        r1 = _entry("r1", "vend-a", "inst-a", "rev-a")
        r2 = _entry("r2", "vend-b", "inst-b", "rev-b")
        self.assertEqual(
            core_scheduler.select_reviewer("vend-a", [], entries_fn=lambda name: [r1, r2] if name == "review" else []),
            r2["selection"],
        )
        self.assertIsNone(
            core_scheduler.select_reviewer(["vend-a", "vend-b"], [], candidates=[r1, r2]),
        )

        # select_available preserves explicit blocked=set() without invoking blocked_identities_fn.
        blk_calls: list[int] = []
        avail_pick = core_scheduler.select_available(
            "build",
            "standard",
            allow=lambda e: e["id"] == "alt",
            blocked=set(),
            blocked_identities_fn=lambda: (blk_calls.append(1), {"prov-a:m-alt"})[1],
            in_order_fn=lambda ln, task_type=None: [e_def, e_alt],
            signals_fn=lambda: rows,
        )
        self.assertEqual(avail_pick, e_alt)
        self.assertEqual(blk_calls, [])

        # select_after_refusal unions current blocks with refused selection identities.
        seen_blocked: list[set[str]] = []

        def fake_available(ln: str, tt: str, *, active_counts: object, allow: object, blocked: set[str]) -> dict[str, object]:
            seen_blocked.append(set(blocked))
            return e_alt

        after = core_scheduler.select_after_refusal(
            {"instanceId": "prov-d", "model": "default"},
            "standard",
            "build",
            active_counts={"x": 1},
            allow=None,
            selection_identities_fn=lambda sel, ln: {"prov-d:default"},
            blocked_identities_fn=lambda table=None: {"existing:m"},
            available_fn=fake_available,
        )
        self.assertEqual(after, e_alt)
        self.assertEqual(seen_blocked, [{"existing:m", "prov-d:default"}])


class CoreSchedulerRouteBSeamsAndImportProof(unittest.TestCase):
    def test_route_monkeypatch_seams_remain_intact(self) -> None:
        e1 = _entry("e1", "vend-a", "inst-a", "m1")
        e2 = _entry("e2", "vend-b", "inst-b", "m2")

        # route.evidence honors patched _first_run_checkpoints, _same_checkpoint_head, time.monotonic.
        ev_rows = [
            {"event": "attempt_started", "attempt": "a1", "kind": "build", "model": "m1", "ts": 10,
             "data": {"taskType": "standard", "provider": "inst-a", "started": 10}},
            {"event": "attempt_ended", "attempt": "a1", "thread": "h1", "ts": 20,
             "data": {"outcome": "completed", "seconds": 10}},
        ]
        with mock.patch.object(route, "_first_run_checkpoints", side_effect=lambda ba, d, m: [(ba["h1"][0][2], "/p", "i", "f", 0, 10)]) as m_cp, \
             mock.patch.object(route, "_same_checkpoint_head", return_value=True) as m_head, \
             mock.patch.object(route.time, "monotonic", side_effect=[1.0, 1.1]) as m_mono:
            _, _, stats = route.evidence("standard", ev_rows, 50)
        m_cp.assert_called_once()
        m_head.assert_called_once()
        self.assertEqual(m_mono.call_count, 2)
        self.assertEqual(stats[("inst-a", "m1")][5], 1)

        # route.choose honors patched route.evidence, route.live_runner, route.time.time, route.models.*
        with mock.patch.object(route, "evidence", return_value=({}, set(), {})) as m_ev, \
             mock.patch.object(route, "live_runner", return_value="fake-runner") as m_run, \
             mock.patch.object(route.time, "time", return_value=77.0) as m_time, \
             mock.patch.object(route.models, "entry_blocked", side_effect=lambda e, b: e["id"] == "e1") as m_eb:
            picked = route.choose("standard", [e1, e2], [])
        self.assertEqual(picked, e2)
        m_run.assert_called_once_with(None)
        m_time.assert_called_once_with()
        m_ev.assert_called_once_with("standard", [], 77.0, runner="fake-runner")
        self.assertEqual(m_eb.call_count, 2)

        # route.reviewer honors patched route.models.entries and route.choose.
        with mock.patch.object(route.models, "entries", return_value=[e1, e2]) as m_ent, \
             mock.patch.object(route, "choose", return_value=e2) as m_ch:
            self.assertEqual(route.reviewer("vend-a", []), e2["selection"])
        m_ent.assert_called_once_with("review")
        m_ch.assert_called_once()

        # route.available honors patched models.blocked_identities, models.in_order, route.signals, route.choose.
        with mock.patch.object(route.models, "blocked_identities", return_value={"inst-a:m1"}) as m_blk, \
             mock.patch.object(route.models, "in_order", return_value=[e1, e2]) as m_ord, \
             mock.patch.object(route, "signals", return_value=[{"k": 1}]) as m_sig, \
             mock.patch.object(route, "choose", return_value=e2) as m_ch2:
            self.assertEqual(route.available("build", "standard"), e2)
        m_blk.assert_called_once_with()
        m_ord.assert_called_once_with("build", task_type="standard")
        m_sig.assert_called_once_with()
        m_ch2.assert_called_once()

        # route.on_refusal honors patched models.selection_identities, models.blocked_identities, route.available.
        with mock.patch.object(route.models, "selection_identities", return_value={"inst-a:m1"}) as m_sid, \
             mock.patch.object(route.models, "blocked_identities", return_value={"other:x"}) as m_bid, \
             mock.patch.object(route, "available", return_value=e2) as m_av:
            self.assertEqual(route.on_refusal(e1["selection"], "standard", "build", active_counts=None, allow=None), e2)
        m_sid.assert_called_once_with(e1["selection"], "build")
        m_bid.assert_called_once_with(table=None)
        m_av.assert_called_once_with(
            "build", "standard", active_counts=None, allow=None, blocked={"other:x", "inst-a:m1"},
        )

    def test_script_mode_and_package_mode_import_parity(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        script_probe = (
            "import core_scheduler, route; "
            "assert route.core_scheduler is core_scheduler; "
            f"assert all(hasattr(core_scheduler, n) for n in {SLICE_B_CORE_HELPERS!r}); "
            "print(core_scheduler.router_shadow_enabled({'routerShadow': 'on'}))"
        )
        script_proc = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(BIN_DIR),
            env={**base_env, "PYTHONPATH": str(BIN_DIR)},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(script_proc.returncode, 0, script_proc.stderr)
        self.assertEqual(script_proc.stdout.strip(), "True")

        pkg_probe = (
            "from coordinator.bin import core_scheduler, route; "
            "assert route.core_scheduler is core_scheduler; "
            f"assert all(hasattr(core_scheduler, n) for n in {SLICE_B_CORE_HELPERS!r}); "
            "print(core_scheduler.router_shadow_enabled({'routerShadow': 'off'}))"
        )
        pkg_proc = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT),
            env={**base_env, "PYTHONPATH": f"{ROOT}{os.pathsep}{BIN_DIR}"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(pkg_proc.returncode, 0, pkg_proc.stderr)
        self.assertEqual(pkg_proc.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
