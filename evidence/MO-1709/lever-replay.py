from datetime import datetime
from pathlib import Path
import os

import replay
from replay import journal, learner, read_journal
from tick_health import DRIVE_LOG, dispatch_refusals, drive_refusals

at = lambda t: datetime.fromisoformat("2026-12-03T" + t).timestamp()
start, end = at("12:00"), at("19:30")
queue = Path(os.environ.get("COORDQ_DIR") or Path.home() / "Code/coordinator/queue")
rows, unreadable = read_journal(os.path.expanduser(journal.DEFAULT_DIR), start - learner.WAIT_AGE, end)
drive, mtime = replay.tail(Path.home() / DRIVE_LOG)
rows.extend(drive_refusals(drive, captured_at=mtime, cutoff=start - learner.WAIT_AGE))
rows.extend(dispatch_refusals(replay.tail(queue / "dispatch.log")[0]))
observed = set()
for boundary, findings in learner.replay(rows, start, end):
    label = datetime.fromtimestamp(boundary).strftime("%H:%M")
    top = next((f for f in findings if f["query"] == "top_lever" and f["checked"] is None), None)
    if top:
        print(f"{label} top: {top['lever']} -> {', '.join(top['frees'])}")
    waits = [f for f in findings if f["query"] == "wait"]
    for kind, select in (
        ("dependency on #1620", lambda r: any(x.endswith("#1620") for x in r["blockers"])),
        ("whole cell", lambda r: r["reason"] == "coupled_cell"),
        ("runner.py whole-file claim", lambda r: r["reason"] == "file_claim" and r["file"].endswith("/runner.py")),
    ):
        if kind not in observed and (refs := sorted({f["frees"][0] for f in waits
                                                  if any(select(r) for r in f["predicted"]["reasons"])})):
            print(f"{label} first observed {kind}: {', '.join(refs)}")
            observed.add(kind)
print(f"Unreadable journal rows: {unreadable}")
