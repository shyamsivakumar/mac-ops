import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from coordinator.bin import journal, learner


REPO = "shyamsivakumar/mac-ops"
END = datetime.fromisoformat("2026-12-03T23:33:00+00:00").timestamp()
START = END - 8 * learner.DAY
KEYS = ("ts", "event", "repo", "ticket", "pr", "head", "kind", "data")
rows = []
try:
    journal_dir = Path(journal.journal_path(END)).parent
    for path in sorted(journal_dir.iterdir()):
        if not path.match("events-[0-9][0-9][0-9][0-9]-[0-9][0-9].jsonl"):
            continue
        with path.open("rb") as stream:
            for number, line in enumerate(stream, 1):
                try:
                    raw = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(raw, dict) or not isinstance(raw.get("event"), str):
                    continue
                ts, repo = raw.get("ts"), raw.get("repo")
                if isinstance(ts, (int, float)) and START < ts <= END and repo in (REPO, None):
                    rows.append({"row_id": f"{path.name}:{number}", **{key: raw.get(key) for key in KEYS}})
except OSError as exc:
    raise SystemExit(f"learner replay: cannot read journal ({type(exc).__name__})") from None
if not rows:
    raise SystemExit("learner replay: no journal rows in the replay window")
recent = [row for row in rows if row["ts"] > END - 7 * learner.DAY]
print("Journal replay rows", len(recent),
      "event types", len({row["event"] for row in recent}))
findings = learner.deep(rows, end=END)
print("Finding totals", dict(sorted(Counter(item["query"] for item in findings).items())))

targets = {
    "Review slots": ("slow_steps", "review_slots"),
    "Function locks": ("slow_steps", "function_locks"),
    "Stacking": ("slow_steps", "stacking"),
    "#1620 first": ("slow_steps", "blocked:1620"),
    "runner.py split": ("slow_steps", "runner"),
    "Repeat findings": ("repeat_findings", None),
    "Bug classes": ("bug_classes", None),
    "Wasted builds": ("wasted_builds", None),
    "Co-change coupling": ("co_change_coupling", None),
}
for label, (query, key) in targets.items():
    matches = [item for item in findings if item["query"] == query
               and (key is None or item["predicted"]["metric"][-1] == key)]
    if not matches:
        print(label, "no matching evidence")
        continue
    item = matches[0]
    print(label, "evidence", len(item["evidence"]), item["evidence"][:3], "tickets",
          len(item["frees"]), item["frees"][:3])

score_end = max(row["ts"] for row in rows) - learner.DAY
previous = learner.deep(rows, end=score_end)
scored = learner.score(previous, rows)
checks = [item["checked"] for item in scored if item["checked"] is not None]
print("Previous predictions", len(scored), "scored", len(checks), "met", sum(check["met"] for check in checks))
print("PR #1694 journal events", dict(sorted(Counter(
    row["event"] for row in rows if row["repo"] == REPO and row["pr"] == 1694).items())))

runner_claims, deferrals = {}, {}
for row in sorted(recent, key=lambda row: row["ts"]):
    if row["repo"] != REPO:
        continue
    ticket, event, data = str(row["ticket"]), row["event"], row["data"] or {}
    if event == "claim":
        if data.get("action") == "release":
            runner_claims.pop(ticket, None)
        elif "coordinator/bin/runner.py" in data.get("files", []):
            runner_claims[ticket] = (data["expires_at"], row["row_id"])
    elif event == "start_deferred":
        for overlap in data.get("overlaps", []):
            if (claim := runner_claims.get(str(overlap["ref"]))) and claim[0] > row["ts"]:
                deferrals[row["row_id"]] = (ticket, claim[1])
print("Deferrals while the blocker held a whole runner.py claim", len(deferrals), list(deferrals.items())[:3])
