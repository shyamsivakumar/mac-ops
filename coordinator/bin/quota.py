#!/usr/bin/env python3
import fcntl, glob, json, os, sys, time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
def quota_path(path=None): return Path(path or os.environ.get("COORD_QUOTA_PATH") or ROOT / "policy/quota.jsonl")
def day_of(ts): return time.strftime("%Y-%m-%d", time.gmtime(ts))
def parse_iso(text): return float(text) if isinstance(text, (int, float)) and not isinstance(text, bool) else datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
def _num(v, cast=float):
    if isinstance(v, bool) or not isinstance(v, (int, float, str)): raise ValueError
    return cast(v)
def _load(text):
    rows, bad = [], 0
    for line in text.splitlines():
        if not line.strip(): continue
        try: row = json.loads(line)
        except json.JSONDecodeError: bad += 1; continue
        if isinstance(row, dict): rows.append(row)
        else: bad += 1
    return rows, bad
def read_rows(path):
    rows, bad = _load(Path(path).read_text(encoding="utf-8", errors="replace") if Path(path).exists() else "")
    if any(row.get("source") == "job_ended" for row in rows) and not _runner_enabled():
        rows = [row for row in rows if row.get("source") != "job_ended"]
    return rows, bad
def _cursor(rows):
    for row in reversed(rows):
        if row.get("kind") == "cursor" and isinstance(row.get("files"), dict): return dict(row["files"]), float(row.get("journal_ts") or 0)
    return {}, 0.0
def spend_through(rows, provider, day, until=None):
    total = 0.0
    for r in rows:
        if r.get("kind") != "usage" or r.get("provider") != provider or r.get("day") != day: continue
        at = r.get("at", r.get("ts"))
        if until is not None and not (isinstance(at, (int, float)) and at <= until): continue
        try: total += _num(r.get("spend") or 0)
        except ValueError: pass
    return total
def _locked(path, build):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX); fh.seek(0)
        rows, bad = _load(fh.read()); new, result = build(rows, bad)
        blob = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in new)
        if blob: fh.seek(0, os.SEEK_END); fh.write(blob); fh.flush()
        return result
def _turn(rec):
    if not isinstance(rec, dict): return "bad"
    msg = rec.get("message")
    if rec.get("type") != "message" or not isinstance(msg, dict) or msg.get("role") != "assistant": return None
    usage = msg.get("usage")
    if not isinstance(usage, dict): return None
    cost = {} if usage.get("cost") is None else usage.get("cost")
    if not isinstance(cost, dict): return "bad"
    try:
        ts = parse_iso(rec["timestamp"])
        return (ts, msg.get("provider") or "unknown", msg.get("model") or "unknown", _num(cost.get("total") or 0),
                _num(usage.get("input") or 0, int), _num(usage.get("output") or 0, int), _num(usage.get("cacheRead") or 0, int))
    except (KeyError, TypeError, ValueError, AttributeError): return "bad"
def _runner_enabled():
    override = os.environ.get("COORDQ_TICKETS_CONFIG")
    config = Path(override) if override else Path.home() / ".coordinator/tickets.json"
    try:
        if not override and not config.exists():
            config = ROOT / "coordinator/config/tickets.json"
        return json.loads(config.read_text(encoding="utf-8"))["RUNNER_PORT"] is True
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False


def _runner_rows(ev, rows, now):
    data = ev.get("data")
    at = ev.get("ts")
    if not isinstance(data, dict) or type(at) not in (int, float) or not 0 <= at <= 253402300799:
        return
    job, outcome, provider = (data.get(key) for key in ("job_id", "outcome", "provider"))
    head = ev.get("head")
    if not all(isinstance(value, str) and value for value in (job, outcome, provider)) or (head is not None and not isinstance(head, str)):
        return
    day = day_of(at)
    common = dict(provider=provider, day=day, at=at, ts=now, completion=[job, head, outcome], source="job_ended")
    model = data.get("model", ev.get("model"))
    cost, tokens = data.get("cost_usd"), data.get("tokens")
    if isinstance(model, str) and isinstance(tokens, dict) and type(cost) in (int, float) and 0 <= cost < float("inf"):
        counts = dict(input=tokens.get("input"), output=tokens.get("output"), cacheRead=tokens.get("cacheRead", 0))
        if all(type(value) is int and value >= 0 for value in counts.values()):
            yield dict(common, kind="usage", model=model, spend=cost, **counts)
    refusal = data.get("kind", ev.get("kind"))
    if outcome != "refused" or refusal not in ("quota_or_billing", "rate_limit"):
        return
    if refusal == "quota_or_billing":
        yield dict(common, kind="limit", spend=spend_through(rows, provider, day, at))
    reset = data.get("reset")
    if type(reset) in (int, float) and at < reset <= 253402300799:
        yield dict(common, kind="reset", at=reset)


def sample(pi_root=None, path=None, now=None, journal_dir=None):
    root, path, now = Path(pi_root or os.environ.get("COORD_PI_ROOT", Path.home() / ".pi")), quota_path(path), time.time() if now is None else float(now)
    jdir = Path(journal_dir or os.environ.get("COORD_JOURNAL_DIR", Path.home() / ".local/state/coordinator/journal"))
    runner_enabled = _runner_enabled()
    def build(rows, bad):
        completions = {(json.dumps(row["completion"]), row["kind"]) for row in rows
                       if runner_enabled and isinstance(row.get("completion"), list) and isinstance(row.get("kind"), str)}
        files, jts = _cursor(rows); buckets = defaultdict(lambda: [0.0, 0, 0, 0]); skipped = malformed = 0
        for session in sorted(glob.glob(str(root / "*" / "sessions" / "**" / "*.jsonl"), recursive=True)):
            if os.path.islink(session) or not os.path.isfile(session): continue
            start = int(files.get(session, 0))
            try: fd = os.open(session, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError: skipped += 1; continue
            try:
                with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(start); chunk, end = fh.read(), fh.tell()
            except OSError: skipped += 1; continue
            for line in chunk.splitlines():
                if not line.strip(): continue
                try: rec = json.loads(line)
                except json.JSONDecodeError: malformed += 1; continue
                turn = _turn(rec)
                if turn == "bad": malformed += 1; continue
                if not turn: continue
                ts, p, m, spend, i, o, c = turn; b = buckets[(day_of(ts), p, m, ts)]
                b[0] += spend; b[1] += i; b[2] += o; b[3] += c
            files[session] = end
        new = [{"kind": "usage", "day": d, "provider": p, "model": m, "spend": v[0], "input": v[1], "output": v[2], "cacheRead": v[3], "at": at, "ts": now} for (d, p, m, at), v in sorted(buckets.items())]
        merged = [row for row in rows if runner_enabled or row.get("source") != "job_ended"] + new
        newest = jts
        if jdir.is_dir():
            for jpath in sorted(jdir.glob("events-*.jsonl")):
                try: text = jpath.read_text(encoding="utf-8", errors="replace")
                except OSError: skipped += 1; continue
                for line in text.splitlines():
                    if not line.strip(): continue
                    try: ev = json.loads(line)
                    except json.JSONDecodeError: malformed += 1; continue
                    if isinstance(ev, dict) and runner_enabled and ev.get("event") == "job_ended":
                        for row in _runner_rows(ev, merged, now):
                            key = (json.dumps(row["completion"]), row["kind"])
                            if key not in completions:
                                completions.add(key)
                                new.append(row)
                                merged.append(row)
                        continue
                    if not isinstance(ev, dict) or not isinstance(ev.get("ts"), (int, float)) or ev["ts"] <= jts: continue
                    newest = max(newest, float(ev["ts"]))
                    data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
                    prov = data.get("provider") or ev.get("provider")
                    if ev.get("event") == "provider_exhausted" and prov:
                        at = float(ev["ts"]); day = day_of(at)
                        new += [{"kind": "limit", "provider": prov, "day": day, "spend": spend_through(merged, prov, day, at), "at": at, "source": "journal", "ts": now}]
                        if isinstance(data.get("reset_at"), (int, float)):
                            new += [{"kind": "reset", "provider": prov, "at": float(data["reset_at"]), "source": "journal", "ts": now}]
        new.append({"kind": "cursor", "files": files, "journal_ts": newest, "skipped": skipped, "malformed": malformed + bad, "sampled_at": now})
        return new, {"rows": sum(row["kind"] == "usage" for row in new), "skipped": skipped, "malformed": malformed + bad, "journal_ts": newest}
    return _locked(path, build)
def refusal(provider, at=None, spend=None, path=None, source="refusal"):
    path, at = quota_path(path), time.time() if at is None else float(at); day = day_of(at)
    runner_enabled = _runner_enabled()
    def build(rows, bad):
        rows = [row for row in rows if runner_enabled or row.get("source") != "job_ended"]
        value = float(spend) if spend is not None else spend_through(rows, provider, day, at)
        row = {"kind": "limit", "provider": provider, "day": day, "spend": value, "at": at, "source": source, "ts": time.time()}
        return [row], row
    return _locked(path, build)
def reset_event(provider, at, source, path=None):
    at = parse_iso(at) if isinstance(at, str) else float(at)
    def build(rows, bad):
        row = {"kind": "reset", "provider": provider, "at": at, "source": source, "ts": time.time()}
        return [row], row
    return _locked(quota_path(path), build)
def state(provider, path=None, now=None):
    path, now = quota_path(path), time.time() if now is None else float(now)
    day, rows, malformed = day_of(now), *read_rows(path)
    spend = spend_through(rows, provider, day, None)
    limits = [r for r in rows if r.get("kind") == "limit" and r.get("provider") == provider and r.get("day") == day]
    limit = float(limits[-1]["spend"]) if limits else None
    future = [float(r["at"]) for r in rows if r.get("kind") == "reset" and r.get("provider") == provider and isinstance(r.get("at"), (int, float)) and float(r["at"]) >= now]
    models = defaultdict(lambda: {"spend": 0.0, "input": 0, "output": 0, "cacheRead": 0})
    for r in rows:
        if r.get("kind") == "usage" and r.get("provider") == provider and r.get("day") == day:
            m = models[r.get("model") or "unknown"]
            try: m["spend"] += _num(r.get("spend") or 0); m["input"] += _num(r.get("input") or 0, int); m["output"] += _num(r.get("output") or 0, int); m["cacheRead"] += _num(r.get("cacheRead") or 0, int)
            except ValueError: pass
    remaining = None if not limit else max(0.0, (limit - spend) / limit)
    return {"provider": provider, "day": day, "spend": spend, "limit": limit, "remaining": remaining, "next_reset": (future[-1] if future else None), "models": dict(models), "malformed": malformed}
def report(path=None, now=None, file=None):
    path, now, out = quota_path(path), time.time() if now is None else float(now), file or sys.stdout
    day, rows, malformed = day_of(now), *read_rows(path)
    print("quota day %s (UTC)" % day, file=out)
    for provider in sorted({r.get("provider") for r in rows if r.get("kind") == "usage" and r.get("day") == day}):
        st = state(provider, path=path, now=now)
        for model, v in sorted(st["models"].items(), key=lambda kv: -kv[1]["spend"]):
            print("%s %s spend=%.4f in=%d out=%d cache=%d" % (provider, model, v["spend"], v["input"], v["output"], v["cacheRead"]), file=out)
        print("  state spend=%.4f limit=%s remaining=%s next_reset=%s" % (st["spend"], "none" if st["limit"] is None else "%.4f" % st["limit"], "n/a" if st["remaining"] is None else "%.2f%%" % (100 * st["remaining"]), "none" if st["next_reset"] is None else time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(st["next_reset"]))), file=out)
    print("malformed_lines=%d" % malformed, file=out)
if __name__ == "__main__":
    a = sys.argv[1:]; p = None
    if a[:1] == ["--path"]: p, a = a[1], a[2:]
    c = a[0] if a else "report"
    if c == "report": report(path=p)
    elif c == "sample": print(json.dumps(sample(path=p)))
    elif c == "state": print(json.dumps(state(a[1], path=p)))
    elif c == "refusal": print(json.dumps(refusal(a[1], path=p)))
    elif c == "reset": print(json.dumps(reset_event(a[1], a[2], a[3], path=p)))
    else: raise SystemExit("usage: quota.py [--path FILE] sample|refusal|reset|state|report")
