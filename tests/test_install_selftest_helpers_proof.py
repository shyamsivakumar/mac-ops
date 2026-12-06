"""Proof tests for installer support of relocated selftest helper proofs (Stage 2 P2.11a)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator  # noqa: E402

REQUIRED_SELFTEST_HELPER_PROOFS = (
    ("board_integrity.py", "tests/board_integrity_proof.py", "board_integrity_proof.py"),
    ("live_smoke.py", "tests/live_smoke_proof.py", "live_smoke_proof.py"),
    ("script_results.py", "tests/script_results_proof.py", "script_results_proof.py"),
)


def _seed_minimal_checkout(root: Path) -> None:
    (root / "coordinator/bin").mkdir(parents=True)
    (root / "coordinator/config").mkdir(parents=True)
    (root / "coordinator/launchd").mkdir(parents=True)
    (root / "coordinator/models.json").write_text("{}\n")
    for name in install_coordinator.CONFIG_FILES:
        cfg_path = root / "coordinator/config" / name
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text("{}\n")
    (root / "coordinator/overnight").mkdir(parents=True)
    (root / "coordinator/overnight/overnight").write_text("#!/usr/bin/env python3\n")
    (root / "tests").mkdir(parents=True)
    (root / "tests/overnight_selftest_proof.py").write_text("def main():\n    return 0\n")
    scan = root / install_coordinator.WORKTREE_SCAN_DIR / "scan.sh"
    scan.parent.mkdir(parents=True)
    scan.write_text("#!/bin/sh\nexit 0\n")
    (scan.parent / "com.shyam.worktree-scan.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<plist version="1.0"><dict/></plist>\n'
    )
    pi_bin = root / "coordinator/pi/bin"
    pi_bin.mkdir(parents=True)
    for name in install_coordinator.PI_BIN_FILES:
        (pi_bin / name).write_text("#!/bin/sh\n")
    for rel, _ in install_coordinator.PI_FILES:
        target = root / "coordinator/pi" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# pi\n")


class TestInstallSelftestHelperProofs(unittest.TestCase):
    def test_plan_installs_relocated_helper_proofs_when_legacy_files_absent(self):
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td) / "checkout"
            home = Path(td) / "home"
            _seed_minimal_checkout(checkout)
            (checkout / "tests/board_integrity_proof.py").write_text("def defects(s): return []\n")
            (checkout / "tests/live_smoke_proof.py").write_text("def fixture(): return None\n")
            (checkout / "tests/script_results_proof.py").write_text("def reconcile(r, n): return []\n")

            planned = {dst: (src, mode) for src, dst, mode in install_coordinator.plan(checkout, home)}
            for _, rel, installed_name in REQUIRED_SELFTEST_HELPER_PROOFS:
                expected_src = checkout / rel
                expected_dst = home / ".local/bin" / installed_name
                self.assertIn(expected_dst, planned)
                self.assertEqual(planned[expected_dst], (expected_src, 0o755))

    def test_plan_skips_relocated_helper_proofs_while_legacy_files_exist(self):
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td) / "checkout"
            home = Path(td) / "home"
            _seed_minimal_checkout(checkout)
            for legacy_name, rel, _ in REQUIRED_SELFTEST_HELPER_PROOFS:
                (checkout / "coordinator/overnight" / legacy_name).write_text("# legacy\n")
                (checkout / rel).write_text("# relocated\n")

            planned_dsts = {dst for _, dst, _ in install_coordinator.plan(checkout, home)}
            for legacy_name, _, installed_name in REQUIRED_SELFTEST_HELPER_PROOFS:
                self.assertIn(home / ".local/bin" / legacy_name, planned_dsts)
                self.assertNotIn(home / ".local/bin" / installed_name, planned_dsts)

    def test_plan_omits_helper_proof_when_neither_legacy_nor_relocated_exists(self):
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td) / "checkout"
            home = Path(td) / "home"
            _seed_minimal_checkout(checkout)

            planned_dsts = {dst for _, dst, _ in install_coordinator.plan(checkout, home)}
            for legacy_name, _, installed_name in REQUIRED_SELFTEST_HELPER_PROOFS:
                self.assertNotIn(home / ".local/bin" / legacy_name, planned_dsts)
                self.assertNotIn(home / ".local/bin" / installed_name, planned_dsts)

    def test_verify_install_archives_relocated_helper_proofs_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            repo = base / "repo"
            home = base / "home"
            home.mkdir()
            journal_dir = base / "journal"
            journal_dir.mkdir()
            _seed_minimal_checkout(repo)
            (repo / "tests/board_integrity_proof.py").write_text("def defects(s): return []\n")
            (repo / "tests/live_smoke_proof.py").write_text("def fixture(): return None\n")
            (repo / "tests/script_results_proof.py").write_text("def reconcile(r, n): return []\n")
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "test",
                "GIT_AUTHOR_EMAIL": "t@example.com",
                "GIT_COMMITTER_NAME": "test",
                "GIT_COMMITTER_EMAIL": "t@example.com",
            }
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "seed"], cwd=repo, env=env, check=True, capture_output=True)

            observed_snapshots: list[dict[str, bytes | None]] = []
            real_changes = install_coordinator.changes

            def observe_changes(snapshot: Path, target_home: Path, coordinator: Path | None = None):
                observed_snapshots.append({
                    rel: (snapshot / rel).read_bytes() if (snapshot / rel).is_file() else None
                    for _, rel, _ in REQUIRED_SELFTEST_HELPER_PROOFS
                })
                return real_changes(snapshot, target_home, coordinator)

            with patch.dict(
                os.environ, {"HOME": str(home), "COORD_JOURNAL_DIR": str(journal_dir)}
            ), patch.object(
                sys, "path", list(sys.path)
            ), patch.object(
                install_coordinator, "changes", side_effect=observe_changes
            ):
                result = install_coordinator.verify(
                    repo,
                    home=home,
                    coordinator=base / "missing-coordinator",
                    main_ref="HEAD",
                    fetch=False,
                    session=lambda _home: None,
                )

            self.assertIn("Refusing coordinator install or launchctl", result["jobs_error"] or "")
            self.assertEqual(len(observed_snapshots), 1)
            snapshot_files = observed_snapshots[0]
            differ = set(result["differ"])
            for _, rel, installed_name in REQUIRED_SELFTEST_HELPER_PROOFS:
                self.assertEqual(
                    snapshot_files[rel],
                    (repo / rel).read_bytes(),
                    f"verify snapshot missing {rel}",
                )
                self.assertIn(str(home / ".local/bin" / installed_name), differ)


if __name__ == "__main__":
    unittest.main()
