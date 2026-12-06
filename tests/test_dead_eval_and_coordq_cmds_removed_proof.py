"""Proof that dead install_heldout.py and coordq actrate/waits commands are removed."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import part_map_check

SELF_REL = "tests/test_dead_eval_and_coordq_cmds_removed_proof.py"
DELETED_EVAL_REL = "coordinator/evals/hillclimb/install_heldout.py"
COORDQ_PATH = ROOT / "coordinator/bin/coordq"
DEAD_COORDQ_FUNCS = ("cmd_actrate", "cmd_waits")
DEAD_COORDQ_CMDS = ("actrate", "waits")
LIVE_COORDQ_SIBLINGS = ("cmd_wait", "wait_ages", "cmd_decision", "decision_rows")
LIVE_COORDQ_CMDS = ("wait", "decision", "status", "dispatch", "gatekeep")


def _load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_dead_cmds_proof", str(COORDQ_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _run_coordq(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(COORDQ_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _tracked_files() -> list[str]:
    raw = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        stderr=subprocess.PIPE,
        timeout=30,
    )
    return [entry for entry in raw.decode("utf-8", "surrogateescape").split("\0") if entry]


def _extract_subcommands(help_text: str) -> set[str]:
    start = help_text.find("{")
    end = help_text.find("}", start)
    if start == -1 or end == -1:
        return set()
    return {item.strip() for item in help_text[start + 1 : end].split(",") if item.strip()}


class TestDeadEvalAndCoordqCmdsRemoved(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = COORDQ_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source, filename=str(COORDQ_PATH))
        cls.coordq = _load_coordq()

    def test_install_heldout_is_absent_and_unreferenced(self) -> None:
        self.assertFalse(
            (ROOT / DELETED_EVAL_REL).exists(),
            f"{DELETED_EVAL_REL} must be deleted",
        )
        tracked = _tracked_files()
        self.assertNotIn(DELETED_EVAL_REL, tracked)

        hits: list[str] = []
        for rel in tracked:
            if rel == SELF_REL or rel.startswith("evidence/"):
                continue
            path = ROOT / rel
            if not path.is_file():
                continue
            data = path.read_bytes()
            if b"\x00" in data:
                continue
            if "install_heldout" in data.decode("utf-8", "replace"):
                hits.append(rel)
        self.assertEqual(hits, [], f"tracked files still reference install_heldout: {hits}")

    def test_dead_coordq_functions_absent_from_ast_and_module(self) -> None:
        defined_funcs = {
            node.name
            for node in ast.walk(self.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        referenced_names = {
            node.id for node in ast.walk(self.tree) if isinstance(node, ast.Name)
        }
        for name in DEAD_COORDQ_FUNCS:
            with self.subTest(symbol=name):
                self.assertNotIn(name, defined_funcs)
                self.assertNotIn(name, referenced_names)
                self.assertFalse(hasattr(self.coordq, name))

        for sibling in LIVE_COORDQ_SIBLINGS:
            with self.subTest(sibling=sibling):
                self.assertIn(sibling, defined_funcs)
                self.assertTrue(callable(getattr(self.coordq, sibling, None)))

    def test_coordq_help_exits_zero_and_excludes_dead_subcommands(self) -> None:
        proc = _run_coordq("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        choices = _extract_subcommands(proc.stdout)
        self.assertTrue(choices, f"missing subcommand choices in coordq --help:\n{proc.stdout}")
        for dead in DEAD_COORDQ_CMDS:
            with self.subTest(dead=dead):
                self.assertNotIn(dead, choices)
        for live in LIVE_COORDQ_CMDS:
            with self.subTest(live=live):
                self.assertIn(live, choices)

    def test_coordq_cli_parser_rejects_dead_subcommands(self) -> None:
        for dead in DEAD_COORDQ_CMDS:
            with self.subTest(dead=dead):
                proc = _run_coordq(dead)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("invalid choice", proc.stderr)

    def test_part_map_check_passes(self) -> None:
        self.assertEqual(part_map_check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
