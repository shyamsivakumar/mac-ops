#!/usr/bin/env python3
"""Post-merge fault-rate verification and optional ticket reopen (VERIFY-1)."""
import argparse, datetime as dt, glob, json, math, os, re, shlex, sys, time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import gh_gateway, journal
FIXED, NOT_FIXED, TOO_EARLY = "fixed", "not fixed", "too early"
REPO_RE, EVENT_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"), re.compile(r"^[A-Za-z0-9_.:-]+$")
SIG_RE = re.compile(r"(?im)^\s*fault\s+signature\s*:\s*(.+?)\s*$")

def parse_ts(value):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"invalid timestamp: {value!r}")
    try:
        ts = float(value)
    except (TypeError, ValueError, OverflowError):
        p = dt.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        ts = (p if p.tzinfo else p.replace(tzinfo=dt.timezone.utc)).timestamp()
    if not math.isfinite(ts):
        raise ValueError(f"non-finite timestamp: {value!r}")
    return ts
def parse_ticket(value):
    if value is not None and (isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, str) and value.isdigit())) or int(value) <= 0):
        raise ValueError(f"invalid ticket number: {value!r}")
    return None if value is None else int(value)
def parse_signature(spec):
    event, fields = None, []
    for tok in shlex.split((spec or "").strip()):
        op = "~=" if "~=" in tok else ("=" if "=" in tok else None)
        if not op and event is None:
            event = tok
        elif op and (parts := tok.split(op, 1))[0]:
            event, _ = (parts[1], None) if (parts[0] == "event" and op == "=" and event is None) else (event, fields.append((parts[0], op, parts[1])))
        else:
            raise ValueError(f"invalid signature token: {tok!r}")
    if not event or not EVENT_RE.match(event):
        raise ValueError(f"invalid event name in signature: {spec!r}")
    return event, fields
def extract_signature(body):
    m = SIG_RE.search(body or "")
    if not m:
        raise ValueError("ticket body has no 'Fault signature:' line")
    return parse_signature(m.group(1))
def _lookup(row, key):
    if "." not in key:
        return row[key] if row.get(key) is not None else (row["data"].get(key) if isinstance(row.get("data"), dict) else None)
    cur = row
    for part in key.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur
def matches(row, event, fields):
    return (row.get("event") or row.get("cls")) == event and all(
        (a := _lookup(row, k)) is not None and (v in str(a) if op == "~=" else str(a) == str(v)) for k, op, v in fields)

def read_sources(sources=None):
    rows, bad, errors = [], 0, []
    for src in (list(sources) if sources else [journal.journal_dir()]):
        files = sorted(glob.glob(os.path.join(src, "events-*.jsonl"))) if os.path.isdir(src) else ([src] if os.path.isfile(src) else [])
        if not files:
            errors.append(f"unreadable or empty source: {src}")
        for path in files:
            try:
                with open(path, encoding="utf-8") as fh:
                    for raw in fh:
                        if raw.strip():
                            try:
                                obj = json.loads(raw)
                                if not isinstance(obj, dict) or isinstance(obj.get("ts"), bool) or not math.isfinite(ts := float(obj["ts"])):
                                    raise ValueError
                                rows.append({**obj, "ts": ts})
                            except (ValueError, KeyError, TypeError, OverflowError):
                                bad += 1
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{path}: {exc}")
    return rows, bad, errors

def verify_fix(event, fields, merged_at, sources=None, now=None, window_hours=72.0, min_window_hours=12.0, max_ratio=0.25, loaded=None):
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (window_hours, min_window_hours, max_ratio)) or window_hours <= 0 or min_window_hours < 0 or window_hours < min_window_hours or not (0.0 <= max_ratio <= 1.0):
        raise ValueError("invalid window or ratio parameters")
    m_ts, now_ts = parse_ts(merged_at), (time.time() if now is None else parse_ts(now))
    rows, bad, errors = loaded if loaded is not None else read_sources(sources)
    elapsed_h, win_s = (now_ts - m_ts) / 3600.0, window_hours * 3600.0
    after_end = min(now_ts, m_ts + win_s)
    after_h = max(0.0, (after_end - m_ts) / 3600.0)
    bc = sum(1 for r in rows if m_ts - win_s <= r["ts"] < m_ts and matches(r, event, fields))
    ac = sum(1 for r in rows if m_ts <= r["ts"] <= after_end and matches(r, event, fields))
    br, ar = round(bc / (window_hours / 24.0), 3), (round(ac / (after_h / 24.0), 3) if after_h > 0 else 0.0)
    verdict, reason = (
        (TOO_EARLY, f"read error: {errors[0]}") if errors else
        (TOO_EARLY, f"observed {after_h:.1f}h < min {min_window_hours:.1f}h") if after_h < min_window_hours else
        (TOO_EARLY, "no baseline events in before/after windows") if bc == 0 and ac == 0 else
        (NOT_FIXED, "fault rate did not drop") if bc == 0 or ac * window_hours > bc * after_h * max_ratio else (FIXED, "fault rate dropped"))
    return {"verdict": verdict, "reason": reason, "event": event, "fields": [f"{k}{op}{v}" for k, op, v in fields], "merged_at": m_ts, "elapsed_hours": round(elapsed_h, 2),
            "after_hours": round(after_h, 2), "window_hours": window_hours, "before_count": bc, "before_rate": br, "after_count": ac, "after_rate": ar, "bad_lines": bad, "read_errors": errors}

def _gh(cmd, repo, ticket, runner=None):
    if not REPO_RE.match(repo or "") or parse_ticket(ticket) is None:
        raise ValueError(f"invalid repo/ticket: {repo!r} #{ticket!r}")
    proc = (runner or gh_gateway.run)(cmd, timeout=60, caller_name="verify_fix")
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or f"gh exited {proc.returncode}").strip())
    return proc.stdout

def reopen_ticket(repo, ticket, res, runner=None):
    if res.get("verdict") != NOT_FIXED:
        raise ValueError(f"refusing to reopen on verdict {res.get('verdict')!r}")
    if any(isinstance(res.get(k), bool) or not isinstance(res.get(k), (int, float)) for k in ("before_count", "before_rate", "after_count", "after_rate")):
        raise ValueError("cannot reopen without numeric before/after counts and rates")
    comment = (f"Post-merge fix verification: **{res['verdict']}** for `{' '.join([res['event'], *res.get('fields', [])])}`.\n"
               f"- Before ({res['window_hours']:.1f}h): {res['before_count']} ({res['before_rate']:.2f}/d)\n- After ({res.get('after_hours', res['elapsed_hours']):.1f}h): {res['after_count']} ({res['after_rate']:.2f}/d)\n- Reason: {res['reason']} (unreadable lines skipped: {res['bad_lines']})")
    _gh(["gh", "issue", "reopen", str(ticket), "-R", repo, "--comment", comment], repo, ticket, runner)
    return comment

def main(argv=None, runner=None):
    ap = argparse.ArgumentParser(description="Verify whether a merged fix stopped its fault.")
    for name, kw in (("--repo", {"default": "shyamsivakumar/mac-ops"}), ("--ticket", {"type": int}), ("--merged-at", {}), ("--signature", {}), ("--event", {}), ("--field", {"action": "append", "default": []}), ("--source", {"action": "append"}), ("--window-hours", {"type": float, "default": 72.0}), ("--min-window-hours", {"type": float, "default": 12.0}), ("--max-ratio", {"type": float, "default": 0.25}), ("--now", {}), ("--reopen", {"action": "store_true"}), ("--batch", {}), ("--json", {"action": "store_true", "dest": "as_json"})):
        ap.add_argument(name, **kw)
    args = ap.parse_args(argv)
    try:
        cache, out = {}, []
        items = json.loads(sys.stdin.read() if args.batch == "-" else Path(args.batch).read_text(encoding="utf-8")) if args.batch else [{"repo": args.repo, "ticket": args.ticket, "signature": args.signature or (" ".join([args.event, *args.field]) if args.event else None), "merged_at": args.merged_at}]
        if not isinstance(items, list) or any(not isinstance(it, dict) for it in items):
            raise ValueError("invalid --batch input")
        for it in items:
            repo, ticket, merged_at = it.get("repo") or args.repo, parse_ticket(it.get("ticket")), it.get("merged_at")
            if not REPO_RE.match(repo or "") or (args.reopen and ticket is None):
                raise ValueError(f"invalid repo/ticket: {repo!r} #{ticket!r}")
            sig = it.get("signature") or (" ".join([it["event"], *(it.get("fields") or [])]) if it.get("event") else None)
            ev, flds = parse_signature(sig) if sig else extract_signature(json.loads(_gh(["gh", "issue", "view", str(ticket), "-R", repo, "--json", "body"], repo, ticket, runner)).get("body", ""))
            if merged_at is None:
                prs = json.loads(_gh(["gh", "pr", "list", "-R", repo, "--state", "merged", "--search", f"Refs #{ticket}", "--json", "number,mergedAt,body"], repo, ticket, runner))
                merged_at = max((p["mergedAt"] for p in prs if p.get("mergedAt") and re.search(rf"(?i)\b(?:refs|fixes|closes|resolves)\s+#{ticket}\b", p.get("body") or "")), default=None)
                if not merged_at:
                    raise ValueError(f"no merged PR found for #{ticket}; pass --merged-at")
            srcs = tuple(it.get("sources") or args.source or ())
            loaded = cache[srcs] if srcs in cache else cache.setdefault(srcs, read_sources(srcs or None))
            r = verify_fix(ev, flds, merged_at, now=it.get("now", args.now), window_hours=it.get("window_hours", args.window_hours), min_window_hours=it.get("min_window_hours", args.min_window_hours), max_ratio=it.get("max_ratio", args.max_ratio), loaded=loaded)
            r.update({"reopened": False, **({"repo": repo, "ticket": ticket} if ticket is not None else {})})
            out.append((repo, ticket, r))
        for repo, ticket, r in out:
            if args.reopen and r["verdict"] == NOT_FIXED:
                r["reopen_comment"], r["reopened"] = reopen_ticket(repo, ticket, r, runner), True
        print(json.dumps([r for _, _, r in out] if args.batch else out[0][2], indent=2) if args.as_json else "\n".join(f"{('#' + str(r['ticket']) + ' ') if 'ticket' in r else ''}{r['verdict']} before={r['before_count']}({r['before_rate']}/d) after={r['after_count']}({r['after_rate']}/d) after_h={r['after_hours']}h bad_lines={r['bad_lines']}" for _, _, r in out))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"verify_fix: {exc}", file=sys.stderr)
        return 1
if __name__ == "__main__": raise SystemExit(main())
