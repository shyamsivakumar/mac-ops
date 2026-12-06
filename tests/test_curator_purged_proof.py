"""Proof that the dead zero-caller coordinator/bin/curator CLI is purged."""

from __future__ import annotations

import ast
import contextlib
import io
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import part_map_check
from tests import test_design_matrix, test_frdp_baseline


class TestCuratorPurged(unittest.TestCase):
    def test_curator_cli_file_removed(self):
        curator_path = ROOT / "coordinator/bin/curator"
        self.assertFalse(
            curator_path.exists() or curator_path.is_symlink(),
            "coordinator/bin/curator must not remain in the repository",
        )

    def test_zero_live_curator_references_in_coordinator(self):
        coordinator_dir = ROOT / "coordinator"
        for path in sorted(coordinator_dir.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            raw = path.read_bytes()
            text = raw.decode("utf-8", errors="ignore")
            self.assertNotIn(
                "curator",
                text.lower(),
                f"{path.relative_to(ROOT)} still references curator",
            )
            first_line = raw.splitlines()[0] if raw else b""
            if path.suffix == ".py" or (
                path.suffix == "" and first_line.startswith(b"#!") and b"python" in first_line
            ):
                tree = ast.parse(raw, filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertNotIn(
                                "curator",
                                alias.name.split("."),
                                f"{path.relative_to(ROOT)} still imports {alias.name}",
                            )
                    elif isinstance(node, ast.ImportFrom):
                        mod_parts = set((node.module or "").split("."))
                        name_parts = {alias.name for alias in node.names}
                        self.assertNotIn(
                            "curator",
                            mod_parts | name_parts,
                            f"{path.relative_to(ROOT)} still imports curator",
                        )

    def test_policy_and_part_map_metadata_purged(self):
        fr_dp = json.loads((ROOT / "policy/fr_dp.json").read_text(encoding="utf-8"))
        self.assertNotIn("curator", fr_dp["Cards"]["units"])
        self.assertNotIn("curator", json.dumps(fr_dp).lower())

        baseline = json.loads((ROOT / "policy/design_matrix_baseline.json").read_text(encoding="utf-8"))
        self.assertNotIn("bin/curator", baseline["writer decisions.json"])
        self.assertNotIn("curator", json.dumps(baseline).lower())

        parts_md = (ROOT / "coordinator/PARTS.md").read_text(encoding="utf-8")
        self.assertNotIn("curator", parts_md.lower())

    def test_part_map_design_matrix_and_frdp_baseline_pass(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = part_map_check.main([])
        self.assertEqual(rc, 0)
        self.assertIn("0 unowned", out.getvalue())
        self.assertIn("callers match the graph", out.getvalue())

        suite = unittest.TestSuite([
            test_design_matrix.DesignMatrixTests("test_baseline_can_only_shrink"),
            test_frdp_baseline.FrdpBaselineTests("test_baseline_can_only_shrink"),
        ])
        result = unittest.TestResult()
        suite.run(result)
        self.assertTrue(result.wasSuccessful(), f"errors={result.errors} failures={result.failures}")


if __name__ == "__main__":
    unittest.main()
