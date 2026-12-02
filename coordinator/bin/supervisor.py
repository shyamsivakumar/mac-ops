#!/usr/bin/env python3
import argparse, fcntl, json, math, os, re, sys, time
_BIN = os.path.dirname(os.path.realpath(__file__))
if _BIN not in sys.path: sys.path.insert(0, _BIN)
import decision_queue, journal
DEFAULT_CURSOR = "~/.local/state/coordinator/supervisor-cursor.json"
DEFAULT_STUCK, REPEAT_STUCK, TS_MAX = 7200.0, 3, 10 ** 18
MERGED = frozenset(("merged", "merged_outside_lane", "partial_merged"))
CLOSED, ASK = frozenset(("ticket_closed",)), frozenset(("merge_held", "approval_wait_started"))
PROGRESS = frozenset(("attempt_started", "ticket_started", "fix_sent", "launched", "gate_verdict", "pr_new_head", "attempt_ended"))
READY, START = frozenset(("ticket_opened", "assigned", "attempt_ended")), frozenset(("ticket_started", "attempt_started"))
MONTH = re.compile(r"^events-\d{4}-\d{2}\.jsonl$")
def cursor_path(path=None):
    return str(path) if path is not None else (os.environ.get("COORD_SUPERVISOR_CURSOR") or os.path.expanduser(DEFAULT_CURSOR))
def _finite(v):
    try: return (not isinstance(v, bool)) and isinstance(v, (int, float)) and abs(v) <= TS_MAX and math.isfinite(float(v))
    except (OverflowError, ValueError): return False
def _valid(row): return isinstance(row, dict) and _finite(row.get("ts")) and isinstance(row.get("event"), str) and bool(row["event"])
def subject(row):
    repo = row.get("repo") if isinstance(row.get("repo"), str) and row.get("repo") else None
    pr, ticket = row.get("pr"), row.get("ticket")
    if repo is not None and pr is not None and not isinstance(pr, bool): return f"pr:{repo}#{pr}"
    if repo is not None and ticket is not None and not isinstance(ticket, bool): return f"ticket:{repo}#{ticket}"
    wait = (row.get("data") if isinstance(row.get("data"), dict) else {}).get("wait_id") or row.get("item")
    return f"item:{wait.strip()}" if isinstance(wait, str) and wait.strip() else None
def learned_stuck_limit(rows, floor=DEFAULT_STUCK):
    starts, durs = {}, []
    for row in rows:
        if (key := subject(row)) is None: continue
        if row["event"] in START: starts[key] = row["ts"]
        elif row["event"] == "attempt_ended" and key in starts: durs.append(float(row["ts"]) - float(starts.pop(key)))
    return float(floor) if len(durs) < 3 else max(float(floor), sorted(durs)[len(durs) // 2] * 2.0)
def _ask_item(row, now):
    data, ev = (row.get("data") if isinstance(row.get("data"), dict) else {}), row["event"]
    if ev == "merge_held":
        repo, pr = row.get("repo"), row.get("pr")
        return {"subject": f"merge_hold:{repo}#{pr}", "category": "merge_hold", "title": f"Merge hold for {repo}#{pr}: {data.get('reason') or 'held'}",
                "default": "hold", "deadline": now + 86400, "options": ["merge", "hold", "close"]}
    if ev != "approval_wait_started" or str(data.get("owner") or "").lower() != "shyam": return None
    wait = data.get("wait_id") or row.get("item") or "approval"
    return {"subject": str(wait), "category": "merge_hold", "title": f"Approval wait {wait}", "default": "hold",
            "deadline": now + 86400, "options": ["approve", "hold", "close"]}
def _blank(): return {"merged": False, "closed": False, "ready": False, "fix_head": None, "fix_count": 0, "last_progress": None, "stuck_reported": False}
def _apply(mem, row):
    ev = row["event"]
    if ev in MERGED: mem["merged"] = True
    if ev in CLOSED: mem["closed"] = True
    if ev in READY: mem["ready"] = True
    if ev in START: mem["ready"] = False
    if ev in PROGRESS: mem["last_progress"] = float(row["ts"])
    if ev == "fix_sent":
        head = row.get("head") if isinstance(row.get("head"), str) else None
        if head and head == mem.get("fix_head"): mem["fix_count"] = int(mem.get("fix_count") or 0) + 1
        else: mem["fix_head"], mem["fix_count"] = head, (1 if head else 0); mem["stuck_reported"] = False
    elif ev in PROGRESS: mem["fix_head"], mem["fix_count"] = None, 0; mem["stuck_reported"] = False
def next_steps(rows, *, now=None, enqueue=None, stuck_limit=None, free_capacity=0, history=None, memory=None):
    now = time.time() if now is None else float(now)
    enqueue = decision_queue.enqueue if enqueue is None else enqueue
    limit = learned_stuck_limit(history or rows) if stuck_limit is None else float(stuck_limit)
    mem, by, order = (memory if isinstance(memory, dict) else {}), {}, []
    for row in rows:
        if not _valid(row): continue
        key = subject(row)
        if key is None: continue
        if key not in by: by[key] = []; order.append(key)
        by[key].append(row)
    for key in order:
        cur = mem.setdefault(key, _blank())
        for r in by[key]: _apply(cur, r)
    for key, cur in list(mem.items()):
        if key in by or cur.get("last_progress") is None or cur.get("stuck_reported"): continue
        if now - float(cur["last_progress"]) >= limit and not (cur.get("merged") or cur.get("closed")): order.append(key)
    out = []
    for key in order:
        cur, decision = mem[key], "nothing"
        if cur.get("merged") and cur.get("closed"): decision = "done"
        else:
            for r in by.get(key, []):
                if r["event"] in ASK and (ask := _ask_item(r, now)) and enqueue(ask, now=now).get("status") != "duplicate":
                    decision = "blocked_on_shyam"
            if decision != "blocked_on_shyam" and (not cur.get("stuck_reported")) and (int(cur.get("fix_count") or 0) >= REPEAT_STUCK or (
                cur.get("last_progress") is not None and now - float(cur["last_progress"]) >= limit
                and not (cur.get("merged") or cur.get("closed")))):
                decision = "stuck"; cur["stuck_reported"] = True
            elif decision != "blocked_on_shyam" and free_capacity > 0 and cur.get("ready"): decision = "next"
        out.append({"subject": key, "decision": decision})
        if decision == "done": mem.pop(key, None)
    return out
def read_since(state=None, now=None):
    state, files = dict(state or {}), dict((state or {}).get("files") or {})
    now = time.time() if now is None else float(now)
    rows, unreadable = [], 0
    for path in sorted({journal.journal_path(now - 32 * 86400), journal.journal_path(now)}):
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
    subjects = {str(k): dict(v) for k, v in (state.get("subjects") or {}).items() if isinstance(v, dict)}
    return rows, unreadable, {"files": files, "unreadable": int(state.get("unreadable") or 0) + unreadable, "subjects": subjects}
def load_state(path=None):
    path, empty = cursor_path(path), {"files": {}, "unreadable": 0, "subjects": {}}
    if not os.path.exists(path): return empty
    try:
        with open(path, encoding="utf-8") as fh: data = json.load(fh)
        if not isinstance(data, dict): raise ValueError("not an object")
    except (OSError, ValueError) as exc: raise RuntimeError(f"supervisor: cursor unreadable: {exc}") from None
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    subjects = {str(k): dict(v) for k, v in (data.get("subjects") or {}).items() if isinstance(v, dict)}
    return {"files": {str(k): int(v) for k, v in files.items() if _finite(v) and int(v) >= 0},
            "unreadable": int(data["unreadable"]) if _finite(data.get("unreadable")) else 0, "subjects": subjects}
def save_state(state, path=None):
    path = cursor_path(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, sort_keys=True, indent=2); fh.write("\n"); fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)
def run_once(*, path=None, now=None, free_capacity=0, stuck_limit=None):
    cpath = cursor_path(path)
    os.makedirs(os.path.dirname(os.path.abspath(cpath)) or ".", exist_ok=True)
    fd = os.open(cpath + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX); state = load_state(cpath)
        rows, unreadable, new_state = read_since(state, now=now)
        decisions = next_steps(rows, now=now, stuck_limit=stuck_limit, free_capacity=free_capacity,
                               history=list(journal.recent_rows(now)), memory=new_state["subjects"]); save_state(new_state, cpath)
    finally: os.close(fd)
    return decisions, unreadable
def main(argv=None):
    p = argparse.ArgumentParser(); p.add_argument("--once", action="store_true"); p.add_argument("--cursor", default=None)
    p.add_argument("--now", type=float, default=None); p.add_argument("--capacity", type=int, default=0); p.add_argument("--stuck-limit", type=float, default=None); a = p.parse_args(argv)
    if not a.once: p.error("only --once is supported in this step")
    if a.capacity < 0 or (a.now is not None and not _finite(a.now)) or (a.stuck_limit is not None and (not _finite(a.stuck_limit) or a.stuck_limit < 0)):
        print("supervisor: invalid numeric option", file=sys.stderr); return 2
    try: decisions, unreadable = run_once(path=a.cursor, now=a.now, free_capacity=a.capacity, stuck_limit=a.stuck_limit)
    except RuntimeError as exc: print(exc, file=sys.stderr); return 1
    if not (actionable := [d for d in decisions if d["decision"] != "nothing"]): return 0
    print(json.dumps({"decisions": actionable, "unreadable": unreadable}, sort_keys=True)); return 0
if __name__ == "__main__": sys.exit(main())
