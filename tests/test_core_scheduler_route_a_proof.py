from __future__ import annotations

import ast
from email.utils import formatdate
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

DIRECT_REEXPORTS = (
    "refusal_response",
    "provider_load",
    "number",
)
DELEGATED_HELPERS = (
    "place",
    "gate_model",
    "rebalance_launch_args",
)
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


class CoreSchedulerRouteADelegationAndPurityProof(unittest.TestCase):
    def test_route_reexports_and_delegates_slice_a_without_duplicate_logic(self) -> None:
        self.assertIs(route.core_scheduler, core_scheduler)
        source = ROUTE_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }

        for name in DIRECT_REEXPORTS:
            with self.subTest(reexport=name):
                self.assertTrue(hasattr(core_scheduler, name), f"core_scheduler missing {name}")
                self.assertIs(getattr(route, name), getattr(core_scheduler, name))
                self.assertNotIn(name, top_defs, f"route.py must not locally redefine {name}")

        for name in DELEGATED_HELPERS:
            with self.subTest(delegator=name):
                self.assertTrue(hasattr(core_scheduler, name), f"core_scheduler missing {name}")
                node = top_defs.get(name)
                self.assertIsInstance(node, ast.FunctionDef)
                assert isinstance(node, ast.FunctionDef)
                self.assertEqual(len(node.body), 1, f"route.{name} should be a single-statement delegator")
                self.assertIsInstance(node.body[0], ast.Return)
                self.assertIn(f"core_scheduler.{name}(", ast.unparse(node))

        for name in KEPT_IN_ROUTE:
            with self.subTest(kept=name):
                self.assertIn(name, top_defs, f"route.py must keep {name}")
                self.assertFalse(hasattr(core_scheduler, name), f"core_scheduler must not absorb {name}")

        route_imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                route_imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                route_imports.add(node.module.split(".")[0])
        self.assertFalse(route_imports & {"re", "datetime", "email"})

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


class CoreSchedulerRouteAFunctionalProof(unittest.TestCase):
    def test_refusal_response_edge_cases_and_parity(self) -> None:
        now = 1796192280.0
        reset = now + 3600.0
        http_date = formatdate(reset, usegmt=True)
        cases = [
            ("not json", ({"error": "not json"}, None, None)),
            (json.dumps("plain text"), ({"error": "plain text"}, None, None)),
            (json.dumps([1, 2, 3]), ({}, None, None)),
            (json.dumps(None), ({}, None, None)),
            ({"thread": {"id": "h1"}, "statusCode": 503}, ({"thread": {"id": "h1"}, "statusCode": 503}, 503, None)),
            ({"status": 99}, ({"error": {"status": 99}}, None, None)),
            ({"code": 400, "headers": {"Retry-After": "60"}}, ({"error": {"code": 400, "headers": {"Retry-After": "60"}}}, 400, None)),
            ({"status": 429, "headers": "bad"}, ({"error": {"status": 429, "headers": "bad"}}, 429, None)),
            (json.dumps({"error": {"code": 429, "headers": {"X-RateLimit-Reset": str(reset)}}}),
             ({"error": {"code": 429, "headers": {"X-RateLimit-Reset": str(reset)}}}, 429, reset)),
            ({"status": 429, "headers": {"Retry-After": http_date}},
             ({"error": {"status": 429, "headers": {"Retry-After": http_date}}}, 429, reset)),
            ({"status": 429, "headers": {"Retry-After": "3600"}},
             ({"error": {"status": 429, "headers": {"Retry-After": "3600"}}}, 429, reset)),
            ({"status": 429, "headers": {"Retry-After": True, "X-RateLimit-Reset": str(reset)}},
             ({"error": {"status": 429, "headers": {"Retry-After": True, "X-RateLimit-Reset": str(reset)}}}, 429, reset)),
            ({"status": 429, "headers": {"Retry-After": "0", "X-RateLimit-Reset": str(now - 5)}},
             ({"error": {"status": 429, "headers": {"Retry-After": "0", "X-RateLimit-Reset": str(now - 5)}}}, 429, None)),
            ({"status": 429, "headers": {"Retry-After": "Mon, 01 Jan 1970 00:00:00", "X-RateLimit-Reset": "nan"}},
             ({"error": {"status": 429, "headers": {"Retry-After": "Mon, 01 Jan 1970 00:00:00", "X-RateLimit-Reset": "nan"}}}, 429, None)),
            ({"status": 429, "headers": {"Retry-After": "Mon, 99 Jan 2026 00:00:00 GMT", "X-RateLimit-Reset": "1e100"}},
             ({"error": {"status": 429, "headers": {"Retry-After": "Mon, 99 Jan 2026 00:00:00 GMT", "X-RateLimit-Reset": "1e100"}}}, 429, None)),
        ]
        for failure, expected in cases:
            with self.subTest(failure=failure):
                self.assertEqual(core_scheduler.refusal_response(failure, now), expected)
                self.assertEqual(route.refusal_response(failure, now), expected)

    def test_provider_load_and_number_edge_cases(self) -> None:
        counts = {"provA:m1": 2, "provA:m2": 3, "provB:m1": 4, "bare": 9}
        self.assertEqual(core_scheduler.provider_load("provA", counts), 5)
        self.assertEqual(core_scheduler.provider_load("provB", counts), 4)
        self.assertEqual(core_scheduler.provider_load("bare", counts), 9)
        self.assertEqual(core_scheduler.provider_load("missing", counts), 0)
        self.assertEqual(core_scheduler.provider_load("provA", None), 0)
        self.assertEqual(route.provider_load("provA", counts), 5)

        self.assertEqual(core_scheduler.number(0), 0)
        self.assertEqual(core_scheduler.number(7), 7)
        self.assertEqual(core_scheduler.number(2.5), 2.5)
        for bad in (True, False, -1, -0.5, float("inf"), float("-inf"), float("nan"), "5", None, []):
            with self.subTest(bad=bad):
                self.assertEqual(core_scheduler.number(bad), 0)
                self.assertEqual(route.number(bad), 0)

    def test_place_standalone_and_route_parity_edge_cases(self) -> None:
        manifests = {
            "loc": {"workspace": "local", "enforces": ["no_merge"]},
            "loc_ro": {"workspace": "local", "enforces": ["read_only", "no_merge"], "gpu": True},
            "rem": {"workspace": "remote", "provider": "overflow", "enforces": ["no_merge"]},
            "ios_m1": {"workspace": "remote", "provider": "m1", "enforces": ["no_merge"]},
        }
        base_kwargs = dict(live_local=1, slots=4, load=1.0, cpus=4, rows=[], now=100.0)

        # iOS requires m1 remote runner even when pinned or metrics unread.
        ios_job = {"platform": "ios", "identities": ["owner/MyApp"]}
        self.assertEqual(
            core_scheduler.place(ios_job, manifests, live_local=None, slots=None, load=None, cpus=1, local_repos=["MyApp/"]),
            ("ios_m1", "iOS requires the M1 runner"),
        )
        self.assertEqual(
            core_scheduler.place(ios_job, {"loc": manifests["loc"], "rem": manifests["rem"]}, **base_kwargs),
            (None, "no compatible runner"),
        )

        # Local repo pinning (case-insensitive basename).
        pinned_job = {"identities": ["Owner/Repo-One/"]}
        self.assertEqual(
            core_scheduler.place(pinned_job, manifests, live_local=4, slots=4, load=9.0, cpus=4, local_repos=["repo-one"], rows=[], now=100.0),
            ("loc", "local repository"),
        )

        # Unread metrics fall back to local only.
        for bad_kwargs, expected_reason in (
            (dict(live_local=4, slots=0, load=1.0, cpus=4), "slots unread"),
            (dict(live_local=4, slots=True, load=1.0, cpus=4), "slots unread"),
            (dict(live_local=4, slots=4, load=float("nan"), cpus=4), "load unread"),
            (dict(live_local=4, slots=4, load=True, cpus=4), "load unread"),
            (dict(live_local=-1, slots=4, load=1.0, cpus=4), "live unread"),
            (dict(live_local=None, slots=4, load=1.0, cpus=4), "live unread"),
        ):
            with self.subTest(reason=expected_reason, bad_kwargs=bad_kwargs):
                self.assertEqual(core_scheduler.place({}, manifests, **bad_kwargs, rows=[], now=100.0), ("loc", expected_reason))
                self.assertEqual(route.place({}, manifests, **bad_kwargs, rows=[], now=100.0), ("loc", expected_reason))

        # Thresholds + requires/enforces.
        self.assertEqual(core_scheduler.place({}, manifests, **base_kwargs), ("loc", "1/4 slots, load 1.0"))
        self.assertEqual(
            core_scheduler.place({}, {"loc": manifests["loc"], "rem": manifests["rem"]}, live_local=4, slots=4, load=1.0, cpus=4, rows=[], now=100.0),
            ("rem", "4/4 slots, load 1.0"),
        )
        self.assertEqual(
            core_scheduler.place({}, {"loc": manifests["loc"], "rem": manifests["rem"]}, live_local=0, slots=4, load=3.0, cpus=4, rows=[], now=100.0),
            ("rem", "load 3.0"),
        )
        self.assertEqual(
            core_scheduler.place({"requires": {"gpu": True}, "enforces": ["read_only"]}, manifests, **base_kwargs)[0],
            "loc_ro",
        )

        # Learned provider pressure (reset, provider_exhausted, route_observed capacity).
        pair = {"loc": manifests["loc"], "rem": manifests["rem"]}
        busy = dict(live_local=4, slots=4, load=1.0, cpus=4, now=100.0)
        reset_row = {"kind": "reset", "at": 110.0, "provider": "overflow"}
        exhausted_row = {"event": "provider_exhausted", "data": {"provider": "overflow", "reset_at": 110.0}}
        observed_rows = [
            {"event": "route_observed", "data": {"provider": "overflow", "demand": 3, "success": True}},
            {"event": "route_observed", "data": {"provider": "overflow", "demand": 3, "success": False}},
        ]
        for rows, counts, expected in (
            ([reset_row], None, ("loc", "learned provider pressure")),
            ([{"kind": "reset", "at": 100.0, "provider": "overflow"}], None, ("rem", "4/4 slots, load 1.0")),
            ([exhausted_row], None, ("loc", "learned provider pressure")),
            (observed_rows, {"overflow:job": 2}, ("loc", "learned provider pressure")),
            (observed_rows, {"overflow:job": 1}, ("rem", "4/4 slots, load 1.0")),
        ):
            with self.subTest(rows=rows, counts=counts):
                self.assertEqual(core_scheduler.place({}, pair, **busy, rows=rows, active_counts=counts), expected)
                self.assertEqual(route.place({}, pair, **busy, rows=rows, active_counts=counts), expected)

        # signals_fn errors are swallowed safely.
        def broken_signals() -> list[object]:
            raise OSError("disk unavailable")

        self.assertEqual(
            core_scheduler.place({}, pair, **busy, rows=None, signals_fn=broken_signals),
            ("rem", "4/4 slots, load 1.0"),
        )

    def test_gate_model_and_rebalance_launch_args_edge_cases(self) -> None:
        calls: list[set[str]] = []

        def fake_reviewer(excluded: set[str], rows: object, *, candidates: object, blocked: object, now: object) -> object:
            calls.append(set(excluded))
            assert isinstance(candidates, list)
            for c in candidates:
                if c["vendor"] not in excluded and core_scheduler.identity(c["selection"]) not in blocked:  # type: ignore[operator]
                    return c["selection"]
            return None

        sel_a = {"instanceId": "inst-a", "model": "rev-a"}
        sel_b = {"instanceId": "inst-b", "model": "rev-b"}
        candidates = [{"vendor": "vend-a", "selection": sel_a}, {"vendor": "vend-b", "selection": sel_b}]
        table = {"build": [{"vendor": "vend-a", "selection": {"model": "prov/custom-m"}}]}

        # Excludes builder vendor (via table) + fallback when exclude_vendors blocks remaining vendor.
        picked = core_scheduler.gate_model(
            [{"model": "x/custom-m:high"}, "nova-3"],
            table=table,
            candidates=candidates,
            rows=[],
            blocked=set(),
            exclude_vendors=("vend-b",),
            now=50.0,
            reviewer_fn=fake_reviewer,
            vendor_prefixes=(("nova", "vend-c"),),
        )
        self.assertEqual(picked, sel_b)
        self.assertEqual(calls, [{"vend-a", "vend-b", "vend-c"}, {"vend-a", "vend-c"}])

        # Empty exclude_vendors does not retry reviewer_fn a second time.
        calls.clear()
        none_pick = core_scheduler.gate_model(
            ["custom-m"],
            table=table,
            candidates=candidates,
            rows=[],
            blocked={"inst-b:rev-b"},
            exclude_vendors=(),
            now=50.0,
            reviewer_fn=fake_reviewer,
        )
        self.assertIsNone(none_pick)
        self.assertEqual(calls, [{"vend-a"}])

        # rebalance_launch_args branches + precedence.
        selection = {"instanceId": "inst-a", "model": "prov/m1"}
        entry = {"id": "e1", "vendor": "vend-a", "selection": selection}
        args = {"modelSelection": selection}
        base = dict(entry=entry, blocked=set(), refused=set(), unsupported=False, after_refusal=False)
        self.assertEqual(core_scheduler.rebalance_launch_args({}, **base), "reuse")
        self.assertEqual(core_scheduler.rebalance_launch_args({}, **{**base, "after_refusal": True}), "replace")
        self.assertEqual(core_scheduler.rebalance_launch_args(args, **base), "keep")
        self.assertEqual(core_scheduler.rebalance_launch_args(args, **{**base, "unsupported": True}), "unsupported")
        self.assertEqual(core_scheduler.rebalance_launch_args(args, **{**base, "blocked": {"inst-a:m1"}}), "blocked")
        self.assertEqual(core_scheduler.rebalance_launch_args(args, **{**base, "refused": {"inst-a:m1"}, "unsupported": True}), "blocked")
        self.assertEqual(core_scheduler.rebalance_launch_args(args, **{**base, "refused": {"inst-a:m1"}, "after_refusal": True}), "replace")
        self.assertEqual(core_scheduler.rebalance_launch_args(args, **{**base, "unsupported": True, "after_refusal": True}), "replace")
        self.assertEqual(core_scheduler.rebalance_launch_args(args, **{**base, "after_refusal": True}), "keep")
        # Entry-level block detected via entry_blocked_fn even when selection identity differs.
        self.assertEqual(
            core_scheduler.rebalance_launch_args(
                {"modelSelection": {"instanceId": "router", "model": "task/standard"}},
                entry=entry,
                blocked={"other"},
                refused=(),
                unsupported=False,
                after_refusal=False,
                entry_blocked_fn=lambda e, b: "other" in b,
            ),
            "blocked",
        )


class CoreSchedulerRouteASeamsAndImportProof(unittest.TestCase):
    def test_route_monkeypatch_seams_remain_intact(self) -> None:
        pair = {
            "loc": {"workspace": "local", "enforces": []},
            "rem": {"workspace": "remote", "provider": "overflow", "enforces": []},
        }
        reset = {"kind": "reset", "at": 11, "provider": "overflow"}
        with mock.patch.object(route, "signals", return_value=[reset]) as m_sig, \
             mock.patch.object(route.time, "time", return_value=10) as m_time:
            self.assertEqual(route.place({}, pair, live_local=4, slots=4, load=0.0, cpus=4), ("loc", "learned provider pressure"))
        m_sig.assert_called_once_with()
        m_time.assert_called_once_with()

        with mock.patch.object(route, "evidence", return_value=({"overflow": 1}, set(), {})) as m_ev:
            self.assertEqual(
                route.place({}, pair, live_local=4, slots=4, load=0.0, cpus=4, rows=[], active_counts={"overflow:x": 1}, now=5),
                ("loc", "learned provider pressure"),
            )
        m_ev.assert_called_once()

        sel = {"instanceId": "inst-r", "model": "rev"}
        with mock.patch.object(route, "reviewer", return_value=sel) as m_rev:
            self.assertEqual(
                route.gate_model(["m1"], table={}, candidates=[], rows=[], blocked=set(), exclude_vendors=(), now=1),
                sel,
            )
        m_rev.assert_called_once()

        with mock.patch.object(route.models, "entry_blocked", return_value=True) as m_eb:
            self.assertEqual(
                route.rebalance_launch_args(
                    {"modelSelection": {"instanceId": "i", "model": "m"}},
                    entry={"id": "e", "selection": {"instanceId": "i", "model": "m"}},
                    blocked=set(),
                    refused=(),
                    unsupported=False,
                    after_refusal=False,
                ),
                "blocked",
            )
        m_eb.assert_called_once()

    def test_script_mode_and_package_mode_import_parity(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        script_probe = (
            "import core_scheduler, route; "
            "assert route.core_scheduler is core_scheduler; "
            f"assert all(getattr(route, n) is getattr(core_scheduler, n) for n in {DIRECT_REEXPORTS!r}); "
            "print(route.number(3), route.provider_load('p', {'p:a': 2}))"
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
        self.assertEqual(script_proc.stdout.strip(), "3 2")

        pkg_probe = (
            "from coordinator.bin import core_scheduler, route; "
            "assert route.core_scheduler is core_scheduler; "
            f"assert all(getattr(route, n) is getattr(core_scheduler, n) for n in {DIRECT_REEXPORTS!r}); "
            "print(route.rebalance_launch_args({}, entry=None, blocked=set(), refused=(), unsupported=False, after_refusal=False))"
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
        self.assertEqual(pkg_proc.stdout.strip(), "reuse")


if __name__ == "__main__":
    unittest.main()
