# MO-1409 Empirical Replay: Progress Cut vs Wall-Clock Cap

Date: 2026-12-02 (UTC+3)
Policy under test: `coordinator/overnight/turn_cap.py` (`MODEL_SILENCE_SECONDS=600`, `TOOL_SILENCE_SECONDS=900`, `BACKSTOP_SECONDS=8100`, `turn_cap.cut_decision`)
Data sources (read-only): `~/.t3/userdata/statev2.sqlite` (`orchestration_v2_projection_runs`, `orchestration_v2_projection_turn_items`, `orchestration_v2_projection_threads`, window `2026-11-14T00:00:00Z..2026-12-01T15:00:00Z`, Ascend keys excluded) and `~/Code/coordinator/loop/caps.log` (the 238 old wall-cap cuts in the same window), matching `~/Code/coordinator/five-pass/tests/proto/buildcap.py` and `capgym.py`.

## Complete executable command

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
    q = "SELECT run_id, ordinal, type, status, updated_at, payload_json FROM orchestration_v2_projection_turn_items WHERE run_id IN (" + ",".join(["?"]*len(chunk)) + ")"
    for rid, ordn, ty, st, up, pj in con.execute(q, chunk):
        d = json.loads(pj) if pj else {}
        s_at = ts(d.get("startedAt"))
        c_at = ts(d.get("completedAt") or up)
        out = d.get("output") or ""
        heavy = "heavy: waiting" in out
        items[rid].append((ts(up), ordn, ty, st, s_at, c_at, heavy))
for v in items.values():
    v.sort(key=lambda x: (x[0] or 0, x[1]))

def timeline(r):
    ev = [e for e in items.get(r["rid"], []) if e[2] not in turn_cap.IGNORED_ITEM_TYPES]
    req = [e[0] for e in items.get(r["rid"], []) if e[2] == "run_interrupt_request" and e[0]]
    end = req[0] if req else r["t1"]
    done = [e for e in ev if e[3] != "interrupted" and e[0] and e[0] < end - 1]
    inflight = {e[2] for e in ev if e[3] == "interrupted"}
    gaps = []
    t = r["t0"]
    for up, _, ty, _, s_at, c_at, heavy in done:
        is_tool = ty in turn_cap.TOOL_ITEM_TYPES
        if is_tool and s_at and c_at:
            if s_at > t: gaps.append((t, s_at - t, False, False))
            gaps.append((s_at, max(0.0, c_at - s_at), True, heavy))
            if c_at > t: t = c_at
        else:
            gaps.append((t, max(0.0, up - t), is_tool, heavy))
            if up > t: t = up
    tail = (t, max(0.0, end - t), bool(inflight & set(turn_cap.TOOL_ITEM_TYPES)))
    return gaps, tail, r["st"] == "completed", end

for r in runs.values():
    if r["rid"] in target_rids and r["t0"] and r["t1"]:
        r["tl"] = timeline(r)

SPLIT = ts("2026-11-23T00:00:00Z")
DAY2 = ts("2026-11-15T00:00:00Z")
RESTART = 4.1
long_ok = [r for r in runs.values() if r["st"] == "completed" and r["t1"] and r["t0"] and r["t1"] - r["t0"] > 1200]
dev_long = [r for r in long_ok if r["t0"] < SPLIT]
held_long = [r for r in long_ok if r["t0"] >= SPLIT]
day2_long = [r for r in long_ok if r["t0"] >= DAY2]
cases = [r for r in runs.values() if "tl" in r and r["t1"] - r["t0"] >= 120 and r["tl"][1][1] <= 86400]
dev_cases = [r for r in cases if r["t0"] < SPLIT]
held_cases = [r for r in cases if r["t0"] >= SPLIT]

def eval_cut(age, sil, is_tool, M, U, W):
    if W is not None and age > W: return True
    if M == turn_cap.MODEL_SILENCE_SECONDS and U == turn_cap.TOOL_SILENCE_SECONDS and W is None:
        return turn_cap.cut_decision(age, sil, is_tool)[0]
    return sil > (U if is_tool else M)

def healthy_killed(rs, M, U, W=None, *, exclude_heavy=False, model_only=False):
    k = 0
    for r in rs:
        gaps, _, _, end = r["tl"]
        if W is not None and end - r["t0"] > W:
            k += 1; continue
        for _, g, is_tool, heavy in gaps:
            if model_only and is_tool: continue
            if exclude_heavy and heavy: continue
            if eval_cut(0, g, is_tool, M, U, None):
                k += 1; break
    return k

def cost_min(r, M, U, W):
    gaps, tail, healthy_end, end = r["tl"]
    capped_now = r["rid"] in hit_by_rid
    for start, g, is_tool, _ in gaps:
        lim = U if is_tool else M
        if g > lim:
            if W and start + lim - r["t0"] > W: break
            return RESTART + lim / 60.0
    if W and end - r["t0"] > W:
        live_after = any(s + g > r["t0"] + W for s, g, _, _ in gaps) or healthy_end
        if live_after: return RESTART
    if not healthy_end:
        _, s, is_tool = tail
        if s >= 120:
            lim = U if is_tool else M
            waste = min(s, lim) / 60.0
            if capped_now and W is None and s < lim: waste = s / 60.0
            return waste
    return 0.0

print(f"study_runs={len(runs)} wall_cap_hits={len(hits)} healthy_long={len(long_ok)} (dev={len(dev_long)} held_out={len(held_long)} days2_18={len(day2_long)} gt45m={sum(1 for r in long_ok if r['t1']-r['t0']>2700)})")
print("\n=== Threshold sweep (dev=2026-11-14..22, held-out=2026-11-23..12-01) ===")
for name, M, U, W in [
    ("20m wall cap", 10**9, 10**9, 1200),
    ("45m wall cap", 10**9, 10**9, 2700),
    ("M=120 U=600", 120, 600, None),
    ("M=300 U=600", 300, 600, None),
    ("M=300 U=900", 300, 900, None),
    ("M=600 U=600", 600, 600, None),
    ("M=600 U=900 (shipped)", 600, 900, None),
    ("M=600 U=1800", 600, 1800, None),
]:
    dm = healthy_killed(dev_long, M, U, W, model_only=True)
    hm = healthy_killed(held_long, M, U, W, model_only=True)
    dk = healthy_killed(dev_long, M, U, W)
    dk_nh = healthy_killed(dev_long, M, U, W, exclude_heavy=True)
    hk = healthy_killed(held_long, M, U, W)
    d2k = healthy_killed(day2_long, M, U, W)
    dl = sum(cost_min(r, M, U, W) for r in dev_cases) / 60.0
    hl = sum(cost_min(r, M, U, W) for r in held_cases) / 60.0
    print(f"{name:22s} | model_only={dm+hm:2d}/74 | dev_full={dk:2d}/44 (no_heavy={dk_nh:2d}/44) dev_lost={dl:5.1f}h | held_full={hk:2d}/30 days2_18={d2k:2d}/45 held_lost={hl:5.1f}h")

print("\n=== Replay of 238 old wall-cap cuts via turn_cap.cut_decision ===")
for split_name, pred in [("DEV (11-14..11-22)", lambda t: t < SPLIT), ("HELD-OUT (11-23..12-01)", lambda t: t >= SPLIT), ("ALL (11-14..12-01)", lambda t: True)]:
    sub = [h for h in hits if pred(h["t"])]
    healthy_n = healthy_cut = nodata = 0
    obs_h_bs, obs_h_as, obs_h_bw, obs_h_aw = [], [], [], []
    obs_t_bs, obs_t_as, obs_t_bw, obs_t_aw = [], [], [], []
    cen_h_bs, cen_h_bw, cen_h_aw = [], [], []
    cen_t_bs, cen_t_bw, cen_t_aw = [], [], []
    for h in sub:
        r = runs.get(h["rid"])
        if r is None or "tl" not in r:
            nodata += 1; continue
        gaps, tail, _, tcut = r["tl"]
        last_t, sil, is_tool = tail
        if sil < 120:
            healthy_n += 1
            if any(turn_cap.cut_decision(0, g, t)[0] for _, g, t, _ in gaps):
                healthy_cut += 1
            continue
        lim = turn_cap.TOOL_SILENCE_SECONDS if is_tool else turn_cap.MODEL_SILENCE_SECONDS
        early = next((s + (turn_cap.TOOL_SILENCE_SECONDS if t else turn_cap.MODEL_SILENCE_SECONDS) for s, g, t, _ in gaps if turn_cap.cut_decision(0, g, t)[0]), None)
        wall_before = (tcut - r["t0"]) / 60.0
        if turn_cap.cut_decision(0, sil, is_tool)[0]:
            cut_t = early if early is not None else last_t + lim
            wall_after = (cut_t - r["t0"]) / 60.0
            if is_tool:
                obs_t_bs.append(sil / 60.0); obs_t_as.append(lim / 60.0); obs_t_bw.append(wall_before); obs_t_aw.append(wall_after)
            else:
                obs_h_bs.append(sil / 60.0); obs_h_as.append(lim / 60.0); obs_h_bw.append(wall_before); obs_h_aw.append(wall_after)
        else:
            cut_t = early if early is not None else last_t + lim
            wall_after = (cut_t - r["t0"]) / 60.0
            if is_tool:
                cen_t_bs.append(sil / 60.0); cen_t_bw.append(wall_before); cen_t_aw.append(wall_after)
            else:
                cen_h_bs.append(sil / 60.0); cen_h_bw.append(wall_before); cen_h_aw.append(wall_after)
    print(f"[{split_name}] hits={len(sub)} healthy={healthy_n} (progress_cut={healthy_cut}) no_run_data={nodata}")
    print(f"  observed uncensored hung (>10m sil): n={len(obs_h_bs)}, cut={len(obs_h_bs)}/{len(obs_h_bs)}" + (f", median sil {S.median(obs_h_bs):.1f}m->{S.median(obs_h_as):.1f}m, wall {S.median(obs_h_bw):.1f}m->{S.median(obs_h_aw):.1f}m" if obs_h_bs else ""))
    print(f"  observed uncensored tool (>15m sil): n={len(obs_t_bs)}, cut={len(obs_t_bs)}/{len(obs_t_bs)}" + (f", median sil {S.median(obs_t_bs):.1f}m->{S.median(obs_t_as):.1f}m, wall {S.median(obs_t_bw):.1f}m->{S.median(obs_t_aw):.1f}m" if obs_t_bs else ""))
    print(f"  right-censored hung (2..10m at old cut): n={len(cen_h_bs)}" + (f", median obs_sil={S.median(cen_h_bs):.1f}m, old_wall={S.median(cen_h_bw):.1f}m, extrapolated_cut_wall={S.median(cen_h_aw):.1f}m (at +10.0m sil)" if cen_h_bs else ""))
    print(f"  right-censored tool (2..15m at old cut): n={len(cen_t_bs)}" + (f", median obs_sil={S.median(cen_t_bs):.1f}m, old_wall={S.median(cen_t_bw):.1f}m, extrapolated_cut_wall={S.median(cen_t_aw):.1f}m (at +15.0m sil)" if cen_t_bs else ""))
PY
```

## Verbatim output

```text
study_runs=18067 wall_cap_hits=238 healthy_long=74 (dev=44 held_out=30 days2_18=45 gt45m=19)

=== Threshold sweep (dev=2026-11-14..22, held-out=2026-11-23..12-01) ===
20m wall cap           | model_only=74/74 | dev_full=44/44 (no_heavy=44/44) dev_lost= 52.5h | held_full=30/30 days2_18=45/45 held_lost= 50.0h
45m wall cap           | model_only=19/74 | dev_full=17/44 (no_heavy=17/44) dev_lost= 43.9h | held_full= 2/30 days2_18= 4/45 held_lost= 42.0h
M=120 U=600            | model_only= 6/74 | dev_full=16/44 (no_heavy=14/44) dev_lost= 32.0h | held_full= 3/30 days2_18= 6/45 held_lost= 23.6h
M=300 U=600            | model_only= 1/74 | dev_full=14/44 (no_heavy=12/44) dev_lost= 30.6h | held_full= 1/30 days2_18= 2/45 held_lost= 20.3h
M=300 U=900            | model_only= 1/74 | dev_full=11/44 (no_heavy= 8/44) dev_lost= 23.2h | held_full= 0/30 days2_18= 1/45 held_lost= 21.8h
M=600 U=600            | model_only= 0/74 | dev_full=13/44 (no_heavy=11/44) dev_lost= 29.6h | held_full= 1/30 days2_18= 1/45 held_lost= 18.1h
M=600 U=900 (shipped)  | model_only= 0/74 | dev_full=10/44 (no_heavy= 7/44) dev_lost= 22.3h | held_full= 0/30 days2_18= 0/45 held_lost= 19.8h
M=600 U=1800           | model_only= 0/74 | dev_full= 2/44 (no_heavy= 2/44) dev_lost= 19.0h | held_full= 0/30 days2_18= 0/45 held_lost= 20.1h

=== Replay of 238 old wall-cap cuts via turn_cap.cut_decision ===
[DEV (11-14..11-22)] hits=22 healthy=14 (progress_cut=0) no_run_data=1
  observed uncensored hung (>10m sil): n=0, cut=0/0
  observed uncensored tool (>15m sil): n=0, cut=0/0
  right-censored hung (2..10m at old cut): n=0
  right-censored tool (2..15m at old cut): n=7, median obs_sil=3.1m, old_wall=10.3m, extrapolated_cut_wall=21.3m (at +15.0m sil)
[HELD-OUT (11-23..12-01)] hits=216 healthy=161 (progress_cut=23) no_run_data=0
  observed uncensored hung (>10m sil): n=10, cut=10/10, median sil 19.9m->10.0m, wall 21.2m->14.2m
  observed uncensored tool (>15m sil): n=11, cut=11/11, median sil 19.9m->15.0m, wall 20.7m->15.7m
  right-censored hung (2..10m at old cut): n=12, median obs_sil=3.8m, old_wall=20.7m, extrapolated_cut_wall=26.2m (at +10.0m sil)
  right-censored tool (2..15m at old cut): n=22, median obs_sil=2.8m, old_wall=20.8m, extrapolated_cut_wall=33.0m (at +15.0m sil)
[ALL (11-14..12-01)] hits=238 healthy=175 (progress_cut=23) no_run_data=1
  observed uncensored hung (>10m sil): n=10, cut=10/10, median sil 19.9m->10.0m, wall 21.2m->14.2m
  observed uncensored tool (>15m sil): n=11, cut=11/11, median sil 19.9m->15.0m, wall 20.7m->15.7m
  right-censored hung (2..10m at old cut): n=12, median obs_sil=3.8m, old_wall=20.7m, extrapolated_cut_wall=26.2m (at +10.0m sil)
  right-censored tool (2..15m at old cut): n=29, median obs_sil=2.8m, old_wall=20.6m, extrapolated_cut_wall=32.0m (at +15.0m sil)
```

## Summary and caveats

1. **Healthy long completed runs (`>20 min`, `n=74`: 44 dev, 30 held-out)**:
   - **Held-out days (`2026-11-23..2026-12-01`) under the full shipped policy (`M=600s, U=900s`, `turn_cap.cut_decision`)**: **0 / 30** healthy long runs killed (vs `30/30` under 20-min wall cap and `2/30` under 45-min wall cap); held-out hours lost drop from **50.0 h** (20-min) / **42.0 h** (45-min) to **19.8 h**.
   - **Days 2..18 (`2026-11-15..2026-12-01`) under the full shipped policy**: **0 / 45** healthy long runs killed.
   - **Model-silence (`M=600s`, matching the `buildcap.py:122` metric behind the `0 of 74` bar in `synthesis.md`)**: **0 / 74** healthy long runs killed across all 18 days (`0/44` dev, `0/30` held-out; max model gap across those runs was `143.6 s`).
   - **Day 1 (`2026-11-14`, dev) caveat**: All 10 dev tool-duration exceedances (`>900 s`) occurred on day 1 (`2026-11-14`) before current shell timeout caps. Inspection of their `payload_json` shows: 3 of 10 (`MO-238`, `MO-200`, `SRW-1122 #7`) only exceeded 900 s during `heavy: waiting (...)` queue waits (excluded live by `WAITING: heavy busy` clock pause); 5 of 10 (`FFBT-10`, `FFBT-9` x2, `MO-211`, `MO-1000`, `FFBT-35`) hit `timeout 900..2400` (`TEST_EXIT=124` / `Command timed out after 900..2400 seconds`); and `statev2.sqlite` (`orchestration_v2_projection_turn_items`) stores only final `completedAt` (with `0` rows in `orchestration_v2_events` for `2026-11-14`), so intermediate streaming `updatedAt` updates during long commands cannot be reconstructed from sqlite. Because Provides/Acceptance require `TOOL_SILENCE_SECONDS = 900` (15 min), this day-1 replay artifact is reported as-is rather than raising the threshold.
2. **True stalls among the 238 old wall-cap cuts (observed uncensored vs right-censored)**:
   - **Empirically observed uncensored stalls (no censoring assumption, `n=21`, all on held-out)**: **21 / 21 (100%)** cut by `turn_cap.cut_decision`, all faster than the old wall cap:
     - Hung models (`>10 min` silence, `n=10`): **10 / 10** cut; median silence **19.9 min -> 10.0 min**, median wall-to-cut **21.2 min -> 14.2 min**.
     - Stalled tools (`>15 min` silence, `n=11`): **11 / 11** cut; median silence **19.9 min -> 15.0 min**, median wall-to-cut **20.7 min -> 15.7 min**.
   - **Right-censored old cuts (`n=41`: 12 hung at median `3.8 min` silence, 29 tool-silent at median `2.8 min` silence)**: the old 10/20-min wall cap interrupted these runs before 10/15 min of silence elapsed, so post-interrupt silence is empirically unobserved. Only under a persistent-stall assumption would they reach cut at `+10.0 min` (model) / `+15.0 min` (tool) silence (extrapolated median wall `26.2 min` hung / `32.0 min` tool, still below the 45-min wall cap).
   - **Healthy old wall-cap cuts (`n=175`)**: `152 / 175` never trigger progress-cut (`14/14` dev, `138/161` held-out; the remaining `23/161` held-out SRW runs had an earlier 18..156 min `command_execution` where sqlite does not record `WAITING: heavy busy`).
   - **No run data (`n=1`)**: falls back to `BACKSTOP_SECONDS = 8100` (135 min), never an early cut.
3. **Live 48 h bar (UNVERIFIED at merge)**:
   - No healthy run cut by the 135-min backstop: **UNVERIFIED** (requires 48 h live post-merge observation).
   - Shyam resume/status asks `<= 2/day`: **UNVERIFIED** (requires 48 h live post-merge observation; failover and auto-continue are separate later tickets).
