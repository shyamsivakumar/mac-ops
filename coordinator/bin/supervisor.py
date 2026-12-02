#!/usr/bin/env python3
"""Decide the next factory step from journal rows since a cursor."""
import argparse, calendar, json, math, os, re, sys, time
_BIN = os.path.dirname(os.path.realpath(__file__))
if _BIN not in sys.path: sys.path.insert(0, _BIN)
import decision_queue, journal
DEFAULT_CURSOR = "~/.local/state/coordinator/supervisor-cursor.json"
DEFAULT_STUCK, REPEAT_STUCK = 7200.0, 3
MERGED = frozenset(("merged", "merged_outside_lane", "partial_merged"))
CLOSED, ASK = frozenset(("ticket_closed",)), frozenset(("merge_held", "approval_wait_started"))
PROGRESS = frozenset(("attempt_started", "ticket_started", "fix_sent", "launched", "gate_verdict", "pr_new_head", "attempt_ended"))
READY = frozenset(("ticket_opened", "assigned", "attempt_ended"))
MONTH = re.compile(r"^events-\d{4}-\d{2}\.jsonl$")
def cursor_path(path=None):
    return str(path) if path is not None else (os.environ.get("COORD_SUPERVISOR_CURSOR") or os.path.expanduser(DEFAULT_CURSOR))
def _finite(v): return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
def _valid(row): return isinstance(row, dict) and _finite(row.get("ts")) and isinstance(row.get("event"), str) and bool(row["event"])
def _data(row):
    data = row.get("data"); return data if isinstance(data, dict) else {}
def subject(row):
    repo = row.get("repo") if isinstance(row.get("repo"), str) and row.get("repo") else None
    pr, ticket = row.get("pr"), row.get("ticket")
    if repo is not None and pr is not None and not isinstance(pr, bool): return f"pr:{repo}#{pr}"
    if repo is not None and ticket is not None and not isinstance(ticket, bool): return f"ticket:{repo}#{ticket}"
    wait = _data(row).get("wait_id") or row.get("item")
    return f"item:{wait.strip()}" if isinstance(wait, str) and wait.strip() else None
def learned_stuck_limit(rows, floor=DEFAULT_STUCK):
    starts, durs = {}, []
    for row in rows:
        key = subject(row)
        if key is None: continue
        if row["event"] in ("ticket_started", "attempt_started"): starts[key] = row["ts"]
        elif row["event"] == "attempt_ended" and key in starts: durs.append(float(row["ts"]) - float(starts.pop(key)))
    if len(durs) < 3: return float(floor)
    durs.sort(); return max(float(floor), durs[len(durs) // 2] * 2.0)
def _ask_item(row, now):
    data, ev = _data(row), row["event"]
    if ev == "merge_held":
        repo, pr = row.get("repo"), row.get("pr")
        return {"subject": f"merge_hold:{repo}#{pr}", "category": "merge_hold",
                "title": f"Merge hold for {repo}#{pr}: {data.get('reason') or 'held'}",
                "default": "hold", "deadline": now + 86400, "options": ["merge", "hold", "close"]}
    if ev == "approval_wait_started" and str(data.get("owner") or "").lower() == "shyam":
        wait = data.get("wait_id") or row.get("item") or "approval"
        return {"subject": str(wait), "category": "merge_hold", "title": f"Approval wait {wait}",
                "default": "hold", "deadline": now + 86400, "options": ["approve", "hold", "close"]}
    return None
def next_steps(rows, *, now=None, enqueue=None, stuck_limit=None, free_capacity=0, history=None):
    """Return one decision per changed ticket or PR from rows since the cursor."""
    now = time.time() if now is None else float(now)
    enqueue = decision_queue.enqueue if enqueue is None else enqueue
    limit = learned_stuck_limit(history or rows) if stuck_limit is None else float(stuck_limit)
    by, order = {}, []
    for row in rows:
        if not _valid(row): continue
        key = subject(row)
        if key is None: continue
        if key not in by: by[key] = []; order.append(key)
        by[key].append(row)
    out = []
    for key in order:
        group, events = by[key], [r["event"] for r in by[key]]
        decision = "nothing"
        if any(ev in MERGED for ev in events) and (any(ev in CLOSED for ev in events) or key.startswith("pr:")):
            decision = "done"
        else:
            ask = next((item for r in group if r["event"] in ASK and (item := _ask_item(r, now))), None)
            if ask is not None:
                enqueue(ask, now=now); decision = "blocked_on_shyam"
            else:
                fixes = [r.get("head") for r in group if r["event"] == "fix_sent"]
                last = fixes[-1] if fixes else None
                run = 0
                for head in reversed(fixes):
                    if head != last: break
                    run += 1
                last_progress = max((r["ts"] for r in group if r["event"] in PROGRESS), default=None)
                heads = [r.get("head") for r in group if isinstance(r.get("head"), str) and r.get("head")]
                if (last is not None and run >= REPEAT_STUCK and (not heads or heads[-1] == last)) or (
                    last_progress is not None and now - float(last_progress) >= limit
                    and not any(ev in MERGED or ev in CLOSED for ev in events)
                ):
                    decision = "stuck"
                elif free_capacity > 0 and any(ev in READY for ev in events):
                    decision = "next"
        out.append({"subject": key, "decision": decision})
    return out
def read_since(state=None, now=None):
    """Read complete journal lines after the cursor; skip and count unreadable ones."""
    state, files = dict(state or {}), dict((state or {}).get("files") or {})
    now = time.time() if now is None else float(now)
    year, month = time.gmtime(now)[:2]
    first = calendar.timegm((year, month, 1, 0, 0, 0))
    rows, unreadable = [], 0
    for path in sorted({journal.journal_path(first - 86400), journal.journal_path(now)}):
        name = os.path.basename(path)
        if not MONTH.match(name) or not os.path.exists(path): continue
        offset = int(files.get(name) or 0)
        try:
            with open(path, "rb") as fh: fh.seek(offset); data = fh.read()
        except OSError: unreadable += 1; continue
        cut = data.rfind(b"\n") + 1
        for line in data[:cut].split(b"\n")[:-1]:
            if not line.strip(): continue
            try: row = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError): unreadable += 1; continue
            if not _valid(row): unreadable += 1; continue
            rows.append(row)
        files[name] = offset + cut
    return rows, unreadable, {"files": files, "unreadable": int(state.get("unreadable") or 0) + unreadable}
def load_state(path=None):
    path = cursor_path(path)
    if not os.path.exists(path): return {"files": {}, "unreadable": 0}
    try:
        with open(path, encoding="utf-8") as fh: data = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"supervisor: cursor unreadable: {exc}", file=sys.stderr); return {"files": {}, "unreadable": 0}
    if not isinstance(data, dict): return {"files": {}, "unreadable": 0}
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    return {"files": {str(k): int(v) for k, v in files.items() if _finite(v) and int(v) >= 0},
            "unreadable": int(data["unreadable"]) if _finite(data.get("unreadable")) else 0}
def save_state(state, path=None):
    path = cursor_path(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, sort_keys=True, indent=2); fh.write("\n"); fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)
def run_once(*, path=None, now=None, free_capacity=0, stuck_limit=None):
    state = load_state(path)
    rows, unreadable, new_state = read_since(state, now=now)
    decisions = next_steps(rows, now=now, stuck_limit=stuck_limit, free_capacity=free_capacity,
                           history=list(journal.recent_rows(now)))
    save_state(new_state, path)
    return decisions, unreadable
def main(argv=None):
    p = argparse.ArgumentParser(description="Event-driven supervisor over journal rows.")
    p.add_argument("--once", action="store_true"); p.add_argument("--cursor", default=None)
    p.add_argument("--now", type=float, default=None); p.add_argument("--capacity", type=int, default=0)
    p.add_argument("--stuck-limit", type=float, default=None)
    a = p.parse_args(argv)
    if not a.once: p.error("only --once is supported in this step")
    if a.capacity < 0 or (a.now is not None and not _finite(a.now)) or (
        a.stuck_limit is not None and (not _finite(a.stuck_limit) or a.stuck_limit < 0)):
        print("supervisor: invalid numeric option", file=sys.stderr); return 2
    decisions, unreadable = run_once(path=a.cursor, now=a.now, free_capacity=a.capacity, stuck_limit=a.stuck_limit)
    actionable = [d for d in decisions if d["decision"] != "nothing"]
    if not actionable: return 0
    print(json.dumps({"decisions": actionable, "unreadable": unreadable}, sort_keys=True)); return 0
if __name__ == "__main__": sys.exit(main())
