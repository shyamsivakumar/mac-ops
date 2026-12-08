"""Pure file-claim conflicts, deadlock-free admission, and expiry from journal events (Harness v2 FR3)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
import posixpath
import re
from types import MappingProxyType
from typing import Any, NamedTuple

DEFAULT_LEASE: float = 720.0
MERGED_EVENTS: frozenset[str] = frozenset(("merged", "merged_outside_lane", "partial_merged"))
TERMINAL_STATUSES: frozenset[str] = frozenset(("completed", "interrupted", "failed", "cancelled", "rolled_back", "archived"))
_CLAIM_ACTIONS: frozenset[str] = frozenset(("acquire", "handover", "stuck", "release"))
_OWNER_PR: re.Pattern[str] = re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")
_GLOB_TAIL: re.Pattern[str] = re.compile(r"[^/]*[*?].*", flags=re.DOTALL)


class Claim(NamedTuple):
    claim_id: str; repo: str; ticket: int; owner: str; files: tuple[str, ...]; expires_at: float
    acquired_at: float = 0.0; thread: str | None = None; pr: int | None = None; stale_reason: str | None = None


class Request(NamedTuple):
    repo: str; ticket: int; files: tuple[str, ...]
    owner: str = ""; requested_at: float = 0.0; task_type: str | None = None


class Deferred(NamedTuple):
    request: Request; blockers: tuple[Claim | Request, ...]


class Admission(NamedTuple):
    admitted: tuple[Request, ...]; deferred: tuple[Deferred, ...]; yielded: tuple[Claim, ...] = ()


class State(NamedTuple):
    live: tuple[Claim, ...]; expired: tuple[Claim, ...]; limits: Mapping[str, float]
    unknown: tuple[dict[str, Any], ...]; now: float


def _pos_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _nonempty(v: Any) -> str | None: return v if isinstance(v, str) and v.strip() else None


def _finite(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)): return None
    try: f = float(v)
    except OverflowError: return None
    return f if math.isfinite(f) else None


def _require_state(state: Any) -> State:
    if not isinstance(state, State): raise ValueError("state must be a claims.State")
    return state


def matches(path: str, scope: str) -> bool: return scope == "." or path == scope or path.startswith(scope.rstrip("/") + "/")


def entry(raw: str) -> tuple[str, frozenset[str]]:
    path, _, names = raw.partition("::")
    return path, frozenset(n.strip() for n in names.split(",") if n.strip())


def overlap(a: str, b: str) -> bool:
    (pa, fa), (pb, fb) = entry(a), entry(b)
    return (matches(pa, pb) or matches(pb, pa)) and (not fa or not fb or bool(fa & fb))


def narrow_entries(entries: Iterable[str]) -> set[str]:
    parsed = [(e, *entry(e)) for e in set(entries)]
    narrow = {p for _, p, funcs in parsed if funcs}
    return {e for e, p, funcs in parsed if funcs or p not in narrow}


def scope_paths(files: Any, *, allow_root: bool = False) -> tuple[str, ...]:
    if not isinstance(files, (list, tuple, set, frozenset)): raise ValueError("files must be paths relative to the repository")
    out: set[str] = set()
    for path in files:
        if allow_root and path == ".": out.add("."); continue
        if not isinstance(path, str) or not path or path.startswith("/") or "\0" in path or ".." in path.split("/"):
            raise ValueError("files must be paths relative to the repository")
        base, funcs = entry(path)
        if posixpath.normpath(path) == "." or posixpath.normpath(base) == ".":
            raise ValueError("files must be paths relative to the repository")
        clean = posixpath.normpath(_GLOB_TAIL.sub("", base) if ("*" in base or "?" in base) else base)
        out.add(clean + (("::" + ",".join(sorted(funcs))) if funcs else ""))
    return tuple(sorted(narrow_entries(out)))


def owner_pr(owner: Any, repo: str) -> int | None:
    m = _OWNER_PR.match(owner) if isinstance(owner, str) else None
    return int(m[2]) if m and m[1].lower() == repo else None


def tie_key(req: Request) -> tuple[int, float, str]: return (req.ticket, req.requested_at, req.owner)
def precedes(a: Request, b: Request) -> bool: return tie_key(a) < tie_key(b)


def lease_seconds(state: State, task_type: str | None = None, *, default: float = DEFAULT_LEASE) -> float:
    lim = _require_state(state).limits
    return lim[task_type] if task_type and task_type in lim else lim.get("", default)


def _coerce_request(raw: Request | Mapping[str, Any]) -> Request:
    if isinstance(raw, Request): vals: tuple[Any, ...] = raw
    elif isinstance(raw, Mapping): vals = (raw.get("repo"), raw.get("ticket"), raw.get("files"), raw.get("owner", ""), raw.get("requested_at", 0.0), raw.get("task_type"))
    else: raise ValueError("request must be a Request or Mapping")
    repo, ticket, files, owner, req_at, task_type = vals
    repo_s, ticket_i, req_f = _nonempty(repo), _pos_int(ticket), _finite(req_at)
    if repo_s is None or ticket_i is None or req_f is None or not isinstance(owner, str) or (task_type is not None and not isinstance(task_type, str)):
        raise ValueError("invalid request")
    return Request(repo_s.lower(), ticket_i, scope_paths(files), owner, req_f, task_type)


def _parse_claim(raw: Mapping[str, Any], d: Mapping[str, Any]) -> tuple[str, int, str, str, str, tuple[str, ...], float] | None:
    repo, ticket, cid, action, owner, expires = _nonempty(raw.get("repo")), _pos_int(raw.get("ticket")), _nonempty(d.get("claim_id")), d.get("action"), _nonempty(d.get("owner")), _finite(d.get("expires_at"))
    if (repo is None or ticket is None or cid is None or not isinstance(action, str) or action not in _CLAIM_ACTIONS
            or owner is None or expires is None or expires <= 0 or not isinstance(d.get("files"), list)
            or ("hint" in d and (not isinstance(d["hint"], str) or not isinstance(d.get("reason"), str)))):
        return None
    try: return repo.lower(), ticket, cid, action, owner, scope_paths(d["files"], allow_root=True), expires
    except ValueError: return None


def reduce(events: Iterable[Any], *, now: float | None = None) -> State:
    now_f = _finite(now) if now is not None else None
    if now is not None and now_f is None: raise ValueError("now must be a finite number")
    by_id: dict[str, tuple[str, int, bool, str, tuple[str, ...], float, Mapping[str, Any], int, float, int, Any]] = {}
    current_ids: dict[tuple[str, int], str] = {}; released_ids: set[str] = set()
    merged_seq: dict[tuple[str, int], int] = {}; ended_threads: dict[str, int] = {}
    limits: dict[str, float] = {}; unknown: list[dict[str, Any]] = []; latest_ts: float | None = None
    def bad(seq: int, ev: str | None, reason: str) -> None: unknown.append({"index": seq, "event": ev, "reason": reason})

    for seq, raw in enumerate(events):
        if not isinstance(raw, Mapping): bad(seq, None, "not_a_mapping"); continue
        if (ev := _nonempty(raw.get("event"))) is None: bad(seq, None, "missing_event"); continue
        if (data := raw.get("data")) is not None and not isinstance(data, Mapping): bad(seq, ev, "bad_data"); continue
        d: Mapping[str, Any] = data or {}
        if (ts_val := _finite(raw.get("ts"))) is not None and (latest_ts is None or ts_val > latest_ts): latest_ts = ts_val
        if ev == "claim":
            if (parsed := _parse_claim(raw, d)) is None: bad(seq, ev, "bad_claim_row"); continue
            repo_l, ticket, cid, action, owner, paths, expires = parsed
            if action == "acquire":
                current_ids[(repo_l, ticket)] = cid; released_ids.discard(cid)
                by_id[cid] = (repo_l, ticket, False, owner, paths, expires, d, seq, ts_val or 0.0, seq, d.get("thread"))
            elif action == "handover":
                prev = by_id.get(cid)
                if current_ids.get((repo_l, ticket)) != cid or cid in released_ids or prev is None or prev[2]:
                    bad(seq, ev, "orphan_handover"); continue
                th_s, th_v = (seq, d.get("thread")) if d.get("thread") != prev[10] else (prev[9], prev[10])
                by_id[cid] = (repo_l, ticket, False, owner, paths, expires, d, prev[7], prev[8], th_s, th_v)
            else:
                prev = by_id.get(cid)
                a_seq, a_ts, th_s, th_v = prev[7:] if prev is not None else (-1, 0.0, -1, None)
                by_id[cid] = (repo_l, ticket, action == "release" or "hint" in d, owner, paths, expires, d, a_seq, a_ts, th_s, th_v)
        elif ev == "claim_released":
            if (cid_rel := _nonempty(d.get("claim_id"))) is None or (d.get("reason") is not None and not isinstance(d.get("reason"), str)):
                bad(seq, ev, "bad_claim_released")
            else: released_ids.add(cid_rel)
        elif ev == "claim_lease_learned":
            raw_lim = d.get("limits")
            if not isinstance(raw_lim, Mapping) or any(not isinstance(k, str) or (vf := _finite(v)) is None or vf <= 0 for k, v in raw_lim.items()):
                bad(seq, ev, "bad_claim_lease_learned")
            else: limits = {k: float(v) for k, v in raw_lim.items()}
        elif "claim" in ev.lower(): bad(seq, ev, "unknown_claim_event")
        elif ev in MERGED_EVENTS:
            repo_m = _nonempty(raw.get("repo"))
            vals = [v for f in (("pr",) if ev == "partial_merged" else ("pr", "ticket")) if (v := _pos_int(raw.get(f))) is not None]
            if repo_m is None or not vals: bad(seq, ev, "bad_merged_row")
            else:
                for v in vals: merged_seq[(repo_m.lower(), v)] = seq
        elif ev in ("thread_ended", "attempt_ended"):
            thr, st_v = raw.get("thread"), d.get("status") if d.get("status") is not None else d.get("outcome")
            if st_v is not None and not isinstance(st_v, str): bad(seq, ev, "bad_terminal_status")
            elif ev == "thread_ended" and _nonempty(thr) is None: bad(seq, ev, "bad_thread_ended")
            elif ev == "attempt_ended" and thr is not None and not isinstance(thr, str): bad(seq, ev, "bad_attempt_ended")
            elif isinstance(thr, str) and thr.strip() and st_v in TERMINAL_STATUSES: ended_threads[thr] = seq

    eff_now = now_f if now_f is not None else (latest_ts if latest_ts is not None else 0.0)
    live_list: list[Claim] = []; expired_list: list[Claim] = []
    for cid in current_ids.values():
        if cid in released_ids: continue
        repo_l, ticket, closed, owner, paths, expires, d, acq, a_ts, th_s, _ = by_id[cid]
        if closed: continue
        pr_val, thread_val = _pos_int(d.get("pr")) or owner_pr(owner, repo_l), _nonempty(d.get("thread"))
        reason = (
            "pr_merged" if merged_seq.get((repo_l, ticket), -1) > acq or (pr_val is not None and merged_seq.get((repo_l, pr_val), -1) > acq)
            else "thread_completed" if thread_val and not owner.lower().startswith("ticket:") and ended_threads.get(thread_val, -1) > th_s
            else "lease_expired" if expires <= eff_now else None
        )
        (live_list if reason is None else expired_list).append(Claim(cid, repo_l, ticket, owner, paths, expires, a_ts, thread_val, pr_val, reason))
    return State(tuple(live_list), tuple(expired_list), MappingProxyType(limits), tuple(unknown), eff_now)


def expire(state: State, now: float) -> State:
    st, now_f = _require_state(state), _finite(now)
    if now_f is None: raise ValueError("now must be a finite number")
    still = tuple(c for c in st.live if c.expires_at > now_f)
    dead = tuple(c._replace(stale_reason="lease_expired") for c in st.live if c.expires_at <= now_f)
    return State(still, st.expired + dead, st.limits, st.unknown, now_f)


def release_events(state: State) -> tuple[dict[str, Any], ...]:
    return tuple(
        {"event": "claim_released", "repo": c.repo, "ticket": c.ticket,
         "data": {"claim_id": c.claim_id, "owner": c.owner, "files": list(c.files), "reason": c.stale_reason or "lease_expired"}}
        for c in _require_state(state).expired
    )


def _files_overlap(a: tuple[str, ...], b: tuple[str, ...]) -> bool: return any(overlap(x, y) for x in a for y in b)
def _conflicts_on(live: Iterable[Claim], req: Request) -> tuple[Claim, ...]: return tuple(c for c in live if c.repo == req.repo and c.ticket != req.ticket and _files_overlap(req.files, c.files))


def conflicts(state: State, request: Request | Mapping[str, Any], *, now: float | None = None) -> tuple[Claim, ...]:
    return _conflicts_on((expire(state, now) if now is not None else _require_state(state)).live, _coerce_request(request))


def admit(state: State, requests: Iterable[Request | Mapping[str, Any]], *, now: float | None = None) -> Admission:
    eff = expire(state, now) if now is not None else _require_state(state)
    ordered = sorted((_coerce_request(r) for r in requests), key=lambda r: (r.repo, tie_key(r)))
    live_now: list[Claim] = list(eff.live); yielded: list[Claim] = []
    # Yield partial pending reservations (no running thread) held by blocked lower-priority requests to break deadlocks
    while (drop := next((
        c for idx_l, r_lose in enumerate(ordered) if _conflicts_on(live_now, r_lose)
        for c in live_now
        if c.repo == r_lose.repo and c.ticket == r_lose.ticket and c.thread is None
        and any(r_win.repo == r_lose.repo and precedes(r_win, r_lose) and _files_overlap(r_win.files, c.files) for r_win in ordered[:idx_l])
    ), None)) is not None:
        live_now.remove(drop); yielded.append(drop)
    admitted: list[Request] = []; deferred: list[Deferred] = []
    for req in ordered:
        live_hits: tuple[Claim | Request, ...] = _conflicts_on(live_now, req)
        seen = {(c.repo, c.ticket) for c in live_hits}
        blockers = live_hits + tuple(
            o for o in admitted
            if o.repo == req.repo and (o.repo, o.ticket) not in seen and (o.ticket == req.ticket or _files_overlap(req.files, o.files))
        )
        if blockers: deferred.append(Deferred(req, blockers))
        else: admitted.append(req)
    return Admission(tuple(admitted), tuple(deferred), tuple(yielded))
