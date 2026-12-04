from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "coordinator/bin"))
import journal
import tick_health as health
from status_line import read_journal

with TemporaryDirectory() as scratch:
    root = Path(scratch)
    now = datetime.fromisoformat("2026-12-04T14:15:00").timestamp()
    board = root / "decisions.json"
    board.write_text('{"items":[]}')
    drive = root / "drive.log"
    drive.write_text("=== 14:13:00\nload 4: starting up to 6 live builders; 2 live\n"
                     "ticket #42 refused: unexpected format\n")
    os.utime(drive, (now, now))
    journal_root = root / "journal"
    journal_root.mkdir()
    (journal_root / "events-2026-12.jsonl").write_text("partial json\n")
    with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(journal_root), "COORDQ_DIR": scratch,
                                 "COORD_REFUSAL_SPIKES": "off", "COORD_LEARNER": "on",
                                 "COORDINATOR_DECISIONS": str(board)}), \
         patch.object(journal, "installation_receipt", return_value={}), patch.object(health, "DRIVE_LOG", drive):
        health.refusal_alarm(now)
        assert read_journal(journal_root, now - 1800, health.time.time())[0] == []
        with patch.dict(os.environ, {"COORD_LEARNER": "off"}):
            health.refusal_alarm(now, scheduled=True)
        assert read_journal(journal_root, now - 1800, health.time.time())[0] == []
        health.refusal_alarm(now, scheduled=True)
        health.refusal_alarm(now, scheduled=True)
        rows, unreadable = read_journal(journal_root, now - 1800, health.time.time())
        assert len(rows) == unreadable == 1 and rows[0]["event"] == "learner_tick"
        wait, capacity = rows[0]["data"]["findings"]
        assert wait["predicted"]["reasons"] == [{"reason": "unknown", "blockers": []}]
        assert capacity["predicted"]["idle"] == 4
        print("One receipt for two scheduled calls. Diagnostic and off calls write nothing.")
        print("Unknown wait survives one unreadable row. Idle is 4 (6 minus 2).")

        with patch.object(journal, "emit", return_value=None):
            assert "could not be recorded" in health.refusal_alarm(now + 1800, scheduled=True)
        print("A failed journal append returns a learner alarm.")
