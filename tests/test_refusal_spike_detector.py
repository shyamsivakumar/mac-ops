import sys
import unittest
from datetime import datetime
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    from tick_health import drive_refusals, refusal_spikes

NOW = datetime(2026, 12, 4, 0, 0, 20).timestamp()
REPO = "shyamsivakumar/mac-ops"


class RefusalSpikeTests(unittest.TestCase):
    def test_strict_count_and_ticket_thresholds(self):
        cases = [(1, (1745,), 0, []), (18, (1708, 1709, 1718), 0, []),
                 (4, (1708, 1709, 1718, 1719), 0, [4]), (20, (1729, 1737), 150, []),
                 (21, (1729, 1737), 150, [21]), (21, (1729, 1737), 1800, [])]
        for count, numbers, step, expected in cases:
            with self.subTest(count=count, numbers=numbers, step=step):
                rows = [{"ts": NOW - i * step, "repo": REPO, "event": "refused",
                         "pr": numbers[i % len(numbers)], "data": {"reason": "merge refused"}}
                        for i in range(count)]
                hits = refusal_spikes([None, *rows], now=NOW)
                self.assertEqual([hit["count"] for hit in hits], expected)
                self.assertEqual([hit["tickets"] for hit in hits], [[f"{REPO}#{n}" for n in numbers]] if expected else [])

    def test_drive_passes_across_midnight(self):
        lines = ["=== 23:59:50", "ticket #1709: waiting (refused: template sections Standing instruction (missing))",
                 "#1729 cf97c490: PASS -> merge 1 X Pull request "
                 "shyamsivakumar/mac-ops#1729 is not mergeable: the merge commit cannot be cleanly created.",
                 "=== 00:00:10", "#1745 00e26e88: no gate -> nothing queued", "#1745 00e26e88: PASS -> merge 0"]
        rows = drive_refusals(lines, captured_at=NOW, cutoff=NOW - 1800)
        self.assertEqual([(r.get("ticket"), r.get("pr"), NOW - r["ts"], r["data"]["reason"]) for r in rows], [
            (1709, None, 30, "template sections Standing instruction (missing)"),
            (None, 1729, 30, "the merge commit cannot be cleanly created."),
            (None, 1745, 10, "nothing queued"),
        ])
