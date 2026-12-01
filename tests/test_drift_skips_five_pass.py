"""Analysis scripts under ~/Code/coordinator/five-pass are not installed code; drift status ignores them."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import install_coordinator  # noqa: E402


class FivePassDrift(unittest.TestCase):
    def test_five_pass_scripts_are_not_unsourced_code(self):
        with tempfile.TemporaryDirectory() as checkout, tempfile.TemporaryDirectory() as live:
            (Path(live) / "five-pass/tests").mkdir(parents=True)
            (Path(live) / "five-pass/tests/t5_invariants.py").write_text("x = 1\n")
            (Path(live) / "stray.py").write_text("x = 1\n")
            found = install_coordinator.unsourced_code(Path(checkout), Path(live))
        self.assertEqual(found, ["stray.py"])


if __name__ == "__main__":
    unittest.main()
