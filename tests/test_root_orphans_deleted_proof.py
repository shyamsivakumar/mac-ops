"""Proof that 0-caller offline root harnesses replay_controller.py and verify_capacity.py are deleted."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TestRootOrphansDeleted(unittest.TestCase):
    def test_retired_root_harnesses_removed(self):
        for name in ("replay_controller.py", "verify_capacity.py"):
            self.assertFalse(
                (ROOT / name).exists(),
                f"{name} is a 0-caller offline harness and must remain deleted",
            )


if __name__ == "__main__":
    unittest.main()
