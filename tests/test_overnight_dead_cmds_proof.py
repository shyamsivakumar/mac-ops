"""Proof tests for Stage 2 P0.4a-2 removal of dead overnight subcommands."""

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
OVERNIGHT_PATH = ROOT / "coordinator/overnight/overnight"

DEAD_SYMBOLS = ("cmd_order", "summarize")
DEAD_SUBCOMMANDS = ("order", "turncap", "board-integrity", "script-results", "script-run")
LIVE_SUBCOMMANDS = ("shift", "act", "board", "report", "park", "policy", "selftest")


def _load_overnight():
    loader = importlib.machinery.SourceFileLoader("overnight_dead_cmds_proof", str(OVERNIGHT_PATH))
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


class TestOvernightDeadCmdsProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.overnight = _load_overnight()
        cls.source = OVERNIGHT_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source, filename=str(OVERNIGHT_PATH))

    def test_dead_symbols_removed_from_module_and_ast(self):
        defined_funcs = {
            node.name
            for node in ast.walk(self.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for name in DEAD_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertNotIn(name, defined_funcs)
                self.assertFalse(hasattr(self.overnight, name))

    def test_top_level_help_excludes_dead_subcommands_and_keeps_live(self):
        proc = _run_cli("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        help_text = proc.stdout
        for cmd in LIVE_SUBCOMMANDS:
            with self.subTest(live=cmd):
                self.assertIn(cmd, help_text)
        first_choice_line = next(
            (line for line in help_text.splitlines() if "{" in line and "}" in line),
            "",
        )
        self.assertTrue(first_choice_line, f"missing choices line in help:\n{help_text}")
        choices_str = first_choice_line.split("{", 1)[1].split("}", 1)[0]
        choices = {item.strip() for item in choices_str.split(",") if item.strip()}
        self.assertEqual(choices, set(LIVE_SUBCOMMANDS))
        for dead in DEAD_SUBCOMMANDS:
            with self.subTest(dead=dead):
                self.assertNotIn(dead, choices)

    def test_dead_subcommands_are_rejected_by_parser(self):
        for cmd in DEAD_SUBCOMMANDS:
            with self.subTest(dead=cmd):
                proc = _run_cli(cmd)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("invalid choice", proc.stderr)

    def test_live_subcommands_are_registered_and_parseable(self):
        cases = [
            (["shift", "--dry-run"], "cmd_shift"),
            (["act", "owner/repo#1"], "cmd_act"),
            (["board", "--json"], "cmd_board"),
            (["report", "--dry-run"], "cmd_report"),
            (["park", "--dry-run"], "cmd_park"),
            (["policy", "--dry-run"], "cmd_policy"),
            (["selftest"], "_run_selftest"),
        ]
        for argv, handler in cases:
            with self.subTest(command=argv[0]):
                stub = mock.MagicMock(return_value=0)
                with (
                    mock.patch.object(sys, "argv", ["overnight", *argv]),
                    mock.patch.object(self.overnight, handler, stub),
                ):
                    rc = self.overnight.main()

                self.assertEqual(rc, 0)
                stub.assert_called_once()


if __name__ == "__main__":
    unittest.main()
