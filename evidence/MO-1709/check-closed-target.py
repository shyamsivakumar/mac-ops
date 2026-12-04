from datetime import datetime
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "coordinator/bin"))
import journal
import learner
import tick_health

with TemporaryDirectory() as scratch:
    root = Path(scratch)
    board = root / "decisions.json"
    board.write_text('{"items":[]}')
    drive = root / "drive.log"
    first = datetime.fromisoformat("2026-12-04T14:01:00").timestamp()
    with patch.dict(os.environ, {"COORD_JOURNAL_DIR": scratch, "COORDQ_DIR": scratch,
                                 "COORDINATOR_DECISIONS": str(board), "COORD_LEARNER": "on",
                                 "COORD_REFUSAL_SPIKES": "off"}), \
         patch.object(journal, "installation_receipt", return_value={}), patch.object(tick_health, "DRIVE_LOG", drive):
        for index in range(3):
            stamp = first + index * learner.TICK
            header = datetime.fromtimestamp(stamp - 20).strftime("=== %H:%M:%S")
            with drive.open("a") as stream:
                stream.write(f"{header}\nload 4: starting up to 6 live builders; 4 live\n"
                             "ticket #42 refused: blocked by open #9\n")
            os.utime(drive, (stamp, stamp))
            with patch.object(tick_health.time, "time", return_value=stamp - 60):
                if index == 2:
                    assert journal.emit("ticket_closed", "ticket", repo="shyamsivakumar/mac-ops", ticket=9)
            with patch.object(tick_health.time, "time", return_value=stamp):
                assert tick_health.refusal_alarm(stamp, scheduled=True) == ""
            cards = json.loads(board.read_text())["items"]
            if index == 1:
                assert len(cards) == 1 and cards[0]["owner"] == "shyam"
                assert "#9" in cards[0]["title"] and "#42" in cards[0]["title"]
            else:
                assert cards == [], cards
print("One tick left the board empty. Two ticks published #9 for #42. Closing #9 withdrew the card despite a later refusal.")
