#!/usr/bin/env python3
"""Offline replay gym and promotion gate for policy/turn_cap.json."""
import argparse, csv, datetime as dt, gzip, io, itertools, json, math, re, statistics, sys, tarfile, zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICY, DEFAULT_HISTORY = ROOT / "policy/turn_cap.json", ROOT / "policy/history.jsonl"
DEFAULT_DATA, DEFAULT_SPLIT = Path.home() / "Code/artifacts/self-healing-harness/cap-raw.tgz", "2026-11-25T21:00:00Z"
TRT, ASCEND = dt.timezone(dt.timedelta(hours=3)), frozenset(("MCP", "AUH", "OPS", "DBT", "OMN"))
TOOLS = frozenset(("command_execution", "dynamic_tool", "mcp_tool_call", "web_search", "subagent"))
SKIP, POLICY_KEYS = frozenset(("run_interrupt_request", "run_interrupt_result", "checkpoint")), ("model_silence_seconds", "tool_silence_seconds", "wall_cap_seconds")
KEY_RE, HIT_RE = re.compile(r"\b([A-Z]{2,5}-\d+[a-z]?)\b"), re.compile(r"- cap hit \S+ \| \S+ \| .* \| (run:\S+) \| [\d.]+ min")
DEV_GRID = tuple(itertools.product((60, 120, 300, 600), (300, 600, 900, 1800), (None, 2700)))

def parse_ts(text, safe=False):
    try: return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() if text else None
    except ValueError:
        if safe: return None
        raise
def _threshold(name, val):
    if val is None: return None
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val <= 0:
        raise ValueError(f"invalid {name}: {val!r}")
    return float(val)
def load_policy(path):
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict) or not all(k in data for k in POLICY_KEYS):
        raise ValueError(f"policy must be a JSON object with {', '.join(POLICY_KEYS)}: {path}")
    for key in ("warn_seconds", "resume_gap_seconds"): _threshold(key, data.get(key))
    return tuple(_threshold(k, data[k]) for k in POLICY_KEYS)

def _read_sources(data_path):
    path, specs = Path(data_path), (("runs.csv.gz", "runs.csv"), ("items.csv.gz", "items.csv"), ("caps.log",))
    if not path.exists(): raise ValueError(f"missing replay data: {path}")
    def read_one(opener, names):
        for name in names:
            raw = opener(name)
            if raw is not None:
                with raw, (gzip.open(raw, "rt", encoding="utf-8", errors="replace") if name.endswith(".gz")
                           else io.TextIOWrapper(raw, encoding="utf-8", errors="replace")) as fh:
                    return fh.read().splitlines()
        raise ValueError(f"missing replay file {names[0]} in {path}")
    if path.is_dir():
        return tuple(read_one(lambda n: open(path / n, "rb") if (path / n).is_file() else None, s) for s in specs)
    with tarfile.open(path, "r:*") as tf:
        members = {m.name.lstrip("./"): m for m in tf.getmembers() if m.isfile()}
        return tuple(read_one(lambda n: tf.extractfile(members[n]) if n in members else None, s) for s in specs)

def load_replay(data_path, split_iso=DEFAULT_SPLIT):
    split_ts = parse_ts(split_iso)
    if split_ts is None: raise ValueError("split timestamp is required")
    run_lines, item_lines, cap_lines = _read_sources(data_path)
    runs, items, bykey = {}, {}, {}
    for row in csv.reader(run_lines):
        if len(row) < 9: continue
        match = KEY_RE.search(row[7])
        key = match.group(1) if match else None
        if key and key.split("-")[0] in ASCEND: continue
        t0, t1 = parse_ts(row[5], True), parse_ts(row[6], True)
        runs[row[0]] = (row[0], row[4], t0, t1, key)
        if key and t0 is not None: bykey.setdefault(key, []).append(t0)
    for row in csv.reader(item_lines):
        up = parse_ts(row[3], True) if len(row) >= 4 and row[0] in runs else None
        if up is not None: items.setdefault(row[0], []).append((up, row[1], row[2]))
    for seq in (*items.values(), *bykey.values()): seq.sort()
    hits = [m.group(1) for line in cap_lines for m in (HIT_RE.match(line),) if m]
    waits = [(max(tcut, runs[rid][3] or tcut), nxt, (nxt - tcut) / 60.0) for rid in hits if rid in runs and runs[rid][4]
             for tcut in (next((e[0] for e in items.get(rid, ()) if e[1] == "run_interrupt_request"), runs[rid][3]),)
             for nxt in (next((t for t in bykey.get(runs[rid][4], ()) if tcut is not None and t > tcut), None),) if nxt is not None]
    if not waits: raise ValueError("no restart waits in caps.log")
    dev_waits = [w for tcut, nxt, w in waits if tcut < split_ts and nxt < split_ts]
    restart, dev_restart = statistics.median(w for _, _, w in waits), (statistics.median(dev_waits) if dev_waits else None)
    hitset, dev, held, held_ev = set(hits), [], [], False
    for rid, st, t0, t1, _ in runs.values():
        if t0 is None or t1 is None or t1 - t0 < 120: continue
        ev_all = items.get(rid, ())
        end = next((e[0] for e in ev_all if e[1] == "run_interrupt_request"), t1)
        if t0 < split_ts <= max(t1, end, ev_all[-1][0] if ev_all else t1): continue
        ev = [e for e in ev_all if e[1] not in SKIP]
        done = [e for e in ev if e[2] != "interrupted" and e[0] < end - 1]
        ts = [t0] + [e[0] for e in done]
        if end - ts[-1] > 86400: continue
        if t0 >= split_ts and ev_all: held_ev = True
        gaps = [(ts[i], ts[i + 1] - ts[i], done[i][1] in TOOLS) for i in range(len(done))]
        (dev if t0 < split_ts else held).append((t0, st == "completed", end, rid in hitset, gaps, (ts[-1], end - ts[-1], bool({e[1] for e in ev if e[2] == "interrupted"} & TOOLS))))
    if {dt.datetime.fromtimestamp(t, TRT).date() for c in dev for t in (c[0], c[2])} & {dt.datetime.fromtimestamp(c[0], TRT).date() for c in held}:
        raise ValueError("dev and held-out splits share calendar days")
    if not held or not held_ev: raise ValueError("no held-out runs with item events in replay data")
    return {"dev": dev, "held": held, "restart": restart, "dev_restart": dev_restart}

def run_cost(case, policy, restart, clamp_wall=True):
    t0, ok, end, _, gaps, tail = case
    ml, ul, w = (float("inf") if policy[0] is None else policy[0]), (float("inf") if policy[1] is None else policy[1]), policy[2]
    for start, gap, tool in gaps:
        lim = ul if tool else ml
        if gap >= lim:
            if w is not None and start + lim - t0 > w: break
            return restart + lim / 60.0
    if w is not None and end - t0 > w and (any(s + g > t0 + w for s, g, _ in gaps) or ok): return restart
    if not ok and tail[1] >= 120:
        lim = ul if tail[2] else ml
        return min(tail[1], lim if (w is None or not clamp_wall) else min(lim, max(0.0, t0 + w - tail[0]))) / 60.0
    return 0.0
def hours_lost(cases, policy, restart, clamp_wall=True): return sum(run_cost(c, policy, restart, clamp_wall) for c in cases) / 60.0
def pick_dev(dev, restart, grid=DEV_GRID):
    if not dev or restart is None: raise ValueError("no dev runs or restart waits for candidate selection")
    return min(grid, key=lambda pol: hours_lost(dev, pol, restart))

def record_history(path, trigger, expected, before_h, after_h, accepted):
    p, rows = Path(path), []
    for line in (p.read_text(encoding="utf-8", errors="replace").splitlines() if p.exists() else ()):
        try: obj = json.loads(line) if line.strip() else None
        except ValueError: continue
        if isinstance(obj, dict): rows.append(obj)
    prev_ok = [r for r in rows if r.get("accepted")]
    cur_ver = max((r["version"] for r in prev_ok if type(r.get("version")) is int), default=0)
    rb = prev_ok[-1]["id"] if prev_ok and isinstance(prev_ok[-1].get("id"), str) else "turn_cap-v0"
    row = {"id": f"turn_cap-{len(rows) + 1}", "trigger": trigger, "expected_outcome": expected, "before_metric": round(before_h, 3),
           "after_metric": round(after_h, 3), "version": cur_ver + int(bool(accepted)), "rollback_id": rb, "accepted": bool(accepted)}
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh: fh.write(json.dumps(row) + "\n")
    return row
def main(argv=None):
    ap = argparse.ArgumentParser(description="Replay policy/turn_cap.json on held-out days")
    for f, k in (("--incumbent", {"default": str(DEFAULT_POLICY)}), ("--candidate", {"action": "append", "default": []}),
                 ("--pick-dev", {"action": "store_true"}), ("--data", {"default": str(DEFAULT_DATA)}), ("--split", {"default": DEFAULT_SPLIT}),
                 ("--gate", {"action": "store_true"}), ("--history", {"default": str(DEFAULT_HISTORY)}), ("--trigger", {}), ("--expected-outcome", {})): ap.add_argument(f, **k)
    args = ap.parse_args(argv)
    try:
        incumbent, replay = load_policy(args.incumbent), load_replay(args.data, args.split)
        cands = [(p, load_policy(p)) for p in args.candidate] + ([("dev-pick", pick_dev(replay["dev"], replay["dev_restart"]))] if args.pick_dev else [])
        if not cands: raise ValueError("pass --candidate or --pick-dev")
        held, restart = replay["held"], replay["restart"]
        inc_h, results = hours_lost(held, incumbent, restart), [(l, p, hours_lost(held, p, restart)) for l, p in cands]
        batch_ok = all(ch < inc_h for _, _, ch in results)
        if args.gate:
            for l, _, ch in results: record_history(args.history, args.trigger or l, args.expected_outcome or f"held-out < {inc_h:.1f} h", inc_h, ch, batch_ok)
    except (OSError, EOFError, ValueError, csv.Error, tarfile.TarError, zlib.error) as exc:
        print(f"policy_gym: {exc}", file=sys.stderr); return 1
    print(f"replay: dev={len(replay['dev'])} held={len(held)} restart={restart:.1f} min\nincumbent {args.incumbent}: held-out {inc_h:.1f} h lost")
    for l, p, ch in results: print(f"candidate {l} {p}: held-out {ch:.1f} h lost ({ch - inc_h:+.1f} h) -> {'ACCEPT' if ch < inc_h else 'REJECT'}")
    return 0 if (not args.gate or batch_ok) else 1
if __name__ == "__main__": sys.exit(main())
