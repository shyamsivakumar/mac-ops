"""--quick is the iteration check: fast, writes no proof, and never passes when a check could not run."""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.environ.get("MAC_OPS_FAST_CHECK_QUICK"), "started by --quick itself")
class Quick(unittest.TestCase):
    def run_quick(self, path):
        started = time.monotonic()
        env = {**os.environ, "PATH": path}
        result = subprocess.run([sys.executable, "scripts/mac_ops_fast_check.py", "--quick"], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        return result, time.monotonic() - started

    def test_a_missing_tool_fails_quick(self):
        result, _ = self.run_quick("/usr/bin:/bin")  # no uvx, so Ruff is `not run`
        self.assertEqual(result.returncode, 1, result.stdout[-400:])
        self.assertIn("not run", result.stdout)
        self.assertIn("quick: failed", result.stdout)

    def test_quick_writes_no_proof_file(self):
        """Neither a failing nor a passing --quick run changes any proof file's bytes."""
        def proofs():
            return {p: p.read_bytes() for p in ROOT.glob("evidence/**/check-proof.md")}
        before = proofs()
        failing, _ = self.run_quick("/usr/bin:/bin")
        passing, seconds = self.run_quick(os.environ["PATH"])
        self.assertEqual(failing.returncode, 1)
        self.assertEqual(passing.returncode, 0, passing.stdout[-400:])
        self.assertIn("quick: passed", passing.stdout)
        self.assertLess(seconds, 60)
        self.assertEqual(proofs(), before)


if __name__ == "__main__":
    unittest.main()
