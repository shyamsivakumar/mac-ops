"""Cutover regression tests for compiled coord binary, install_coordinator, replay_gate, and bloat_ledger."""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator  # noqa: E402
from scripts import bloat_ledger  # noqa: E402


class CoordCutoverTests(unittest.TestCase):
    def test_v2_plan_and_plist_target_compiled_coord_binary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            plan = install_coordinator.v2_plan(ROOT, home)
            targets = {dst: src for src, dst, _ in plan}
            coord_dst = home / ".local/bin/coord"
            self.assertIn(coord_dst, targets)
            self.assertEqual(targets[coord_dst], ROOT / "coordinator/core-ts/dist/coord")
            self.assertIn(home / ".coordinator/runners.json", targets)
            self.assertEqual(targets[home / ".local/bin/emit-m1-health"], ROOT / "scripts/emit_m1_health.py")
            self.assertFalse(any("coordinator/v2" in str(src) for src, _, _ in plan))

            rendered = install_coordinator.render_v2_plists(home, checkout=ROOT)
            self.assertEqual(len(rendered), 3)
            by_name = {plist_path.name: (plist_bytes, plist_path) for plist_bytes, plist_path in rendered}
            self.assertIn("dev.coordinator.v2.tick.plist", by_name)
            self.assertIn("dev.coordinator.acp-supervisor.plist", by_name)
            self.assertIn("dev.coordinator.m1-health.plist", by_name)
            plist_bytes, plist_path = by_name["dev.coordinator.v2.tick.plist"]
            self.assertEqual(plist_path, home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist")
            parsed = plistlib.loads(plist_bytes)
            self.assertEqual(parsed["ProgramArguments"], [str(coord_dst), "tick"])
            self.assertNotIn("PYTHONUNBUFFERED", parsed["EnvironmentVariables"])
            acp_parsed = plistlib.loads(by_name["dev.coordinator.acp-supervisor.plist"][0])
            self.assertIn("/coordinator/acp/acp_supervisor.py", " ".join(acp_parsed["ProgramArguments"]))

    def test_v2_smoke_checks_pass_with_coord_binary_in_temp_home(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            for src, dst, mode in install_coordinator.v2_plan(ROOT, home):
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                os.chmod(dst, mode)
            fake_gh = home / ".local/bin/gh"
            fake_gh.write_text("#!/bin/sh\necho 'gh version 2.0.0-fake'\n", encoding="utf-8")
            os.chmod(fake_gh, 0o755)
            checks = install_coordinator.v2_smoke_checks(home)
            self.assertTrue(checks)
            self.assertTrue(all(c["healthy"] for c in checks), checks)

    def test_bloat_ledger_counts_single_tree_core_ts_runtime_only(self) -> None:
        report = bloat_ledger.analyze(ROOT)
        cats = report["categories"]
        core_ts_paths = {r["path"] for r in cats["CORE_TS"]["items"]}
        self.assertIn("coordinator/core-ts/src/tick.ts", core_ts_paths)
        self.assertFalse(any("/test/" in p or "/scripts/" in p for p in core_ts_paths))
        self.assertFalse((ROOT / "coordinator/v2").exists())

    def test_replay_gate_scenario_and_mutation_detection(self) -> None:
        ok_proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts/replay_gate"), "--scenario",
             str(ROOT / "coordinator/replay/scenarios/gate-pass-flip"), "--repeat-check", "--props", "--json"],
            cwd=str(ROOT), capture_output=True, text=True, check=False,
        )
        self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr or ok_proc.stdout)
        self.assertTrue(json.loads(ok_proc.stdout)["ok"])

        mut_proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts/replay_gate"), "--scenario",
             str(ROOT / "coordinator/replay/scenarios/gate-pass-flip"), "--mutate", "gate-pass-flip"],
            cwd=str(ROOT), capture_output=True, text=True, check=False,
        )
        self.assertEqual(mut_proc.returncode, 1)


if __name__ == "__main__":
    unittest.main()
