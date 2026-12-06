"""Proof that dead coordstart is purged and test-only turn_summary.py is relocated to tests/."""

from __future__ import annotations

import ast
import contextlib
import importlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator
from scripts import part_map_check
from tests import test_design_matrix, test_frdp_baseline

REMOVED_NAMES = ("coordstart", "turn_summary")


def _iter_runtime_files() -> list[Path]:
    files: list[Path] = [ROOT / "install_coordinator.py"]
    for directory in (ROOT / "coordinator", ROOT / "scripts"):
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            files.append(path)
    return files


class TestCoordstartAndTurnSummaryRelocated(unittest.TestCase):
    def test_old_paths_removed_and_turn_summary_relocated_to_tests(self):
        self.assertFalse(
            (ROOT / "coordinator/bin/coordstart").exists(),
            "coordinator/bin/coordstart must be purged",
        )
        self.assertFalse(
            (ROOT / "coordinator/bin/turn_summary.py").exists(),
            "coordinator/bin/turn_summary.py must not remain under coordinator/bin/",
        )
        self.assertTrue(
            (ROOT / "tests/turn_summary_proof.py").is_file(),
            "tests/turn_summary_proof.py must exist under tests/",
        )

    def test_metadata_and_docs_exclude_purged_and_relocated_entries(self):
        for meta_rel in ("coordinator/PARTS.md", "policy/fr_dp.json", "scripts/part_map_check.py"):
            text = (ROOT / meta_rel).read_text(encoding="utf-8")
            for name in REMOVED_NAMES:
                self.assertNotIn(name, text, f"{meta_rel} still references {name}")

        readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("coordstart", readme_text)

    def test_zero_non_test_runtime_references_and_installer_excludes_both(self):
        design_matrix_path = (ROOT / "scripts/design_matrix.py").resolve()
        for path in _iter_runtime_files():
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("coordstart", text, f"{path} still references coordstart")
            if path.resolve() == design_matrix_path:
                tree = ast.parse(text, filename=str(path))
                tiers_lines: set[int] = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign):
                        if any(isinstance(t, ast.Name) and t.id == "TIERS" for t in node.targets):
                            tiers_lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
                for lineno, line in enumerate(text.splitlines(), start=1):
                    if "turn_summary" in line:
                        self.assertIn(
                            lineno,
                            tiers_lines,
                            f"{path}:{lineno} references turn_summary outside inert TIERS lookup",
                        )
            else:
                self.assertNotIn("turn_summary", text, f"{path} still references turn_summary")

        with tempfile.TemporaryDirectory() as tmp:
            planned = install_coordinator.plan(ROOT, Path(tmp))
            installed_names = {dest.name for _, dest, _ in planned}
            self.assertNotIn("coordstart", installed_names)
            self.assertNotIn("turn_summary.py", installed_names)
            self.assertNotIn("turn_summary_proof.py", installed_names)

    def test_relocated_turn_summary_imports_and_runs_cli_cleanly(self):
        mod = importlib.import_module("tests.turn_summary_proof")
        for attr in ("extract_questions", "build_summary", "cmd_summarize", "cmd_check", "cmd_report", "main"):
            self.assertTrue(callable(getattr(mod, attr, None)), attr)

        sample = (
            "Completed verification checks cleanly on the worker branch.\n"
            "Should we merge this change now?\n"
        )
        summary_text, points, questions = mod.build_summary(sample)
        self.assertEqual(questions, ["Should we merge this change now?"])
        self.assertTrue(points)
        self.assertIn("Should we merge this change now?", summary_text)

        help_proc = subprocess.run(
            [sys.executable, str(ROOT / "tests/turn_summary_proof.py"), "--help"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("summarize", help_proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / "full.txt"
            summary = Path(tmp) / "summary.txt"
            store = Path(tmp) / "store"
            full.write_text(sample, encoding="utf-8")

            sum_proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tests/turn_summary_proof.py"),
                    "summarize",
                    "--tab",
                    "t99",
                    "--turn",
                    "1",
                    "--full",
                    str(full),
                    "--store",
                    str(store),
                    "--summary-out",
                    str(summary),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(sum_proc.returncode, 0, sum_proc.stderr)
            payload = json.loads(sum_proc.stdout)
            self.assertEqual(payload["questions_in_full"], 1)
            self.assertEqual(payload["questions_in_summary"], 1)

            chk_proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tests/turn_summary_proof.py"),
                    "check",
                    "--full",
                    str(full),
                    "--summary",
                    str(summary),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(chk_proc.returncode, 0, chk_proc.stdout + chk_proc.stderr)
            self.assertIn("status=PASS", chk_proc.stdout)

    def test_part_map_design_matrix_and_frdp_baseline_pass(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = part_map_check.main([])
        self.assertEqual(rc, 0)
        rendered = out.getvalue()
        self.assertIn("77 files", rendered)
        self.assertIn("0 unowned", rendered)

        suite = unittest.TestSuite([
            test_design_matrix.DesignMatrixTests("test_baseline_can_only_shrink"),
            test_frdp_baseline.FrdpBaselineTests("test_baseline_can_only_shrink"),
        ])
        result = unittest.TestResult()
        suite.run(result)
        self.assertTrue(result.wasSuccessful(), f"errors={result.errors} failures={result.failures}")


if __name__ == "__main__":
    unittest.main()
