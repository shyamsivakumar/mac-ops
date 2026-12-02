#!/usr/bin/env python3
import argparse, fcntl, json, os, re, time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from journal import emit, journal_dir, parse_request_id


class Refused(RuntimeError):
    pass

@contextmanager
def _board(write=False):
    try:
        path = Path(journal_dir())
        if write:
            path.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            yield []
            return
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield list(_rows(path))
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise Refused(f"cannot read claims journal: {exc}") from exc

def _rows(path):
    for entry in sorted(path.iterdir()):
        if entry.match("events-*.jsonl"):
            with entry.open(encoding="utf-8") as source:
                fcntl.flock(source, fcntl.LOCK_SH)
                for line in source:
                    row = json.loads(line)
                    if row.get("event") == "claim":
                        data = row["data"]
                        if (not all(isinstance(data[k], str) for k in ("claim_id", "owner", "action"))
                                or not isinstance(row["repo"], str) or type(row["ticket"]) is not int
                                or not isinstance(data["files"], list) or not all(isinstance(p, str) for p in data["files"])
                                or not 0 < data["expires_at"] < float("inf")):
                            raise ValueError("invalid claim row")
                        yield row

def _active(rows):
    latest = {row["data"]["claim_id"]: row for row in rows}
    now = time.time()
    return [row for row in latest.values()
            if row["data"]["action"] != "release" and row["data"]["expires_at"] > now]

def _overlapping_paths(wanted, held):
    return {path for path in held for other in wanted if path == other or (
        "." in (path, other) or path.startswith(other.rstrip("/") + "/") or other.startswith(path.rstrip("/") + "/"))}

def _check(repo, files, rows):
    for row in _active(rows):
        data = row["data"]
        if row["repo"] == repo.lower() and (hits := _overlapping_paths(files, data["files"])):
            raise Refused(f"{min(hits)} held by {data['owner']} ({row['repo']}#{row['ticket']})")

def _append(repo, number, **data):
    if not isinstance(data["owner"], str) or not data["owner"].strip():
        raise Refused("a claim needs an owner")
    data.pop("via_tick", None)
    row = emit("claim", "claims", repo=repo, ticket=number, data=data)
    if row is None:
        raise Refused("cannot write claims journal")
    return row

def _reserve_paths(files):
    if not isinstance(files, (list, tuple, set)) or any(
            not isinstance(path, str) or os.path.normpath(path) == "." or path.startswith("/")
            or ".." in path.split("/") or "\0" in path for path in files):
        raise Refused("files must be paths relative to the repository")
    paths = set()
    for path in files:
        prefix, *pattern = re.split(r"[*?]", path, maxsplit=1)
        paths.add(os.path.normpath(prefix.rpartition("/")[0] if pattern else path))
    return sorted(paths)

def claim(ticket, files, owner, lease_seconds, cost):
    ref = parse_request_id(f"ticket:{ticket}:a1")
    if ref["repo"] is None:
        raise Refused("expected ticket as owner/repo#number")
    if type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= 10**18:
        raise Refused("lease must be a positive finite number of seconds")
    paths = _reserve_paths(files)
    with _board(write=True) as rows:
        _check(ref["repo"], paths, rows)
        return _append(ref["repo"].lower(), ref["ticket"], action="acquire", claim_id=uuid4().hex, files=paths,
                       owner=owner, expires_at=time.time() + lease_seconds, cost=cost)

def _change(action, claim_id, **updates):
    with _board(write=True) as rows:
        for row in _active(rows):
            data = row["data"]
            if data["claim_id"] == claim_id:
                return _append(row["repo"], row["ticket"], **{**data, **updates, "action": action})
        raise Refused(f"no live claim with ID {claim_id}")

def release(claim_id):
    return _change("release", claim_id)

def handover(claim_id, new_owner):
    return _change("handover", claim_id, owner=new_owner)

def stuck(claim_id, reason):
    return _change("stuck", claim_id, reason=reason)

def live():
    return _active(audit())

def audit(ticket=None):
    with _board() as rows:
        return [row for row in rows if ticket is None or f"{row['repo']}#{row['ticket']}" == ticket.lower()]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="claims")
    parser.add_argument("command", choices=("list", "audit", "release"))
    parser.add_argument("target", nargs="?")
    args = parser.parse_args()
    if (args.command == "list") != (args.target is None):
        parser.error("list takes no argument, audit needs a ticket, and release needs a claim ID")
    try:
        command = {"list": live, "audit": audit, "release": release}[args.command]
        print(json.dumps(command() if args.target is None else command(args.target)))
    except Refused as exc:
        parser.exit(1, f"claims: {exc}\n")
