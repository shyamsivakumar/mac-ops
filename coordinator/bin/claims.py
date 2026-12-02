#!/usr/bin/env python3
import fcntl, functools, json, math, os, re, sys, time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from journal import emit, journal_dir, parse_request_id

class Refused(RuntimeError):
    pass

_NO_HINT = object()
PROGRESS = frozenset(("attempt_started", "ticket_started", "fix_sent", "launched", "gate_verdict", "pr_new_head", "attempt_ended"))

@contextmanager
def _board(write=False, *, expire=False):
    try:
        root = Path(journal_dir())
        if write:
            root.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        except FileNotFoundError:
            if write:
                raise
            yield []
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if write or expire else fcntl.LOCK_SH)
            rows = []
            for path in sorted(p for p in root.iterdir() if p.match("events-*.jsonl")):
                with path.open(encoding="utf-8") as source:
                    fcntl.flock(source, fcntl.LOCK_SH)
                    rows.extend(row for line in source if (row := json.loads(line)).get("event") == "claim")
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
            if expire:
                now = time.time()
                for row in _unreleased(rows):
                    if not supervised(row) and row["data"]["expires_at"] <= now:
                        data = {**row["data"], "action": "release", "reason": "lease_expired"}
                        rows.append(_append(row["repo"], row["ticket"], **data))
            yield rows
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"cannot read claims journal: {exc}") from exc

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

def _attempt(row):
    attempt = row.get("attempt")
    return attempt if isinstance(attempt, str) else f"ticket:{row.get('repo')}#{row.get('ticket')}:a{attempt}"

def learned_claim_limit(rows, task_type=None):
    history = sorted((row for row in rows if isinstance(row, dict) and row.get("event") in PROGRESS), key=lambda row: row["ts"])
    types, gaps = {}, []
    for index, row in enumerate(history[:-1]):
        event, key = row["event"], _attempt(row)
        if event in {"ticket_started", "attempt_started"}:
            types[key] = row.get("data", {}).get("taskType") or types.get(key) or row.get("kind")
        elif event == "attempt_ended" and row.get("data", {}).get("status") != "superseded":
            if (gap := history[index + 1]["ts"] - row["ts"]) > 0:
                gaps.append((types.get(key) or row.get("kind") or parse_request_id(key)["kind"], gap))
    percentile = 95
    selected = [gap for kind, gap in gaps if kind == task_type]
    if len(selected) < 100 // (100 - percentile):
        selected = [gap for _, gap in gaps]
    return sorted(selected)[math.ceil(len(selected) * percentile / 100) - 1] if selected else None

def supervised(row):
    data = row["data"]
    ref = parse_request_id(data["owner"])
    legacy = row["repo"] == "shyamsivakumar/mac-ops" and data["owner"].startswith("ticket:")
    return data.get("supervised", legacy and (ref["repo"], ref["ticket"]) == (row["repo"], row["ticket"]))

def live(rows=None, *, expire=True):
    if rows is None:
        with _board(expire=expire) as board:
            return _unreleased(board) if expire else live(board)
    now = time.time()
    return [r for r in _unreleased(rows) if supervised(r) or r["data"]["expires_at"] > now]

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

def claim(ticket, files, owner, lease_seconds, cost, *, preview=False, supervised=None):
    ref = parse_request_id(f"ticket:{ticket.lower()}:a1")
    if supervised is False and lease_seconds is None:
        lease_seconds = 4 * 3600
    if ref["repo"] is None or type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= 10**18:
        raise Refused("claim needs a ticket reference and a positive finite lease")
    if not isinstance(files, (list, tuple, set)) or any(
        not isinstance(p, str) or p.startswith("/") or "\0" in p or ".." in p.split("/")
        or os.path.normpath(p) == "." for p in files):
        raise Refused("files must be paths relative to the repository")
    paths = _narrowed({os.path.normpath(re.sub(r"[^/]*[*?].*", "", _entry(path)[0], flags=re.DOTALL))
                       + (("::" + ",".join(sorted(_entry(path)[1]))) if _entry(path)[1] else "") for path in files})
    repo = ref["repo"]
    with _board(not preview, expire=not preview) as rows:
        history = [r for r in rows if r["repo"] == repo]
        held_rows = live(history) if preview else _unreleased(history)
        for row in (r for r in held_rows if r["ticket"] != ref["ticket"]):
            data = row["data"]
            for held in data["files"]:
                if any(_overlap(path, held) for path in paths):
                    raise Refused(f"{held} held by {data['owner']} ({repo}#{row['ticket']})")
        return history if preview else _append(repo, ref["ticket"], action="acquire", claim_id=uuid4().hex,
                                               files=sorted(paths), owner=owner, expires_at=time.time() + lease_seconds, cost=cost,
                                               **({} if supervised is None else {"supervised": supervised}))

def _change(action, claim_id=None, *, ticket=None, expire=True, **updates):
    with _board(True, expire=expire) as rows:
        found = [r for r in _unreleased(rows) if r["data"]["claim_id"] == claim_id or f"{r['repo']}#{r['ticket']}" == ticket]
        if not found and ticket is None:
            raise Refused(f"no live claim with ID {claim_id}")
        return [_append(r["repo"], r["ticket"], **{**r["data"], **updates, "action": action}) for r in found]

release = functools.partial(_change, "release")

def handover(claim_id, new_owner):
    return _change("handover", claim_id, owner=new_owner)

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
