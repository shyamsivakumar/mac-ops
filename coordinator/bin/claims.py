#!/usr/bin/env python3
import fcntl, functools, json, os, re, sys, time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from journal import emit, journal_dir, parse_request_id

class Refused(RuntimeError):
    pass

class NoLiveClaim(Refused):
    pass

_NO_HINT = object()
MERGED_EVENTS = frozenset(("merged", "merged_outside_lane", "partial_merged"))
TERMINAL_STATUSES = frozenset(("completed", "interrupted", "failed", "cancelled", "rolled_back", "archived"))
_OWNER_PR = re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")

def _owner_pr(owner, repo):
    m = _OWNER_PR.match(owner) if isinstance(owner, str) else None
    return int(m[2]) if m and m[1].lower() == repo else None
def _stale_reason(row, acq_seq, th_seq, merged_seq, ended_threads):
    repo, data = row["repo"], row["data"]
    cid, acq = data["claim_id"], acq_seq.get(data["claim_id"], -1)
    pr = data.get("pr") if type(data.get("pr")) is int else _owner_pr(data["owner"], repo)
    if merged_seq.get((repo, row["ticket"]), -1) > acq or (pr is not None and merged_seq.get((repo, pr), -1) > acq):
        return "pr_merged"
    thread = data.get("thread")
    if isinstance(thread, str) and thread and not data["owner"].lower().startswith("ticket:") and ended_threads.get(thread, -1) > th_seq.get(cid, acq):
        return "thread_completed"
    return None

@contextmanager
def _board_rows(write=False, *, expire=False):
    try:
        root = Path(journal_dir())
        if write:
            root.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        except FileNotFoundError:
            if write:
                raise
            yield [], {}
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if write or expire else fcntl.LOCK_SH)
            rows, acq_seq, th_seq, th_val, merged_seq, ended_threads, seq = [], {}, {}, {}, {}, {}, 0
            for path in sorted(p for p in root.iterdir() if p.match("events-*.jsonl")):
                with path.open(encoding="utf-8") as source:
                    fcntl.flock(source, fcntl.LOCK_SH)
                    for line in source:
                        row = json.loads(line)
                        ev, data = row.get("event"), row.get("data")
                        if ev == "claim":
                            rows.append(row)
                            if isinstance(data, dict) and isinstance(cid := data.get("claim_id"), str):
                                if data.get("action") == "acquire":
                                    acq_seq[cid] = th_seq[cid] = seq
                                    th_val[cid] = data.get("thread")
                                elif data.get("action") == "handover" and data.get("thread") != th_val.get(cid):
                                    th_seq[cid], th_val[cid] = seq, data.get("thread")
                        elif ev in MERGED_EVENTS and isinstance(row.get("repo"), str):
                            repo_l = row["repo"].lower()
                            for field in (("pr",) if ev == "partial_merged" else ("pr", "ticket")):
                                if type(row.get(field)) is int:
                                    merged_seq[(repo_l, row[field])] = seq
                        elif ev in ("thread_ended", "attempt_ended") and isinstance(row.get("thread"), str):
                            status = (data.get("status") or data.get("outcome")) if isinstance(data, dict) else None
                            if status in TERMINAL_STATUSES:
                                ended_threads[row["thread"]] = seq
                        seq += 1
            if any(
                not isinstance(r["repo"], str) or type(r["ticket"]) is not int
                or not isinstance((d := r["data"])["claim_id"], str)
                or d["action"] not in ("acquire", "handover", "stuck", "release")
                or not isinstance(d["owner"], str) or not isinstance(d["files"], list)
                or any(not isinstance(p, str) for p in d["files"])
                or not 0 < d["expires_at"] < float("inf")
                or ("hint" in d and (not isinstance(d["hint"], str) or not isinstance(d["reason"], str)))
                for r in rows
            ):
                raise Refused("cannot read claims journal: invalid claim row")
            stale = {r["data"]["claim_id"]: reason for r in _unreleased(rows)
                     if (reason := _stale_reason(r, acq_seq, th_seq, merged_seq, ended_threads))}
            if expire:
                now = time.time()
                for row in _unreleased(rows):
                    if reason := stale.get(row["data"]["claim_id"]) or ("lease_expired" if row["data"]["expires_at"] <= now else None):
                        rows.append(_append(row["repo"], row["ticket"], **{**row["data"], "action": "release", "reason": reason}))
            yield rows, stale
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"cannot read claims journal: {exc}") from exc

@contextmanager
def _board(write=False, *, expire=False):
    with _board_rows(write, expire=expire) as (rows, _):
        yield rows

def audit(ticket=None, *, include_expiry=False):
    """Return explicit board actions by default. Include lease releases for a full audit."""
    with _board(expire=True) as rows:
        return [r for r in rows
                if (ticket is None or f"{r['repo']}#{r['ticket']}" == ticket.lower())
                and (include_expiry or r["data"]["action"] != "release" or r["data"].get("reason") != "lease_expired")]

def _unreleased(rows):
    latest_by_id = {r["data"]["claim_id"]: r for r in rows}
    current_ids = {(r["repo"], r["ticket"]): r["data"]["claim_id"]
                   for r in rows if r["data"]["action"] == "acquire"}
    held = []
    for claim_id in current_ids.values():
        row = latest_by_id[claim_id]
        data = row["data"]
        if data["action"] == "release" or (data["action"] == "stuck" and "hint" in data):
            continue
        held.append(row)
    return held

def live(rows=None):
    if rows is None:
        with _board(expire=True) as board:
            return _unreleased(board)
    now = time.time()
    return [r for r in _unreleased(rows) if r["data"]["expires_at"] > now]

def matches(path, scope):
    return scope == "." or path == scope or path.startswith(scope.rstrip("/") + "/")

def _entry(entry):
    """`path` claims the whole file; `path::f1,f2` claims only those functions of it."""
    path, _, names = entry.partition("::")
    return path, frozenset(n.strip() for n in names.split(",") if n.strip())

def _overlap(a, b):
    (pa, fa), (pb, fb) = _entry(a), _entry(b)
    return (matches(pa, pb) or matches(pb, pa)) and (not fa or not fb or bool(fa & fb))

def _narrowed(entries):
    """A file named both whole and by function (scope prose plus a `file::fn` line) is claimed by function."""
    narrow = {_entry(e)[0] for e in entries if _entry(e)[1]}
    return {e for e in entries if _entry(e)[1] or e not in narrow}

def _append(repo, ticket, **data):
    if not isinstance(data["owner"], str) or not data["owner"].strip():
        raise Refused("a claim needs an owner")
    data.pop("via_tick", None)
    if (row := emit("claim", "claims", repo=repo, ticket=ticket, data=data)) is None:
        raise Refused("cannot write claims journal")
    return row

def scope_paths(files):
    if not isinstance(files, (list, tuple, set)) or any(
        not isinstance(p, str) or p.startswith("/") or "\0" in p or ".." in p.split("/")
        or os.path.normpath(p) == "." for p in files):
        raise Refused("files must be paths relative to the repository")
    return _narrowed({os.path.normpath(re.sub(r"[^/]*[*?].*", "", _entry(path)[0], flags=re.DOTALL))
                       + (("::" + ",".join(sorted(_entry(path)[1]))) if _entry(path)[1] else "") for path in files})

def claim(ticket, files, owner, lease_seconds, cost, *, preview=False, thread=None, pr=None):
    ref = parse_request_id(f"ticket:{ticket.lower()}:a1")
    if ref["repo"] is None or type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= 10**18:
        raise Refused("claim needs a ticket reference and a positive finite lease")
    paths = scope_paths(files)
    repo = ref["repo"]
    with _board_rows(not preview, expire=not preview) as (rows, stale):
        history = [r for r in rows if r["repo"] == repo]
        held_rows = [r for r in live(history) if r["data"]["claim_id"] not in stale] if preview else _unreleased(history)
        for row in (r for r in held_rows if r["ticket"] != ref["ticket"]):
            data = row["data"]
            for held in data["files"]:
                if any(_overlap(path, held) for path in paths):
                    raise Refused(f"{held} held by {data['owner']} ({repo}#{row['ticket']})")
        meta = {**({"thread": thread} if isinstance(thread, str) and thread else {}),
                **({"pr": pr} if type(pr) is int and pr > 0 else {})}
        return history if preview else _append(repo, ref["ticket"], action="acquire", claim_id=uuid4().hex,
                                               files=sorted(paths), owner=owner, expires_at=time.time() + lease_seconds,
                                               cost=cost, **meta)

def _change(action, claim_id=None, *, ticket=None, expected=None, **updates):
    with _board(True, expire=expected is None) as rows:
        held = _unreleased(rows) if expected is None else live(rows)
        if expected is not None:
            current = {(r["repo"], r["ticket"]): r for r in held}
            if any(current.get(node) != row for node, row in expected.items()):
                raise Refused("claims changed before release")
        found = [r for r in held if r["data"]["claim_id"] == claim_id or f"{r['repo']}#{r['ticket']}" == ticket]
        if not found and ticket is None:
            raise NoLiveClaim(f"no live claim with ID {claim_id}")
        return [_append(r["repo"], r["ticket"], **{**r["data"], **updates, "action": action}) for r in found]

release = functools.partial(_change, "release")

def release_for_thread(thread=None, *, owner=None, reason="thread_completed"):
    if not (isinstance(thread, str) and thread.strip()) and not (isinstance(owner, str) and owner.strip()):
        return []
    with _board(True, expire=True) as rows:
        found = [r for r in _unreleased(rows) if (owner and r["data"]["owner"] == owner)
                 or (thread and r["data"].get("thread") == thread and not r["data"]["owner"].lower().startswith("ticket:"))]
        return [_append(r["repo"], r["ticket"], **{**r["data"], "action": "release", "reason": reason}) for r in found]

def handover(claim_id, new_owner):
    return _change("handover", claim_id, owner=new_owner)

def renew(claim_id, expires_at, *, reacquire=False):
    if type(expires_at) not in (int, float) or not 0 < expires_at < float("inf"):
        raise Refused("renew needs a positive finite expiry")
    with _board(True, expire=True) as rows:
        held = _unreleased(rows)
        found = [r for r in held if r["data"]["claim_id"] == claim_id]
        if found:
            return _append(found[0]["repo"], found[0]["ticket"], **{**found[0]["data"], "expires_at": expires_at, "action": "handover"})
        if reacquire:
            prior = next((r for r in reversed(rows) if r["data"]["claim_id"] == claim_id), None)
            if prior and prior["data"]["action"] == "release" and prior["data"].get("reason") == "lease_expired":
                repo, ticket, data = prior["repo"], prior["ticket"], prior["data"]
                latest = next((r for r in reversed(rows) if (r["repo"], r["ticket"]) == (repo, ticket)), None)
                if latest and latest["data"]["claim_id"] == claim_id:
                    for row in (r for r in held if r["repo"] == repo and r["ticket"] != ticket):
                        for other in row["data"]["files"]:
                            if any(_overlap(path, other) for path in data["files"]):
                                raise NoLiveClaim(f"claim {claim_id} expired; {other} held by {row['data']['owner']} ({repo}#{row['ticket']})")
                    kept = {k: data[k] for k in ("files", "owner", "cost", "thread", "pr") if k in data}
                    return _append(repo, ticket, action="acquire", claim_id=uuid4().hex, expires_at=expires_at, **kept)
        raise NoLiveClaim(f"no live claim with ID {claim_id}")

def stuck(claim_id, reason, hint=_NO_HINT):
    if hint is _NO_HINT:
        return _change("stuck", claim_id, reason=reason)
    if not all(isinstance(value, str) and value.strip() for value in (reason, hint)):
        raise Refused("a stuck report needs a reason and hint")
    with _board(True, expire=True) as rows:
        for row in reversed(rows):
            data = row["data"]
            if data["claim_id"] != claim_id:
                continue
            if data["action"] == "release" and data.get("reason") != "lease_expired":
                break
            if data.get("reason") == reason and data.get("hint") == hint:
                return [row]
            report = {**data, "action": "stuck", "reason": reason, "hint": hint}
            return [_append(row["repo"], row["ticket"], **report)]
        raise Refused(f"no claim eligible for a stuck report with ID {claim_id}")

if __name__ == "__main__":
    commands = {"list": live, "audit": functools.partial(audit, include_expiry=True), "release": release}
    command, *args = sys.argv[1:] or [""]
    if command not in commands or len(args) != (command != "list"):
        sys.exit("usage: claims list | audit owner/repo#number | release claim-id")
    try:
        print(json.dumps(commands[command](*args)))
    except Refused as exc:
        sys.exit(f"claims: {exc}")
