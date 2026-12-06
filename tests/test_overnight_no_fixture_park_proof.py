"""Proof tests for Stage 2 Wave 5 D4 purge of dead cmd_fixture_park and park --fixture."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OVERNIGHT_PATH = ROOT / "coordinator" / "overnight" / "overnight"


def _load_overnight():
    loader = importlib.machinery.SourceFileLoader("overnight_no_fixture_park_proof", str(OVERNIGHT_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(OVERNIGHT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


class TestOvernightNoFixtureParkProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.overnight = _load_overnight()
        cls.source = OVERNIGHT_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source, filename=str(OVERNIGHT_PATH))
        cls.defined_funcs = {
            node.name
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def test_cmd_fixture_park_absent_from_ast_source_and_module(self):
        self.assertNotIn("cmd_fixture_park", self.defined_funcs)
        self.assertNotIn("cmd_fixture_park", self.source)
        self.assertFalse(hasattr(self.overnight, "cmd_fixture_park"))

    def test_park_help_omits_fixture_flag(self):
        proc = _run_cli("park", "--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("--fixture", proc.stdout)
        self.assertIn("--root", proc.stdout)
        self.assertIn("--dry-run", proc.stdout)
        self.assertIn("--deadline", proc.stdout)

    def test_park_rejects_fixture_flag_cleanly(self):
        proc = _run_cli("park", "--fixture", "nonexistent.json")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unrecognized arguments: --fixture", proc.stderr)

    def test_park_cycle_invokes_cmd_park_without_fixture_attr(self):
        captured: list[object] = []

        def fake_cmd_park(args):
            captured.append(args)
            return 0

        with mock.patch.object(self.overnight, "cmd_park", side_effect=fake_cmd_park):
            self.overnight.park_cycle(Path("/tmp/unused-park-root"), 9999999999.0)

        self.assertEqual(len(captured), 1)
        self.assertFalse(hasattr(captured[0], "fixture"))
        self.assertFalse(captured[0].dry_run)

    def test_run_stall_fixture_remains_intact(self):
        self.assertIn("run_stall_fixture", self.defined_funcs)
        self.assertTrue(callable(getattr(self.overnight, "run_stall_fixture", None)))


if __name__ == "__main__":
    unittest.main()
