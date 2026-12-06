"""Proof that the dead zero-caller coordinator/bin/coordinator-refresh CLI is purged."""

from __future__ import annotations

import ast
import contextlib
import io
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import part_map_check
from tests import test_design_matrix, test_frdp_baseline


class TestCoordinatorRefreshPurged(unittest.TestCase):
    def test_coordinator_refresh_cli_file_removed(self) -> None:
        cli_path = ROOT / "coordinator/bin/coordinator-refresh"
        self.assertFalse(
            cli_path.exists() or cli_path.is_symlink(),
            "coordinator/bin/coordinator-refresh must not remain in the repository",
        )

    def test_zero_live_coordinator_refresh_references_in_coordinator(self) -> None:
        coordinator_dir = ROOT / "coordinator"
        for path in sorted(coordinator_dir.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            raw = path.read_bytes()
            text = raw.decode("utf-8", errors="ignore").lower()
            self.assertNotIn(
                "coordinator-refresh",
                text,
                f"{path.relative_to(ROOT)} still references coordinator-refresh",
            )
            self.assertNotIn(
                "coordinator_refresh",
                text,
                f"{path.relative_to(ROOT)} still references coordinator_refresh",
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
                                "coordinator_refresh",
                                alias.name.split("."),
                                f"{path.relative_to(ROOT)} still imports {alias.name}",
                            )
                    elif isinstance(node, ast.ImportFrom):
                        mod_parts = set((node.module or "").split("."))
                        name_parts = {alias.name for alias in node.names}
                        self.assertNotIn(
                            "coordinator_refresh",
                            mod_parts | name_parts,
                            f"{path.relative_to(ROOT)} still imports coordinator_refresh",
                        )

    def test_policy_and_part_map_metadata_purged(self) -> None:
        fr_dp = json.loads((ROOT / "policy/fr_dp.json").read_text(encoding="utf-8"))
        self.assertNotIn("coordinator-refresh", fr_dp["Schedule"]["units"])
        self.assertNotIn("coordinator-refresh", json.dumps(fr_dp).lower())
        self.assertNotIn("coordinator_refresh", json.dumps(fr_dp).lower())

        parts_md = (ROOT / "coordinator/PARTS.md").read_text(encoding="utf-8")
        self.assertNotIn("coordinator-refresh", parts_md.lower())
        self.assertNotIn("coordinator_refresh", parts_md.lower())

    def test_part_map_design_matrix_and_frdp_baseline_pass(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = part_map_check.main([])
        output = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("0 unowned", output)
        self.assertIn("callers match the graph", output)
        match = re.search(r"(\d+)\s+files", output)
        self.assertIsNotNone(match, f"expected tracked file count in part_map_check output: {output!r}")
        assert match is not None
        self.assertLessEqual(int(match.group(1)), 81)

        suite = unittest.TestSuite([
            test_design_matrix.DesignMatrixTests("test_baseline_can_only_shrink"),
            test_frdp_baseline.FrdpBaselineTests("test_baseline_can_only_shrink"),
        ])
        result = unittest.TestResult()
        suite.run(result)
        self.assertTrue(result.wasSuccessful(), f"errors={result.errors} failures={result.failures}")


if __name__ == "__main__":
    unittest.main()
