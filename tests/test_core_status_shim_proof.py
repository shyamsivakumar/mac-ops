from __future__ import annotations

import ast
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_status, status_line
from scripts import design_matrix, part_map_check
BIN_DIR = ROOT / "coordinator" / "bin"
SCRIPT = BIN_DIR / "status_line.py"
NOW = 1796169600.0  # 2026-12-02T00:00:00Z

DELEGATED_SYMBOLS = (
    "MONTH_FILE",
    "FRACTION",
    "GATE_CLEARS",
    "CAP_CLEARS",
    "ATTEMPT_ENDS",
    "_finite",
    "_scalar",
    "_expiry",
    "count_blocked_providers",
    "read_journal",
    "summarize",
    "learner_notice",
    "format_line",
)


class StatusLineShimIdentityAndAstProof(unittest.TestCase):
    def test_symbols_alias_core_status_identically(self) -> None:
        self.assertIs(getattr(status_line, "core_status", None), core_status)
        for name in DELEGATED_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertIs(getattr(status_line, name), getattr(core_status, name))

    def test_no_local_pure_defs_and_no_forbidden_imports_in_status_line(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(SCRIPT))
        self.assertLessEqual(len(source.splitlines()), 55)

        top_funcs = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertEqual(top_funcs, {"main"})
        self.assertFalse(any(isinstance(node, ast.ClassDef) for node in tree.body))

        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(imported.isdisjoint({"subprocess", "urllib", "http", "socket", "requests"}))


class StatusLineImportModesAndCliProof(unittest.TestCase):
    def test_package_script_and_source_file_loader_import_modes(self) -> None:
        symbols_expr = repr(DELEGATED_SYMBOLS)
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        package_probe = (
            "from coordinator.bin import core_status, status_line; "
            "assert status_line.core_status is core_status; "
            f"assert all(getattr(status_line, n) is getattr(core_status, n) for n in {symbols_expr}); "
            f"print(status_line.format_line(status_line.summarize(None, None, now={NOW!r})))"
        )
        res_pkg = subprocess.run(
            [sys.executable, "-B", "-c", package_probe],
            cwd=str(ROOT),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_pkg.returncode, 0, res_pkg.stderr)
        expected_zero = "merges=0 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0"
        self.assertEqual(res_pkg.stdout.strip(), expected_zero)

        script_probe = (
            "import core_status, status_line; "
            "assert status_line.core_status is core_status; "
            f"assert all(getattr(status_line, n) is getattr(core_status, n) for n in {symbols_expr}); "
            f"print(status_line.format_line(status_line.summarize(None, None, now={NOW!r})))"
        )
        script_env = {**clean_env, "PYTHONPATH": str(BIN_DIR)}
        res_script = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(ROOT),
            env=script_env,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_script.returncode, 0, res_script.stderr)
        self.assertEqual(res_script.stdout.strip(), expected_zero)

        loader_probe = (
            "import importlib.util, sys; "
            "from importlib.machinery import SourceFileLoader; "
            f"assert {str(BIN_DIR)!r} not in sys.path; "
            f"loader = SourceFileLoader('status_line_direct', {str(SCRIPT)!r}); "
            "spec = importlib.util.spec_from_loader(loader.name, loader); "
            "mod = importlib.util.module_from_spec(spec); "
            "loader.exec_module(mod); "
            "import core_status; "
            "assert mod.core_status is core_status; "
            f"assert all(getattr(mod, n) is getattr(core_status, n) for n in {symbols_expr}); "
            f"print(mod.format_line(mod.summarize(None, None, now={NOW!r})))"
        )
        res_loader = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd=str(ROOT),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_loader.returncode, 0, res_loader.stderr)
        self.assertEqual(res_loader.stdout.strip(), expected_zero)

    def test_cli_main_text_json_and_invalid_options(self) -> None:
        rows = [
            {"ts": NOW - 3600, "event": "merged", "repo": "o/r", "pr": 10},
            {"ts": NOW - 1800, "event": "gate_queued", "repo": "o/r", "pr": 20, "head": "h20"},
            {"ts": NOW - 900, "event": "decision_shown", "item": "wait-1"},
        ]
        with tempfile.TemporaryDirectory(prefix="status-shim-") as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            (jdir / "events-2026-12.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in rows),
                encoding="utf-8",
            )
            bfile = Path(tmp) / "providers-blocked.json"
            bfile.write_text(json.dumps({"blocked": {"p:m": {"reason": "manual"}}}), encoding="utf-8")

            expected_summary = core_status.summarize(jdir, bfile, now=NOW)
            expected_line = core_status.format_line(expected_summary)

            out_text = io.StringIO()
            with redirect_stdout(out_text):
                rc_text = status_line.main([
                    "--journal-dir", str(jdir),
                    "--blocked-file", str(bfile),
                    "--now", str(NOW),
                ])
            self.assertEqual(rc_text, 0)
            self.assertEqual(out_text.getvalue().strip(), expected_line)

            out_json = io.StringIO()
            with redirect_stdout(out_json):
                rc_json = status_line.main([
                    "--json",
                    "--journal-dir", str(jdir),
                    "--blocked-file", str(bfile),
                    "--now", str(NOW),
                ])
            self.assertEqual(rc_json, 0)
            self.assertEqual(json.loads(out_json.getvalue()), expected_summary)

            err = io.StringIO()
            with redirect_stderr(err):
                rc_bad = status_line.main(["--hours", "0"])
            self.assertEqual(rc_bad, 2)
            self.assertIn("invalid numeric option", err.getvalue())

            clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            proc = subprocess.run(
                [
                    sys.executable, "-B", str(SCRIPT),
                    "--json",
                    "--journal-dir", str(jdir),
                    "--blocked-file", str(bfile),
                    "--now", str(NOW),
                ],
                cwd=str(ROOT),
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), expected_summary)


class CoreStatusTier0RegistrationProof(unittest.TestCase):
    def test_design_matrix_registers_core_status_tier0_and_edge_valid(self) -> None:
        tier0 = design_matrix.TIERS[0].split()
        self.assertIn("core_status", tier0)
        self.assertEqual(design_matrix.TIER.get("core_status"), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_status.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/status_line.py")), 5)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/status_line.py"), Path("coordinator/bin/core_status.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/status_line.py -> coordinator/bin/core_status.py", findings)
        self.assertEqual(part_map_check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
