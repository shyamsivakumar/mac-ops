"""Pure dead/looping run detection and claim release from journal state (Harness v2 FR7)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
import re
from types import MappingProxyType
from typing import Any

MODEL_SILENCE_SECONDS, TOOL_SILENCE_SECONDS, BACKSTOP_SECONDS, WARN_SECONDS = 600.0, 3000.0, 8100.0, 600.0
DEFAULT_NO_PR_GRACE, MIN_NO_PR_GRACE, MAX_NO_PR_GRACE, SUPERSEDED_GRACE_SECONDS = 300.0, 60.0, 900.0, 300.0
STALL_CAP, LOOP_FAILURE_CAP, DAILY_RELAUNCH_CAP, EARLY_END_LOOP_CAP = 3, 3, 2, 2

_TICKET_ATT_RE = re.compile(r"^ticket:([^#:\s]+)#(\d+):a(\d+)$")
_HEADED_ATT_RE = re.compile(r"^(gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::.*)?$")
_RETRY_SUFFIX_RE = re.compile(r"(?::(?:[a-z0-9._-]+:)?retry\d*)+$", re.I)
_COORDQ_ITEM_RE = re.compile(r"\(coordq #(\d+)\)\s*$")
_EXEMPT_TITLE_RE = re.compile(r"ascend|herdr|coordinator|staging test and promote", re.I)

_CLAIM_ACTIONS = frozenset("acquire handover stuck release".split())
_MERGED_EVENTS = frozenset("merged merged_outside_lane partial_merged".split())
_CLOSED_EVENTS = frozenset("ticket_closed issue_already_closed ticket_abandoned".split())
_TERMINAL_OUTCOMES = frozenset("completed finished interrupted failed stopped cancelled rolled_back archived cut".split())
_FAILED_OUTCOMES = frozenset("failed interrupted stopped cut".split())
_RUN_EVENTS = frozenset("enqueued attempt_started launched attempt_ended job_ended thread_ended thread_archived dropped launch_failed run_reaped".split())
_PR_HEAD_EVENTS = frozenset(
    "pr_opened pr_updated gate_queued gate_verdict gate review prereview_queued prereview_findings "
    "scope_checked proof_run fix_sent fix merged merged_outside_lane partial_merged pr_closed".split()
)
KNOWN_EVENTS: frozenset[str] = frozenset((
    "after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned "
    "attempt_ended attempt_started auto_release_blocked auto_release_config_error auto_release_preflight_failed "
    "auto_release_reconciled auto_release_reported auto_release_rollback_started auto_release_skipped "
    "auto_release_started auto_release_verified auto_revert background_wake_resend backstop_catch "
    "board_cli board_refused canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned close_failed "
    "conflict_sent dead_run_reported decision decision_answered decision_cleared decision_expired "
    "decision_queue_cleared decision_queue_fallback decision_queue_fallback_failed decision_queued decision_shown "
    "dispatch_overrun dropped enqueued experiment_needs_click experiment_promoted experiment_promotion_refused "
    "experiment_undone fix_idle fix_resent fix_sent fix_skipped_owned floor_topup gap gate_cap_waived gate_finding "
    "gate_finding_label gate_queued gate_score_dropped gate_skipped gate_verdict inbox_run_failed inbox_would_wake "
    "incident_filed incident_invalid incident_open_failed incident_oversize incident_poll_failed "
    "incident_reconcile_failed incident_reconciled incident_start_failed incident_started incident_state_unreadable "
    "install_verified issue_already_closed job_ended launch_failed launched learner_tick main_refresh_fetch_timeout "
    "merge_health_needs_review merge_health_probe merge_health_unreadable merge_held merge_intent merged "
    "merged_outside_lane older_heads partial_merged placement prereview_findings prereview_queued prereview_skipped "
    "proof_fetch_failed proof_rescoped proof_run provider_blocked provider_exhausted provider_probe_failed "
    "provider_rate_limited provider_unblocked queue_fallback recut refused resend reviewer_token_missing round_cap "
    "round_cap_extended route_observed rule_proposed run_early_end scope_checked scope_read_failed scope_to_builder "
    "slots stack_base_unreadable stack_prepared start_deferred thread_archived thread_ended ticket_abandoned "
    "ticket_closed ticket_opened ticket_started verdict_block_missing verify_fix_result wait_cycle_broken "
    "wait_source_unreadable worker_timeout claim_released gate review fix merge_hold pr_opened pr_updated pr_closed "
    "ticket_stage run_reaped decision_raised limit_learned start_refused"
).split())


@dataclass(frozen=True)
class DeadRun:
    run_id: str; category: str; reason: str; action: str
    repo: str | None = None; ticket: int | None = None; pr: int | None = None; head: str | None = None
    thread: str | None = None; attempt: Any = None; kind: str | None = None
    age_seconds: float | None = None; silence_seconds: float | None = None
    claim_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClaimToFree:
    claim_id: str; repo: str; ticket: int; owner: str; reason: str
    thread: str | None = None; pr: int | None = None; run_id: str | None = None


@dataclass(frozen=True)
class ReapPlan:
    runs: tuple[DeadRun, ...]; claims: tuple[ClaimToFree, ...]; events: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]; warnings: tuple[dict[str, Any], ...] = ()

    @property
    def unknown_count(self) -> int: return len(self.unknown)
    @property
    def run_ids(self) -> tuple[str, ...]: return tuple(r.run_id for r in self.runs)
    @property
    def claim_ids(self) -> tuple[str, ...]: return tuple(c.claim_id for c in self.claims)


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)): return None
    f = float(val)
    return f if math.isfinite(f) else None

def _pos_int(val: Any, *, allow_digits: bool = False) -> tuple[int | None, bool]:
    if val is None: return None, True
    if isinstance(val, bool): return None, False
    if isinstance(val, int): return (val, True) if val > 0 else (None, False)
    if allow_digits and isinstance(val, str) and val.isascii() and val.isdigit():
        num = int(val)
        return (num, True) if num > 0 else (None, False)
    return None, False

def _opt_str(val: Any) -> tuple[str | None, bool]:
    return (None, True) if val is None else ((val, True) if isinstance(val, str) else (None, False))

def _nonempty(val: Any) -> str | None: return val if isinstance(val, str) and val.strip() else None
def _attr(obj: Any, name: str, default: Any = None) -> Any: return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)

def _parse_attempt_meta(att: Any) -> dict[str, Any]:
    if not isinstance(att, str) or not att: return {}
    if m := _TICKET_ATT_RE.match(att):
        return {"kind": "build", "repo": m.group(1), "ticket": int(m.group(2)), "attempt_num": int(m.group(3))}
    if m := _HEADED_ATT_RE.match(att):
        k = {"prereview-fix": "fix", "prereview": "review", "vote": "gate"}.get(m.group(1), m.group(1))
        return {"kind": k, "repo": m.group(2), "pr": int(m.group(3)), "head": m.group(4)}
    return {}

def _claim_owner_pr(owner: str, repo_l: str) -> int | None:
    m = _HEADED_ATT_RE.match(owner.partition(" (coordq #")[0])
    return int(m.group(3)) if m and m.group(2).lower() == repo_l else None

def _owner_coordq_item(owner: str) -> int | None:
    m = _COORDQ_ITEM_RE.search(owner)
    return int(m.group(1)) if m else None

def _valid_claim(repo: str | None, ticket: int | None, data: Mapping[str, Any]) -> bool:
    exp, files, act = _finite(data.get("expires_at")), data.get("files"), data.get("action")
    return (
        bool(repo) and ticket is not None and isinstance(data.get("claim_id"), str) and bool(data["claim_id"])
        and isinstance(act, str) and act in _CLAIM_ACTIONS and isinstance(data.get("owner"), str)
        and isinstance(files, list) and all(isinstance(p, str) for p in files) and exp is not None and exp > 0
        and ("hint" not in data or (isinstance(data["hint"], str) and isinstance(data.get("reason"), str)))
    )

def _exempt_run(title: str | None, obs: Mapping[str, Any], repo: str | None, excluded: frozenset[str]) -> bool:
    branch = obs.get("branch")
    return bool(
        (repo and repo.lower() in excluded) or (title and _EXEMPT_TITLE_RE.search(title))
        or (isinstance(branch, str) and branch.startswith("herdr/"))
        or obs.get("pinned") or obs.get("blockedOnThreadWait") or obs.get("pendingBackgroundTasks") or obs.get("waiting_heavy")
    )

def cut_decision(
    age: float, silence: float | None, tool_in_progress: bool = False,
    *, kind: str | None = None, limits: Mapping[str, float] | None = None,
) -> tuple[bool, str, float, float]:
    """Pure turn-cap cut rule preserved from turn_cap.py."""
    if silence is None:
        cap = float(limits["wall_cap_seconds"]) if limits and _finite(limits.get("wall_cap_seconds")) else BACKSTOP_SECONDS
        return age > cap, "backstop_timeout", cap, age
    if limits and kind and _finite(limits.get(kind)):
        lim = float(limits[kind])
        return silence > lim, f"learned_{kind}", lim, silence
    key, default_lim, rsn = ("tool_silence_seconds", TOOL_SILENCE_SECONDS, "tool_silence") if tool_in_progress else ("model_silence_seconds", MODEL_SILENCE_SECONDS, "model_silence")
    lim = float(limits[key]) if limits and _finite(limits.get(key)) else default_lim
    return silence > lim, rsn, lim, silence

def _coerce_event(raw: Any, idx: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    def err(reason: str, ev_name: Any = None) -> tuple[None, dict[str, Any]]:
        return None, {"index": idx, "event": ev_name, "reason": reason}
    if not isinstance(raw, Mapping): return err("not_a_mapping")
    if (ev := _nonempty(raw.get("event"))) is None: return err("missing_event")
    if (ts := _finite(raw.get("ts"))) is None: return err("bad_ts", ev)
    if ev not in KNOWN_EVENTS: return err("unknown_event", ev)
    raw_data = raw.get("data")
    if raw_data is not None and not isinstance(raw_data, Mapping): return err("bad_data", ev)
    data: Mapping[str, Any] = raw_data or MappingProxyType({})
    pr, pr_ok = _pos_int(raw.get("pr"))
    ticket, tk_ok = _pos_int(raw.get("ticket"), allow_digits=True)
    if not pr_ok or not tk_ok: return err("bad_target_id", ev)
    strs: dict[str, str | None] = {}
    for fld in ("actor", "repo", "head", "thread", "kind", "model"):
        val, ok = _opt_str(raw.get(fld))
        if not ok: return err("bad_field_type", ev)
        strs[fld] = val
    item, attempt = raw.get("item"), raw.get("attempt")
    if isinstance(item, bool) or (item is not None and not isinstance(item, (int, str))): return err("bad_identity", ev)
    if isinstance(attempt, bool) or (attempt is not None and not isinstance(attempt, (int, str))): return err("bad_identity", ev)
    if ev in ("attempt_ended", "job_ended", "thread_ended") and any(data.get(sf) is not None and not isinstance(data.get(sf), str) for sf in ("status", "outcome")):
        return err("bad_status", ev)
    if ev == "claim" and not _valid_claim(strs["repo"], ticket, data): return err("bad_claim_payload", ev)
    if ev == "run_reaped" and not (_nonempty(data.get("run_id")) or _nonempty(attempt) or _nonempty(strs["thread"])):
        return err("bad_reap_payload", ev)
    return {"ts": ts, "event": ev, "actor": strs["actor"], "repo": strs["repo"], "ticket": ticket, "pr": pr,
            "head": strs["head"], "thread": strs["thread"], "item": item, "attempt": attempt,
            "kind": strs["kind"], "model": strs["model"], "data": data}, None

def _run_alias_keys(ev: Mapping[str, Any]) -> list[tuple[str, Any]]:
    keys: list[tuple[str, Any]] = []
    att, repo, ticket, thread, item = ev["attempt"], ev["repo"], ev["ticket"], ev["thread"], ev["item"]
    if isinstance(att, str) and att:
        keys.append(("a", att))
        if m := _TICKET_ATT_RE.match(att): keys.append(("rt", (m.group(1).lower(), int(m.group(2)), int(m.group(3)))))
    elif isinstance(att, int) and repo and ticket is not None:
        keys.extend((("a", f"ticket:{repo}#{ticket}:a{att}"), ("rt", (repo.lower(), ticket, att))))
    if thread: keys.append(("t", thread))
    if item not in (None, ""): keys.append(("i", item))
    return keys

def _work_target_key(ev: Mapping[str, Any], rec: Mapping[str, Any] | None = None) -> tuple[str, Any] | None:
    src = rec or ev
    meta = _parse_attempt_meta(ev.get("attempt") or src.get("attempt"))
    kind, repo = ev.get("kind") or src.get("kind") or meta.get("kind"), ev.get("repo") or src.get("repo") or meta.get("repo")
    pr = ev.get("pr") if ev.get("pr") is not None else (src.get("pr") or meta.get("pr"))
    head = ev.get("head") or src.get("head") or meta.get("head")
    ticket = ev.get("ticket") if ev.get("ticket") is not None else (src.get("ticket") or meta.get("ticket"))
    if repo and pr is not None and head: return ("pr", (kind or "run", repo.lower(), pr, head))
    if repo and ticket is not None: return ("ticket", (repo.lower(), ticket))
    att = ev.get("attempt") or src.get("attempt")
    if isinstance(att, str) and att: return ("att", _RETRY_SUFFIX_RE.sub("", att))
    req = (ev.get("data") or {}).get("request")
    return ("att", _RETRY_SUFFIX_RE.sub("", req)) if isinstance(req, str) and req else None

def _make_dead(rrec: Mapping[str, Any], category: str, reason: str, action: str, *,
               age: float | None = None, silence: float | None = None, claim_ids: tuple[str, ...] = ()) -> DeadRun:
    return DeadRun(
        run_id=str(rrec["run_id"]), category=category, reason=reason, action=action,
        repo=rrec.get("repo"), ticket=rrec.get("ticket"), pr=rrec.get("pr"), head=rrec.get("head"),
        thread=rrec.get("thread"), attempt=rrec.get("attempt"), kind=rrec.get("kind"),
        age_seconds=None if age is None else round(age, 3),
        silence_seconds=None if silence is None else round(silence, 3), claim_ids=claim_ids,
    )

def _build_events(runs: Iterable[DeadRun], claims: Iterable[ClaimToFree], now: float) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    for dr in runs:
        data: dict[str, Any] = {"run_id": dr.run_id, "category": dr.category, "reason": dr.reason, "action": dr.action, "claim_ids": list(dr.claim_ids)}
        if dr.age_seconds is not None: data["age_seconds"] = round(dr.age_seconds, 3)
        if dr.silence_seconds is not None: data["silence_seconds"] = round(dr.silence_seconds, 3)
        out.append({"v": 1, "ts": now, "event": "run_reaped", "actor": "reap", "repo": dr.repo, "ticket": dr.ticket,
                    "pr": dr.pr, "head": dr.head, "thread": dr.thread, "item": None, "attempt": dr.attempt,
                    "kind": dr.kind, "model": None, "arm": None, "data": data})
    for cl in claims:
        cdata: dict[str, Any] = {"claim_id": cl.claim_id, "owner": cl.owner, "reason": cl.reason}
        if cl.run_id is not None: cdata["run_id"] = cl.run_id
        out.append({"v": 1, "ts": now, "event": "claim_released", "actor": "reap", "repo": cl.repo, "ticket": cl.ticket,
                    "pr": cl.pr, "head": None, "thread": cl.thread, "item": None, "attempt": None,
                    "kind": None, "model": None, "arm": None, "data": cdata})
    return tuple(out)

def _eval_running(rrec: Mapping[str, Any], now: float, obs: Mapping[str, Any], limits: Mapping[str, float],
                  cids: tuple[str, ...], warnings: list[dict[str, Any]]) -> tuple[DeadRun | None, float]:
    age = max(0.0, now - float(rrec["started_ts"]) - max(0.0, _finite(obs.get("paused_seconds")) or 0.0))
    if age > WARN_SECONDS: warnings.append({"run_id": str(rrec["run_id"]), "reason": "mis_sized", "age_seconds": round(age, 1)})
    last_act = _finite(obs.get("last_activity_ts"))
    silence = None if last_act is None else max(0.0, now - last_act - max(0.0, _finite(obs.get("item_paused_seconds")) or 0.0))
    should_cut, cut_reason, _, _ = cut_decision(age, silence, bool(obs.get("tool_in_progress")), kind=_nonempty(obs.get("command_kind")), limits=limits)
    return (_make_dead(rrec, "no_progress", cut_reason, "release", age=age, silence=silence, claim_ids=cids) if should_cut else None), age

def _dead_from_views(
    state: Any, now: float, *, limits: Mapping[str, float], activity: Mapping[str, Mapping[str, Any]],
    stall_ticks: Mapping[str, int], excluded: frozenset[str], harness_only: frozenset[str], no_pr_grace: float | None,
) -> ReapPlan:
    runs_map, claims_map = _attr(state, "runs") or {}, _attr(state, "claims") or {}
    stale_map, tickets_map = _attr(state, "stale_claims") or {}, _attr(state, "tickets") or {}
    open_prs, merged_prs, closed_prs = _attr(state, "open_prs") or {}, _attr(state, "merged_prs") or {}, _attr(state, "closed_prs") or {}
    unk = tuple(_attr(state, "unknown") or ())
    if not isinstance(runs_map, Mapping) or not isinstance(claims_map, Mapping):
        raise ValueError("state views must expose mapping runs and claims")
    open_tk_prs = {(str(k[0]).lower(), tk) for k, pv in open_prs.items()
                   if isinstance(k, tuple) and len(k) == 2 and isinstance((tk := _attr(pv, "ticket")), int) and not isinstance(tk, bool)}
    dead_runs: list[DeadRun] = []; warnings: list[dict[str, Any]] = []
    reaped_ids: set[str] = set(); reaped_threads: set[str] = set(); reaped_tickets: set[tuple[str, int]] = set()
    for rid, rv in runs_map.items():
        rrec = {
            "run_id": str(_attr(rv, "run_id") or rid), "status": str(_attr(rv, "status") or ""),
            "repo": _attr(rv, "repo"), "ticket": _attr(rv, "ticket"), "pr": _attr(rv, "pr"),
            "head": _attr(rv, "head"), "thread": _attr(rv, "thread"), "kind": _attr(rv, "kind"),
            "attempt": _attr(rv, "attempt"), "started_ts": _finite(_attr(rv, "started_ts")) or _finite(_attr(rv, "last_ts")),
            "ended_ts": _finite(_attr(rv, "ended_ts")), "outcome": str(_attr(rv, "outcome") or ""),
        }
        run_id, status, repo, ticket, pr, head, thread, kind = (
            rrec["run_id"], rrec["status"], rrec["repo"], rrec["ticket"], rrec["pr"], rrec["head"], rrec["thread"], rrec["kind"],
        )
        obs = activity.get(run_id) or (activity.get(thread) if thread else None) or {}
        if status == "reaped" or _exempt_run(_nonempty(obs.get("title")), obs, repo, excluded): continue
        dr: DeadRun | None = None
        if status in ("running", "queued") and rrec["started_ts"] is not None:
            age = max(0.0, now - float(rrec["started_ts"]) - max(0.0, _finite(obs.get("paused_seconds")) or 0.0))
            if status == "running":
                dr, age = _eval_running(rrec, now, obs, limits, (), warnings)
            if dr is None and repo and pr is not None and head:
                pv = open_prs.get((repo, pr))
                cur_h = _attr(pv, "head") if pv is not None else None
                if (repo, pr) in merged_prs or (repo, pr) in closed_prs or (cur_h and cur_h != head):
                    grace = 0.0 if kind in ("gate", "review") or status == "queued" else SUPERSEDED_GRACE_SECONDS
                    moved_at = _finite(_attr(pv or merged_prs.get((repo, pr)) or closed_prs.get((repo, pr)), "last_ts")) or rrec["started_ts"]
                    if now - moved_at >= grace:
                        rsn = "pr_merged" if (repo, pr) in merged_prs else ("pr_closed" if (repo, pr) in closed_prs else "head_moved")
                        dr = _make_dead(rrec, "superseded", rsn, "settle", age=age)
        elif status == "ended" and kind == "build" and repo and ticket is not None:
            if str(_attr(tickets_map.get((repo, ticket)), "stage") or "started") not in ("closed", "abandoned") and (repo.lower(), ticket) not in open_tk_prs:
                grace = no_pr_grace if no_pr_grace is not None else DEFAULT_NO_PR_GRACE
                if rrec["outcome"] in _FAILED_OUTCOMES or (rrec["ended_ts"] is not None and now - rrec["ended_ts"] > grace):
                    dr = _make_dead(rrec, "finished_no_pr", f"run_{rrec['outcome']}" if rrec["outcome"] in _FAILED_OUTCOMES else "finished_without_pr",
                                    "park" if repo.lower() in harness_only else "relaunch")
        if dr is not None:
            dead_runs.append(dr); reaped_ids.add(run_id)
            if thread: reaped_threads.add(thread)
            if repo and ticket is not None and kind == "build": reaped_tickets.add((repo.lower(), ticket))
    for skey, ticks in stall_ticks.items():
        if ticks >= STALL_CAP and skey not in reaped_ids:
            dead_runs.append(DeadRun(skey, "looping", "stall_cap", "park")); reaped_ids.add(skey)
    claims_to_free: list[ClaimToFree] = []; seen_cids: set[str] = set()
    for cid, reason in stale_map.items():
        if isinstance(cid, str) and cid and cid not in seen_cids:
            seen_cids.add(cid); claims_to_free.append(ClaimToFree(cid, "", 0, "", str(reason)))
    for cv in claims_map.values():
        cid = str(_attr(cv, "claim_id") or "")
        if not cid or cid in seen_cids: continue
        crepo, cticket, owner, cthr, cpr = str(_attr(cv, "repo") or ""), int(_attr(cv, "ticket") or 0), str(_attr(cv, "owner") or ""), _attr(cv, "thread"), _attr(cv, "pr")
        exp = _finite(_attr(cv, "expires_at"))
        claim_rsn: str | None = (
            "lease_expired" if exp is not None and exp <= now
            else "pr_merged" if (crepo, cpr) in merged_prs or (cpr is None and any(k[0].lower() == crepo.lower() and _attr(v, "ticket") == cticket and not _attr(v, "partial") for k, v in merged_prs.items()))
            else "ticket_closed" if str(_attr(tickets_map.get((crepo, cticket)), "stage") or "") in ("closed", "abandoned")
            else "run_reaped" if (cthr and cthr in reaped_threads) or owner.partition(" (coordq #")[0] in reaped_ids or (crepo.lower(), cticket) in reaped_tickets
            else None
        )
        if claim_rsn is not None:
            seen_cids.add(cid); claims_to_free.append(ClaimToFree(cid, crepo, cticket, owner, claim_rsn, cthr, cpr))
    return ReapPlan(tuple(dead_runs), tuple(claims_to_free), _build_events(dead_runs, claims_to_free, now), unk, tuple(warnings))


def dead(state: Any, now: float) -> ReapPlan:
    """FR7: find dead, silent, looping, or finished-without-PR runs and claims to free from state alone."""
    now_f = _finite(now)
    if now_f is None or now_f < 0: raise ValueError(f"now must be a non-negative finite number, got {now!r}")
    limits: dict[str, float] = {}; activity: dict[str, Mapping[str, Any]] = {}; stall_ticks: dict[str, int] = {}
    extra_open_prs: set[tuple[str, int]] = set(); excluded: frozenset[str] = frozenset(); harness_only: frozenset[str] = frozenset()
    no_pr_grace: float | None = None; raw_events: Iterable[Any] | None = None

    if isinstance(state, Mapping):
        if "events" in state:
            if not isinstance(state["events"], Iterable) or isinstance(state["events"], (str, bytes, Mapping)):
                raise ValueError("state['events'] must be an iterable of events")
            raw_events = state["events"]
        elif not ("runs" in state and "claims" in state):
            raise ValueError("state mapping must contain 'events' or ('runs' and 'claims')")
        if isinstance(raw_lim := state.get("limits"), Mapping):
            limits = {str(k): float(v) for k, v in raw_lim.items() if _finite(v) is not None and float(v) > 0}
        if isinstance(raw_act := state.get("activity"), Mapping):
            activity = {str(k): v for k, v in raw_act.items() if isinstance(v, Mapping)}
        if isinstance(raw_st := state.get("stall_ticks"), Mapping):
            stall_ticks = {str(k): v for k, v in raw_st.items() if isinstance(v, int) and not isinstance(v, bool)}
        if isinstance(raw_ex := state.get("excluded_repos"), Iterable) and not isinstance(raw_ex, (str, bytes)):
            excluded = frozenset(str(r).lower() for r in raw_ex if isinstance(r, str))
        if isinstance(raw_ho := state.get("harness_only_repos"), Iterable) and not isinstance(raw_ho, (str, bytes)):
            harness_only = frozenset(str(r).lower() for r in raw_ho if isinstance(r, str))
        if (g := _finite(state.get("no_pr_grace"))) is not None and g >= 0: no_pr_grace = g
        if isinstance(raw_op := state.get("open_prs"), Iterable) and not isinstance(raw_op, (str, bytes)):
            extra_open_prs = {(it[0].lower(), it[1]) for it in raw_op if isinstance(it, tuple) and len(it) == 2 and isinstance(it[0], str) and type(it[1]) is int}
        if raw_events is None:
            return _dead_from_views(state, now_f, limits=limits, activity=activity, stall_ticks=stall_ticks,
                                    excluded=excluded, harness_only=harness_only, no_pr_grace=no_pr_grace)
    elif hasattr(state, "runs") and hasattr(state, "claims"):
        return _dead_from_views(state, now_f, limits=limits, activity=activity, stall_ticks=stall_ticks,
                                excluded=excluded, harness_only=harness_only, no_pr_grace=no_pr_grace)
    elif isinstance(state, Iterable) and not isinstance(state, (str, bytes)):
        raw_events = state
    else:
        raise ValueError(f"unsupported state type: {type(state).__name__}")

    unk: list[dict[str, Any]] = list(getattr(raw_events, "unknown", ()))
    runs: dict[str, dict[str, Any]] = {}; run_aliases: dict[tuple[str, Any], str] = {}
    reaped_keys: set[str] = set(); archived_threads: set[str] = set()
    pr_latest_head: dict[tuple[str, int], tuple[str, float]] = {}; pr_status: dict[tuple[str, int], tuple[str, float]] = {}
    pr_round_cap: dict[tuple[str, int], tuple[str | None, float]] = {}; ticket_state: dict[tuple[str, int], dict[str, Any]] = {}
    ticket_open_prs: dict[tuple[str, int], set[int]] = {}; pr_to_ticket: dict[tuple[str, int], int] = {}
    target_failures: dict[tuple[str, Any], list[dict[str, Any]]] = {}; target_reaped: set[tuple[str, Any]] = set()
    early_ends: dict[str, int] = {}; ticket_daily_fails: dict[tuple[str, int, int], int] = {}
    claim_latest: dict[str, tuple[dict[str, Any], int]] = {}; claim_current: dict[tuple[str, int], str] = {}
    claim_acq_seq: dict[str, int] = {}; claim_th_seq: dict[str, int] = {}; claim_th_val: dict[str, Any] = {}
    claim_held_since: dict[str, float] = {}; released_claims: set[str] = set()
    merged_seq: dict[tuple[str, int], int] = {}; closed_ts: dict[tuple[str, int], float] = {}
    ended_threads: dict[str, int] = {}; ended_attempts: dict[str, int] = {}; ended_items: dict[int, int] = {}
    learned_claim_limits: dict[str, float] = {}

    def ensure_ticket(repo_s: str, tk: int) -> dict[str, Any]:
        return ticket_state.setdefault((repo_s.lower(), tk), {
            "repo": repo_s, "ticket": tk, "stage": "todo", "attempt": 0, "open_attempt_ts": None,
            "saved_open_attempt_ts": None, "merged_by_pr": None, "task_type": None, "last_progress_ts": 0.0,
        })

    for idx, raw in enumerate(raw_events):
        ev, issue = _coerce_event(raw, idx)
        if issue is not None or ev is None:
            if issue is not None: unk.append(issue)
            continue
        ts = ev["ts"]
        if ts > now_f: continue
        name, d, meta = ev["event"], ev["data"], _parse_attempt_meta(ev["attempt"])
        repo = ev["repo"] or meta.get("repo")
        repo_l = repo.lower() if repo else None
        ticket = ev["ticket"] if ev["ticket"] is not None else meta.get("ticket")
        pr = ev["pr"] if ev["pr"] is not None else meta.get("pr")
        head, kind = ev["head"] or meta.get("head"), ev["kind"] or meta.get("kind")

        if name == "claim_lease_learned" and isinstance(lim := d.get("limits"), Mapping):
            learned_claim_limits = {str(k): float(v) for k, v in lim.items() if _finite(v) is not None and float(v) > 0}
        if name == "thread_archived" and ev["thread"]: archived_threads.add(ev["thread"])
        if name == "run_reaped":
            for rk_val in (d.get("run_id"), ev["attempt"], ev["thread"]):
                if isinstance(rk_val, str) and rk_val: reaped_keys.add(rk_val)
            if repo_l and ticket is not None and (trec := ticket_state.get((repo_l, ticket))): trec["open_attempt_ts"] = None
            if wt := _work_target_key(ev): target_reaped.add(wt)
            for cid in (d.get("claim_ids") if isinstance(d.get("claim_ids"), list) else ()):
                if isinstance(cid, str) and cid: released_claims.add(cid)

        if repo_l and pr is not None:
            pkey = (repo_l, pr)
            if ticket is not None: pr_to_ticket[pkey] = ticket
            eff_tk = ticket if ticket is not None else pr_to_ticket.get(pkey)
            if name in _MERGED_EVENTS:
                pr_status[pkey], merged_seq[pkey] = ("merged", ts), idx
                pr_round_cap.pop(pkey, None)
                if eff_tk is not None:
                    ticket_open_prs.get((repo_l, eff_tk), set()).discard(pr)
                    trec = ensure_ticket(repo or repo_l, eff_tk)
                    trec["last_progress_ts"] = max(trec["last_progress_ts"], ts)
                    if name == "partial_merged":
                        if trec["stage"] == "merged" and trec.get("merged_by_pr") == pr:
                            trec.update(stage="started", open_attempt_ts=trec.get("saved_open_attempt_ts"), merged_by_pr=None)
                            merged_seq.pop((repo_l, eff_tk), None)
                    else:
                        merged_seq[(repo_l, eff_tk)] = idx
                        trec.update(saved_open_attempt_ts=trec["open_attempt_ts"], open_attempt_ts=None, stage="merged", merged_by_pr=pr)
                target_failures.pop(("pr", ("gate", repo_l, pr, head)), None)
                target_failures.pop(("pr", ("fix", repo_l, pr, head)), None)
            elif name == "pr_closed":
                if pr_status.get(pkey, ("", 0.0))[0] != "merged": pr_status[pkey] = ("closed", ts)
                pr_round_cap.pop(pkey, None)
                if eff_tk is not None: ticket_open_prs.get((repo_l, eff_tk), set()).discard(pr)
            elif name in _PR_HEAD_EVENTS and head:
                if (prev_h := pr_latest_head.get(pkey)) is None or prev_h[0] != head:
                    pr_latest_head[pkey] = (head, ts)
                    if eff_tk is not None:
                        trec = ensure_ticket(repo or repo_l, eff_tk)
                        trec["last_progress_ts"] = max(trec["last_progress_ts"], ts)
                        target_failures.pop(("ticket", (repo_l, eff_tk)), None)
                        target_reaped.discard(("ticket", (repo_l, eff_tk)))
                if eff_tk is not None and pr_status.get(pkey, ("open", 0.0))[0] == "open":
                    ticket_open_prs.setdefault((repo_l, eff_tk), set()).add(pr)
            if name == "gate_finding" and eff_tk is not None and pr_status.get(pkey, ("open", 0.0))[0] == "open":
                ticket_open_prs.setdefault((repo_l, eff_tk), set()).add(pr)
            if name == "round_cap": pr_round_cap[pkey] = (head, ts)
            elif name in ("gate_cap_waived", "recut"): pr_round_cap.pop(pkey, None)
            elif name in ("gate_verdict", "gate", "review") and str(d.get("verdict") or "").upper() == "PASS":
                pr_round_cap.pop(pkey, None)
                if head:
                    target_failures.pop(("pr", ("gate", repo_l, pr, head)), None)
                    target_reaped.discard(("pr", ("gate", repo_l, pr, head)))

        if repo_l and ticket is not None:
            tkey = (repo_l, ticket)
            if name == "ticket_started":
                trec = ensure_ticket(repo or repo_l, ticket)
                att_num = ev["attempt"] if isinstance(ev["attempt"], int) else meta.get("attempt_num") or (trec["attempt"] + 1)
                trec.update(stage="started", attempt=max(trec["attempt"], att_num), open_attempt_ts=ts, last_progress_ts=max(trec["last_progress_ts"], ts))
                if isinstance(d.get("taskType"), str) and d["taskType"]: trec["task_type"] = d["taskType"]
                target_reaped.discard(("ticket", tkey))
            elif name in _CLOSED_EVENTS:
                ensure_ticket(repo or repo_l, ticket).update(stage="abandoned" if name == "ticket_abandoned" else "closed", open_attempt_ts=None)
                closed_ts[tkey] = ts
            elif name == "attempt_ended" and ev["actor"] == "ticket":
                trec = ensure_ticket(repo or repo_l, ticket)
                ev_att = ev["attempt"] if isinstance(ev["attempt"], int) else meta.get("attempt_num")
                st_str = str(d.get("status") or d.get("outcome") or "").lower()
                if ev_att is None or trec["attempt"] == 0 or ev_att == trec["attempt"]:
                    trec["open_attempt_ts"] = None
                    if st_str in ("failed", "cut", "stalled"):
                        trec["stage"] = "todo"
                        day_b = int(ts // 86400)
                        ticket_daily_fails[(repo_l, ticket, day_b)] = ticket_daily_fails.get((repo_l, ticket, day_b), 0) + 1
                if ev_att is not None and st_str in ("failed", "cut", "superseded", "completed"):
                    reaped_keys.add(f"ticket:{repo or repo_l}#{ticket}:a{ev_att}")

        if name in ("run_early_end", "resend") and (ek := ev["thread"] or _nonempty(d.get("key")) or _nonempty(ev["attempt"])):
            early_ends[ek] = early_ends.get(ek, 0) + 1

        if name in _RUN_EVENTS:
            akeys = _run_alias_keys(ev)
            matched = list(dict.fromkeys(run_aliases[k] for k in akeys if k in run_aliases))
            rk: str | None = (
                next((k for k in matched if not k.startswith(("item:", "thread:"))), matched[0]) if matched
                else ev["attempt"] if isinstance(ev["attempt"], str) and ev["attempt"]
                else f"ticket:{repo}#{ticket}:a{ev['attempt']}" if isinstance(ev["attempt"], int) and repo and ticket is not None
                else f"thread:{ev['thread']}" if ev["thread"]
                else f"item:{ev['item']}" if ev["item"] not in (None, "") else None
            )
            if matched and rk is not None:
                for other in matched:
                    if other == rk or other not in runs: continue
                    orec, keep = runs.pop(other), runs[rk]
                    keep["last_ts"] = max(keep["last_ts"], orec["last_ts"])
                    if orec.get("started_ts") is not None and (keep.get("started_ts") is None or orec["started_ts"] < keep["started_ts"]): keep["started_ts"] = orec["started_ts"]
                    if orec.get("ended_ts") is not None and (keep.get("ended_ts") is None or orec["ended_ts"] > keep["ended_ts"]): keep["ended_ts"] = orec["ended_ts"]
                    if orec["status"] in ("ended", "dropped", "failed", "reaped") and keep["status"] in ("queued", "running"):
                        keep["status"] = orec["status"]
                        if orec.get("outcome"): keep["outcome"] = orec["outcome"]
                    for fld in ("kind", "repo", "ticket", "pr", "head", "thread", "item", "attempt", "title", "outcome"):
                        if keep.get(fld) is None and orec.get(fld) is not None: keep[fld] = orec[fld]
                    for ak, av in list(run_aliases.items()):
                        if av == other: run_aliases[ak] = rk
            if rk is not None:
                if rk.startswith(("item:", "thread:")):
                    canon = ev["attempt"] if isinstance(ev["attempt"], str) and ev["attempt"] else (
                        f"ticket:{repo}#{ticket}:a{ev['attempt']}" if isinstance(ev["attempt"], int) and repo and ticket is not None else None
                    )
                    if canon is not None and canon != rk and canon not in runs:
                        moved = runs.pop(rk); moved["run_id"] = canon; runs[canon] = moved
                        for ak, av in list(run_aliases.items()):
                            if av == rk: run_aliases[ak] = canon
                        rk = canon
                rrec = runs.setdefault(rk, {
                    "run_id": rk, "status": "queued", "kind": None, "repo": None, "ticket": None, "pr": None, "head": None,
                    "thread": None, "item": None, "attempt": None, "title": None, "started_ts": None, "ended_ts": None,
                    "outcome": None, "last_ts": ts, "reaped": False,
                })
                for ak in akeys: run_aliases[ak] = rk
                rrec["last_ts"] = max(rrec["last_ts"], ts)
                for fld, val in (("kind", kind), ("repo", repo), ("ticket", ticket), ("pr", pr), ("head", head),
                                 ("thread", ev["thread"]), ("item", ev["item"]), ("attempt", ev["attempt"])):
                    if val is not None: rrec[fld] = val
                if isinstance(d.get("title"), str) and d["title"]: rrec["title"] = d["title"]
                if name == "enqueued" and rrec["status"] not in ("running", "ended", "reaped"): rrec["status"] = "queued"
                elif name in ("attempt_started", "launched"):
                    rrec["status"] = "running"
                    cand = st_ts if (st_ts := _finite(d.get("started"))) is not None and st_ts <= ts else ts
                    if rrec["started_ts"] is None or cand < rrec["started_ts"]: rrec["started_ts"] = cand
                elif name in ("attempt_ended", "job_ended", "thread_ended", "thread_archived"):
                    out_str = str(d.get("status") or d.get("outcome") or ("archived" if name == "thread_archived" else "")).lower()
                    rrec["status"], rrec["ended_ts"] = "ended", ts if rrec["ended_ts"] is None else max(rrec["ended_ts"], ts)
                    if out_str and not (name == "job_ended" and rrec.get("outcome") in _FAILED_OUTCOMES): rrec["outcome"] = out_str
                    if out_str in _TERMINAL_OUTCOMES:
                        if rrec["thread"]: ended_threads[rrec["thread"]] = idx
                        if isinstance(rrec["attempt"], str): ended_attempts[rrec["attempt"]] = idx
                        if isinstance(rrec["item"], int): ended_items[rrec["item"]] = idx
                    if out_str in _FAILED_OUTCOMES and ev["actor"] != "ticket":
                        if wt := _work_target_key(ev, rrec): target_failures.setdefault(wt, []).append({**rrec, "ts": ts, "outcome": out_str})
                        if rrec["repo"] and rrec["ticket"] is not None and rrec["kind"] == "build":
                            day_b = int(ts // 86400)
                            ticket_daily_fails[(rrec["repo"].lower(), rrec["ticket"], day_b)] = ticket_daily_fails.get((rrec["repo"].lower(), rrec["ticket"], day_b), 0) + 1
                elif name in ("dropped", "launch_failed"):
                    rrec.update(status="dropped" if name == "dropped" else "failed", ended_ts=ts, outcome=name)
                    if isinstance(rrec["attempt"], str): ended_attempts[rrec["attempt"]] = idx
                    if isinstance(rrec["item"], int): ended_items[rrec["item"]] = idx
                    if wt := _work_target_key(ev, rrec): target_failures.setdefault(wt, []).append({**rrec, "ts": ts, "outcome": name})
                elif name == "run_reaped":
                    rrec.update(status="reaped", reaped=True, ended_ts=ts)

        if name == "claim":
            cid, act = str(d["claim_id"]), str(d["action"])
            claim_latest[cid] = (ev, idx)
            if act == "acquire" and repo_l and ticket is not None:
                claim_current[(repo_l, ticket)] = cid
                claim_acq_seq[cid] = claim_th_seq[cid] = idx; claim_th_val[cid] = d.get("thread")
                claim_held_since[cid] = hs if (hs := _finite(d.get("held_since"))) is not None else ts
                released_claims.discard(cid)
            elif act == "handover":
                if d.get("thread") != claim_th_val.get(cid): claim_th_seq[cid], claim_th_val[cid] = idx, d.get("thread")
                if cid not in claim_held_since: claim_held_since[cid] = hs if (hs := _finite(d.get("held_since"))) is not None else ts
            elif act == "release": released_claims.add(cid)
        elif name == "claim_released":
            if isinstance(rel_cid := d.get("claim_id"), str) and rel_cid: released_claims.add(rel_cid)
            elif repo_l and ticket is not None and (prev_cid := claim_current.get((repo_l, ticket))): released_claims.add(prev_cid)

    dead_runs: list[DeadRun] = []; warnings: list[dict[str, Any]] = []
    flagged_ids: set[str] = set(); flagged_threads: set[str] = set(); flagged_tickets: set[tuple[str, int]] = set()
    claim_to_run: dict[str, str] = {}
    live_claims: list[tuple[str, dict[str, Any]]] = []; superseded_claims: list[tuple[str, dict[str, Any]]] = []
    active_cids = set(claim_current.values())
    for cid, (cev, _) in claim_latest.items():
        cd, act = cev["data"], str(cev["data"]["action"])
        if cid in released_claims or act == "release" or (act == "stuck" and "hint" in cd): continue
        (live_claims if cid in active_cids else superseded_claims).append((cid, cev))

    def matching_claims(rrec: Mapping[str, Any]) -> tuple[str, ...]:
        r_repo, r_tk, r_thr, r_id, r_item = (rrec.get("repo") or "").lower(), rrec.get("ticket"), rrec.get("thread"), rrec.get("run_id"), rrec.get("item")
        return tuple(
            cid for cid, cev in live_claims
            if (r_thr and cev["data"].get("thread") == r_thr)
            or (r_id and str(cev["data"]["owner"]).partition(" (coordq #")[0] == r_id)
            or (isinstance(r_item, int) and _owner_coordq_item(str(cev["data"]["owner"])) == r_item)
            or (r_repo and r_tk is not None and rrec.get("kind") == "build" and (cev["repo"] or "").lower() == r_repo
                and cev["ticket"] == r_tk and str(cev["data"]["owner"]).lower().startswith(f"ticket:{r_repo}#{r_tk}:a"))
        )

    def add_dead(dr: DeadRun) -> None:
        if dr.run_id in flagged_ids: return
        flagged_ids.add(dr.run_id)
        if dr.thread: flagged_threads.add(dr.thread)
        if dr.repo and dr.ticket is not None and dr.kind == "build": flagged_tickets.add((dr.repo.lower(), dr.ticket))
        for cid in dr.claim_ids: claim_to_run[cid] = dr.run_id
        dead_runs.append(dr)

    day_now = int(now_f // 86400)
    for rk, rrec in runs.items():
        if rrec["reaped"] or rk in reaped_keys or (rrec["thread"] and (rrec["thread"] in reaped_keys or rrec["thread"] in archived_threads)): continue
        obs = activity.get(rk) or (activity.get(rrec["thread"]) if rrec["thread"] else None) or {}
        if _exempt_run(rrec["title"] or _nonempty(obs.get("title")), obs, rrec["repo"], excluded): continue
        status, repo, ticket, pr, head, kind = rrec["status"], rrec["repo"], rrec["ticket"], rrec["pr"], rrec["head"], rrec["kind"]
        repo_l, cids = (repo.lower() if repo else None), matching_claims(rrec)

        if status in ("running", "queued"):
            age: float | None = None
            if status == "running" and rrec["started_ts"] is not None:
                dr, age = _eval_running(rrec, now_f, obs, limits, cids, warnings)
                if dr is not None: add_dead(dr); continue
            if repo_l and pr is not None:
                pkey, grace = (repo_l, pr), (0.0 if kind in ("gate", "review") or status == "queued" else SUPERSEDED_GRACE_SECONDS)
                if (pst := pr_status.get(pkey)) is not None and now_f - pst[1] >= grace:
                    add_dead(_make_dead(rrec, "superseded", f"pr_{pst[0]}", "settle", age=age, claim_ids=cids)); continue
                if head and (lh := pr_latest_head.get(pkey)) is not None and lh[0] != head and now_f - lh[1] >= grace:
                    add_dead(_make_dead(rrec, "superseded", "head_moved", "settle", age=age, claim_ids=cids)); continue
                if status == "running" and rrec["started_ts"] is not None and (rc := pr_round_cap.get(pkey)) is not None and kind in ("fix", "gate") and rc[0] in (None, head) and rrec["started_ts"] <= rc[1]:
                    add_dead(_make_dead(rrec, "looping", "round_cap", "park", age=age, claim_ids=cids)); continue
            if status == "running" and repo_l and ticket is not None and kind == "build" and (trec := ticket_state.get((repo_l, ticket))) is not None:
                att_num = _parse_attempt_meta(rk).get("attempt_num") or (rrec["attempt"] if isinstance(rrec["attempt"], int) else None)
                if trec["stage"] in ("closed", "abandoned", "merged") and now_f - closed_ts.get((repo_l, ticket), trec["last_progress_ts"]) >= SUPERSEDED_GRACE_SECONDS:
                    add_dead(_make_dead(rrec, "superseded", "ticket_closed", "settle", age=age, claim_ids=cids))
                elif att_num is not None and trec["attempt"] > att_num:
                    add_dead(_make_dead(rrec, "superseded", "newer_attempt", "settle", age=age, claim_ids=cids))
        elif status in ("ended", "dropped", "failed"):
            out_str = str(rrec["outcome"] or "")
            if rrec["thread"] and early_ends.get(rrec["thread"], 0) >= EARLY_END_LOOP_CAP:
                add_dead(_make_dead(rrec, "looping", "early_end_loop", "park", claim_ids=cids)); continue
            if kind == "build" and repo_l and ticket is not None:
                tkey = (repo_l, ticket); trec = ticket_state.get(tkey)
                att_num = _parse_attempt_meta(rk).get("attempt_num") or (rrec["attempt"] if isinstance(rrec["attempt"], int) else None)
                if trec is not None and (trec["stage"] in ("closed", "abandoned", "merged") or (att_num is not None and trec["attempt"] > att_num)
                                         or (trec["open_attempt_ts"] is None and not cids and out_str not in _FAILED_OUTCOMES)): continue
                if ticket_open_prs.get(tkey) or tkey in extra_open_prs: continue
                daily_fails = ticket_daily_fails.get((repo_l, ticket, day_now), 0)
                if out_str in _FAILED_OUTCOMES or status in ("dropped", "failed"):
                    cat, rsn = ("looping", "relaunch_cap") if daily_fails >= DAILY_RELAUNCH_CAP else ("finished_no_pr", f"run_{out_str or status}")
                    add_dead(_make_dead(rrec, cat, rsn, "park" if (daily_fails >= DAILY_RELAUNCH_CAP or repo_l in harness_only) else "relaunch", claim_ids=cids))
                elif rrec["ended_ts"] is not None:
                    tt = trec["task_type"] if trec else None
                    raw_g = no_pr_grace if no_pr_grace is not None else learned_claim_limits.get(tt or "", learned_claim_limits.get("", DEFAULT_NO_PR_GRACE))
                    grace = raw_g if no_pr_grace is not None else min(MAX_NO_PR_GRACE, max(MIN_NO_PR_GRACE, raw_g))
                    ref_ts = max(rrec["ended_ts"], trec["last_progress_ts"] if trec else 0.0)
                    if now_f - ref_ts > grace:
                        cat, rsn = ("looping", "relaunch_cap") if daily_fails >= DAILY_RELAUNCH_CAP else ("finished_no_pr", "finished_without_pr")
                        add_dead(_make_dead(rrec, cat, rsn, "park" if (daily_fails >= DAILY_RELAUNCH_CAP or repo_l in harness_only) else "relaunch",
                                            silence=now_f - ref_ts, claim_ids=cids))
            elif out_str in ("interrupted", "stopped"):
                add_dead(_make_dead(rrec, "terminal_dead", f"run_{out_str}", "release", claim_ids=cids))

    for wt, fails in target_failures.items():
        if wt in target_reaped or len(fails) < LOOP_FAILURE_CAP: continue
        last = fails[-1]
        if wt[0] == "pr" and ((wt[1][1], wt[1][2]) in pr_status or pr_latest_head.get((wt[1][1], wt[1][2]), (wt[1][3], 0.0))[0] != wt[1][3]): continue
        if wt[0] == "ticket" and (trec := ticket_state.get(wt[1])) is not None and trec["stage"] in ("closed", "abandoned", "merged"): continue
        if str(last["run_id"]) not in reaped_keys and str(last["run_id"]) not in flagged_ids:
            add_dead(_make_dead(last, "looping", "retry_loop", "park", claim_ids=matching_claims(last)))
    for skey, ticks in stall_ticks.items():
        if ticks >= STALL_CAP and skey not in reaped_keys and skey not in flagged_ids:
            add_dead(DeadRun(skey, "looping", "stall_cap", "park"))

    claims_to_free: list[ClaimToFree] = []; seen_cids: set[str] = set()
    for cid, cev in superseded_claims:
        cd, crepo = cev["data"], cev["repo"] or ""
        cpr = cd.get("pr") if type(cd.get("pr")) is int else _claim_owner_pr(str(cd["owner"]), crepo.lower())
        seen_cids.add(cid); claims_to_free.append(ClaimToFree(cid, crepo, cev["ticket"] or 0, str(cd["owner"]), "superseded",
                                                              cd.get("thread") if isinstance(cd.get("thread"), str) else None, cpr))
    for cid, cev in live_claims:
        if cid in seen_cids: continue
        cd, crepo, cticket = cev["data"], cev["repo"] or "", cev["ticket"] or 0
        crepo_l, owner = crepo.lower(), str(cd["owner"])
        own_base = owner.partition(" (coordq #")[0]
        cthr = cd.get("thread") if isinstance(cd.get("thread"), str) and cd["thread"] else None
        cpr = cd.get("pr") if type(cd.get("pr")) is int else _claim_owner_pr(owner, crepo_l)
        acq, th_seq = claim_acq_seq.get(cid, -1), claim_th_seq.get(cid, claim_acq_seq.get(cid, -1))
        held_since, exp = claim_held_since.get(cid, cev["ts"]), float(cd["expires_at"])
        is_tk_claim, item_id, linked_run = owner.lower().startswith("ticket:"), _owner_coordq_item(owner), claim_to_run.get(cid)
        reason: str | None = (
            "pr_merged" if merged_seq.get((crepo_l, cticket), -1) > acq or (cpr is not None and merged_seq.get((crepo_l, cpr), -1) > acq)
            else "ticket_closed" if closed_ts.get((crepo_l, cticket), -math.inf) >= held_since
            else "thread_completed" if not is_tk_claim and (
                (cthr is not None and ended_threads.get(cthr, -1) > th_seq)
                or ended_attempts.get(own_base, -1) > acq or (item_id is not None and ended_items.get(item_id, -1) > acq))
            else "lease_expired" if exp <= now_f
            else "run_reaped" if (linked_run is not None or (cthr is not None and cthr in flagged_threads)
                                  or own_base in flagged_ids or (is_tk_claim and (crepo_l, cticket) in flagged_tickets))
            else None
        )
        if reason is not None:
            seen_cids.add(cid); claims_to_free.append(ClaimToFree(cid, crepo, cticket, owner, reason, cthr, cpr, linked_run))
    return ReapPlan(tuple(dead_runs), tuple(claims_to_free), _build_events(dead_runs, claims_to_free, now_f), tuple(unk), tuple(warnings))
