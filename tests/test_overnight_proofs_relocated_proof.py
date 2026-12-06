"""Proof that non-runtime overnight proof harnesses are relocated to tests/ and remain runnable."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


class TestOvernightProofsRelocated(unittest.TestCase):
    def test_old_paths_removed_and_relocated_to_tests(self):
        relocated = (
            ("coordinator/overnight/proofs/item_failure.py", "tests/item_failure_proof.py"),
            ("coordinator/overnight/board_integrity.py", "tests/board_integrity_proof.py"),
            ("coordinator/overnight/script_results.py", "tests/script_results_proof.py"),
        )
        for old_rel, new_rel in relocated:
            self.assertFalse((ROOT / old_rel).exists(), f"{old_rel} must not remain under coordinator/overnight/")
            self.assertTrue((ROOT / new_rel).is_file(), f"{new_rel} must exist under tests/")
        proofs_dir = ROOT / "coordinator/overnight/proofs"
        self.assertEqual(
            [p for p in proofs_dir.rglob("*") if p.is_file() and "__pycache__" not in p.parts] if proofs_dir.exists() else [],
            [],
            "coordinator/overnight/proofs must contain no files",
        )

    def test_zero_runtime_references_remain(self):
        retired = {"item_failure", "board_integrity", "script_results"}
        runtime_files: list[Path] = [ROOT / "install_coordinator.py"]
        for directory in (ROOT / "coordinator/bin", ROOT / "coordinator/overnight"):
            for path in sorted(directory.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix == ".py" or (path.suffix == "" and path.read_bytes().startswith(b"#!") and b"python" in path.read_bytes().splitlines()[0]):
                    runtime_files.append(path)
        for path in runtime_files:
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = set(alias.name.split("."))
                        self.assertFalse(parts & retired, f"{path} still imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod_parts = set((node.module or "").split("."))
                    name_parts = {alias.name for alias in node.names}
                    self.assertFalse((mod_parts | name_parts) & retired, f"{path} still imports from {node.module}")

        for meta_rel in ("policy/fr_dp.json", "scripts/part_map_check.py", "scripts/design_matrix.py", "coordinator/PARTS.md"):
            text = (ROOT / meta_rel).read_text(encoding="utf-8")
            for name in retired:
                self.assertNotIn(name, text, f"{meta_rel} still references {name}")

    def test_item_failure_proof_runs_all_cases(self):
        proc = subprocess.run(
            [sys.executable, str(TESTS / "item_failure_proof.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        for expected in (
            "PASS: one item fails; nonzero health; Concerning untouched",
            "PASS: all items fail; nonzero health; Concerning untouched",
            "PASS: the API budget stops after an item failed; nonzero health; Concerning untouched",
            "PASS: temporary plant and sandbox removed",
        ):
            self.assertIn(expected, proc.stdout)

    def test_board_integrity_proof_executes_defects_and_main(self):
        audit = _load_module("board_integrity_proof", TESTS / "board_integrity_proof.py")

        def issue(number: int, title: str, stages: list[str]):
            return {
                "number": number,
                "title": title,
                "state": "OPEN",
                "labels": [{"name": f"stage:{stage}"} for stage in stages],
            }

        rows = [
            issue(1, "MO-1 missing", []),
            issue(2, "MO-2 dup stage", ["todo", "started"]),
            issue(3, "bad key", ["todo"]),
            issue(4, "MO-4 dup", ["todo"]),
            issue(5, "MO-4 dup", ["todo"]),
            issue(6, "MO-6 started", ["todo"]),
            issue(7, "MO-7 parked", ["backlog"]),
            issue(8, "MO-8 blocked", ["todo"]),
            issue(9, "MO-9 merged", ["todo"]),
        ]
        rows[7]["blockedBy"] = {"totalCount": 1, "nodes": [{"number": 7}]}
        snapshot = {
            "tickets": [{"repo": "fixture/repo", "number": 6, "stage": "started"}],
            "repos": {
                "fixture/repo": {
                    "key": "MO",
                    "issues": rows,
                    "prs": [
                        {"number": 10, "state": "OPEN", "body": "Refs #7"},
                        {"number": 11, "state": "MERGED", "body": "Refs #9"},
                    ],
                }
            },
        }
        expected = sorted([
            "fixture/repo#1: expected exactly one stage",
            "fixture/repo#2: expected exactly one stage",
            "fixture/repo#3: malformed key",
            "fixture/repo: duplicate key MO-4: [4, 5]",
            "fixture/repo#6: started lost stage:started",
            "fixture/repo#8: blocked by parked #7 with open PR #10",
            "fixture/repo#9: merged PR #11 issue still open",
        ])
        self.assertEqual(audit.defects(snapshot), expected)

        with patch("sys.stdin", io.StringIO(json.dumps(snapshot))), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(audit.main(), 1)
        self.assertEqual(out.getvalue().splitlines(), expected)

        clean = {
            "tickets": [],
            "repos": {"fixture/repo": {"key": "MO", "issues": [issue(1, "MO-1 healthy", ["started"])], "prs": []}},
        }
        with patch("sys.stdin", io.StringIO(json.dumps(clean))), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(audit.main(), 0)
        self.assertEqual(out.getvalue(), "")

        truncated = {
            "tickets": [],
            "repos": {
                "fixture/repo": {
                    "key": "MO",
                    "issues": [
                        issue(7, "MO-7 parked", ["backlog"]),
                        {**issue(8, "MO-8 blocked", ["todo"]), "blockedBy": {"totalCount": 2, "nodes": [{"number": 7}]}},
                    ],
                    "prs": [{"number": 10, "state": "OPEN", "body": "Refs #7"}],
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "truncated blockers"):
            audit.defects(truncated)

    def test_script_results_proof_executes_reconcile_audit_and_run_script(self):
        results = _load_module("script_results_proof", TESTS / "script_results_proof.py")
        records = [
            {"repo": "fixture/repo", "issue": 1, "deadline": 99, "state": "WAITING"},
            {"repo": "fixture/repo", "issue": 2, "deadline": 100, "state": "WAITING"},
            {"repo": "fixture/repo", "issue": 3, "deadline": 101, "state": "WAITING"},
            {"repo": "fixture/repo", "issue": 4, "deadline": 99, "state": "WAITING", "result": "PASS"},
            {"repo": "fixture/repo", "issue": 5, "deadline": 101, "state": "WAITING", "result": "FAIL"},
        ]
        self.assertEqual(
            results.reconcile(records, 100),
            [
                {"action": "recut", "repo": "fixture/repo", "issue": 1},
                {"action": "recut", "repo": "fixture/repo", "issue": 5},
            ],
        )
        self.assertEqual([r["state"] for r in records], ["FAIL", "WAITING", "WAITING", "PASS", "FAIL"])
        self.assertEqual(results.reconcile(records, 100), [])

        with patch("sys.stdin", io.StringIO(json.dumps([{"repo": "fixture/repo", "issue": 9, "deadline": 50, "state": "WAITING"}]))), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(results.audit_main(100), 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["records"][0]["state"], "FAIL")
        self.assertEqual(payload["actions"], [{"action": "recut", "repo": "fixture/repo", "issue": 9}])

        for outcome, status, reason in (
            (subprocess.CompletedProcess([], 0), "PASS", "artifact"),
            (subprocess.CompletedProcess([], 7), "FAIL", "exit 7"),
            (subprocess.TimeoutExpired(["fixture-script"], 2), "FAIL", "timeout"),
            (OSError("missing"), "FAIL", "launch error: missing"),
        ):
            calls = []

            def fake_run(command, _outcome=outcome, _calls=calls, **kwargs):
                _calls.append((command, kwargs))
                if command == ["fixture-script"]:
                    if isinstance(_outcome, Exception):
                        raise _outcome
                    return _outcome
                return subprocess.CompletedProcess(command, 0)

            with patch.object(results.subprocess, "run", fake_run):
                rc = results.run_script("fixture/repo", 1, "abc", 2, ["fixture-script"], "artifact")
            self.assertEqual(rc, int(status == "FAIL"))
            self.assertEqual(
                calls,
                [
                    (["fixture-script"], {"timeout": 2, "check": False}),
                    (
                        ["gh", "issue", "comment", "1", "--repo", "fixture/repo", "--body", f"RESULT: {status} abc {reason}"],
                        {"timeout": 60, "check": True},
                    ),
                ],
            )

    def test_part_map_design_matrix_and_frdp_baseline_pass(self):
        from scripts import part_map_check
        from tests import test_design_matrix, test_frdp_baseline

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(part_map_check.main([]), 0)

        suite = unittest.TestSuite([
            test_design_matrix.DesignMatrixTests("test_baseline_can_only_shrink"),
            test_frdp_baseline.FrdpBaselineTests("test_baseline_can_only_shrink"),
        ])
        result = unittest.TestResult()
        suite.run(result)
        self.assertTrue(result.wasSuccessful(), f"errors={result.errors} failures={result.failures}")


if __name__ == "__main__":
    unittest.main()
