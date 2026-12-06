#!/usr/bin/env python3
import glob, json, os, sys, time
from collections import defaultdict
from pathlib import Path

if __package__:
    from . import core_scheduler
else:
    _BIN = str(Path(__file__).resolve().parent)
    if _BIN not in sys.path:
        sys.path.insert(0, _BIN)
    import core_scheduler

ROOT = core_scheduler.ROOT
quota_path = core_scheduler.quota_path
day_of = core_scheduler.day_of
parse_iso = core_scheduler.parse_iso
_num = core_scheduler._num
_load = core_scheduler._load
_cursor = core_scheduler._cursor
spend_through = core_scheduler.spend_through
_locked = core_scheduler._locked
_turn = core_scheduler._turn
_runner_enabled = core_scheduler._runner_enabled
_runner_rows = core_scheduler._runner_rows
read_rows = core_scheduler.read_rows
refusal = core_scheduler.refusal
reset_event = core_scheduler.reset_event
state = core_scheduler.state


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
        merged = [row for row in rows if row.get("source") != "job_ended"] + new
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
                        for row in _runner_rows(ev, now):
                            key = (json.dumps(row["completion"]), row["kind"])
                            if key not in completions:
                                completions.add(key)
                                new.append(row)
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
