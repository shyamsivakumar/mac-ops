import json
import sqlite3
from collections import Counter
from datetime import datetime

from coordinator.bin import history_store, learner


REPO = "shyamsivakumar/mac-ops"
END = datetime.fromisoformat("2026-12-03T23:33:00+00:00").timestamp()
KEYS = ("row_id", "ts", "event", "repo", "ticket", "pr", "head", "kind", "data")
sql = f"SELECT {', '.join(KEYS)} FROM journal WHERE ts > ? AND ts <= ? AND (repo = ? OR repo IS NULL)"
try:
    records = history_store.query(sql, (END - 8 * learner.DAY, END, REPO))
except (OSError, ValueError, ImportError, sqlite3.DatabaseError) as exc:
    raise SystemExit(f"learner replay: cannot read history store ({type(exc).__name__})") from None
if not records:
    raise SystemExit("learner replay: no journal rows in the replay window")
rows = [{key: record[index] for index, key in enumerate(KEYS)} for record in records]
for row in rows:
    row["data"] = json.loads(row["data"])
recent = [row for row in rows if row["ts"] > END - 7 * learner.DAY]
print("History store version", history_store.VERSION, "journal rows", len(recent),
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
