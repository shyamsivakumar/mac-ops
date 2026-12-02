#!/usr/bin/env python3
import fcntl, functools, json, os, re, sys, time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from journal import emit, journal_dir, parse_request_id

class Refused(RuntimeError):
    pass

@contextmanager
def _board(write=False):
    try:
        root = Path(journal_dir())
        if write:
            root.mkdir(parents=True, exist_ok=True)
        if not write and not root.exists():
            yield []
            return
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            rows = []
            for path in sorted(p for p in root.iterdir() if p.match("events-*.jsonl")):
                with path.open(encoding="utf-8") as source:
                    fcntl.flock(source, fcntl.LOCK_SH)
                    rows.extend(row for line in source if (row := json.loads(line)).get("event") == "claim")
            if any(not isinstance(r["data"]["files"], list) or not 0 < r["data"]["expires_at"] < float("inf") for r in rows):
                raise Refused("cannot read claims journal: invalid claim row")
            yield rows
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"cannot read claims journal: {exc}") from exc

def audit(ticket=None):
    with _board() as rows:
        return [r for r in rows if ticket is None or f"{r['repo']}#{r['ticket']}" == ticket.lower()]

def live(rows=None):
    latest = {(r["repo"], r["ticket"]): r for r in (audit() if rows is None else rows)}
    now = time.time()
    return [r for r in latest.values() if r["data"]["action"] != "release" and r["data"]["expires_at"] > now]

def matches(path, scope):
    return scope == "." or path == scope or path.startswith(scope.rstrip("/") + "/")

def _append(repo, ticket, **data):
    if not isinstance(data["owner"], str) or not data["owner"].strip():
        raise Refused("a claim needs an owner")
    data.pop("via_tick", None)
    if (row := emit("claim", "claims", repo=repo, ticket=ticket, data=data)) is None:
        raise Refused("cannot write claims journal")
    return row

def claim(ticket, files, owner, lease_seconds, cost, *, preview=False):
    ref = parse_request_id(f"ticket:{ticket.lower()}:a1")
    if ref["repo"] is None or type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= 10**18:
        raise Refused("claim needs a ticket reference and a positive finite lease")
    if not isinstance(files, (list, tuple, set)) or any(
        not isinstance(p, str) or p.startswith("/") or "\0" in p or ".." in p.split("/")
        or os.path.normpath(p) == "." for p in files):
        raise Refused("files must be paths relative to the repository")
    paths = {os.path.normpath(re.sub(r"[^/]*[*?].*", "", path, flags=re.DOTALL)) for path in files}
    repo = ref["repo"]
    with _board(not preview) as rows:
        history = [r for r in rows if r["repo"] == repo]
        for row in (r for r in live(history) if r["ticket"] != ref["ticket"]):
            data = row["data"]
            for held in data["files"]:
                if any(matches(path, held) or matches(held, path) for path in paths):
                    raise Refused(f"{held} held by {data['owner']} ({repo}#{row['ticket']})")
        return history if preview else _append(repo, ref["ticket"], action="acquire", claim_id=uuid4().hex,
                                               files=sorted(paths), owner=owner, expires_at=time.time() + lease_seconds, cost=cost)

def _change(action, claim_id=None, *, ticket=None, **updates):
    with _board(True) as rows:
        found = [r for r in live(rows) if r["data"]["claim_id"] == claim_id or f"{r['repo']}#{r['ticket']}" == ticket]
        if not found and ticket is None:
            raise Refused(f"no live claim with ID {claim_id}")
        return [_append(r["repo"], r["ticket"], **{**r["data"], **updates, "action": action}) for r in found]

release = functools.partial(_change, "release")

def handover(claim_id, new_owner):
    return _change("handover", claim_id, owner=new_owner)

def stuck(claim_id, reason):
    return _change("stuck", claim_id, reason=reason)

if __name__ == "__main__":
    commands = {"list": live, "audit": audit, "release": release}
    command, *args = sys.argv[1:] or [""]
    if command not in commands or len(args) != (command != "list"):
        sys.exit("usage: claims list | audit owner/repo#number | release claim-id")
    try:
        print(json.dumps(commands[command](*args)))
    except Refused as exc:
        sys.exit(f"claims: {exc}")
