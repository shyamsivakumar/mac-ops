import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CheckPythonProof(unittest.TestCase):
    def test_missing_interpreter_is_incomplete(self):
        env = {**os.environ, "MAC_OPS_CHECK_PYTHON": "/missing/mac-ops-python"}
        result = subprocess.run(["/usr/bin/python3", "scripts/mac_ops_fast_check.py", "--plan"],
                                cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("incomplete", result.stderr)
        self.assertIn("pinned Python", result.stderr)

    def test_runner_uses_pinned_interpreter(self):
        source = (ROOT / "scripts/mac_ops_fast_check.py").read_text()
        self.assertIn('PINNED_PYTHON if part == "python3"', source)
        self.assertIn('f"Python: `{PINNED_PYTHON}`"', source)
        self.assertNotIn('[sys.executable,', source)
