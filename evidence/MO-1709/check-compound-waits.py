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

with TemporaryDirectory() as directory:
    root = Path(directory)
    board = root / "decisions.json"
    board.write_text('{"items":[]}')
    drive = root / "drive.log"
    first = int(tick_health.time.time() // learner.TICK) * learner.TICK - learner.TICK + 60
    dependency = "blocked by open shyamsivakumar/mac-ops#9"
    approval = '; text blockers: the body requires an approval before building: "Review #9"'
    with patch.dict(os.environ, {"COORD_JOURNAL_DIR": directory, "COORDQ_DIR": directory,
                                 "COORDINATOR_DECISIONS": str(board), "COORD_REFUSAL_SPIKES": "off"}), \
         patch.object(journal, "installation_receipt", return_value={}), patch.object(tick_health, "DRIVE_LOG", drive):
        os.environ.pop("COORD_LEARNER", None)
        for index in range(3):
            stamp = first + index * learner.TICK
            header = datetime.fromtimestamp(stamp - 20).strftime("=== %H:%M:%S\n")
            with drive.open("a") as log:
                log.write(header + "load 4: starting up to 6 live builders; 4 live\n")
                log.write(f"ticket #42 refused: {dependency}{approval}\n")
                log.write(f"ticket #43 refused: {dependency}{approval if index == 2 else ''}\n")
            os.utime(drive, (stamp, stamp))
            with patch.object(tick_health.time, "time", return_value=stamp):
                assert tick_health.refusal_alarm(stamp, scheduled=True) == ""
            cards = json.loads(board.read_text())["items"]
            if index == 1:
                assert len(cards) == 1 and cards[0]["owner"] == "shyam"
                title = cards[0]["title"]
                assert "#43." in title and "#42" not in title and "1 fewer idle builders" in title
                print(title)
            else:
                assert cards == []
    print("One observation left the board empty. A new approval withdrew the card with two idle builders.")
