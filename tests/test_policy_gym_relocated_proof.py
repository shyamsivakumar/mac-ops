"""Proof that zero-runtime-caller policy_gym.py is relocated to tests/ and remains runnable."""

from __future__ import annotations

import ast
import contextlib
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
from tests import policy_gym_proof
from tests import test_design_matrix, test_frdp_baseline


class TestPolicyGymRelocated(unittest.TestCase):
    def test_old_path_removed_and_relocated_to_tests(self):
        self.assertFalse(
            (ROOT / "coordinator/bin/policy_gym.py").exists(),
            "coordinator/bin/policy_gym.py must not remain under coordinator/bin/",
        )
        self.assertTrue(
            (ROOT / "tests/policy_gym_proof.py").is_file(),
            "tests/policy_gym_proof.py must exist under tests/",
        )

    def test_zero_runtime_references_and_installer_excludes_policy_gym(self):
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
                        self.assertNotIn("policy_gym", alias.name.split("."), f"{path} still imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod_parts = set((node.module or "").split("."))
                    name_parts = {alias.name for alias in node.names}
                    self.assertNotIn("policy_gym", mod_parts | name_parts, f"{path} still imports policy_gym")

        for meta_rel in (
            "policy/fr_dp.json",
            "scripts/part_map_check.py",
            "scripts/design_matrix.py",
            "coordinator/PARTS.md",
        ):
            text = (ROOT / meta_rel).read_text(encoding="utf-8")
            self.assertNotIn("policy_gym", text, f"{meta_rel} still references policy_gym")

        with tempfile.TemporaryDirectory() as tmp:
            planned = install_coordinator.plan(ROOT, Path(tmp))
            installed_names = {dest.name for _, dest, _ in planned}
            self.assertNotIn("policy_gym.py", installed_names)
            self.assertNotIn("policy_gym_proof.py", installed_names)

    def test_relocated_module_resolves_repo_paths_and_runs_replay(self):
        self.assertEqual(policy_gym_proof.ROOT, ROOT)
        self.assertEqual(policy_gym_proof.DEFAULT_POLICY, ROOT / "policy/turn_cap.json")
        self.assertEqual(policy_gym_proof.DEFAULT_HISTORY, ROOT / "policy/history.jsonl")
        self.assertTrue(policy_gym_proof.DEFAULT_POLICY.is_file())
        self.assertTrue(policy_gym_proof.DEFAULT_HISTORY.is_file())

        thresholds = policy_gym_proof.load_policy(policy_gym_proof.DEFAULT_POLICY)
        self.assertEqual(len(thresholds), 3)
        self.assertEqual(policy_gym_proof.item_kind("command_execution", "git status"), "git")

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "runs.csv").write_text(
                "\n".join([
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-1 a,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:50:00Z,2026-11-25T11:00:00Z,MO-1 a,proj",
                    "run:h1,t2,1,p,failed,2026-11-26T01:00:00Z,2026-11-26T02:30:00Z,MO-2 b,proj",
                ]) + "\n",
                encoding="utf-8",
            )
            (d / "items.csv").write_text(
                "\n".join([
                    "run:d1,run_interrupt_request,completed,2026-11-25T10:45:00Z",
                    "run:h1,agent_message,completed,2026-11-26T01:10:00Z",
                ]) + "\n",
                encoding="utf-8",
            )
            (d / "caps.log").write_text(
                "- cap hit 2026-11-25T10:45Z | t3 | MO-1 a | run:d1 | 45.0 min\n",
                encoding="utf-8",
            )
            inc = d / "incumbent.json"
            cand = d / "candidate.json"
            hist = d / "history.jsonl"
            inc.write_text(
                json.dumps({"model_silence_seconds": None, "tool_silence_seconds": None, "wall_cap_seconds": 2700}),
                encoding="utf-8",
            )
            cand.write_text(
                json.dumps({"model_silence_seconds": 300, "tool_silence_seconds": 600, "wall_cap_seconds": None}),
                encoding="utf-8",
            )
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = policy_gym_proof.main([
                    "--incumbent", str(inc),
                    "--candidate", str(cand),
                    "--data", str(d),
                    "--history", str(hist),
                    "--gate",
                ])
            self.assertEqual(rc, 0, err.getvalue())
            self.assertIn("ACCEPT", out.getvalue())
            self.assertTrue(hist.is_file())

        proc = subprocess.run(
            [sys.executable, str(ROOT / "tests/policy_gym_proof.py"), "--help"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Replay policy/turn_cap.json", proc.stdout)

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
