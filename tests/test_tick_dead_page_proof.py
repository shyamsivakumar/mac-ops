import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


BIN = Path(__file__).resolve().parents[1] / "coordinator/bin"
TICK_JOB = "dev.coordinator.tick"
ALARM = "tick-dead"
OTHER_CARD = {"id": "another-alarm"}


class TickDeadPageProof(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.log = self.root / "Library/Logs/coordinator/tick.log"
        self.log.parent.mkdir(parents=True)
        self.log.write_text("last tick ended\n")
        self.age_log(70)
        self.holds = self.root / ".coordinator/job-holds.json"
        self.holds.parent.mkdir()
        self.decisions = self.root / "decisions.json"
        self.decisions.write_text('{"items": []}')
        self.board = self.root / "mac-ops-owner.json"
        self.board.write_text(json.dumps({"items": [OTHER_CARD]}))
        (self.root / "kill.switch").touch()
        launchctl = self.root / "launchctl"
        launchctl.write_text(
            '#!/bin/sh\n'
            'printf "%s\\n" "$*" >> "$HOME/launchctl.calls"\n'
            'if [ "$TICK_FIXTURE" = unloaded ]; then\n'
            '    echo "Could not find service dev.coordinator.tick" >&2\n'
            '    exit 113\n'
            'fi\n'
            'echo "Could not find domain" >&2\n'
            'exit 112\n'
        )
        launchctl.chmod(0o700)

    def age_log(self, minutes):
        stamp = time.time() - 60 * minutes
        os.utime(self.log, (stamp, stamp))

    def dispatch(self, fixture="unloaded"):
        result = subprocess.run(
            [sys.executable, str(BIN / "supervisor.py"), "--dispatch"],
            env={
                "HOME": str(self.root), "PATH": f"{self.root}:/usr/bin:/bin",
                "COORDQ_DIR": str(self.root), "COORDINATOR_DECISIONS": str(self.decisions),
                "COORD_JOURNAL_DIR": str(self.root / "journal"), "TICK_FIXTURE": fixture,
            },
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("kill switch is on", result.stdout)

    def cards(self):
        self.assertEqual(json.loads(self.decisions.read_text())["items"], [])
        items = json.loads(self.board.read_text())["items"]
        self.assertIn(OTHER_CARD, items)
        return [item for item in items if item["id"] == ALARM]

    def events(self):
        rows = [json.loads(line) for log in (self.root / "journal").glob("*.jsonl")
                for line in log.read_text().splitlines()]
        tick_events = [row for row in rows if row["data"].get("alarm") == ALARM]
        for row in tick_events:
            self.assertEqual(row["data"]["board"], str(self.board))
            self.assertFalse(row["data"].get("via_tick"))
        return [row["event"] for row in tick_events]

    def probes(self):
        trace = self.root / "launchctl.calls"
        return trace.read_text().splitlines() if trace.exists() else []

    def test_unloaded_tick_raises_once_and_two_fresh_passes_withdraw_once(self):
        self.dispatch()
        cards = self.cards()
        self.assertEqual(len(cards), 1, f"expected one {ALARM} card from dispatch")
        self.assertIn("70.0 minutes", cards[0]["title"])
        self.assertIn("unloaded", cards[0]["title"])
        first_board = self.board.read_bytes()
        self.age_log(71)
        self.dispatch()
        self.assertEqual(self.board.read_bytes(), first_board)
        self.assertEqual(self.events(), ["alarm_raised"])
        self.assertEqual(self.log.read_text(), "last tick ended\n")

        for tick in (1, 2):
            self.log.write_text(f"fixture tick {tick} ended\n")
            self.dispatch()
            self.assertEqual(self.cards(), [])
        self.assertEqual(self.events(), ["alarm_raised", "alarm_withdrawn"])
        self.assertEqual(self.probes(), [f"print gui/{os.getuid()}/{TICK_JOB}"] * 2)

    def test_tick_hold_suppresses_page_and_other_jobs_hold_does_not(self):
        other_hold = {"dev.coordinator.lanes": {"reason": "lanes maintenance"}}
        self.holds.write_text(json.dumps({**other_hold, TICK_JOB: {"reason": "tick maintenance"}}))
        self.dispatch()
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.events(), [])
        self.assertEqual(self.probes(), [])
        self.assertIn(f"held: {TICK_JOB} (tick maintenance)",
                      (self.root / "dispatch.log").read_text())

        self.holds.write_text(json.dumps(other_hold))
        self.dispatch()
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.events(), ["alarm_raised"])

        self.holds.write_text(json.dumps({TICK_JOB: {"reason": "approved outage"}}))
        self.dispatch()
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.events(), ["alarm_raised", "alarm_withdrawn"])
        self.assertEqual(len(self.probes()), 1)

    def test_unreadable_launchd_and_malformed_holds_do_not_suppress_page(self):
        self.holds.write_text('{"dev.coordinator.tick":')
        self.dispatch(fixture="unavailable")
        cards = self.cards()
        self.assertEqual(len(cards), 1, f"expected one {ALARM} card without launchd state")
        self.assertIn("70.0 minutes", cards[0]["title"])
        self.assertIn("launchd state unavailable", cards[0]["title"])
        self.assertEqual(self.events(), ["alarm_raised"])
        self.assertEqual(len(self.probes()), 1)

    def test_failed_board_write_is_retried_on_the_next_pass(self):
        self.board.write_text("unreadable board")
        self.dispatch()
        self.assertEqual(self.board.read_text(), "unreadable board")
        self.assertEqual(self.events(), [])
        self.assertIn(f"{ALARM}: owner board update failed", (self.root / "dispatch.log").read_text())

        self.board.write_text(json.dumps({"items": [OTHER_CARD]}))
        self.dispatch()
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.events(), ["alarm_raised"])
