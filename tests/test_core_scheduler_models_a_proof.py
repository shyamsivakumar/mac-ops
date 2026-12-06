from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from coordinator.bin import core_scheduler, models
from scripts import design_matrix
from tests.case_core_names_no_backend import BACKEND

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "coordinator/bin"
CORE_SCHEDULER_FILE = BIN_DIR / "core_scheduler.py"
MODELS_FILE = BIN_DIR / "models.py"

MIGRATED_CONSTANTS = (
    "LISTS",
    "ROUTER_INSTANCE",
    "ROUTE_PREFIX",
    "DEFAULT_CHAIN",
)

MIGRATED_DEFS = (
    "ModelsError",
    "nonempty_string",
    "validate",
    "reject_constant",
    "is_router",
    "validate_router",
    "chain_of",
    "router_route",
    "route_of",
    "selection_for",
    "chain_models",
    "_executed_models",
    "read_json",
    "identity",
    "same_selection",
)

ALL_ALIASED_SYMBOLS = MIGRATED_CONSTANTS + MIGRATED_DEFS

BLOCKED_WRITERS = (
    "write_blocked",
    "block_provider",
    "cool_provider",
    "unblock",
    "probe_started",
)

PROVIDER_TOKENS = re.compile(r"\b(?:amp|t3|claude|codex|orb|pi)\b", re.IGNORECASE)


def _sample_catalog(extra_build: list[dict[str, object]] | None = None) -> dict[str, object]:
    base_entry = {
        "id": "alpha",
        "vendor": "acme",
        "selection": {"instanceId": "inst-a", "model": "vendor/model-a"},
    }
    return {
        "build": [base_entry, *(extra_build or [])],
        "fix": [base_entry],
        "review": [base_entry],
        "panel": [base_entry],
    }


class CoreSchedulerModelsADelegationProof(unittest.TestCase):
    def test_models_delegates_all_slice4a_symbols_and_drops_duplicate_bodies(self) -> None:
        self.assertIs(models.core_scheduler, core_scheduler)
        for name in ALL_ALIASED_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(core_scheduler, name), f"core_scheduler missing {name}")
                self.assertIs(getattr(models, name), getattr(core_scheduler, name))
        self.assertTrue(hasattr(core_scheduler, "read_router_chain"))

        tree = ast.parse(MODELS_FILE.read_text(encoding="utf-8"))
        top_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        duplicated = sorted(set(MIGRATED_DEFS) & set(top_defs))
        self.assertEqual(duplicated, [], f"duplicate Slice 4a defs still in models.py: {duplicated}")

        rc_node = top_defs.get("router_chain")
        self.assertIsInstance(rc_node, ast.FunctionDef)
        assert isinstance(rc_node, ast.FunctionDef)
        self.assertEqual(len(rc_node.body), 1)
        rc_src = ast.unparse(rc_node)
        self.assertIn("core_scheduler.read_router_chain", rc_src)
        self.assertNotIn("re.search", rc_src)
        self.assertNotIn("json.loads", rc_src)

        for writer in BLOCKED_WRITERS:
            with self.subTest(writer=writer):
                self.assertIn(writer, top_defs)
                self.assertFalse(hasattr(core_scheduler, writer))

    def test_core_scheduler_remains_stdlib_only_and_backend_name_free(self) -> None:
        source = CORE_SCHEDULER_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])

        forbidden = {
            "subprocess", "urllib", "http", "socket",
            "core_store", "core_policy", "quota", "models", "route", "coordq",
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
            self.assertIsNone(BACKEND.search(line), f"backend match at core_scheduler.py:{lineno}: {line}")

        slice_start = source.index("LISTS:")
        slice_text = source[slice_start:]
        self.assertIsNone(
            PROVIDER_TOKENS.search(slice_text),
            f"provider token leaked into Slice 4a of core_scheduler.py: {PROVIDER_TOKENS.findall(slice_text)}",
        )
        self.assertNotIn("t3", (core_scheduler.is_router.__doc__ or "").lower())


class CoreSchedulerModelsAFunctionalProof(unittest.TestCase):
    def test_primitives_identity_same_selection_and_executed_models(self) -> None:
        self.assertTrue(core_scheduler.nonempty_string("ok"))
        for bad in ("", None, 0, 1, True, ["a"], {"a": 1}):
            self.assertFalse(core_scheduler.nonempty_string(bad))

        for tok in ("NaN", "Infinity", "-Infinity"):
            with self.assertRaises(ValueError):
                core_scheduler.reject_constant(tok)

        self.assertEqual(core_scheduler.identity({"instanceId": "inst", "model": "prov/m1"}), "inst:m1")
        self.assertEqual(core_scheduler.identity({"instanceId": "inst", "model": "m1"}), "inst:m1")
        for bad_sel in (None, "inst:m1", {}, {"instanceId": "inst"}, {"model": "m1"}, {"instanceId": "", "model": "m1"}):
            self.assertEqual(core_scheduler.identity(bad_sel), "")

        sel_a = {"instanceId": "inst", "model": "prov/m1"}
        sel_b = {"instanceId": "inst", "model": "m1"}
        self.assertTrue(core_scheduler.same_selection(sel_a, dict(sel_a)))
        self.assertFalse(core_scheduler.same_selection(sel_a, sel_b))
        self.assertFalse(core_scheduler.same_selection(sel_a, None))
        self.assertFalse(core_scheduler.same_selection({"instanceId": "", "model": "m"}, {"instanceId": "", "model": "m"}))

        nested = {
            "executedModel": "prov/top",
            "steps": [
                {"executedModel": ""},
                {"executedModel": 7},
                {"executedModel": "prov/step1", "nested": [{"executedModel": "prov/step2"}]},
            ],
        }
        self.assertEqual(core_scheduler._executed_models(nested), ["prov/top", "prov/step1", "prov/step2"])
        self.assertEqual(core_scheduler._executed_models(None), [])

    def test_validate_and_router_chain_helpers(self) -> None:
        router_entry = {
            "id": "r1",
            "vendor": "multi",
            "selection": {"instanceId": "router", "model": "task/standard"},
            "leads": ["quick"],
            "only": ["standard", "quick", "risky"],
            "maxConcurrent": 2,
            "chains": {
                "standard": ["p1/m1", "p2/m2"],
                "deep": ["p2/m2", "p3/m3"],
            },
            "routes": {"standard": "standard", "risky": "deep"},
        }
        valid = _sample_catalog([router_entry])
        self.assertIs(core_scheduler.validate(valid), valid)

        self.assertTrue(core_scheduler.is_router(router_entry))
        self.assertFalse(core_scheduler.is_router({"selection": {"instanceId": "other", "model": "m"}}))
        self.assertFalse(core_scheduler.is_router("not-a-dict"))

        self.assertEqual(core_scheduler.chain_of(router_entry, "risky"), "deep")
        self.assertEqual(core_scheduler.chain_of(router_entry, "unknown"), "standard")
        self.assertEqual(core_scheduler.chain_of(router_entry, None), "standard")
        self.assertEqual(core_scheduler.route_of(router_entry, "risky"), "task/deep")
        self.assertEqual(core_scheduler.route_of(router_entry), "task/standard")
        self.assertEqual(core_scheduler.router_route({"model": "task/deep"}), "deep")
        self.assertIsNone(core_scheduler.router_route({"model": "plain"}))
        self.assertIsNone(core_scheduler.router_route(None))

        routed_sel = core_scheduler.selection_for(router_entry, "risky")
        self.assertEqual(routed_sel, {"instanceId": "router", "model": "task/deep"})
        self.assertEqual(router_entry["selection"]["model"], "task/standard")
        plain_entry = valid["build"][0]  # type: ignore[index]
        self.assertIs(core_scheduler.selection_for(plain_entry, "risky"), plain_entry["selection"])

        self.assertEqual(core_scheduler.chain_models(router_entry), ["p1/m1", "p2/m2", "p3/m3"])

        bad_catalogs: list[object] = [
            [],
            {**_sample_catalog(), "review": []},
            _sample_catalog([{"id": "alpha", "vendor": "acme", "selection": {"instanceId": "x", "model": "y"}}]),
            _sample_catalog([{"id": "b", "vendor": "acme", "selection": {"instanceId": "x", "model": "y"}, "leads": [""]}]),
            _sample_catalog([{"id": "b", "vendor": "acme", "selection": {"instanceId": "x", "model": "y"}, "maxConcurrent": True}]),
            _sample_catalog([{"id": "b", "vendor": "acme", "selection": {"instanceId": "x", "model": "y"}, "maxConcurrent": 0}]),
            _sample_catalog([{**router_entry, "chains": {}}]),
            _sample_catalog([{**router_entry, "chains": {"standard": []}}]),
            _sample_catalog([{**router_entry, "routes": {}}]),
            _sample_catalog([{**router_entry, "routes": {"risky": "missing"}}]),
            _sample_catalog([{**router_entry, "chains": {"deep": ["p1/m1"]}, "routes": {"risky": "deep"}}]),
        ]
        for broken in bad_catalogs:
            with self.subTest(broken=broken):
                with self.assertRaises(models.ModelsError):
                    models.validate(broken)

    def test_read_router_chain_and_read_json_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="core-scheduler-models-a-") as tmp:
            root = Path(tmp)
            router_ts = root / "task-router.ts"
            router_ts.write_text(
                'const ROUTES: Record<string, string[]> = {\n'
                '    build: ["provA/m1", "provB/m2",],\n'
                '    plain: ["no-slash"],\n'
                '    empty: [],\n'
                '    broken: ["provA/m1", bad],\n'
                '};\n',
                encoding="utf-8",
            )
            self.assertEqual(core_scheduler.read_router_chain("task/build", router_ts), ["provA/m1", "provB/m2"])
            for bad_route in ("build", "task/plain", "task/empty", "task/broken", "task/unknown", None, 42):
                with self.subTest(route=bad_route):
                    self.assertIsNone(core_scheduler.read_router_chain(bad_route, router_ts))

            self.assertIsNone(core_scheduler.read_router_chain("task/build", root / "missing.ts"))
            bad_utf8 = root / "bad.ts"
            bad_utf8.write_bytes(b"\xff\xfe")
            self.assertIsNone(core_scheduler.read_router_chain("task/build", bad_utf8))

            with mock.patch.object(models, "ROUTER_SOURCE", str(router_ts)):
                self.assertEqual(models.router_chain("task/build"), ["provA/m1", "provB/m2"])

            good_json = root / "good.json"
            good_json.write_text('{"ok": 1}', encoding="utf-8")
            self.assertEqual(core_scheduler.read_json(good_json), {"ok": 1})

            with self.assertRaises(FileNotFoundError):
                core_scheduler.read_json(root / "absent.json")

            nan_json = root / "nan.json"
            nan_json.write_text('{"x": NaN}', encoding="utf-8")
            with self.assertRaises(core_scheduler.ModelsError):
                core_scheduler.read_json(nan_json)

            bad_json = root / "bad.json"
            bad_json.write_text("{", encoding="utf-8")
            with self.assertRaises(core_scheduler.ModelsError):
                core_scheduler.read_json(bad_json)

            with self.assertRaises(core_scheduler.ModelsError):
                core_scheduler.read_json(root)


class CoreSchedulerModelsAImportParityProof(unittest.TestCase):
    def test_source_file_loader_and_script_mode_import_parity(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        probe = (
            "import importlib.util, sys\n"
            "from importlib.machinery import SourceFileLoader\n"
            "from pathlib import Path\n"
            f"script = Path({str(MODELS_FILE)!r})\n"
            "bin_dir = str(script.resolve().parent)\n"
            "sys.path[:] = [p for p in sys.path if p and str(Path(p).resolve()) != bin_dir]\n"
            "assert bin_dir not in sys.path\n"
            "loader = SourceFileLoader('models_under_test', str(script))\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            "cs = sys.modules['core_scheduler']\n"
            f"for name in {ALL_ALIASED_SYMBOLS!r}:\n"
            "    assert getattr(mod, name) is getattr(cs, name), name\n"
            "print(mod.identity({'instanceId': 'x', 'model': 'p/m'}))\n"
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
        self.assertEqual(proc.stdout.strip(), "x:m")

        script_env = {**env, "PYTHONPATH": str(BIN_DIR)}
        script_probe = (
            "import core_scheduler, models; "
            f"assert all(getattr(models, n) is getattr(core_scheduler, n) for n in {ALL_ALIASED_SYMBOLS!r}); "
            "print(models.route_of({'routes': {'risky': 'deep'}}, 'risky'))"
        )
        script_proc = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(BIN_DIR),
            env=script_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(script_proc.returncode, 0, script_proc.stderr)
        self.assertEqual(script_proc.stdout.strip(), "task/deep")

    def test_design_matrix_records_models_to_core_scheduler_without_violations(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/models.py")), 1)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_scheduler.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/models.py"), Path("coordinator/bin/core_scheduler.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertFalse(
            any("core_scheduler" in f for f in findings),
            f"unexpected core_scheduler violations: {sorted(findings)}",
        )


if __name__ == "__main__":
    unittest.main()
