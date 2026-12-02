#!/usr/bin/env python3
"""Offline replay gym and promotion gate for policy/turn_cap.json."""
import argparse, contextlib, csv, datetime as dt, fcntl, gzip, io, itertools, json, math, os, re, statistics, sys, tarfile, tempfile, zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICY, DEFAULT_HISTORY = ROOT / "policy/turn_cap.json", ROOT / "policy/history.jsonl"
DEFAULT_DATA, DEFAULT_SPLIT = Path.home() / "Code/artifacts/self-healing-harness/cap-raw.tgz", "2026-11-25T21:00:00Z"
TRT, ASCEND = dt.timezone(dt.timedelta(hours=3)), frozenset(("MCP", "AUH", "OPS", "DBT", "OMN"))
TOOLS = frozenset(("command_execution", "dynamic_tool", "mcp_tool_call", "web_search", "subagent"))
SKIP, POLICY_KEYS = frozenset(("run_interrupt_request", "run_interrupt_result", "checkpoint")), ("model_silence_seconds", "tool_silence_seconds", "wall_cap_seconds")
KEY_RE, HIT_RE = re.compile(r"\b([A-Z]{2,5}-\d+[a-z]?)\b"), re.compile(r"- cap hit \S+ \| \S+ \| .* \| (run:\S+) \| [\d.]+ min")
DEV_GRID = tuple(itertools.product((60, 120, 300, 600), (300, 600, 900, 1800), (None, 2700)))

MIN_HEALTHY_RUNS = 100
COMMAND_PREFIXES = {
    "full_check": r"(?:(?:bash\s+)?(?:\./)?scripts/check\.sh|python3?\s+(?:\./)?scripts/mac_ops_fast_check\.py)",
    "unittest": r"python3?\s+-m\s+unittest",
    "git": r"git",
    "gh": r"gh",
    "build": r"(?:xcodebuild|make|(?:npm|pnpm|bun|yarn)\s+(?:run\s+)?build|(?:cargo|go|swift)\s+build)",
}
WRAPPERS = re.compile(r"""^(?:(?:/bin/)?(?:zsh|bash|sh)\s+-[lc]+\s+['"]?|(?:g?timeout\s+\S+|heavy|uv\s+run)\s+)+""")

def item_kind(item_type, command_prefix):
    if item_type == "command_execution":
        command = WRAPPERS.sub("", command_prefix.strip())
        for kind, prefix in COMMAND_PREFIXES.items():
            if re.match(prefix + r"(?:\s|$)", command):
                return True if kind == "full_check" and re.search(r"""(?<!\S)--quick(?:\s|['"]|$)""", command) else kind
    return True if item_type in TOOLS or item_type in ("file_change", "file_search") else "model_turn"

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

def load_replay(data_path, split_iso=DEFAULT_SPLIT, *, classify=False):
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
        if up is not None:
            kind = item_kind(row[1], row[4] if len(row) > 4 else "") if classify else row[1] in TOOLS
            items.setdefault(row[0], []).append((up, row[1], row[2], kind))
    for seq in items.values(): seq.sort(key=lambda e: e[:3])
    for seq in bykey.values(): seq.sort()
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
        done = [e for e in ev if e[2] != "interrupted" and (t0 <= e[0] <= end if classify else e[0] < end - 1)]
        ts = [t0] + [e[0] for e in done]
        if end - ts[-1] > 86400: continue
        if t0 >= split_ts and ev_all: held_ev = True
        gaps = [(ts[i], ts[i + 1] - ts[i], done[i][3]) for i in range(len(done))]
        tail_kind = (next((e[3] for e in reversed(ev) if e[0] >= ts[-1] and
                           (e[2] == "interrupted" or end - 1 <= e[0] <= end)), "model_turn") if classify
                     else any(e[2] == "interrupted" and e[1] in TOOLS for e in ev))
        if classify and st == "completed" and ev:
            gaps.append((ts[-1], end - ts[-1], tail_kind))
        (dev if t0 < split_ts else held).append((t0, st == "completed", end, rid in hitset, gaps, (ts[-1], end - ts[-1], tail_kind)))
    if {dt.datetime.fromtimestamp(t, TRT).date() for c in dev for t in (c[0], c[2])} & {dt.datetime.fromtimestamp(c[0], TRT).date() for c in held}:
        raise ValueError("dev and held-out splits share calendar days")
    if not held or not held_ev: raise ValueError("no held-out runs with item events in replay data")
    return {"dev": dev, "held": held, "restart": restart, "dev_restart": dev_restart}

def silence_limit(policy, kind, limits):
    fallback = policy[int(kind is True or kind in COMMAND_PREFIXES)]
    return limits.get(kind, fallback if fallback is not None else math.inf)

def run_cost(case, policy, restart, clamp_wall=True, limits=None):
    t0, ok, end, _, gaps, tail = case
    limits, w = limits or {}, policy[2]
    for start, gap, kind in gaps:
        lim = silence_limit(policy, kind, limits)
        if gap >= lim:
            if w is not None and start + lim - t0 > w: break
            return restart + lim / 60.0
    if w is not None and end - t0 > w and (any(s + g > t0 + w for s, g, _ in gaps) or ok): return restart
    if not ok and tail[1] >= 120:
        lim = silence_limit(policy, tail[2], limits)
        return min(tail[1], lim if (w is None or not clamp_wall) else min(lim, max(0.0, t0 + w - tail[0]))) / 60.0
    return 0.0
def hours_lost(cases, policy, restart, clamp_wall=True): return sum(run_cost(c, policy, restart, clamp_wall) for c in cases) / 60.0
def pick_dev(dev, restart, grid=DEV_GRID):
    if not dev or restart is None: raise ValueError("no dev runs or restart waits for candidate selection")
    return min(grid, key=lambda pol: hours_lost(dev, pol, restart))

def learn_limits(dev):
    samples = {}
    for _, healthy, _, _, gaps, _ in dev:
        if not healthy:
            continue
        longest = {}
        for _, gap, kind in gaps:
            if isinstance(kind, str) and gap > longest.get(kind, 0):
                longest[kind] = gap
        for kind, gap in longest.items():
            samples.setdefault(kind, []).append(gap)
    limits = {}
    for kind, values in samples.items():
        if len(values) >= MIN_HEALTHY_RUNS:
            p99 = sorted(values)[math.ceil(len(values) * 0.99) - 1]
            limits[kind] = math.floor(max(p99 * 1.2, max(values))) + 1
    return limits

def learned_score(held, policy, restart, limits):
    costs = [(case[1], run_cost(case, policy, restart, limits=limits)) for case in held]
    killed = sum(healthy and cost > 0 for healthy, cost in costs)
    detections, stalls = [], 0
    for t0, healthy, _, _, _, (start, gap, kind) in held:
        if not healthy and gap >= 120:
            stalls += 1
            deadline = silence_limit(policy, kind, limits)
            if policy[2] is not None:
                deadline = min(deadline, max(0, t0 + policy[2] - start))
            if deadline <= gap:
                detections.append(deadline / 60)
    median = statistics.median(detections) if detections else None
    return sum(cost for _, cost in costs) / 60, killed, median, len(detections), stalls

def record_history(path, trigger, expected, before_h, after_h, accepted, *, learned=None, publish=None):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a+", encoding="utf-8", errors="replace") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return _append_history(fh, trigger, expected, before_h, after_h, accepted, learned, publish)

def _append_history(fh, trigger, expected, before_h, after_h, accepted, learned, publish):
    rows, separator = [], ""
    fh.seek(0)
    for line in fh:
        separator = "" if line.endswith("\n") else "\n"
        try: obj = json.loads(line) if line.strip() else None
        except ValueError: continue
        if isinstance(obj, dict): rows.append(obj)
    prev_ok = [r for r in rows if r.get("accepted")]
    cur_ver = max((r["version"] for r in prev_ok if type(r.get("version")) is int), default=0)
    rb = prev_ok[-1]["id"] if prev_ok and isinstance(prev_ok[-1].get("id"), str) else "turn_cap-v0"
    row = {"id": f"turn_cap-{len(rows) + 1}", "trigger": trigger, "expected_outcome": expected, "before_metric": round(before_h, 3),
           "after_metric": round(after_h, 3), "version": cur_ver + int(bool(accepted)), "rollback_id": rb, "accepted": bool(accepted)}
    if learned is not None:
        row["learned"] = learned
    fh.write(separator + json.dumps(row) + "\n")
    if publish is not None and accepted:
        fh.flush()
        os.fsync(fh.fileno())
        staged, policy_path = publish
        staged.replace(policy_path)
    return row

def run_learning(args, incumbent, replay):
    held, restart = replay["held"], replay["restart"]
    limits = learn_limits(replay["dev"])
    before = learned_score(held, incumbent, restart, {})
    after = learned_score(held, incumbent, restart, limits)
    accepted = bool(limits) and after[1] == 0 and after[0] < before[0]
    if args.gate:
        path, history = Path(args.incumbent).resolve(), Path(args.history)
        if history.resolve() == path or (history.exists() and history.samefile(path)):
            raise ValueError("policy and history must be different files")
        with tempfile.TemporaryDirectory(dir=path.parent) if accepted else contextlib.nullcontext() as tmp:
            staged = None
            if tmp is not None:
                policy = json.loads(path.read_text())
                policy["learned"] = limits
                staged = Path(tmp) / path.name
                staged.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")
                staged.chmod(path.stat().st_mode & 0o777)
            record_history(history, args.trigger or "learn", args.expected_outcome or "zero healthy cuts and fewer held-out hours lost",
                           before[0], after[0], accepted, learned=limits, publish=(staged, path) if accepted else None)
    print(f"replay: dev={len(replay['dev'])} held={len(held)} restart={restart:.1f} min")
    for label, (hours, killed, median, detected, stalls) in (("incumbent", before), ("learned", after)):
        delay = "n/a" if median is None else f"{median:.2f}"
        print(f"{label}: {hours:.3f} h lost, healthy runs killed={killed}, median hang detection={delay} min ({detected}/{stalls} detected)")
    print(f"learned limits (seconds): {json.dumps(limits, sort_keys=True)} -> {'ACCEPT' if accepted else 'REJECT'}")
    return int(args.gate and not accepted)

def main(argv=None):
    ap = argparse.ArgumentParser(description="Replay policy/turn_cap.json on held-out days")
    for f, k in (("--incumbent", {"default": str(DEFAULT_POLICY)}), ("--candidate", {"action": "append", "default": []}),
                 ("--pick-dev", {"action": "store_true"}), ("--data", {"default": str(DEFAULT_DATA)}), ("--split", {"default": DEFAULT_SPLIT}),
                 ("--gate", {"action": "store_true"}), ("--history", {"default": str(DEFAULT_HISTORY)}), ("--trigger", {}), ("--expected-outcome", {})): ap.add_argument(f, **k)
    ap.add_argument("--learn", action="store_true", help="fit class silence limits on dev runs; publish only with --gate")
    args = ap.parse_args(argv)
    try:
        if args.learn and (args.candidate or args.pick_dev):
            raise ValueError("--learn cannot be combined with --candidate or --pick-dev")
        incumbent, replay = load_policy(args.incumbent), load_replay(args.data, args.split, classify=args.learn)
        if args.learn:
            return run_learning(args, incumbent, replay)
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
