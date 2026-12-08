"""Test suite isolation: fake gh first on PATH and temp usage/skip logs."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "coordinator" / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import gh_gateway  # noqa: E402


class IsolationTests(unittest.TestCase):
    """A test run reaches a fake `gh` and temp logs, not the live ones."""

    def test_the_fake_gh_is_first_on_path(self):
        found = shutil.which("gh")
        self.assertIsNotNone(found, "no gh on PATH")
        self.assertIn("fake gh", Path(found).read_text())

    def test_a_call_the_tests_do_not_ask_for_fails(self):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ,
                   "COORDINATOR_GH_REFUSALS": str(Path(scratch) / "refusals.log")}
            result = subprocess.run(["gh", "pr", "view", "1"], env=env,
                                    capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no answer for", result.stderr)

    def test_a_write_to_a_path_the_tests_only_read_fails(self):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ,
                   "COORDINATOR_GH_REFUSALS": str(Path(scratch) / "refusals.log")}
            result = subprocess.run(
                ["gh", "api", "repos/other/project/pulls/99/merge", "-X", "PUT"],
                env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no answer for", result.stderr)

    def test_the_skip_log_is_a_temp_file(self):
        live = Path.home() / "Library/Logs/coordinator/skips.log"
        skip_log = Path(os.environ.get("COORDINATOR_SKIP_LOG", ""))
        self.assertNotEqual(skip_log, live)
        self.assertIn("mac-ops-test-", str(skip_log))

    def test_the_gh_usage_log_is_a_temp_file(self):
        live = Path.home() / "Library/Logs/coordinator/gh-usage.jsonl"
        self.assertNotEqual(gh_gateway.USAGE_LOG, live)
        self.assertIn("mac-ops-test-", str(gh_gateway.USAGE_LOG))


if __name__ == "__main__":
    unittest.main()
