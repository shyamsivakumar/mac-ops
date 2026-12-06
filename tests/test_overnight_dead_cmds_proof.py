"""Proof tests for Stage 2 P0.4a-2 removal of dead overnight subcommands."""

from __future__ import annotations

import argparse
import ast
import importlib.machinery
import importlib.util
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
OVERNIGHT_PATH = ROOT / "coordinator/overnight/overnight"

RETAINED_DRY_RUN_HELPERS = ("cmd_order", "summarize")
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

    def test_retained_dry_run_helpers_present_in_module_and_ast(self):
        defined_funcs = {
            node.name
            for node in ast.walk(self.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for name in RETAINED_DRY_RUN_HELPERS:
            with self.subTest(symbol=name):
                self.assertIn(name, defined_funcs)
                self.assertTrue(callable(getattr(self.overnight, name, None)))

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

    def test_shift_dry_run_invokes_cmd_order_for_preview_and_shift_log(self):
        emitted: list[str] = []
        repo = "shyamsivakumar/mac-ops"
        fake_lane_driver = types.SimpleNamespace(
            LANE_REPOS=[repo],
            merge_mode=lambda _repo, _cfg: "allowed",
            restrict_merge_repos=mock.MagicMock(),
        )
        board_issues = [{"repo": repo, "number": 7, "title": "Dry-run preview item"}]
        collect_result = {
            "failing": [],
            "gate_pass": [],
            "split": [
                {
                    "repo": repo,
                    "number": 7,
                    "key": "MO",
                    "title": "Dry-run preview item",
                    "reason": "ready",
                }
            ],
            "unsplit": [],
            "in_flight": [],
            "backlog": [],
            "counts": {
                repo: {
                    "total": 1,
                    "failing": 0,
                    "gate": 0,
                    "split": 1,
                    "unsplit": 0,
                    "in_flight": 0,
                    "backlog": 0,
                }
            },
            "unverified": [],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            args = argparse.Namespace(dry_run=True, root=tmpdir, deadline=120, report=False)
            with (
                mock.patch.dict(sys.modules, {"lane_driver": fake_lane_driver}),
                mock.patch.object(self.overnight, "emit", side_effect=lambda line="", **_kw: emitted.append(line)),
                mock.patch.object(self.overnight, "load_policy", return_value=({"allow": [repo]}, None)),
                mock.patch.object(
                    self.overnight,
                    "load_config",
                    return_value={"repos": {repo: {"key": "MO"}}},
                ),
                mock.patch.object(self.overnight, "read_board", return_value=(board_issues, False)),
                mock.patch.object(self.overnight, "health_cycle", return_value=([], [])),
                mock.patch.object(
                    self.overnight,
                    "write_cycle_receipt",
                    return_value=root / "receipts" / "cycle.md",
                ),
                mock.patch.object(
                    self.overnight,
                    "read_bodies",
                    return_value=({(repo, 7): "body"}, [], {repo: {7}}),
                ),
                mock.patch.object(
                    self.overnight,
                    "read_decisions",
                    return_value=(root / "decisions.md", ["- keep"]),
                ),
                mock.patch.object(self.overnight, "filter_issues", return_value=(board_issues, [])),
                mock.patch.object(self.overnight, "read_receipts", return_value=({}, None)),
                mock.patch.object(self.overnight, "collect_items", return_value=collect_result),
                mock.patch.object(
                    self.overnight, "cmd_order", wraps=self.overnight.cmd_order
                ) as spy_order,
            ):
                rc = self.overnight.shift_cycle(args)

            self.assertEqual(rc, 0)
            spy_order.assert_called_once()
            order_args = spy_order.call_args.args[0]
            self.assertTrue(order_args.dry_run)
            self.assertEqual(order_args.root, tmpdir)
            self.assertEqual(order_args.allowed, [repo])
            self.assertGreaterEqual(order_args.deadline, 1)

            joined_output = "\n".join(emitted)
            self.assertIn("Overnight order - dry run (read only)", joined_output)
            self.assertIn("Board: 1 tickets", joined_output)
            self.assertIn("Planned items: 1", joined_output)
            self.assertIn(f"{repo}#7", joined_output)

            shift_log = (root / "run" / "shift-log.md").read_text(encoding="utf-8")
            self.assertIn(
                f"planned 1 items | {repo} 1 (failing 0, gate-pass 0, split 1, unsplit 0, in-flight 0, not-ready 0)",
                shift_log,
            )

    def test_shift_dry_run_propagates_board_read_error_from_cmd_order(self):
        emitted: list[str] = []
        repo = "shyamsivakumar/mac-ops"
        fake_lane_driver = types.SimpleNamespace(
            LANE_REPOS=[repo],
            merge_mode=lambda _repo, _cfg: "allowed",
            restrict_merge_repos=mock.MagicMock(),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            args = argparse.Namespace(dry_run=True, root=tmpdir, deadline=120, report=False)
            with (
                mock.patch.dict(sys.modules, {"lane_driver": fake_lane_driver}),
                mock.patch.object(self.overnight, "emit", side_effect=lambda line="", **_kw: emitted.append(line)),
                mock.patch.object(self.overnight, "load_policy", return_value=({"allow": [repo]}, None)),
                mock.patch.object(
                    self.overnight,
                    "load_config",
                    return_value={"repos": {repo: {"key": "MO"}}},
                ),
                mock.patch.object(self.overnight, "read_board", return_value=([], True)),
                mock.patch.object(self.overnight, "health_cycle", return_value=([], [])),
                mock.patch.object(
                    self.overnight,
                    "write_cycle_receipt",
                    return_value=root / "receipts" / "cycle.md",
                ),
                mock.patch.object(
                    self.overnight, "cmd_order", wraps=self.overnight.cmd_order
                ) as spy_order,
            ):
                rc = self.overnight.shift_cycle(args)

            self.assertEqual(rc, 1)
            spy_order.assert_called_once()
            self.assertTrue(
                any("REFUSED: the board list is stale" in line for line in emitted),
                f"expected stale board refusal in output:\n{emitted}",
            )


if __name__ == "__main__":
    unittest.main()
