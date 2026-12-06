"""Proof that root governor harnesses are relocated into tests/ and stay runnable against board_governor.py."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
GIB = 1024 ** 3


class TestRootOrphansRelocated(unittest.TestCase):
    def test_retired_root_harnesses_removed_and_relocated(self):
        for root_name, test_name in (
            ("replay_controller.py", "replay_controller_proof.py"),
            ("verify_capacity.py", "verify_capacity_proof.py"),
        ):
            self.assertFalse(
                (ROOT / root_name).exists(),
                f"{root_name} must not remain at repo root",
            )
            self.assertTrue(
                (TESTS / test_name).is_file(),
                f"{test_name} must exist in tests/",
            )

    def test_verify_capacity_proof_runs_with_mutation_check(self):
        proc = subprocess.run(
            [sys.executable, str(TESTS / "verify_capacity_proof.py"), "--mutation-check"],
            cwd=str(TESTS),
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["passed"])
        self.assertTrue(payload["measured_veto_reproduction_passed"])
        self.assertTrue(payload["active_catchup_passed"])
        self.assertTrue(payload["growth_on_pressure_mutation_detected"])
        self.assertTrue(payload["active_pressure_growth_mutation_detected"])
        self.assertTrue(payload["active_catchup_mutation_detected"])

    def test_replay_controller_proof_replays_against_board_governor(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            overload_file = tmp_path / "overload.jsonl"
            boardfloor_file = tmp_path / "boardfloor.jsonl"
            out_dir = tmp_path / "out"

            overload_row = {
                "time": 1000.0,
                "current": 4,
                "readings": {
                    "load1": 30.0,
                    "cores": 14,
                    "pressure": 4,
                    "cpu_busy_pct": 98.0,
                    "memory_used_pct": 85.0,
                    "available_bytes": 4 * GIB,
                    "total_bytes": 48 * GIB,
                    "free_percent": 15.0,
                    "swap_growth_bytes_per_second": 0.0,
                    "swapout_bytes_per_second": 0.0,
                    "compressor_bytes": 2 * GIB,
                },
            }
            overload_file.write_text(json.dumps(overload_row) + "\n")

            boardfloor_row = {
                "updated_at": 1793150983.444375,
                "board_control": True,
                "board": {
                    "control": "enabled",
                    "current": 0,
                    "decision": {
                        "current": 0,
                        "active": 6,
                        "reason": "await_healthy_window",
                        "active_ids": [f"fixture/{i}" for i in range(6)],
                    },
                },
                "host": {
                    "pressure_level": 1,
                    "cpu_busy_pct": 20.0,
                    "memory_used_pct": 30.0,
                    "headroom_bytes": 32 * GIB,
                    "physical_bytes": 48 * GIB,
                    "load_per_core": 0.2,
                    "captured_monotonic": 1000.0,
                    "free_percent": 66.0,
                    "swap_growth_bytes_per_second": 0.0,
                    "swapout_bytes_per_second": 0.0,
                    "physical_cores": 14,
                },
                "census": {
                    "boot_id": "1793065584",
                    "active": 0,
                    "registry_active": 0,
                    "legacy_active": 0,
                    "job_rss_bytes": [],
                },
                "compressor": {
                    "compressor_bytes": GIB,
                    "sampled_monotonic": 1000.0,
                },
                "capacity": {"heavy_slots": 2},
            }
            boardfloor_file.write_text(json.dumps(boardfloor_row) + "\n")

            proc = subprocess.run(
                [
                    sys.executable,
                    str(TESTS / "replay_controller_proof.py"),
                    "--overload",
                    str(overload_file),
                    "--boardfloor",
                    str(boardfloor_file),
                    "--output",
                    str(out_dir),
                ],
                cwd=str(TESTS),
                capture_output=True,
                text=True,
                check=True,
            )
            summaries = {item["mode"]: item for item in json.loads(proc.stdout)}
            self.assertTrue(summaries["overload"]["passed"])
            self.assertEqual(summaries["overload"]["critical_zero"], 1)
            self.assertTrue(summaries["boardfloor"]["passed"])
            self.assertEqual(summaries["boardfloor"]["replayed_board_limit"], 7)
            self.assertTrue((out_dir / "summary.json").is_file())


if __name__ == "__main__":
    unittest.main()
