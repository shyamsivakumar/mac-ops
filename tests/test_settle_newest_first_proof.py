"""The settle pass lists merged PRs newest first, so a cap drops the oldest, not today's merges.

Tick alert 2026-12-06: 300+ merges in 3 days hit SETTLE TRUNCATED and left 9 just-merged tickets open.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator/overnight"), str(ROOT / "coordinator/bin")]
import lane_merge  # noqa: E402


class SettleNewestFirst(unittest.TestCase):
    def test_merged_list_is_sorted_newest_first_with_room(self):
        calls = []

        def run(cmd, **_):
            calls.append(cmd)
            return "[]"

        with patch.object(lane_merge, "run", run, create=True):
            lane_merge.settle_merged_prs("shyamsivakumar/mac-ops", {})
        cmd = calls[0]
        search = cmd[cmd.index("--search") + 1]
        self.assertIn("sort:updated-desc", search)
        self.assertGreaterEqual(int(cmd[cmd.index("--limit") + 1]), 1000)


if __name__ == "__main__":
    unittest.main()
