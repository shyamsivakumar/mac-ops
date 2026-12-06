"""Proof that live_smoke.py is relocated to tests/live_smoke_proof.py and remains runnable."""

from __future__ import annotations

import ast
import contextlib
import importlib
from importlib.machinery import SourceFileLoader
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator
from scripts import part_map_check
from tests import test_design_matrix, test_frdp_baseline


def _load_overnight_module():
    path = ROOT / "coordinator/overnight/overnight"
    loader = SourceFileLoader("overnight_live_smoke_proof_mod", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TestLiveSmokeRelocated(unittest.TestCase):
    def test_old_path_removed_and_relocated_to_tests(self):
        self.assertFalse(
            (ROOT / "coordinator/overnight/live_smoke.py").exists(),
            "coordinator/overnight/live_smoke.py must not remain under coordinator/overnight/",
        )
        self.assertTrue(
            (ROOT / "tests/live_smoke_proof.py").is_file(),
            "tests/live_smoke_proof.py must exist under tests/",
        )

    def test_relocated_module_importable_resolves_root_and_runs_fixture(self):
        live_smoke_proof = importlib.import_module("tests.live_smoke_proof")
        self.assertEqual(live_smoke_proof.ROOT, ROOT)
        self.assertEqual(set(live_smoke_proof.COMMANDS), {"main", "github", "t3"})
        live_smoke_proof.fixture()

    def test_zero_runtime_imports_and_policy_metadata_updated(self):
        runtime_files: list[Path] = [ROOT / "install_coordinator.py"]
        for directory in (ROOT / "coordinator/bin", ROOT / "coordinator/overnight"):
            for path in sorted(directory.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix == ".py" or (
                    path.suffix == ""
                    and path.read_bytes().startswith(b"#!")
                    and b"python" in path.read_bytes().splitlines()[0]
                ):
                    runtime_files.append(path)
        for path in runtime_files:
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("live_smoke", alias.name.split("."), f"{path} still imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod_parts = set((node.module or "").split("."))
                    name_parts = {alias.name for alias in node.names}
                    self.assertNotIn("live_smoke", mod_parts | name_parts, f"{path} still imports live_smoke")

        for meta_rel in ("policy/fr_dp.json", "coordinator/PARTS.md"):
            text = (ROOT / meta_rel).read_text(encoding="utf-8")
            self.assertNotIn("live_smoke", text, f"{meta_rel} still references live_smoke")

        with tempfile.TemporaryDirectory() as tmp:
            planned = install_coordinator.plan(ROOT, Path(tmp))
            installed_names = {dest.name for _, dest, _ in planned}
            self.assertNotIn("live_smoke.py", installed_names)
            self.assertIn("live_smoke_proof.py", installed_names)

    def test_overnight_live_smoke_loader_paths_and_cli_dispatch(self):
        overnight = _load_overnight_module()
        prev_mod = sys.modules.get("live_smoke")
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td).resolve()
                script = root / "coordinator/overnight/overnight"
                script.parent.mkdir(parents=True)
                script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                proof = root / "tests/live_smoke_proof.py"
                proof.parent.mkdir(parents=True)
                proof.write_text("def main():\n    return ('checkout', __name__)\n", encoding="utf-8")

                with mock.patch.object(overnight, "__file__", str(script)):
                    self.assertEqual(overnight._run_live_smoke(), ("checkout", "live_smoke"))
                    self.assertEqual(Path(sys.modules["live_smoke"].__file__).resolve(), proof.resolve())

                installed_sibling = script.parent / "live_smoke_proof.py"
                installed_sibling.write_text("def main():\n    return ('installed', __name__)\n", encoding="utf-8")
                with mock.patch.object(overnight, "__file__", str(script)):
                    self.assertEqual(overnight._run_live_smoke(), ("installed", "live_smoke"))
                    self.assertEqual(Path(sys.modules["live_smoke"].__file__).resolve(), installed_sibling.resolve())

                legacy_sibling = script.parent / "live_smoke.py"
                legacy_sibling.write_text("def main():\n    return ('legacy', __name__)\n", encoding="utf-8")
                with mock.patch.object(overnight, "__file__", str(script)):
                    self.assertEqual(overnight._run_live_smoke(), ("legacy", "live_smoke"))

            with tempfile.TemporaryDirectory() as td:
                root = Path(td).resolve()
                script = root / "coordinator/overnight/overnight"
                script.parent.mkdir(parents=True)
                script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                with mock.patch.object(overnight, "__file__", str(script)):
                    with self.assertRaises(FileNotFoundError) as ctx:
                        overnight._run_live_smoke()
                self.assertIn("live_smoke_proof.py", str(ctx.exception))

                broken = root / "tests/live_smoke_proof.py"
                broken.parent.mkdir(parents=True)
                broken.write_text("raise RuntimeError('broken live smoke')\n", encoding="utf-8")
                sys.modules.pop("live_smoke", None)
                with mock.patch.object(overnight, "__file__", str(script)):
                    with self.assertRaisesRegex(RuntimeError, "broken live smoke"):
                        overnight._run_live_smoke()
                self.assertNotIn("live_smoke", sys.modules)

            stub = mock.MagicMock(return_value=0)
            with mock.patch.object(sys, "argv", ["overnight", "selftest", "--live"]), \
                    mock.patch.object(overnight, "_run_live_smoke", stub):
                self.assertEqual(overnight.main(), 0)
            stub.assert_called_once()
        finally:
            if prev_mod is None:
                sys.modules.pop("live_smoke", None)
            else:
                sys.modules["live_smoke"] = prev_mod

    def test_part_map_design_matrix_and_frdp_baseline_pass(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = part_map_check.main([])
        self.assertEqual(rc, 0)
        self.assertIn("0 unowned", out.getvalue())

        suite = unittest.TestSuite([
            test_design_matrix.DesignMatrixTests("test_baseline_can_only_shrink"),
            test_frdp_baseline.FrdpBaselineTests("test_baseline_can_only_shrink"),
        ])
        result = unittest.TestResult()
        suite.run(result)
        self.assertTrue(result.wasSuccessful(), f"errors={result.errors} failures={result.failures}")


if __name__ == "__main__":
    unittest.main()
