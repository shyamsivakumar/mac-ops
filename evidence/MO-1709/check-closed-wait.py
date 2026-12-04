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
    first = int(tick_health.time.time() // learner.TICK) * learner.TICK - 2 * learner.TICK + 60
    with patch.dict(os.environ, {"COORD_JOURNAL_DIR": scratch, "COORDQ_DIR": scratch,
                                 "COORDINATOR_DECISIONS": str(board), "COORD_LEARNER": "on",
                                 "COORD_REFUSAL_SPIKES": "off"}), \
         patch.object(journal, "installation_receipt", return_value={}), patch.object(tick_health, "DRIVE_LOG", drive):
        for index, reason in enumerate(("issue is closed; text blockers: #9 is open",
                                        "blocked by open #9", "blocked by open #9")):
            stamp = first + index * learner.TICK
            header = datetime.fromtimestamp(stamp - 20).strftime("=== %H:%M:%S")
            with drive.open("a") as stream:
                stream.write(f"{header}\nload 4: starting up to 6 live builders; 4 live\n"
                             f"ticket #42 refused: {reason}\n")
            os.utime(drive, (stamp, stamp))
            with patch.object(tick_health.time, "time", return_value=stamp):
                assert tick_health.refusal_alarm(stamp, scheduled=True) == ""
            cards = json.loads(board.read_text())["items"]
            if index < 2:
                assert cards == [], f"Premature notice at tick {index + 1}"
            else:
                assert len(cards) == 1 and cards[0]["owner"] == "shyam", cards
                assert "#42" in cards[0]["title"] and "#9" in cards[0]["title"], cards
                print(cards[0]["title"])
    print("Closed issue and one open wait left the board empty. Two open waits published one card.")
