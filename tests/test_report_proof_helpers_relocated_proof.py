"""Proof that test-only history_store.py and journal_coverage.py are relocated to tests/."""

from __future__ import annotations

import ast
import contextlib
import importlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator
from scripts import part_map_check
from tests import test_design_matrix, test_frdp_baseline

RELOCATED_NAMES = ("history_store", "journal_coverage")


def _iter_python_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix == ".py":
            files.append(path)
            continue
        if path.suffix == "":
            raw = path.read_bytes()
            first = raw.splitlines()[0] if raw else b""
            if first.startswith(b"#!") and b"python" in first:
                files.append(path)
    return files


class TestReportProofHelpersRelocated(unittest.TestCase):
    def test_old_paths_removed_and_relocated_to_tests(self):
        for name in RELOCATED_NAMES:
            self.assertFalse(
                (ROOT / f"coordinator/bin/{name}.py").exists(),
                f"coordinator/bin/{name}.py must not remain under coordinator/bin/",
            )
            self.assertTrue(
                (ROOT / f"tests/{name}_proof.py").is_file(),
                f"tests/{name}_proof.py must exist under tests/",
            )

    def test_policy_and_part_map_exclude_relocated_helpers(self):
        for meta_rel in ("coordinator/PARTS.md", "policy/fr_dp.json"):
            text = (ROOT / meta_rel).read_text(encoding="utf-8")
            for name in RELOCATED_NAMES:
                self.assertNotIn(name, text, f"{meta_rel} still references {name}")

    def test_zero_runtime_imports_and_installer_excludes_relocated_helpers(self):
        runtime_files: list[Path] = [ROOT / "install_coordinator.py"]
        for directory in (ROOT / "coordinator", ROOT / "scripts"):
            runtime_files.extend(_iter_python_files(directory))

        forbidden = set(RELOCATED_NAMES)
        for path in runtime_files:
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = set(alias.name.split("."))
                        self.assertFalse(
                            parts & forbidden,
                            f"{path} still imports {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    mod_parts = set((node.module or "").split("."))
                    name_parts = {alias.name for alias in node.names}
                    self.assertFalse(
                        (mod_parts | name_parts) & forbidden,
                        f"{path} still imports from {node.module}",
                    )

        with tempfile.TemporaryDirectory() as tmp:
            planned = install_coordinator.plan(ROOT, Path(tmp))
            installed_names = {dest.name for _, dest, _ in planned}
            for name in RELOCATED_NAMES:
                self.assertNotIn(f"{name}.py", installed_names)
                self.assertNotIn(f"{name}_proof.py", installed_names)

    def test_relocated_modules_import_and_expose_public_callables(self):
        history_store_proof = importlib.import_module("tests.history_store_proof")
        journal_coverage_proof = importlib.import_module("tests.journal_coverage_proof")

        self.assertEqual(history_store_proof.VERSION, 1)
        self.assertTrue(callable(history_store_proof.query))
        for attr in ("summarize", "format_text", "main"):
            self.assertTrue(callable(getattr(journal_coverage_proof, attr, None)), attr)

        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp)
            now = time.time()
            month_file = jdir / time.strftime("events-%Y-%m.jsonl", time.gmtime(now))
            month_file.write_text(
                f'{{"event":"launched","ts":{now - 10},"repo":"o/demo","thread":"T-1"}}\n',
                encoding="utf-8",
            )
            rows = history_store_proof.query(
                "SELECT event, repo FROM journal",
                config={"historyStore": "off"},
                journal_dir=jdir,
                seshi_dir=jdir / "absent",
            )
            self.assertEqual(rows, [("launched", "o/demo")])

            def fake_run(cmd, capture_output=True, text=True, timeout=60):
                return subprocess.CompletedProcess(cmd, 0, "[]", "")

            with mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(jdir)}, clear=False):
                report = journal_coverage_proof.summarize(
                    days=1.0,
                    now=now,
                    run=fake_run,
                    repos=["o/demo"],
                )
            self.assertEqual(report["repos"]["o/demo"]["launches"], 1)
            self.assertIn("o/demo:", journal_coverage_proof.format_text(report))

        proc = subprocess.run(
            [sys.executable, str(ROOT / "tests/journal_coverage_proof.py"), "--help"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--days", proc.stdout)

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
