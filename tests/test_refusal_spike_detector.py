import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    from tick_health import drive_refusals, refusal_alarm, refusal_spikes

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

    def test_refill_refusals_reach_alarm_with_repository_and_ticket(self):
        stamp = datetime.fromtimestamp(NOW).strftime("%Y-%m-%d %H:%M:%S")
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {
            "HOME": home, "COORDQ_DIR": home, "COORD_JOURNAL_DIR": home, "COORD_REFUSAL_SPIKES": "",
        }):
            path = Path(home) / "dispatch.log"
            path.write_text(
                "junk\n"
                + "2026-02-31 00:00:00 refill refused example/other#9: refused: bad labels\n"
                + "".join(f"{stamp} refill refused example/other#{n}: refused: bad labels\n" for n in range(1, 5))
            )
            self.assertEqual(refusal_alarm(NOW),
                             "ALARM: refusal spike: bad labels (4 in 30 min, 4 in episode): "
                             "example/other#1, example/other#2, example/other#3, example/other#4")

    def test_current_window_and_continuing_episode_report_independent_counts(self):
        rows = [{"ts": NOW - i * 150, "repo": REPO, "event": "refused", "pr": 1737 if i < 12 else 1729,
                 "data": {"reason": "merge refused"}} for i in range(21)]
        alert, = refusal_spikes(rows, now=NOW)
        self.assertEqual((alert["window_count"], alert["count"]), (12, 21))
        self.assertEqual(alert["window_tickets"], [f"{REPO}#1737"])
        self.assertEqual(alert["tickets"], [f"{REPO}#1729", f"{REPO}#1737"])
