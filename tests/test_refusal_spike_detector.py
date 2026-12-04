import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import tick_health


REPO = "shyamsivakumar/mac-ops"
NOW = datetime(2026, 12, 4, 0, 0, 20).timestamp()


def refusal(number, reason, age=0, *, pr=False, event="refused"):
    return {"ts": NOW - age, "repo": REPO, "pr" if pr else "ticket": number,
            "event": event, "data": {"reason": reason}}


class RefusalSpikeTests(unittest.TestCase):
    def test_ticket_threshold_counts_distinct_references(self):
        reason = "needs exactly one stage label"
        rows = [refusal(n, reason + ", found 0") for n in (1718, 1708, 1719, 1709)]
        self.assertEqual(tick_health.refusal_spikes(rows[:3] * 6, now=NOW), [])
        self.assertEqual(tick_health.refusal_spikes(rows, now=NOW), [
            {"reason": reason, "count": 4, "tickets": [f"{REPO}#{n}" for n in (1708, 1709, 1718, 1719)]}
        ])

    def test_two_merge_conflicts_cross_the_count_threshold_across_ticks(self):
        reason = "the merge commit cannot be cleanly created"
        rows = [refusal(n, reason + ".", i * 300, pr=True)
                for i in range(11) for n in (1729, 1737)]
        self.assertEqual(tick_health.refusal_spikes(rows[:20], now=NOW), [])
        self.assertEqual(tick_health.refusal_spikes(rows[:21], now=NOW), [
            {"reason": reason, "count": 21, "tickets": [f"{REPO}#1729", f"{REPO}#1737"]}
        ])

    def test_reason_resets_after_quiet_window(self):
        reason = "nothing queued"
        rows = [refusal(1745, reason, i, pr=True) for i in range(21)]
        self.assertEqual(tick_health.refusal_spikes(rows, now=NOW + 1800), [])
        self.assertEqual(tick_health.refusal_spikes(
            rows + [refusal(1745, reason, -1801, pr=True)], now=NOW + 1801), [])

    def test_single_malformed_and_future_rows_raise_nothing(self):
        reason = "nothing queued"
        valid = refusal(1745, reason, pr=True, event="gate_skipped")
        rows = [valid, None, {**valid, "repo": "--bad"}, {**valid, "data": []},
                {**valid, "ts": False}, {**valid, "ts": float("nan")},
                {**valid, "ts": NOW + 60}, {**valid, "event": "merged"}]
        self.assertEqual(tick_health.refusal_spikes(rows, now=NOW), [])

    def test_drive_decodes_midnight_start_merge_and_gate_without_counting_success(self):
        lines = [
            "ticket #1707: waiting (refused: no header)",
            "=== 23:59:50",
            "ticket #1709: waiting (refused: template sections Standing instruction (missing))",
            "#1729 cf97c490: PASS -> merge 1 X Pull request "
            "shyamsivakumar/mac-ops#1729 is not mergeable: the merge commit cannot be cleanly created.",
            "=== 00:00:10",
            "#1745 00e26e88: no gate -> nothing queued",
            "#1745 00e26e88: PASS -> merge 0",
            "ticket #1710: waiting (refused: unknown stage label started)",
        ]
        rows = tick_health.drive_refusals(lines, captured_at=NOW, cutoff=NOW - 1800)
        self.assertEqual([(r.get("ticket"), r.get("pr"), r["data"]["reason"]) for r in rows], [
            (1709, None, "template sections Standing instruction (missing)"),
            (None, 1729, "the merge commit cannot be cleanly created."),
            (None, 1745, "nothing queued"),
            (1710, None, "unknown stage label started"),
        ])
        self.assertEqual([NOW - r["ts"] for r in rows], [30, 30, 10, 10])

    def test_tick_alarm_keeps_journal_signal_when_drive_is_unreadable_and_honors_off(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch)
            (home / tick_health.DRIVE_LOG).mkdir(parents=True)
            rows = [refusal(n, "checked base changed", pr=True) for n in range(1737, 1741)]
            with patch.object(Path, "home", return_value=home), \
                    patch.object(tick_health.journal, "recent_rows", return_value=iter(rows)), \
                    patch.object(tick_health.time, "time", return_value=NOW), \
                    patch.dict(tick_health.os.environ, {"COORD_REFUSAL_SPIKES": ""}), \
                    patch.multiple(tick_health, stale_log_alarm=lambda: "",
                                   job_exit_alarms=lambda _: "", drift_alarm=lambda: "",
                                   stop_rules_alarm=lambda: ""), \
                    patch.object(tick_health.subprocess, "run"):
                alarm = tick_health.tick_alarm()
                self.assertIn("ALARM: refusal drive log unreadable", alarm)
                self.assertIn("checked base changed (4 refusals)", alarm)
                self.assertIn(f"{REPO}#1740", alarm)
            with patch.dict(tick_health.os.environ, {"COORD_REFUSAL_SPIKES": "off"}), \
                    patch.object(tick_health.journal, "recent_rows") as read:
                self.assertEqual(tick_health.refusal_alarm(NOW), "")
                read.assert_not_called()
