from __future__ import annotations

import ast
from contextlib import redirect_stderr
import importlib.util
from io import StringIO
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_scheduler, models  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests.case_core_names_no_backend import BACKEND  # noqa: E402

BIN_DIR = ROOT / "coordinator/bin"
CORE_SCHEDULER_FILE = BIN_DIR / "core_scheduler.py"
MODELS_FILE = BIN_DIR / "models.py"

DIRECT_REEXPORTS = (
    "COOLDOWN_BASE_SECONDS",
    "COOLDOWN_MAX_SECONDS",
    "MANUAL_BLOCK_SECONDS",
    "FRACTION",
    "_finite_number",
    "_cooldown_delay",
    "moment",
    "_raw_expiry",
    "_file_anchor",
    "blocked_at",
)

DELEGATED_HELPERS = {
    "builder_evidence": "builder_evidence",
    "entry_identities": "entry_identities",
    "expiry": "expiry",
    "_norm_blocked": "_norm_blocked",
    "known_identities": "known_identities",
    "ended_cooldown": "ended_cooldown",
    "stale_blocks": "stale_blocks",
    "selection_of": "selection_of",
    "due_cooldown_probes": "due_cooldown_probes",
    "is_blocked": "is_blocked",
    "_pi_spec": "provider_spec",
    "pi_routes": "route_specs",
    "pi_identities": "route_identities",
}

MODELS_ONLY_SYMBOLS = (
    "write_blocked",
    "block_provider",
    "cool_provider",
    "unblock",
    "probe_started",
    "pi_identity",
    "_pi_spec",
    "pi_routes",
    "pi_identities",
    "is_retired_morph",
    "VENDOR_PREFIXES",
    "PI_PROVIDERS",
)

PROVIDER_TOKENS = re.compile(r"\b(?:amp|t3|claude|codex|orb|pi)\b", re.IGNORECASE)


def _sample_catalog() -> dict[str, list[dict[str, object]]]:
    direct_slash = {
        "id": "direct-slash",
        "vendor": "acme",
        "selection": {"instanceId": "inst-a", "model": "prov-a/model-1"},
    }
    mapped_entry = {
        "id": "mapped",
        "vendor": "google",
        "leads": ["quick"],
        "selection": {"instanceId": "antigravity", "model": "gemini-x"},
    }
    unmapped_entry = {
        "id": "unmapped",
        "vendor": "beta",
        "selection": {"instanceId": "custom-inst", "model": "plain-model"},
    }
    retired_entry = {
        "id": "retired",
        "vendor": "morph",
        "selection": {"instanceId": "morph", "model": "morph/morph-old"},
    }
    router_entry = {
        "id": "router-1",
        "vendor": "multi",
        "selection": {"instanceId": "router", "model": "task/standard"},
        "chains": {
            "standard": ["p1/m1", "morph/morph-legacy"],
            "deep": ["p2/m2", "p1/m1"],
        },
        "routes": {"standard": "standard", "deep": "deep"},
    }
    return {
        "build": [direct_slash, mapped_entry, unmapped_entry, retired_entry, router_entry],
        "fix": [mapped_entry],
        "review": [direct_slash],
        "panel": [unmapped_entry],
    }


class CoreSchedulerModelsCDelegationAndPurityProof(unittest.TestCase):
    def test_models_reexports_and_delegates_slice_c_without_duplicate_logic(self) -> None:
        self.assertIs(models.core_scheduler, core_scheduler)
        source = MODELS_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }

        for name in DIRECT_REEXPORTS:
            with self.subTest(reexport=name):
                self.assertTrue(hasattr(core_scheduler, name), f"core_scheduler missing {name}")
                self.assertIs(getattr(models, name), getattr(core_scheduler, name))
                self.assertNotIn(name, top_defs, f"models.py must not locally redefine {name}")

        for mod_name, cs_name in DELEGATED_HELPERS.items():
            with self.subTest(delegator=mod_name):
                self.assertTrue(hasattr(core_scheduler, cs_name), f"core_scheduler missing {cs_name}")
                node = top_defs.get(mod_name)
                self.assertIsInstance(node, ast.FunctionDef)
                assert isinstance(node, ast.FunctionDef)
                self.assertLessEqual(len(node.body), 2, f"models.{mod_name} should stay a thin delegator")
                self.assertIsInstance(node.body[-1], ast.Return)
                self.assertIn(f"core_scheduler.{cs_name}(", ast.unparse(node))

        for writer, planner in (("block_provider", "plan_block_entry"), ("cool_provider", "plan_cooldown_entry")):
            with self.subTest(writer=writer):
                self.assertTrue(hasattr(core_scheduler, planner))
                node = top_defs.get(writer)
                self.assertIsInstance(node, ast.FunctionDef)
                assert isinstance(node, ast.FunctionDef)
                self.assertIn(f"core_scheduler.{planner}(", ast.unparse(node))

        for kept in MODELS_ONLY_SYMBOLS:
            with self.subTest(models_only=kept):
                self.assertTrue(hasattr(models, kept), f"models missing {kept}")
                self.assertFalse(hasattr(core_scheduler, kept), f"core_scheduler must not define {kept}")

        models_imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                models_imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                models_imports.add(node.module.split(".")[0])
        self.assertFalse(models_imports & {"datetime", "re"})

    def test_core_scheduler_purity_tier0_zero_backend_and_zero_writers(self) -> None:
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
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/models.py")), 1)
        rows = design_matrix.measure()
        self.assertIn(("import", Path("coordinator/bin/models.py"), Path("coordinator/bin/core_scheduler.py")), rows)
        findings = design_matrix.violations(rows)
        self.assertFalse(
            any("core_scheduler" in f for f in findings),
            f"unexpected core_scheduler design_matrix violations: {sorted(findings)}",
        )


class CoreSchedulerModelsCFunctionalProof(unittest.TestCase):
    def test_finite_number_cooldown_delay_moment_raw_expiry_and_anchor(self) -> None:
        self.assertEqual(core_scheduler._finite_number(42), 42.0)
        self.assertEqual(core_scheduler._finite_number(3.5), 3.5)
        for bad in (True, False, None, "42", float("inf"), float("-inf"), float("nan"), 10**400, [1]):
            self.assertIsNone(core_scheduler._finite_number(bad))

        self.assertEqual(core_scheduler._cooldown_delay(0, 100, 900), 100)
        self.assertEqual(core_scheduler._cooldown_delay(1, 100, 900), 100)
        self.assertEqual(core_scheduler._cooldown_delay(2, 100, 900), 200)
        self.assertEqual(core_scheduler._cooldown_delay(3, 100, 900), 400)
        self.assertEqual(core_scheduler._cooldown_delay(4, 100, 900), 800)
        self.assertEqual(core_scheduler._cooldown_delay(5, 100, 900), 900)
        self.assertEqual(core_scheduler._cooldown_delay(20, 10, 10000), 640)

        self.assertEqual(core_scheduler.moment("1970-01-01T00:02:40Z"), 160.0)
        self.assertEqual(core_scheduler.moment("1970-01-01T00:02:40"), 160.0)
        self.assertEqual(core_scheduler.moment("1970-01-01T02:02:40+02:00"), 160.0)
        self.assertEqual(core_scheduler.moment("1970-01-01T00:02:40.5Z"), 160.5)
        self.assertEqual(core_scheduler.moment("1970-01-01T00:02:40.500000000+00:00"), 160.5)
        for bad_ts in ("", None, 160, "not-a-timestamp"):
            self.assertIsNone(core_scheduler.moment(bad_ts))

        self.assertEqual(core_scheduler._raw_expiry("not-a-dict"), math.inf)
        self.assertEqual(core_scheduler._raw_expiry({"expires_at": 160, "until": "2099-01-01T00:00:00Z"}), 160.0)
        self.assertEqual(core_scheduler._raw_expiry({"expires_at": None, "until": "1970-01-01T00:02:40Z"}), math.inf)
        self.assertEqual(core_scheduler._raw_expiry({"expires_at": True}), math.inf)
        self.assertEqual(core_scheduler._raw_expiry({"expires_at": 10**400}), math.inf)
        self.assertEqual(core_scheduler._raw_expiry({"until": "1970-01-01T00:02:40Z"}), 160.0)
        self.assertEqual(core_scheduler._raw_expiry({"until": "bad"}), math.inf)
        self.assertEqual(core_scheduler._raw_expiry({}), math.inf)

        self.assertEqual(core_scheduler.blocked_at({"blocked_at": 123.5}), 123.5)
        self.assertEqual(core_scheduler.blocked_at({"blocked_at": True}), 0)
        self.assertEqual(core_scheduler.blocked_at({"blocked_at": "123"}), 0)
        self.assertEqual(core_scheduler.blocked_at("bad"), 0)

        with tempfile.TemporaryDirectory(prefix="core-scheduler-models-c-") as tmp:
            fp = Path(tmp) / "anchor.json"
            fp.write_text("{}", encoding="utf-8")
            os.utime(fp, (500, 500))
            self.assertEqual(core_scheduler._file_anchor(fp, 1000.0), 500.0)
            self.assertEqual(core_scheduler._file_anchor(fp, 250.0), 250.0)
            self.assertEqual(core_scheduler._file_anchor(Path(tmp) / "missing.json", 777.0), 777.0)

    def test_expiry_norm_blocked_ended_cooldown_stale_and_due_probes(self) -> None:
        self.assertEqual(core_scheduler.expiry({"expires_at": 300}, now=100), 300.0)
        self.assertEqual(core_scheduler.expiry({"by": "manual", "blocked_at": 50}, now=100), 50.0 + core_scheduler.MANUAL_BLOCK_SECONDS)
        self.assertEqual(core_scheduler.expiry({"by": "manual", "blocked_at": 0}, now=100), 100 + core_scheduler.MANUAL_BLOCK_SECONDS)
        self.assertEqual(core_scheduler.expiry({"by": "manual", "blocked_at": float("inf")}, now=100, manual_seconds=60), 160)
        self.assertEqual(core_scheduler.expiry({"by": "manual"}, now_fn=lambda: 200.0, manual_seconds=30), 230.0)

        dropped: list[str] = []
        raw_blocked = {
            "z:expired": {"expires_at": 90},
            "a:expired": {"expires_at": 100},
            "m:manual": {"by": "manual"},
            "b:bool": True,
            "c:active": {"expires_at": 500, "reason": "quota"},
        }
        norm = core_scheduler._norm_blocked(raw_blocked, now=100.0, anchor=80.0, on_drop=dropped.append)
        self.assertEqual(dropped, ["a:expired", "z:expired"])
        self.assertEqual(set(norm), {"m:manual", "b:bool", "c:active"})
        self.assertEqual(norm["m:manual"]["expires_at"], 80.0 + core_scheduler.MANUAL_BLOCK_SECONDS)
        self.assertEqual(norm["b:bool"], {"expires_at": 80.0 + core_scheduler.MANUAL_BLOCK_SECONDS})
        self.assertEqual(norm["c:active"], {"expires_at": 500, "reason": "quota"})

        self.assertTrue(core_scheduler.ended_cooldown({"cooldown": True, "expires_at": 100}, 100.0))
        self.assertFalse(core_scheduler.ended_cooldown({"cooldown": True, "expires_at": 101}, 100.0))
        self.assertFalse(core_scheduler.ended_cooldown({"expires_at": 50}, 100.0))
        self.assertFalse(core_scheduler.ended_cooldown("bad", 100.0))

        known = {"a:1", "b:2", "c:3", "d:4", "e:5", "f:6"}
        table = {
            "a:1": {"expires_at": 5000, "blocked_at": 100},
            "b:2": {"expires_at": 5000, "blocked_at": 950},
            "c:3": {"expires_at": 5000, "by": "manual", "blocked_at": 100},
            "d:4": {"by": "manual"},
            "e:5": {"expires_at": 900, "blocked_at": 100},
            "f:6": {"expires_at": 5000},
            "unknown:9": {"expires_at": 5000, "blocked_at": 100},
        }
        self.assertEqual(core_scheduler.stale_blocks(table, known, 200, now=1000.0, anchor=1000.0), ["a:1", "f:6"])

        cooldown_table = {
            "a:1": {"cooldown": True, "expires_at": 2000, "probe_after": 1000},
            "b:2": {"cooldown": True, "expires_at": 2000, "probe_after": 1001},
            "c:3": {"cooldown": True, "expires_at": 900, "probe_after": 800},
            "d:4": {"cooldown": False, "expires_at": 2000, "probe_after": 900},
            "e:5": {"cooldown": True, "expires_at": 2000, "probe_after": True},
            "f:6": True,
            "unknown:9": {"cooldown": True, "expires_at": 2000, "probe_after": 900},
        }
        self.assertEqual(core_scheduler.due_cooldown_probes(cooldown_table, known, now=1000.0, anchor=1000.0), ["a:1"])

        self.assertTrue(core_scheduler.is_blocked({"instanceId": "a", "model": "1"}, {"a:1"}))
        self.assertFalse(core_scheduler.is_blocked({"instanceId": "a", "model": "1"}, set()))
        self.assertTrue(core_scheduler.is_blocked({"instanceId": "a", "model": "1"}, blocked_identities_fn=lambda: {"a:1"}))

    def test_plan_block_entry_and_plan_cooldown_entry_state_machine(self) -> None:
        # Expired or shorter/equal target returns None.
        self.assertIsNone(core_scheduler.plan_block_entry({}, "a:1", expires_at=100, now=100, anchor=100))
        self.assertIsNone(core_scheduler.plan_block_entry({"a:1": {"expires_at": 500}}, "a:1", expires_at=500, now=100, anchor=100))

        # Longer block preserves prior fields, clears cooldown when cooldown=False, sets manual/reason.
        existing = {"a:1": {"expires_at": 300, "cooldown": True, "reason": "old"}}
        planned = core_scheduler.plan_block_entry(existing, "a:1", expires_at=600, now=100, anchor=100, manual=True)
        self.assertEqual(planned, {"expires_at": 600, "blocked_at": 100, "reason": "old", "by": "manual"})
        planned_cd = core_scheduler.plan_block_entry({"a:1": True}, "a:1", expires_at=30000, now=100, anchor=100, cooldown=True, reason="rl")
        self.assertEqual(planned_cd, {"expires_at": 30000, "blocked_at": 100, "cooldown": True, "reason": "rl"})

        # Cooldown: strike 1 fresh entry.
        e1, d1 = core_scheduler.plan_cooldown_entry({}, "a:1", now=1000, anchor=1000, base=180, cap=900, reason="overloaded")
        self.assertEqual(d1, 180)
        self.assertEqual(e1, {"cooldown": True, "strikes": 1, "blocked_at": 1000, "probe_after": 1180, "expires_at": 1900, "reason": "overloaded"})

        # Cooldown: concurrent failure before probe_after coalesces without writing.
        assert e1 is not None
        e_coal, d_coal = core_scheduler.plan_cooldown_entry({"a:1": e1}, "a:1", now=1050, anchor=1000, base=180, cap=900)
        self.assertIsNone(e_coal)
        self.assertEqual(d_coal, 130.0)

        # Cooldown: force_escalate bumps strike to 2 -> delay 360.
        e2, d2 = core_scheduler.plan_cooldown_entry({"a:1": e1}, "a:1", now=1050, anchor=1000, base=180, cap=900, force_escalate=True)
        self.assertEqual(d2, 360)
        assert e2 is not None
        self.assertEqual((e2["strikes"], e2["probe_after"], e2["expires_at"]), (2, 1410, 1950))

        # Cooldown: preserves longer existing expires_at.
        long_cd = {"cooldown": True, "strikes": 2, "probe_after": 1100, "expires_at": 9000}
        e3, d3 = core_scheduler.plan_cooldown_entry({"a:1": long_cd}, "a:1", now=1200, anchor=1000, base=180, cap=900)
        self.assertEqual(d3, 720)
        assert e3 is not None
        self.assertEqual((e3["strikes"], e3["expires_at"]), (3, 9000))

        # Cooldown: corrupted strikes or missing probe_after handled cleanly.
        weird = {"cooldown": True, "strikes": True, "probe_after": 900, "expires_at": 2000}
        e_weird, d_weird = core_scheduler.plan_cooldown_entry({"a:1": weird}, "a:1", now=1000, anchor=1000, base=180, cap=900)
        assert e_weird is not None
        self.assertEqual((e_weird["strikes"], d_weird), (2, 360))
        no_probe = {"cooldown": True, "strikes": 4, "expires_at": 2000}
        e_np, d_np = core_scheduler.plan_cooldown_entry({"a:1": no_probe}, "a:1", now=1000, anchor=1000, base=180, cap=900)
        assert e_np is not None
        self.assertEqual((e_np["strikes"], d_np), (1, 180))

        # Cooldown: non-cooldown quota block and null entry preserved untouched.
        for stronger in ({"expires_at": 5000, "reason": "quota"}, {"by": "manual"}, None, True):
            self.assertEqual(
                core_scheduler.plan_cooldown_entry({"a:1": stronger}, "a:1", now=1000, anchor=1000, base=180, cap=900),
                (None, None),
            )

    def test_builder_evidence_identities_selection_of_and_route_specs(self) -> None:
        self.assertEqual(
            core_scheduler.builder_evidence({"providerInstanceId": "x", "model": "m"}, [{"executedModel": "exec/m1"}]),
            ["exec/m1"],
        )
        self.assertEqual(
            core_scheduler.builder_evidence(
                {"providerInstanceId": "router", "model": "task/standard"},
                [],
                read_chain=lambda r: ["p1/m1", "p2/forbidden-x"],
                excluded_tokens=("FORBIDDEN",),
            ),
            [],
        )
        self.assertEqual(
            core_scheduler.builder_evidence(
                {"providerInstanceId": "any", "model": "task/standard"},
                [],
                read_chain=lambda r: ["p1/m1", "p2/m2"],
                excluded_tokens=("other",),
            ),
            ["p1/m1", "p2/m2"],
        )
        self.assertEqual(
            core_scheduler.builder_evidence(
                {"providerInstanceId": "specialAgent", "model": "m-raw"},
                [],
                instance_aliases={"specialAgent": "aliased"},
            ),
            ["aliased"],
        )
        self.assertEqual(core_scheduler.builder_evidence({"providerInstanceId": "", "model": "m"}, []), [])

        cat = _sample_catalog()
        chain_id = lambda m: core_scheduler.identity({"instanceId": "sub", "model": m})
        router = cat["build"][4]
        self.assertEqual(core_scheduler.entry_identities(router, chain_identity_fn=chain_id), {"sub:m1", "sub:morph-legacy", "sub:m2"})
        self.assertEqual(core_scheduler.entry_identities(router), {"router:standard"})

        known = core_scheduler.known_identities(
            cat,
            entry_identities_fn=lambda e: core_scheduler.entry_identities(e, chain_identity_fn=chain_id),
            exclude_key_fn=lambda k: "morph" in k,
        )
        self.assertIn("inst-a:model-1", known)
        self.assertIn("sub:m1", known)
        self.assertIn("router:deep", known)
        self.assertFalse(any("morph" in k for k in known))

        entries_fn = lambda name: cat[name]
        self.assertEqual(
            core_scheduler.selection_of("inst-a:model-1", entries_fn=entries_fn, chain_identity_fn=chain_id, chain_instance="sub"),
            cat["build"][0]["selection"],
        )
        self.assertEqual(
            core_scheduler.selection_of("sub:m2", entries_fn=entries_fn, chain_identity_fn=chain_id, chain_instance="sub"),
            {"instanceId": "sub", "model": "p2/m2"},
        )
        self.assertEqual(
            core_scheduler.selection_of("ghost:m9", entries_fn=entries_fn, chain_identity_fn=chain_id, chain_instance="sub"),
            {"instanceId": "ghost", "model": "m9"},
        )

        providers = {"antigravity": "ag-prov"}
        exc = lambda v: "morph" in str(v)
        spec_fn = lambda e: core_scheduler.provider_spec(e, providers, exclude_fn=exc)
        self.assertEqual(spec_fn(cat["build"][0]), "prov-a/model-1")
        self.assertEqual(spec_fn(cat["build"][1]), "ag-prov/gemini-x")
        self.assertIsNone(spec_fn(cat["build"][2]))
        self.assertIsNone(spec_fn(cat["build"][3]))

        in_order_fn = lambda ln, task_type=None: core_scheduler.in_order(ln, task_type=task_type, table=cat)
        self.assertEqual(
            core_scheduler.route_specs("build", "quick", in_order_fn=in_order_fn, spec_fn=spec_fn, exclude_fn=exc),
            ["ag-prov/gemini-x", "prov-a/model-1", "p1/m1"],
        )
        self.assertEqual(
            core_scheduler.route_specs("build", "deep", in_order_fn=in_order_fn, spec_fn=spec_fn, exclude_fn=exc),
            ["prov-a/model-1", "ag-prov/gemini-x", "p2/m2", "p1/m1"],
        )
        self.assertEqual(
            core_scheduler.route_identities("build", entries_fn=entries_fn, spec_fn=spec_fn, chain_identity_fn=chain_id, exclude_fn=exc),
            {
                "prov-a/model-1": "inst-a:model-1",
                "ag-prov/gemini-x": "antigravity:gemini-x",
                "p1/m1": "sub:m1",
                "p2/m2": "sub:m2",
            },
        )


class CoreSchedulerModelsCMonkeypatchAndParityProof(unittest.TestCase):
    def test_models_monkeypatch_seams_and_end_to_end_blocked_flow(self) -> None:
        with mock.patch.object(models.time, "time", return_value=500.0), \
             mock.patch.object(models, "MANUAL_BLOCK_SECONDS", 120):
            self.assertEqual(models.expiry({"by": "manual"}), 620.0)
            self.assertTrue(models.ended_cooldown({"cooldown": True}, 620.0))

        with mock.patch.object(models, "router_chain", return_value=["prov/safe-m"]) as m_rc:
            self.assertEqual(models.builder_evidence({"providerInstanceId": "router", "model": "task/standard"}, []), ["prov/safe-m"])
            m_rc.assert_called_once_with("task/standard")
        self.assertEqual(models.builder_evidence({"providerInstanceId": "claudeAgent", "model": "opus"}, []), ["claude"])

        cat = _sample_catalog()
        with mock.patch.object(models, "load", return_value=cat), \
             mock.patch.object(models, "entries", side_effect=lambda name, table=None: (cat if table is None else table)[name]):
            self.assertEqual(models.selection_of("pi:m1"), {"instanceId": "pi", "model": "p1/m1"})
            self.assertEqual(models.pi_routes("deep"), ["prov-a/model-1", "antigravity-acp/gemini-x", "p2/m2", "p1/m1"])
            self.assertEqual(
                models.pi_identities(),
                {
                    "prov-a/model-1": "inst-a:model-1",
                    "antigravity-acp/gemini-x": "antigravity:gemini-x",
                    "p1/m1": "pi:m1",
                    "morph/morph-legacy": "pi:morph-legacy",
                    "p2/m2": "pi:m2",
                },
            )
            self.assertIn("pi:m1", models.known_identities())
            self.assertFalse(any("morph" in k for k in models.known_identities()))

        with mock.patch.object(models, "blocked_identities", return_value={"inst-a:model-1"}) as m_bi:
            self.assertTrue(models.is_blocked({"instanceId": "inst-a", "model": "prov-a/model-1"}))
            m_bi.assert_called_once()

        with tempfile.TemporaryDirectory(prefix="core-scheduler-models-c-io-") as tmp:
            qdir = Path(tmp)
            cat_file = qdir / "models.json"
            cat_file.write_text(json.dumps(cat), encoding="utf-8")
            with mock.patch.dict(os.environ, {"COORDQ_DIR": tmp, "COORDINATOR_MODELS": str(cat_file)}):
                sel = {"instanceId": "inst-a", "model": "prov-a/model-1"}
                self.assertEqual(models.cool_provider(sel, now=1000, reason="429"), 180)
                self.assertEqual(models.cool_provider(sel, now=1060), 120.0)
                self.assertEqual(models.extend_cooldown(sel, now=1060), 360)
                self.assertEqual(models.due_cooldown_probes(now=1419), [])
                self.assertEqual(models.due_cooldown_probes(now=1420), ["inst-a:model-1"])
                models.block_provider({"instanceId": "antigravity", "model": "gemini-x"}, expires_at=2000, now=1000, reason="quota")
                self.assertEqual(models.stale_blocks(200, now=1300), ["antigravity:gemini-x", "inst-a:model-1"])
                err = StringIO()
                with redirect_stderr(err):
                    self.assertEqual(models.blocked_identities(), set())
                self.assertIn("dropped expired block", err.getvalue())

    def test_script_mode_and_source_file_loader_import_parity(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        probe = (
            "import importlib.util, sys\n"
            "from importlib.machinery import SourceFileLoader\n"
            "from pathlib import Path\n"
            f"script = Path({str(MODELS_FILE)!r})\n"
            "bin_dir = str(script.resolve().parent)\n"
            "sys.path[:] = [p for p in sys.path if p and str(Path(p).resolve()) != bin_dir]\n"
            "loader = SourceFileLoader('models_c_under_test', str(script))\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            "cs = sys.modules['core_scheduler']\n"
            f"for name in {DIRECT_REEXPORTS!r}:\n"
            "    assert getattr(mod, name) is getattr(cs, name), name\n"
            "assert mod.moment('1970-01-01T00:02:40Z') == 160.0\n"
            "assert mod._cooldown_delay(3, 180, 900) == 720\n"
            "print('loader-ok')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-I", "-c", probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "loader-ok")

        script_env = {**env, "PYTHONPATH": str(BIN_DIR)}
        script_probe = (
            "import core_scheduler, models\n"
            f"assert all(getattr(models, n) is getattr(core_scheduler, n) for n in {DIRECT_REEXPORTS!r})\n"
            "assert models.expiry({'until': '1970-01-01T00:02:40Z'}) == 160.0\n"
            "print('script-ok')\n"
        )
        proc2 = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(BIN_DIR),
            env=script_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(proc2.stdout.strip(), "script-ok")


if __name__ == "__main__":
    unittest.main()
