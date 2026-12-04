import os, sys, time
from collections import Counter
from datetime import datetime
from pathlib import Path
sys.path.insert(0, "coordinator/bin")
import learner, tick_health
from status_line import read_journal

def logs(now):
    rows = []
    lines = (Path.home() / tick_health.DRIVE_LOG).read_text(errors="replace").split("\n")[:-1]
    rows += tick_health.drive_refusals(lines, captured_at=(Path.home() / tick_health.DRIVE_LOG).stat().st_mtime, cutoff=now - 2 * 86400)
    dispatch = Path.home() / "Code/coordinator/queue/dispatch.log"
    if dispatch.exists():
        rows += tick_health.dispatch_refusals(dispatch.read_text(errors="replace").split("\n"))
    return rows

def run(label, start, end):
    journal_rows, unreadable = read_journal(os.path.expanduser("~/.local/state/coordinator/journal"), start - 3600, end)
    rows = [*logs(time.time()), *journal_rows]
    print(f"\n### {label}\n\njournal rows {len(journal_rows)}, unreadable {unreadable}\n")
    print("| tick | waiting | by reason | idle (max - live) |\n| --- | --- | --- | --- |")
    for boundary, findings in learner.replay(rows, start, end):
        s = learner.summary(findings)
        idle = "unknown" if s["idle"] is None else f"{s['idle']} ({s['max']} - {s['live']})"
        reasons = ", ".join(f"{k} {v}" for k, v in sorted(s["reasons"].items())) or "none"
        print(f"| {datetime.fromtimestamp(boundary):%m-%d %H:%M} | {len(s['waiting'])} | {reasons} | {idle} |")
    return rows

def at(text):
    return datetime.fromisoformat(text).timestamp()

run("2026-12-03 12:00-19:30 local (journal + drive.log + dispatch.log)", at("2026-12-03T12:00"), at("2026-12-03T19:30"))
rows = run("2026-12-04 12:00-now local (journal + drive.log + dispatch.log)", at("2026-12-04T12:00"), time.time())
now = time.time() - time.time() % learner.TICK
print("\n### Detail at the last boundary\n")
for f in learner.tick(rows, now=now):
    p = f["predicted"]
    print(f"- {f['query']} {f['frees']}: {f['lever']} (evidence {f['evidence']})")
