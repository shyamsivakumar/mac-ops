"""Replay real journal events through the new journal helpers and count invariant violations.

usage: python3 replay.py <journal.jsonl>... ; prints before/after counts as JSON.
The helpers run unchanged; only recent_rows reads an in-memory journal and time is the event time.
"""
import collections, json, os, sys, tempfile
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../coordinator/bin"))
import journal

def load(paths):
    rows = []
    for path in paths:
        for line in open(path):
            try: rows.append(json.loads(line))
            except ValueError: pass
    return sorted(rows, key=lambda r: r["ts"])

def count(rows):
    """I0 merges outside the state machine, I4 starts with an attempt still open, dup side effects in 10 min."""
    c = collections.Counter(); open_ = {}; last = {}
    for r in rows:
        e, k = r["event"], (r.get("repo"), str(r.get("ticket")))
        if e == "merged_outside_lane": c["I0_merged_outside_lane"] += 1
        if e == "merged": c["merged_rows"] += 1
        if e == "ticket_started":
            if open_.get(k): c["I4_leaked_attempts"] += 1
            open_[k] = True
        elif e in ("attempt_ended", "ticket_closed", "ticket_abandoned"): open_[k] = False
        if e in ("ticket_started", "gate_queued", "fix_sent"):
            d = r.get("data") or {}
            key = (e, r.get("repo"), r.get("ticket") if e == "ticket_started" else r.get("pr"),
                   None if e == "ticket_started" else r.get("head"), d.get("reviewer") or r.get("model"))
            if e == "ticket_started" and open_.get(k) and k in last and r["ts"] - last[k] < 600: c["dup_side_effects"] += 1
            elif e != "ticket_started" and key in last and r["ts"] - last[key] < 600: c["dup_side_effects"] += 1
            last[key if e != "ticket_started" else k] = r["ts"]
    return dict(c)

def replay(rows):
    out = []
    now = [0.0]
    with tempfile.TemporaryDirectory() as tmp, \
         mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": tmp}), \
         mock.patch.object(journal, "recent_rows", lambda now=None: iter(out)), \
         mock.patch.object(journal, "emit", lambda event, actor, **f: out.append(
             {"ts": now[0], "event": event, "actor": actor, **{k: f.pop(k, None) for k in journal.COMMON}, "data": f})):
        for r in rows:
            now[0] = r["ts"]
            with mock.patch.object(journal.time, "time", return_value=r["ts"]):
                e, d = r["event"], r.get("data") or {}
                if e == "ticket_started":
                    prior = journal.open_attempt(r.get("repo"), r.get("ticket"))
                    if prior and r["ts"] - prior["ts"] < journal.SIDE_EFFECT_WINDOW:
                        continue  # ticket start refuses
                    journal.end_attempt(r.get("repo"), r.get("ticket"), "superseded")
                elif e == "ticket_closed":
                    journal.end_attempt(r.get("repo"), r.get("ticket"), "completed")
                elif e == "ticket_abandoned":
                    journal.end_attempt(r.get("repo"), r.get("ticket"), "cut")
                elif e == "merged_outside_lane":
                    r = {**r, "event": "merged", "data": {**d, "via": "outside_lane"}}
                out.append(r)
    return out

if __name__ == "__main__":
    rows = load(sys.argv[1:])
    after = replay(rows)
    print(json.dumps({"events": len(rows), "before": count(rows), "after": count(after),
                      "attempt_ended": collections.Counter(r["data"].get("status") for r in after if r["event"] == "attempt_ended")}, indent=1))
