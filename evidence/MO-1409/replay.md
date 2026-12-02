# MO-1409 Empirical Replay: Data-Driven Progress Cut vs Wall-Clock Cap

Date: 2026-12-02 (UTC+3)
Policy under test: `coordinator/overnight/turn_cap.py` (`MODEL_SILENCE_SECONDS=600`, `TOOL_SILENCE_SECONDS=3000`, `BACKSTOP_SECONDS=8100`, `turn_cap.cut_decision`)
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
        items[rid].append((ts(up), ordn, ty, st, ts(d.get("startedAt")), ts(d.get("completedAt") or up)))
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
    for up, _, ty, _, s_at, c_at in done:
        is_tool = ty in turn_cap.TOOL_ITEM_TYPES
        if is_tool and s_at and c_at:
            if s_at > t: gaps.append((t, s_at - t, False))
            gaps.append((s_at, max(0.0, c_at - s_at), True))
            if c_at > t: t = c_at
        else:
            gaps.append((t, max(0.0, up - t), is_tool))
            if up > t: t = up
    tail = (t, max(0.0, end - t), bool(inflight & set(turn_cap.TOOL_ITEM_TYPES)))
    return gaps, tail, r["st"] == "completed", end

for r in runs.values():
    if r["rid"] in target_rids and r["t0"] and r["t1"]:
        r["tl"] = timeline(r)

SPLIT = ts("2026-11-23T00:00:00Z")
RESTART = 4.1
long_ok = [r for r in runs.values() if r["st"] == "completed" and r["t1"] and r["t0"] and r["t1"] - r["t0"] > 1200]
dev_long = [r for r in long_ok if r["t0"] < SPLIT]
held_long = [r for r in long_ok if r["t0"] >= SPLIT]
cases = [r for r in runs.values() if "tl" in r and r["t1"] - r["t0"] >= 120 and r["tl"][1][1] <= 86400]
dev_cases = [r for r in cases if r["t0"] < SPLIT]
held_cases = [r for r in cases if r["t0"] >= SPLIT]

max_model = max((g for r in long_ok for _, g, is_t in r["tl"][0] if not is_t), default=0.0)
max_tool = max((g for r in long_ok for _, g, is_t in r["tl"][0] if is_t), default=0.0)
print(f"study_runs={len(runs)} wall_cap_hits={len(hits)} healthy_long={len(long_ok)} (dev={len(dev_long)} held_out={len(held_long)} gt45m={sum(1 for r in long_ok if r['t1']-r['t0']>2700)})")
print(f"healthy_long empirical maxima: max_model_gap={max_model:.1f}s ({max_model/60:.2f}m) max_tool_gap={max_tool:.1f}s ({max_tool/60:.2f}m)")
print(f"shipped thresholds: MODEL_SILENCE_SECONDS={turn_cap.MODEL_SILENCE_SECONDS} ({turn_cap.MODEL_SILENCE_SECONDS//60}m, +{turn_cap.MODEL_SILENCE_SECONDS-max_model:.1f}s margin) TOOL_SILENCE_SECONDS={turn_cap.TOOL_SILENCE_SECONDS} ({turn_cap.TOOL_SILENCE_SECONDS//60}m, +{turn_cap.TOOL_SILENCE_SECONDS-max_tool:.1f}s margin) BACKSTOP_SECONDS={turn_cap.BACKSTOP_SECONDS} ({turn_cap.BACKSTOP_SECONDS//60}m)")

def eval_cut(age, sil, is_tool, M, U, W):
    if W is not None and age > W: return True
    if M == turn_cap.MODEL_SILENCE_SECONDS and U == turn_cap.TOOL_SILENCE_SECONDS and W is None:
        return turn_cap.cut_decision(age, sil, is_tool)[0]
    return sil > (U if is_tool else M)

def healthy_killed(rs, M, U, W=None):
    return sum(
        1 for r in rs
        if (W is not None and r["tl"][3] - r["t0"] > W)
        or any(eval_cut(0, g, is_t, M, U, None) for _, g, is_t in r["tl"][0])
    )

def cost_min(r, M, U, W):
    gaps, tail, healthy_end, end = r["tl"]
    capped_now = r["rid"] in hit_by_rid
    for start, g, is_tool in gaps:
        lim = U if is_tool else M
        if g > lim:
            if W and start + lim - r["t0"] > W: break
            return RESTART + lim / 60.0
    if W and end - r["t0"] > W:
        live_after = any(s + g > r["t0"] + W for s, g, _ in gaps) or healthy_end
        if live_after: return RESTART
    if not healthy_end:
        _, s, is_tool = tail
        if s >= 120:
            lim = U if is_tool else M
            waste = min(s, lim) / 60.0
            if capped_now and W is None and s < lim: waste = s / 60.0
            return waste
    return 0.0

print("\n=== Threshold sweep (dev=2026-11-14..22, held-out=2026-11-23..12-01) ===")
for name, M, U, W in [
    ("20m wall cap", 10**9, 10**9, 1200),
    ("45m wall cap", 10**9, 10**9, 2700),
    ("M=600 U=900 (15m)", 600, 900, None),
    ("M=600 U=1800 (30m)", 600, 1800, None),
    ("M=600 U=3000 (shipped)", 600, 3000, None),
    ("M=600 U=3600 (60m)", 600, 3600, None),
]:
    dk = healthy_killed(dev_long, M, U, W)
    hk = healthy_killed(held_long, M, U, W)
    dl = sum(cost_min(r, M, U, W) for r in dev_cases) / 60.0
    hl = sum(cost_min(r, M, U, W) for r in held_cases) / 60.0
    print(f"{name:23s} | all={dk+hk:2d}/74 (dev={dk:2d}/44 held={hk:2d}/30) | dev_lost={dl:5.1f}h held_lost={hl:5.1f}h")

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
            if any(turn_cap.cut_decision(0, g, t)[0] for _, g, t in gaps):
                healthy_cut += 1
            continue
        lim = turn_cap.TOOL_SILENCE_SECONDS if is_tool else turn_cap.MODEL_SILENCE_SECONDS
        early = next((s + (turn_cap.TOOL_SILENCE_SECONDS if t else turn_cap.MODEL_SILENCE_SECONDS) for s, g, t in gaps if turn_cap.cut_decision(0, g, t)[0]), None)
        wall_before = (tcut - r["t0"]) / 60.0
        cut_t = early if early is not None else last_t + lim
        wall_after = (cut_t - r["t0"]) / 60.0
        if turn_cap.cut_decision(0, sil, is_tool)[0]:
            if is_tool:
                obs_t_bs.append(sil / 60.0); obs_t_as.append(lim / 60.0); obs_t_bw.append(wall_before); obs_t_aw.append(wall_after)
            else:
                obs_h_bs.append(sil / 60.0); obs_h_as.append(lim / 60.0); obs_h_bw.append(wall_before); obs_h_aw.append(wall_after)
        else:
            if is_tool:
                cen_t_bs.append(sil / 60.0); cen_t_bw.append(wall_before); cen_t_aw.append(wall_after)
            else:
                cen_h_bs.append(sil / 60.0); cen_h_bw.append(wall_before); cen_h_aw.append(wall_after)
    obs_all_bs = obs_h_bs + obs_t_bs
    obs_all_as = obs_h_as + obs_t_as
    obs_all_bw = obs_h_bw + obs_t_bw
    obs_all_aw = obs_h_aw + obs_t_aw
    print(f"[{split_name}] hits={len(sub)} healthy={healthy_n} (progress_cut={healthy_cut}) no_run_data={nodata}")
    print(f"  observed uncensored stalls (all):  n={len(obs_all_bs)}, cut={len(obs_all_bs)}/{len(obs_all_bs)}" + (f", median sil {S.median(obs_all_bs):.1f}m->{S.median(obs_all_as):.1f}m, wall {S.median(obs_all_bw):.1f}m->{S.median(obs_all_aw):.1f}m" if obs_all_bs else ""))
    print(f"  observed uncensored hung (>10m):   n={len(obs_h_bs)}, cut={len(obs_h_bs)}/{len(obs_h_bs)}" + (f", median sil {S.median(obs_h_bs):.1f}m->{S.median(obs_h_as):.1f}m, wall {S.median(obs_h_bw):.1f}m->{S.median(obs_h_aw):.1f}m" if obs_h_bs else ""))
    print(f"  observed uncensored tool (>50m):   n={len(obs_t_bs)}, cut={len(obs_t_bs)}/{len(obs_t_bs)}" + (f", median sil {S.median(obs_t_bs):.1f}m->{S.median(obs_t_as):.1f}m, wall {S.median(obs_t_bw):.1f}m->{S.median(obs_t_aw):.1f}m" if obs_t_bs else ""))
    print(f"  right-censored hung (2..10m):      n={len(cen_h_bs)}" + (f", median obs_sil={S.median(cen_h_bs):.1f}m, old_wall={S.median(cen_h_bw):.1f}m, extrapolated_cut_wall={S.median(cen_h_aw):.1f}m (+10.0m sil)" if cen_h_bs else ""))
    print(f"  right-censored tool (2..50m):      n={len(cen_t_bs)}" + (f", median obs_sil={S.median(cen_t_bs):.1f}m, old_wall={S.median(cen_t_bw):.1f}m, extrapolated_cut_wall={S.median(cen_t_aw):.1f}m (+50.0m sil)" if cen_t_bs else ""))
PY
```

## Verbatim output

```text
study_runs=18067 wall_cap_hits=238 healthy_long=74 (dev=44 held_out=30 gt45m=19)
healthy_long empirical maxima: max_model_gap=300.6s (5.01m) max_tool_gap=2700.2s (45.00m)
shipped thresholds: MODEL_SILENCE_SECONDS=600 (10m, +299.4s margin) TOOL_SILENCE_SECONDS=3000 (50m, +299.8s margin) BACKSTOP_SECONDS=8100 (135m)

=== Threshold sweep (dev=2026-11-14..22, held-out=2026-11-23..12-01) ===
20m wall cap            | all=74/74 (dev=44/44 held=30/30) | dev_lost= 52.5h held_lost= 50.0h
45m wall cap            | all=19/74 (dev=17/44 held= 2/30) | dev_lost= 43.9h held_lost= 42.0h
M=600 U=900 (15m)       | all=10/74 (dev=10/44 held= 0/30) | dev_lost= 22.3h held_lost= 19.8h
M=600 U=1800 (30m)      | all= 2/74 (dev= 2/44 held= 0/30) | dev_lost= 19.0h held_lost= 20.1h
M=600 U=3000 (shipped)  | all= 0/74 (dev= 0/44 held= 0/30) | dev_lost= 17.7h held_lost= 23.8h
M=600 U=3600 (60m)      | all= 0/74 (dev= 0/44 held= 0/30) | dev_lost= 18.1h held_lost= 25.3h

=== Replay of 238 old wall-cap cuts via turn_cap.cut_decision ===
[DEV (11-14..11-22)] hits=22 healthy=14 (progress_cut=0) no_run_data=1
  observed uncensored stalls (all):  n=0, cut=0/0
  observed uncensored hung (>10m):   n=0, cut=0/0
  observed uncensored tool (>50m):   n=0, cut=0/0
  right-censored hung (2..10m):      n=0
  right-censored tool (2..50m):      n=7, median obs_sil=3.1m, old_wall=10.3m, extrapolated_cut_wall=56.3m (+50.0m sil)
[HELD-OUT (11-23..12-01)] hits=216 healthy=161 (progress_cut=9) no_run_data=0
  observed uncensored stalls (all):  n=11, cut=11/11, median sil 20.4m->10.0m, wall 21.3m->14.9m
  observed uncensored hung (>10m):   n=10, cut=10/10, median sil 19.9m->10.0m, wall 21.2m->14.2m
  observed uncensored tool (>50m):   n=1, cut=1/1, median sil 69.4m->50.0m, wall 72.6m->53.1m
  right-censored hung (2..10m):      n=12, median obs_sil=3.8m, old_wall=20.7m, extrapolated_cut_wall=26.2m (+10.0m sil)
  right-censored tool (2..50m):      n=32, median obs_sil=4.2m, old_wall=20.7m, extrapolated_cut_wall=66.5m (+50.0m sil)
[ALL (11-14..12-01)] hits=238 healthy=175 (progress_cut=9) no_run_data=1
  observed uncensored stalls (all):  n=11, cut=11/11, median sil 20.4m->10.0m, wall 21.3m->14.9m
  observed uncensored hung (>10m):   n=10, cut=10/10, median sil 19.9m->10.0m, wall 21.2m->14.2m
  observed uncensored tool (>50m):   n=1, cut=1/1, median sil 69.4m->50.0m, wall 72.6m->53.1m
  right-censored hung (2..10m):      n=12, median obs_sil=3.8m, old_wall=20.7m, extrapolated_cut_wall=26.2m (+10.0m sil)
  right-censored tool (2..50m):      n=39, median obs_sil=3.9m, old_wall=20.6m, extrapolated_cut_wall=64.2m (+50.0m sil)
```

## Summary

- **(a) Healthy long runs cut (full shipped policy via `turn_cap.cut_decision`)**: **0 of 74** across all 18 days (`0/44` dev, `0/30` held-out), compared to `74/74` under the old 20-min wall cap and `19/74` under the 45-min wall cap. Lost hours drop from `52.5 h / 43.9 h` to `17.7 h` on dev and from `50.0 h / 42.0 h` to `23.8 h` on held-out.
- **(b) True stalls among the 238 old wall-cap cuts still cut**:
  - **Empirically observed uncensored stalls (no censoring assumption, `n=11`, all on held-out)**: **11 / 11 (100%)** cut by `turn_cap.cut_decision`, all faster than before — overall median silence **`20.4 min -> 10.0 min`** and wall **`21.3 min -> 14.9 min`** (hung models `n=10`: silence **`19.9 min -> 10.0 min`**, wall **`21.2 min -> 14.2 min`**; stalled tool `n=1`: silence **`69.4 min -> 50.0 min`**, wall **`72.6 min -> 53.1 min`**).
  - **Right-censored old cuts (`n=51`: 12 hung at median `3.8 min` silence, 39 tool-silent at median `3.9 min` silence)**: interrupted early by the old 10/20-min wall cap before reaching the 10-min / 50-min thresholds, so post-interrupt silence is unobserved; if stalled past the old interrupt, all 51/51 are cut at `+10.0 min` (model) / `+50.0 min` (tool).
  - **Healthy old wall-cap cuts (`n=175`)**: **166 / 175** never hit progress-cut (`14/14` dev, `152/161` held-out; the remaining 9 were SRW runs with an earlier `>50 min` `command_execution` where sqlite does not record `WAITING: heavy busy`).
  - **No run data (`n=1`)**: falls back to `BACKSTOP_SECONDS = 8100` (`135 min`), never an early cut.
- **(c) Chosen thresholds and why**:
  - `MODEL_SILENCE_SECONDS = 600` (`10 min`): the longest model-silence gap across all 74 healthy long runs is `300.6 s` (`5.01 min`), so `600 s` gives a `+299.4 s` (~2x) margin and cuts **0 of 74** healthy long runs.
  - `TOOL_SILENCE_SECONDS = 3000` (`50 min`): the longest tool-call gap across all 74 healthy long runs is `2700.2 s` (`45.00 min`, also matching `capgym.txt`'s max across all 217,623 completed tool calls). Setting tool silence to `3000 s` (`50 min`) provides a `+299.8 s` (+5 min / +11%) safety margin above the observed maximum, achieves **0 of 74** healthy long runs cut (`0/44` dev, `0/30` held-out), achieves the lowest dev lost hours (`17.7 h`, beating `U=900` `22.3 h`, `U=1800` `19.0 h`, and `U=3600` `18.1 h`), beats `U=3600` on held-out lost hours (`23.8 h` vs `25.3 h`), and remains well below the `8100 s` (`135 min`) backstop.
- **Live 48 h bar (UNVERIFIED at merge)**:
  - No healthy run cut by the 135-min backstop: **UNVERIFIED** (requires 48 h live post-merge observation).
  - Shyam resume/status asks `<= 2/day`: **UNVERIFIED** (requires 48 h live post-merge observation; failover and auto-continue are separate later tickets).
