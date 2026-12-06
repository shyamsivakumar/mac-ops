#!/usr/bin/env python3
import fcntl, functools, json, os, sys, time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

_BIN_DIR = os.path.dirname(os.path.realpath(__file__))
if TYPE_CHECKING:
    import core_store
    from journal import emit, journal_dir, parse_request_id
elif __package__:
    from . import core_store
    from .journal import emit, journal_dir, parse_request_id
else:
    if _BIN_DIR not in sys.path:
        sys.path.insert(0, _BIN_DIR)
    import core_store
    from journal import emit, journal_dir, parse_request_id

class Refused(RuntimeError):
    pass

class NoLiveClaim(Refused):
    pass

_NO_HINT = object()
MERGED_EVENTS, TERMINAL_STATUSES, _OWNER_PR = core_store.MERGED_EVENTS, core_store.TERMINAL_STATUSES, core_store.CLAIM_OWNER_PR
_owner_pr, _stale_reason, _unreleased = core_store.claim_owner_pr, core_store.claim_stale_reason, core_store.unreleased_claims
matches, _entry, _overlap, _narrowed = core_store.claim_matches, core_store.claim_entry, core_store.claim_overlap, core_store.narrow_claim_entries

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
            if any(not core_store.valid_claim_row(r) for r in rows):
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

def live(rows=None):
    if rows is None:
        with _board(expire=True) as board:
            return _unreleased(board)
    now = time.time()
    return [r for r in _unreleased(rows) if r["data"]["expires_at"] > now]

def _append(repo, ticket, **data):
    if not isinstance(data["owner"], str) or not data["owner"].strip():
        raise Refused("a claim needs an owner")
    data.pop("via_tick", None)
    if (row := emit("claim", "claims", repo=repo, ticket=ticket, data=data)) is None:
        raise Refused("cannot write claims journal")
    return row

def scope_paths(files):
    try:
        return core_store.claim_scope_paths(files)
    except ValueError as exc:
        raise Refused(str(exc)) from None

def claim(ticket, files, owner, lease_seconds, cost, *, preview=False, thread=None, pr=None):
    ref = parse_request_id(f"ticket:{ticket.lower()}:a1")
    if ref["repo"] is None or type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= 10**18:
        raise Refused("claim needs a ticket reference and a positive finite lease")
    paths = scope_paths(files)
    repo = ref["repo"]
    with _board_rows(not preview, expire=not preview) as (rows, stale):
        history = [r for r in rows if r["repo"] == repo]
        held_rows = [r for r in live(history) if r["data"]["claim_id"] not in stale] if preview else _unreleased(history)
        if conflict := core_store.find_claim_conflict(held_rows, repo, ref["ticket"], paths):
            held, row = conflict
            raise Refused(f"{held} held by {row['data']['owner']} ({repo}#{row['ticket']})")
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
                    if conflict := core_store.find_claim_conflict(held, repo, ticket, data["files"]):
                        other, row = conflict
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
