from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from io import StringIO
from unittest import mock

from coordinator.bin import core_scheduler, quota
from scripts import design_matrix

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "coordinator/bin"
QUOTA_SCRIPT = BIN_DIR / "quota.py"

SHIMMED_PRIMITIVES = (
    "ROOT",
    "quota_path",
    "day_of",
    "parse_iso",
    "_num",
    "_load",
    "_cursor",
    "spend_through",
    "_locked",
    "_turn",
    "_runner_enabled",
    "_runner_rows",
    "read_rows",
    "refusal",
    "reset_event",
    "state",
)


class CoreSchedulerShimDelegationProof(unittest.TestCase):
    def test_quota_reexports_all_sixteen_primitives_from_core_scheduler(self) -> None:
        self.assertEqual(len(SHIMMED_PRIMITIVES), 16)
        self.assertIs(quota.core_scheduler, core_scheduler)
        for name in SHIMMED_PRIMITIVES:
            with self.subTest(symbol=name):
                self.assertIs(getattr(quota, name), getattr(core_scheduler, name))

    def test_sample_and_report_work_through_shimmed_primitives_and_open_seam(self) -> None:
        with tempfile.TemporaryDirectory(prefix="core-scheduler-shim-") as tmp:
            root = Path(tmp)
            sessions = root / "pi/agent/sessions/s"
            sessions.mkdir(parents=True)
            journal = root / "journal"
            journal.mkdir()
            quota_file = root / "quota.jsonl"
            noon = quota.parse_iso("2026-12-02T12:00:00Z")

            turn = {
                "type": "message",
                "timestamp": "2026-12-02T02:00:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "morph",
                    "model": "m-shim",
                    "usage": {"input": 12, "output": 4, "cacheRead": 8, "cost": {"total": 3.5}},
                },
            }
            (sessions / "day.jsonl").write_text(json.dumps(turn) + "\n", encoding="utf-8")

            writes: list[str] = []
            real_open = open

            def counting_open(path: object, mode: str = "r", *a: object, **k: object) -> object:
                fh = real_open(path, mode, *a, **k)  # type: ignore[call-overload]
                if Path(str(path)) == quota_file and "a" in mode:
                    orig = fh.write

                    def tracked(data: str) -> int:
                        writes.append(data)
                        return orig(data)

                    fh.write = tracked  # type: ignore[method-assign]
                return fh

            with mock.patch("builtins.open", counting_open):
                sampled = quota.sample(pi_root=root / "pi", path=quota_file, now=noon, journal_dir=journal)

            self.assertEqual(sampled["rows"], 1)
            self.assertEqual(len(writes), 1)
            self.assertIn('"kind":"usage"', writes[0])

            refused = quota.refusal("morph", at=noon, path=quota_file)
            self.assertAlmostEqual(refused["spend"], 3.5)
            quota.reset_event("morph", "2026-12-02T15:00:00Z", "announced", path=quota_file)

            st = quota.state("morph", path=quota_file, now=noon)
            self.assertAlmostEqual(st["spend"], 3.5)
            self.assertAlmostEqual(st["limit"], 3.5)
            self.assertEqual(st["next_reset"], quota.parse_iso("2026-12-02T15:00:00Z"))

            buf = StringIO()
            quota.report(path=quota_file, now=noon, file=buf)
            rendered = buf.getvalue()
            self.assertIn("m-shim", rendered)
            self.assertIn("limit=3.5000", rendered)


class CoreSchedulerShimImportSeamsProof(unittest.TestCase):
    def test_source_file_loader_works_without_bin_dir_on_sys_path(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        probe = (
            "import importlib.util, sys\n"
            "from importlib.machinery import SourceFileLoader\n"
            "from pathlib import Path\n"
            f"script = Path({str(QUOTA_SCRIPT)!r})\n"
            "bin_dir = str(script.resolve().parent)\n"
            "sys.path[:] = [p for p in sys.path if p and str(Path(p).resolve()) != bin_dir]\n"
            "assert bin_dir not in sys.path\n"
            "loader = SourceFileLoader('quota_under_test', str(script))\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            "cs = sys.modules['core_scheduler']\n"
            f"for name in {SHIMMED_PRIMITIVES!r}:\n"
            "    assert getattr(mod, name) is getattr(cs, name), name\n"
            "ts = mod.parse_iso('2026-12-02T12:00:00Z')\n"
            "print(mod.day_of(ts), int(ts))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-I", "-c", probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "2026-12-02 1796212800")

    def test_script_mode_import_resolves_core_scheduler(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(BIN_DIR)
        probe = (
            "import core_scheduler, quota; "
            f"assert all(getattr(quota, n) is getattr(core_scheduler, n) for n in {SHIMMED_PRIMITIVES!r}); "
            "print(quota.day_of(quota.parse_iso('2026-12-02T12:00:00Z')))"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(BIN_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "2026-12-02")


class CoreSchedulerDesignMatrixTier0Proof(unittest.TestCase):
    def test_core_scheduler_registered_in_tier0_with_zero_violations(self) -> None:
        self.assertIn("core_scheduler", design_matrix.TIERS[0].split())
        self.assertEqual(design_matrix.TIER.get("core_scheduler"), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_scheduler.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/quota.py")), 0)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/quota.py"), Path("coordinator/bin/core_scheduler.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/quota.py -> coordinator/bin/core_scheduler.py", findings)
        self.assertFalse(
            any("core_scheduler" in finding for finding in findings),
            f"unexpected core_scheduler tier violations: {sorted(findings)}",
        )


if __name__ == "__main__":
    unittest.main()
