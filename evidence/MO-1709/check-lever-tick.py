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
    first = int(tick_health.time.time() // learner.TICK) * learner.TICK - learner.TICK + 60
    with patch.dict(os.environ, {"COORD_JOURNAL_DIR": scratch, "COORDQ_DIR": scratch,
                                 "COORDINATOR_DECISIONS": str(board), "COORD_LEARNER": "on",
                                 "COORD_REFUSAL_SPIKES": "off"}), \
         patch.object(journal, "installation_receipt", return_value={}), patch.object(tick_health, "DRIVE_LOG", drive):
        for index in range(3):
            stamp = first + index * learner.TICK
            prior = drive.read_text() if drive.exists() else ""
            header = datetime.fromtimestamp(stamp - 20).strftime("=== %H:%M:%S\n")
            load = "load 4: starting up to 6 live builders; 4 live\n" if index < 2 else ""
            drive.write_text(prior + header + load + "ticket #42 refused: overlaps #9 on runner.py\n")
            os.utime(drive, (stamp, stamp))
            with patch.object(tick_health.time, "time", return_value=stamp):
                assert tick_health.refusal_alarm(stamp, scheduled=True) == ""
            cards = json.loads(board.read_text())["items"]
            if index == 1:
                assert len(cards) == 1 and "#42" in cards[0]["title"] and cards[0]["owner"] == "shyam"
                print(cards[0]["title"])
            else:
                assert cards == []
        print("The first observation left the board empty. The second published one card. The third withdrew it.")
