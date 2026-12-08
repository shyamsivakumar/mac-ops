"""No time caps (Shyam 2026-12-07): a check that keeps making progress runs to the end; only a silent hang is stopped."""
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fast_check_nocap", ROOT / "scripts/mac_ops_fast_check.py")
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)


class NoTimeCaps(unittest.TestCase):
    def test_slow_but_working_run_is_not_cut_off(self):
        # Prints every second for 6 s with a 3 s stall limit: progress keeps it alive past any fixed cap.
        code = "import time\nfor i in range(6):\n    print(i, flush=True); time.sleep(1)\n"
        with patch.object(fc, "STALL_SECONDS", 3), patch.object(fc, "STALL_POLL", 1):
            res = fc._run_until_stalled([sys.executable, "-c", code], capture=True)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.split(), [str(i) for i in range(6)])

    def test_silent_hang_is_stopped(self):
        with patch.object(fc, "STALL_SECONDS", 3), patch.object(fc, "STALL_POLL", 1):
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                fc._run_until_stalled([sys.executable, "-c", "import time; time.sleep(60)"], capture=True)
        self.assertIn("stalled", str(caught.exception.output))

    def test_proof_run_helper_has_no_default_time_cap(self):
        src = (ROOT / "scripts/mac_ops_fast_check.py").read_text()
        self.assertIn("def run(command, cwd=ROOT, timeout=None, check=True", src)


if __name__ == "__main__":
    unittest.main()
