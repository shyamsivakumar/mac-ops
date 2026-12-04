from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "coordinator/bin"))
import claims
import journal

with TemporaryDirectory() as scratch, patch.dict(os.environ, {"COORD_JOURNAL_DIR": scratch}), \
     patch.object(journal, "installation_receipt", return_value={}):
    first = claims.claim("owner/repo#1", ["runner.py"], "one", 600, None)
    claim_id = first["data"]["claim_id"]
    claims._change("handover", claim_id, files=["runner.py::one"])
    claims.claim("owner/repo#2", ["runner.py::two"], "two", 600, None)
    expected = {(row["repo"], row["ticket"]): row for row in claims.live()}
    claims._change("handover", claim_id, expected=expected, files=["runner.py"])
    rows = claims.live()
    assert claims._overlap(rows[0]["data"]["files"][0], rows[1]["data"]["files"][0])
    print("The current rollback API restored runner.py while another live claim held runner.py::two.")
