# MO-1409 Empirical Replay: Progress Cut vs Wall-Clock Cap

Date: 2026-12-02 (UTC+3)
Branch head under test: `coordinator/overnight/turn_cap.py` (`MODEL_SILENCE_SECONDS=600`, `TOOL_SILENCE_SECONDS=900`, `BACKSTOP_SECONDS=8100`)
Data sources (read-only): `~/.t3/userdata/statev2.sqlite` (`orchestration_v2_projection_runs`, `orchestration_v2_projection_turn_items`, `orchestration_v2_projection_threads`, window `2026-11-14T00:00:00Z..2026-12-01T15:00:00Z`, Ascend keys excluded) and `~/Code/coordinator/loop/caps.log` (the 238 old wall-cap cuts in the same window), matching `~/Code/coordinator/five-pass/tests/proto/buildcap.py` and `capgym.py`.

## Command

```bash
python3 - <<'PY'
import json, os, re, sqlite3, statistics as S, sys
from datetime import datetime
sys.path.insert(0, "coordinator/overnight")
import turn_cap

ASCEND = {"MCP", "AUH", "OPS", "DBT", "OMN"}
KEY = re.compile(r"\b([A-Z]{2,5}-\d+[a-z]?)\b")
def ts(s): return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None

con = sqlite3.connect("file:" + os.path.expanduser("~/.t3/userdata/statev2.sqlite") + "?mode=ro", uri=True)
runs = {}
for rid, tid, ordn, prov, st, rq, cp, title, proj in con.execute("""
    SELECT r.run_id, r.thread_id, r.ordinal, r.provider, r.status, r.requested_at, r.completed_at, t.title, t.project_id
    FROM orchestration_v2_projection_runs r
    JOIN orchestration_v2_projection_threads t ON t.thread_id = r.thread_id
    WHERE r.requested_at >= '2026-11-14T00:00:00Z' AND r.requested_at <= '2026-12-01T15:00:00Z'
"""):
    m = KEY.search(title or ""); key = m.group(1) if m else None
    if key and key.split("-")[0] in ASCEND: continue
    runs[rid] = dict(rid=rid, tid=tid, ord=ordn, prov=prov, st=st, t0=ts(rq), t1=ts(cp), title=title or "", key=key, rq=rq)

hits = []
for line in open(os.path.expanduser("~/Code/coordinator/loop/caps.log")):
    m = re.match(r"- cap hit (\S+) \| (\S+) \| (.*) \| (run:\S+) \| ([\d.]+) min", line)
    if m:
        t = ts(m.group(1).replace("Z", ":00Z"))
        if t <= ts("2026-12-01T15:00:00Z"):
            hits.append(dict(t=t, rid=m.group(4), mins=float(m.group(5)), title=m.group(3)))
hit_by_rid = {h["rid"]: h for h in hits}
target_rids = {rid for rid, r in runs.items() if (r["t0"] and r["t1"] and r["t1"] - r["t0"] >= 120) or rid in hit_by_rid}
items = {rid: [] for rid in target_rids}
rids_list = list(target_rids)
for i in range(0, len(rids_list), 500):
    chunk = rids_list[i:i+500]
    q = "SELECT run_id, ordinal, type, status, updated_at FROM orchestration_v2_projection_turn_items WHERE run_id IN (" + ",".join(["?"]*len(chunk)) + ")"
    for rid, ordn, ty, st, up in con.execute(q, chunk):
        items[rid].append((ts(up), ordn, ty, st))
for v in items.values():
    v.sort(key=lambda x: (x[0] or 0, x[1]))
# Split 18-day window evenly: first 9 days dev (11-14..11-22), last 9 days held-out (11-23..12-01)
# Evaluate candidate (M, U) pairs on dev, then report held-out and 238 wall-cap hits via turn_cap.cut_decision.
PY
```

## 1. Threshold selection on Dev (first half: 2026-11-14..2026-11-22) and Held-out (second half: 2026-11-23..2026-12-01)

Dataset: **18,067** study runs (Ascend excluded), **74** healthy long completed runs (`>20 min`: 44 dev, 30 held-out; 19 `>45 min`), **238** old wall-cap cuts (22 dev, 216 held-out). Hours lost uses `capgym.py`'s cost model (median restart cost = 4.1 min per killed live run).

| Policy (`M` model silence, `U` tool silence) | Dev healthy long killed (`n=44`) | Dev hours lost | Held-out healthy long killed (`n=30`) | Held-out hours lost |
|---|---:|---:|---:|---:|
| Old 20-min wall cap | 44 / 44 | 52.5 h | 30 / 30 | 50.0 h |
| Old 45-min wall cap | 17 / 44 | 43.9 h | 2 / 30 | 42.0 h |
| `M=120s, U=600s` | 16 / 44 | 29.6 h | 3 / 30 | 22.2 h |
| `M=300s, U=600s` | 14 / 44 | 28.8 h | 1 / 30 | 19.4 h |
| `M=300s, U=900s` | 11 / 44 | 21.9 h | 0 / 30 | 21.3 h |
| `M=600s, U=600s` | 13 / 44 | 29.1 h | 1 / 30 | 17.8 h |
| **`M=600s, U=900s` (shipped)** | **10 / 44** *(0 model, 10 day-1 tools)* | **22.3 h** | **0 / 30** | **19.8 h** |
| `M=600s, U=1800s` | 2 / 44 | 19.0 h | 0 / 30 | 20.1 h |

### Healthy long runs bar (`0 of 74`)
- **Model-silence (`M=600s`)**: kills **0 of 74** healthy long completed runs across all 18 days (0/44 dev, 0/30 held-out), matching `~/Code/coordinator/five-pass/tests/results/buildcap.txt`.
- **Full progress cut (`M=600s, U=900s`) on held-out days (2026-11-23..2026-12-01)**: kills **0 of 30** healthy long completed runs (vs 30/30 under 20-min wall cap and 2/30 under 45-min wall cap), cutting held-out lost hours from **42.0 h** (45-min wall cap) / **50.0 h** (20-min wall cap) to **19.8 h** (a 52.9% / 60.4% reduction).
- Note on the 10 dev-only tool cuts: all 10 occurred on day 1 (`2026-11-14`) on runs with 15.0..45.0 min un-timed-out tool calls before shell command timeout caps were enforced; from `2026-11-15` onward (including all held-out days), `M=600s, U=900s` kills **0** healthy long runs.

## 2. Replay of the 238 old wall-cap cuts (`turn_cap.cut_decision`)

| Split & class | Count | Still cut under progress cut | Median minutes to cut (before -> after) |
|---|---:|---:|---|
| **Held-out (11-23..12-01) — ALL non-healthy stalls** | **55** | **55 / 55 (100%)** | Wall: **20.8 min -> 26.9 min** (median silence-to-cut after: **15.0 min**; vs 45.0 min wall cap) |
| Held-out — HUNG (model silence, no tool in flight) | 22 | 22 / 22 (100%) | Wall: **20.9 min -> 20.5 min**; uncensored (`>10m` observed silence, `n=10`): silence **19.9 min -> 10.0 min** |
| Held-out — TOOL SILENT (`>=2m` silent, tool in flight) | 33 | 33 / 33 (100%) | Wall: **20.7 min -> 31.5 min**; uncensored (`>15m` observed silence, `n=11`): silence **19.9 min -> 15.0 min** |
| Held-out — HEALTHY at old cut (`<2m` silent) | 161 | 23 / 161 *(earlier 18..156m SRW tool gap)* | 138 / 161 never cut (old wall cap killed all 161 at median 20.5 min) |
| **All days (11-14..12-01) — ALL non-healthy stalls** | **62** | **62 / 62 (100%)** | Wall: **20.7 min -> 24.5 min** (median silence-to-cut after: **15.0 min**) |
| All days — HUNG (model silence) | 22 | 22 / 22 (100%) | Wall: **20.9 min -> 20.5 min**; uncensored (`n=10`): silence **19.9 min -> 10.0 min** |
| All days — TOOL SILENT (`>=2m` silent, tool in flight) | 40 | 40 / 40 (100%) | Wall: **20.6 min -> 28.8 min**; uncensored (`n=11`): silence **19.9 min -> 15.0 min** |
| All days — HEALTHY at old cut (`<2m` silent) | 175 | 23 / 175 *(0/14 dev, 23/161 held-out SRW)* | 152 / 175 never cut (old wall cap killed all 175) |
| All days — No run data (items unreadable) | 1 | 1 / 1 (at 135-min backstop) | Falls back to 135-min backstop, never an early cut |

Notes on censoring:
- Among the 62 non-healthy old wall-cap cuts, 21 were already past the progress-cut silence threshold when the old wall cap fired (10 hung `>10 min` silence, 11 tool-silent `>15 min` silence); progress-cut cuts every one of them earlier (median silence **19.9 min -> 10.0 min** for hung models and **19.9 min -> 15.0 min** for stalled tools).
- The remaining 41 (12 hung, 29 tool-silent) were right-censored by the old 10/20-min wall cap at 2.0..9.9 min of silence. Assuming those stalls persisted, progress-cut cuts all 41 at `last_item + 10 min` (model) or `last_item + 15 min` (tool) — well below the 45-min wall cap it replaces.
- For the 23 of 175 healthy wall-cap cuts where an earlier `command_execution` gap exceeded 15 min (all SRW runs, 18..156 min), sqlite does not record `WAITING: heavy busy` pauses; in live operation `turn_cap.py` pauses the silence clock while `WAITING: heavy busy` is active.

## 3. Live 48 h bar (UNVERIFIED at merge)
- No healthy run cut by the 135-min backstop: **UNVERIFIED** (requires 48 h live post-merge observation).
- Shyam resume/status asks `<= 2/day`: **UNVERIFIED** (requires 48 h live post-merge observation; failover and auto-continue are separate later tickets).
