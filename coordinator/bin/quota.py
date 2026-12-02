#!/usr/bin/env python3
"""Quota record from pi usage, refusals and resets. No fixed caps."""
import fcntl, glob, json, os, sys, time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "policy/quota.jsonl"
PI_ROOT = Path(os.environ.get("COORD_PI_ROOT", Path.home() / ".pi"))
def quota_path(path=None):
    return Path(path or os.environ.get("COORD_QUOTA_PATH") or DEFAULT_PATH)
def day_of(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))
def parse_iso(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
def append_row(path, row):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX); fh.seek(0, os.SEEK_END)
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")
def read_rows(path):
    path, rows, bad = Path(path), [], 0
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip(): continue
            try: rows.append(json.loads(line))
            except json.JSONDecodeError: bad += 1
    return rows, bad
def cursor_ts(rows):
    vals = [r["ts"] for r in rows if r.get("kind") == "cursor" and isinstance(r.get("ts"), (int, float))]
    return max(vals) if vals else 0.0
def sample(pi_root=None, path=None, now=None):
    root, path, now = Path(pi_root or PI_ROOT), quota_path(path), time.time() if now is None else float(now)
    since = cursor_ts(read_rows(path)[0])
    buckets, skipped, malformed, newest = defaultdict(lambda: [0.0, 0, 0, 0]), 0, 0, since
    for session in sorted(glob.glob(str(root / "*" / "sessions" / "**" / "*.jsonl"), recursive=True)):
        try: handle = open(session, encoding="utf-8", errors="replace")
        except OSError: skipped += 1; continue
        with handle:
            for line in handle:
                try: rec = json.loads(line)
                except json.JSONDecodeError: malformed += 1; continue
                msg = rec.get("message") or {}
                if rec.get("type") != "message" or msg.get("role") != "assistant" or not msg.get("usage"):
                    continue
                try: ts = parse_iso(rec["timestamp"])
                except (KeyError, TypeError, ValueError): malformed += 1; continue
                if ts <= since: continue
                usage = msg["usage"] or {}
                key = (day_of(ts), msg.get("provider") or "unknown", msg.get("model") or "unknown")
                b = buckets[key]
                b[0] += float(((usage.get("cost") or {}).get("total")) or 0.0)
                b[1] += int(usage.get("input") or 0); b[2] += int(usage.get("output") or 0)
                b[3] += int(usage.get("cacheRead") or 0); newest = max(newest, ts)
    for (day, provider, model), (spend, inp, out, cache) in sorted(buckets.items()):
        append_row(path, {"kind": "usage", "day": day, "provider": provider, "model": model,
                          "spend": spend, "input": inp, "output": out, "cacheRead": cache, "ts": now})
    append_row(path, {"kind": "cursor", "ts": newest, "skipped": skipped, "malformed": malformed, "sampled_at": now})
    return {"rows": len(buckets), "skipped": skipped, "malformed": malformed, "cursor": newest}
def day_spend(rows, provider, day):
    return sum(float(r.get("spend") or 0) for r in rows
               if r.get("kind") == "usage" and r.get("provider") == provider and r.get("day") == day)
def refusal(provider, at=None, spend=None, path=None, source="refusal"):
    path, at = quota_path(path), time.time() if at is None else float(at)
    day = day_of(at)
    if spend is None: spend = day_spend(read_rows(path)[0], provider, day)
    row = {"kind": "limit", "provider": provider, "day": day, "spend": float(spend),
           "at": at, "source": source, "ts": time.time()}
    append_row(path, row); return row
def reset_event(provider, at, source, path=None):
    at = parse_iso(at) if isinstance(at, str) else float(at)
    row = {"kind": "reset", "provider": provider, "at": at, "source": source, "ts": time.time()}
    append_row(quota_path(path), row); return row
def _models(rows, provider, day):
    models = defaultdict(lambda: {"spend": 0.0, "input": 0, "output": 0, "cacheRead": 0})
    for r in rows:
        if r.get("kind") == "usage" and r.get("provider") == provider and r.get("day") == day:
            m = models[r.get("model") or "unknown"]
            m["spend"] += float(r.get("spend") or 0); m["input"] += int(r.get("input") or 0)
            m["output"] += int(r.get("output") or 0); m["cacheRead"] += int(r.get("cacheRead") or 0)
    return dict(models)
def state(provider, path=None, now=None):
    path, now = quota_path(path), time.time() if now is None else float(now)
    day, rows, malformed = day_of(now), *read_rows(path)
    spend = day_spend(rows, provider, day)
    limits = [r for r in rows if r.get("kind") == "limit" and r.get("provider") == provider and r.get("day") == day]
    limit = float(limits[-1]["spend"]) if limits else None
    resets = [float(r["at"]) for r in rows if r.get("kind") == "reset" and r.get("provider") == provider
              and isinstance(r.get("at"), (int, float))]
    future = [t for t in resets if t >= now]
    next_reset = min(future) if future else (max(resets) if resets else None)
    remaining = None if not limit else max(0.0, (limit - spend) / limit)
    return {"provider": provider, "day": day, "spend": spend, "limit": limit, "remaining": remaining,
            "next_reset": next_reset, "models": _models(rows, provider, day), "malformed": malformed}
def report(path=None, now=None, file=None):
    path, now, out = quota_path(path), time.time() if now is None else float(now), file or sys.stdout
    day, rows, malformed = day_of(now), *read_rows(path)
    providers = sorted({r.get("provider") for r in rows if r.get("kind") == "usage" and r.get("day") == day})
    print(f"quota day {day} (UTC)", file=out)
    print(f"{'provider':12} {'model':28} {'spend':>10} {'input':>12} {'output':>10} {'cacheRead':>12}", file=out)
    for provider in providers:
        st = state(provider, path=path, now=now)
        for model, v in sorted(st["models"].items(), key=lambda kv: -kv[1]["spend"]):
            print(f"{provider:12} {model:28} {v['spend']:10.4f} {v['input']:12d} {v['output']:10d} {v['cacheRead']:12d}", file=out)
        lim = "none" if st["limit"] is None else f"{st['limit']:.4f}"
        rem = "n/a" if st["remaining"] is None else f"{st['remaining']:.2%}"
        nxt = "none" if st["next_reset"] is None else time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(st["next_reset"]))
        print(f"  state spend={st['spend']:.4f} limit={lim} remaining={rem} next_reset={nxt}", file=out)
    print(f"malformed_lines={malformed}", file=out)
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv); path = None
    if argv[:1] == ["--path"]: path, argv = argv[1], argv[2:]
    if not argv: raise SystemExit("usage: quota.py [--path FILE] sample|refusal|reset|state|report ...")
    cmd, rest = argv[0], argv[1:]
    if cmd == "sample":
        print(json.dumps(sample(pi_root=(rest[1] if rest[:1] == ["--pi-root"] else None), path=path)))
    elif cmd == "refusal":
        kw = {"at": float(rest[rest.index("--at")+1]) if "--at" in rest else None,
              "spend": float(rest[rest.index("--spend")+1]) if "--spend" in rest else None}
        print(json.dumps(refusal(rest[0], path=path, **kw)))
    elif cmd == "reset": print(json.dumps(reset_event(rest[0], rest[1], rest[2], path=path)))
    elif cmd == "state": print(json.dumps(state(rest[0], path=path)))
    elif cmd == "report": report(path=path)
    else: raise SystemExit(f"unknown command: {cmd}")
if __name__ == "__main__":
    main()
