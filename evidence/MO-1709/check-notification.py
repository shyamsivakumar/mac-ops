import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "coordinator/bin"))
import tick_health

with TemporaryDirectory() as scratch:
    path = Path(scratch, "decisions.json")
    path.write_text('{"items":[]}')
    fields = {"version": 1, "query": "top_lever", "evidence": ["r1"], "checked": None,
              "lever": "Split runner.py", "frees": ["shyamsivakumar/mac-ops#1657", "shyamsivakumar/mac-ops#1662"],
              "predicted": {"metric": "idle_while_blocked", "change": -2}}
    with patch.dict(os.environ, {"COORDINATOR_DECISIONS": str(path), "COORD_JOURNAL_DIR": scratch}):
        assert tick_health.learner_notification([fields]) == ""
        card, = json.loads(path.read_text())["items"]
        assert card["owner"] == "shyam" and card["kind"] == "info"
        assert "could free shyamsivakumar/mac-ops#1657, shyamsivakumar/mac-ops#1662" in card["title"]
        print(card["title"])
        assert tick_health.learner_notification([]) == ""
        assert json.loads(path.read_text())["items"] == []
        path.write_text("malformed board")
        assert "could not be written" in tick_health.learner_notification([fields])
        print("No suggestion withdraws the card. An unreadable board returns a learner alarm.")
