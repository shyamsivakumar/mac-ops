"""Pure dead/looping run detection and claim release from journal state (Harness v2 FR7)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math, re
from types import MappingProxyType
from typing import Any

MODEL_SILENCE_SECONDS, TOOL_SILENCE_SECONDS, BACKSTOP_SECONDS, WARN_SECONDS = 600.0, 3000.0, 8100.0, 600.0
DEFAULT_NO_PR_GRACE, MIN_NO_PR_GRACE, MAX_NO_PR_GRACE, SUPERSEDED_GRACE_SECONDS, PARTIAL_MERGE_GRACE = 300.0, 60.0, 900.0, 300.0, 10.0
STALL_CAP, LOOP_FAILURE_CAP, DAILY_RELAUNCH_CAP, EARLY_END_LOOP_CAP = 3, 3, 2, 2

_TICKET_ATT_RE, _HEX_SHA_RE = re.compile(r"^ticket:([^#:\s]+)#(\d+):a(\d+)$"), re.compile(r"^[0-9a-f]{7,40}$")
_HEADED_ATT_RE, _CLAIM_OWNER_PR_RE = re.compile(r"^(gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::.*)?$"), re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")
_RETRY_SUFFIX_RE, _COORDQ_ITEM_RE, _EXEMPT_TITLE_RE = re.compile(r"(?::(?:[a-z0-9._-]+:)?retry\d*)+$", re.I), re.compile(r"\(coordq #(\d+)\)\s*$"), re.compile(r"ascend|herdr|coordinator|staging test and promote", re.I)

_MERGED_EVENTS, _FAILED_OUTCOMES = frozenset("merged merged_outside_lane partial_merged".split()), frozenset("failed interrupted stopped cut".split())
_RUN_EVENTS, _AUTHORITATIVE_HEAD_EVENTS = frozenset("enqueued attempt_started launched attempt_ended job_ended thread_ended thread_archived dropped launch_failed run_reaped".split()), frozenset("pr_opened pr_updated pr_new_head gate_queued scope_checked merged merged_outside_lane partial_merged".split())
KNOWN_EVENTS: frozenset[str] = frozenset((
    "after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned attempt_ended attempt_started auto_release_blocked auto_release_config_error auto_release_preflight_failed auto_release_reconciled auto_release_reported auto_release_rollback_started "
    "auto_release_skipped auto_release_started auto_release_verified auto_revert background_wake_resend backstop_catch board_cli board_refused canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned claim_released close_failed conflict_sent dead_run_reported decision "
    "decision_answered decision_cleared decision_expired decision_queue_cleared decision_queue_fallback decision_queue_fallback_failed decision_queued decision_raised decision_shown dispatch_overrun dropped enqueued experiment_needs_click experiment_promoted experiment_promotion_refused "
    "experiment_undone fix fix_idle fix_resent fix_sent fix_skipped_owned floor_topup gap gate gate_cap_waived gate_finding gate_finding_label gate_queued gate_score_dropped gate_skipped gate_verdict inbox_run_failed inbox_would_wake incident_filed incident_invalid incident_open_failed "
    "incident_oversize incident_poll_failed incident_reconcile_failed incident_reconciled incident_start_failed incident_started incident_state_unreadable install_verified issue_already_closed job_ended launch_failed launched learner_tick limit_learned main_refresh_fetch_timeout "
    "merge_health_needs_review merge_health_probe merge_health_unreadable merge_held merge_hold merge_intent merged merged_outside_lane older_heads partial_merged placement pr_closed pr_new_head pr_opened pr_updated prereview_findings prereview_queued prereview_skipped proof_fetch_failed "
    "proof_rescoped proof_run provider_blocked provider_exhausted provider_probe_failed provider_rate_limited provider_unblocked queue_fallback recut refused resend review reviewer_token_missing round_cap round_cap_extended route_observed rule_proposed run_early_end run_reaped "
    "scope_checked scope_read_failed scope_to_builder slots stack_base_unreadable stack_prepared start_deferred start_refused thread_archived thread_ended ticket_abandoned ticket_closed ticket_opened ticket_stage ticket_started verdict_block_missing verify_fix_result wait_cycle_broken wait_source_unreadable worker_timeout"
).split())

@dataclass(frozen=True)
class DeadRun:
    run_id: str; category: str; reason: str; action: str
    repo: str | None = None; ticket: int | None = None; pr: int | None = None; head: str | None = None; thread: str | None = None
    attempt: Any = None; kind: str | None = None; age_seconds: float | None = None; silence_seconds: float | None = None; claim_ids: tuple[str, ...] = ()

@dataclass(frozen=True)
class ClaimToFree:
    claim_id: str; repo: str | None; ticket: int | None; owner: str; reason: str
    thread: str | None = None; pr: int | None = None; run_id: str | None = None

@dataclass(frozen=True)
class ReapPlan:
    runs: tuple[DeadRun, ...]; claims: tuple[ClaimToFree, ...]; events: tuple[dict[str, Any], ...]; unknown: tuple[dict[str, Any], ...]; warnings: tuple[dict[str, Any], ...] = ()
    unknown_count = property(lambda self: len(self.unknown))
    run_ids = property(lambda self: tuple(r.run_id for r in self.runs))
    claim_ids = property(lambda self: tuple(c.claim_id for c in self.claims))

def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)): return None
    try: f = float(val)
    except OverflowError: return None
    return f if math.isfinite(f) else None

def _pos_int(v: Any, digits: bool = False) -> tuple[int | None, bool]:
    if v is None: return None, True
    n = v if isinstance(v, int) and not isinstance(v, bool) else (int(v) if digits and isinstance(v, str) and v.isascii() and v.isdigit() else 0)
    return (n, True) if n > 0 else (None, False)

def _nonempty(v: Any) -> str | None: return v if isinstance(v, str) and v.strip() else None
def _attr(o: Any, name: str, default: Any = None) -> Any: return o.get(name, default) if isinstance(o, Mapping) else getattr(o, name, default)
def _ci_map(m: Any) -> dict[tuple[str, Any], Any]: return {(str(k[0]).lower(), k[1]): v for k, v in (m or {}).items() if isinstance(k, tuple) and len(k) == 2}
def _att_num(rk: str, att: Any) -> int | None: return _parse_attempt_meta(rk).get("attempt_num") or (att if isinstance(att, int) and not isinstance(att, bool) else None)
def _claim_owner_pr(owner: str, repo_l: str) -> int | None: return int(m.group(2)) if (m := _CLAIM_OWNER_PR_RE.match(owner.partition(" (coordq #")[0])) and m.group(1).lower() == repo_l else None
def _owner_coordq_item(owner: str) -> int | None: return int(m.group(1)) if (m := _COORDQ_ITEM_RE.search(owner)) else None
def _same_head(a: str | None, b: str | None) -> bool: return isinstance(a, str) and isinstance(b, str) and bool(a and b) and ((al := a.lower()) == (bl := b.lower()) or (bool(_HEX_SHA_RE.fullmatch(al)) and bool(_HEX_SHA_RE.fullmatch(bl)) and (al.startswith(bl) or bl.startswith(al))))

def _parse_attempt_meta(att: Any) -> dict[str, Any]:
    if not isinstance(att, str) or not att: return {}
    if m := _TICKET_ATT_RE.match(att): return {"kind": "build", "repo": m.group(1), "ticket": int(m.group(2)), "attempt_num": int(m.group(3))}
    if m := _HEADED_ATT_RE.match(att): return {"kind": {"prereview-fix": "fix", "prereview": "review", "vote": "gate"}.get(m.group(1), m.group(1)), "repo": m.group(2), "pr": int(m.group(3)), "head": m.group(4)}
    return {}

def cut_decision(age: float, silence: float | None, tool_in_progress: bool = False, *, kind: str | None = None, limits: Mapping[str, float] | None = None) -> tuple[bool, str, float, float]:
    """Pure turn-cap cut rule preserved from turn_cap.py."""
    if silence is None:
        cap = float(limits["wall_cap_seconds"]) if limits and _finite(limits.get("wall_cap_seconds")) else BACKSTOP_SECONDS
        return age > cap, "backstop_timeout", cap, age
    if limits and kind and _finite(limits.get(kind)): return silence > float(limits[kind]), f"learned_{kind}", float(limits[kind]), silence
    key, dlim, rsn = ("tool_silence_seconds", TOOL_SILENCE_SECONDS, "tool_silence") if tool_in_progress else ("model_silence_seconds", MODEL_SILENCE_SECONDS, "model_silence")
    lim = float(limits[key]) if limits and _finite(limits.get(key)) else dlim
    return silence > lim, rsn, lim, silence

def _coerce_event(raw: Any, idx: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    def err(r: str, ev_n: Any = None) -> tuple[None, dict[str, Any]]: return None, {"index": idx, "event": ev_n, "reason": r}
    if not isinstance(raw, Mapping): return err("not_a_mapping")
    if (ev := _nonempty(raw.get("event"))) is None: return err("missing_event")
    if (ts := _finite(raw.get("ts"))) is None: return err("bad_ts", ev)
    if ev not in KNOWN_EVENTS: return err("unknown_event", ev)
    if (d := raw.get("data")) is not None and not isinstance(d, Mapping): return err("bad_data", ev)
    data: Mapping[str, Any] = d or MappingProxyType({})
    pr, pr_ok = _pos_int(raw.get("pr")); ticket, tk_ok = _pos_int(raw.get("ticket"), True)
    if not (pr_ok and tk_ok): return err("bad_target_id", ev)
    strs = {k: raw.get(k) for k in ("actor", "repo", "head", "thread", "kind", "model")}
    if any(v is not None and not isinstance(v, str) for v in strs.values()): return err("bad_field_type", ev)
    item, attempt = raw.get("item"), raw.get("attempt")
    if any(isinstance(v, bool) or (v is not None and not isinstance(v, (int, str))) for v in (item, attempt)): return err("bad_identity", ev)
    if ev in ("attempt_ended", "job_ended", "thread_ended") and ((sv := data.get("status")) is not None and not isinstance(sv, str) or (ov := data.get("outcome")) is not None and not isinstance(ov, str) or not (_nonempty(sv) or _nonempty(ov))): return err("bad_status", ev)
    elif ev == "claim" and not (strs["repo"] and ticket is not None and isinstance(data.get("claim_id"), str) and data["claim_id"] and isinstance(act := data.get("action"), str) and act in ("acquire", "handover", "stuck", "release") and isinstance(data.get("owner"), str) and isinstance(files := data.get("files"), list) and all(isinstance(p, str) for p in files) and (exp := _finite(data.get("expires_at"))) is not None and exp > 0 and ("hint" not in data or (isinstance(data["hint"], str) and isinstance(data.get("reason"), str)))): return err("bad_claim_payload", ev)
    elif ev == "claim_released" and not ((isinstance(rc, str) and bool(rc.strip())) if (rc := data.get("claim_id")) is not None else (bool(strs["repo"]) and ticket is not None)): return err("bad_claim_payload", ev)
    elif ev == "run_reaped" and not (_nonempty(data.get("run_id")) or _nonempty(attempt) or _nonempty(strs["thread"])): return err("bad_reap_payload", ev)
    return {"ts": ts, "event": ev, **strs, "ticket": ticket, "pr": pr, "item": item, "attempt": attempt, "data": data}, None

def _work_target_key(ev: Mapping[str, Any], rec: Mapping[str, Any] | None = None) -> tuple[str, Any] | None:
    src = rec or ev; meta = _parse_attempt_meta(ev.get("attempt") or src.get("attempt"))
    kind, repo = ev.get("kind") or src.get("kind") or meta.get("kind"), ev.get("repo") or src.get("repo") or meta.get("repo")
    pr, head = (ev.get("pr") if ev.get("pr") is not None else (src.get("pr") or meta.get("pr"))), (ev.get("head") or src.get("head") or meta.get("head"))
    ticket = ev.get("ticket") if ev.get("ticket") is not None else (src.get("ticket") or meta.get("ticket"))
    if repo and pr is not None and head: return ("pr", (kind or "run", repo.lower(), pr, head.lower()[:7]))
    if repo and ticket is not None: return ("ticket", (repo.lower(), ticket))
    if isinstance(att := ev.get("attempt") or src.get("attempt"), str) and att: return ("att", _RETRY_SUFFIX_RE.sub("", att))
    return ("att", _RETRY_SUFFIX_RE.sub("", req)) if isinstance(req := (ev.get("data") or {}).get("request"), str) and req else None

def _build_events(runs: Iterable[DeadRun], claims: Iterable[ClaimToFree], now: float) -> tuple[dict[str, Any], ...]:
    def row(ev: str, data: dict[str, Any], **kw: Any) -> dict[str, Any]: return {"v": 1, "ts": now, "event": ev, "actor": "reap", "repo": None, "ticket": None, "pr": None, "head": None, "thread": None, "item": None, "attempt": None, "kind": None, "model": None, "arm": None, **kw, "data": data}
    return tuple([row("run_reaped", {"run_id": r.run_id, "category": r.category, "reason": r.reason, "action": r.action, "claim_ids": list(r.claim_ids), **({} if r.age_seconds is None else {"age_seconds": round(r.age_seconds, 3)}), **({} if r.silence_seconds is None else {"silence_seconds": round(r.silence_seconds, 3)})}, repo=r.repo, ticket=r.ticket, pr=r.pr, head=r.head, thread=r.thread, attempt=r.attempt, kind=r.kind) for r in runs]
                 + [row("claim_released", {"claim_id": c.claim_id, "owner": c.owner, "reason": c.reason, **({} if c.run_id is None else {"run_id": c.run_id})}, repo=c.repo, ticket=c.ticket, pr=c.pr, thread=c.thread) for c in claims])

def _parse_state(state: Any) -> tuple[Iterable[Any] | None, dict[str, Any]]:
    opts: dict[str, Any] = {"limits": {}, "activity": {}, "stall_ticks": {}, "extra_open_prs": set(), "excluded": frozenset(), "harness_only": frozenset(), "no_pr_grace": None}
    if not isinstance(state, Mapping):
        if hasattr(state, "runs") and hasattr(state, "claims"): return None, opts
        if isinstance(state, Iterable) and not isinstance(state, (str, bytes)): return state, opts
        raise ValueError(f"unsupported state type: {type(state).__name__}")
    if "events" in state:
        if not isinstance(state["events"], Iterable) or isinstance(state["events"], (str, bytes, Mapping)): raise ValueError("state['events'] must be an iterable of events")
        raw_events: Iterable[Any] | None = state["events"]
    elif "runs" in state and "claims" in state: raw_events = None
    else: raise ValueError("state mapping must contain 'events' or ('runs' and 'claims')")
    if isinstance(m := state.get("limits"), Mapping): opts["limits"] = {str(k): float(v) for k, v in m.items() if _finite(v) is not None and float(v) > 0}
    if isinstance(m := state.get("activity"), Mapping): opts["activity"] = {str(k): v for k, v in m.items() if isinstance(v, Mapping)}
    if isinstance(m := state.get("stall_ticks"), Mapping): opts["stall_ticks"] = {str(k): v for k, v in m.items() if isinstance(v, int) and not isinstance(v, bool)}
    for k, dst in (("excluded_repos", "excluded"), ("harness_only_repos", "harness_only")):
        if isinstance(s := state.get(k), Iterable) and not isinstance(s, (str, bytes)): opts[dst] = frozenset(r.lower() for r in s if isinstance(r, str))
    if (g := _finite(state.get("no_pr_grace"))) is not None and g >= 0: opts["no_pr_grace"] = g
    if isinstance(op := state.get("open_prs"), Iterable) and not isinstance(op, (str, bytes)): opts["extra_open_prs"] = {(x[0].lower(), x[1]) for x in op if isinstance(x, tuple) and len(x) == 2 and isinstance(x[0], str) and type(x[1]) is int}
    return raw_events, opts

def _fold_views(state: Any, now: float) -> dict[str, Any]:
    runs_map, claims_map = _attr(state, "runs") or {}, _attr(state, "claims") or {}
    if not isinstance(runs_map, Mapping) or not isinstance(claims_map, Mapping): raise ValueError("state views must expose mapping runs and claims")
    open_ci, merged_ci, closed_ci, tickets_ci = _ci_map(_attr(state, "open_prs")), _ci_map(_attr(state, "merged_prs")), _ci_map(_attr(state, "closed_prs")), _ci_map(_attr(state, "tickets"))
    prs: dict[tuple[str, int], dict[str, Any]] = {}; ticket_open_prs: dict[tuple[str, int], set[int]] = {}
    def get_pr(k: tuple[str, int]) -> dict[str, Any]: return prs.setdefault(k, {"head": None, "verdicts": [], "status": None, "cap": None})
    for st, mp in (("closed", closed_ci), ("merged", merged_ci)):
        for k, v in mp.items(): get_pr(k)["status"] = (st, _finite(_attr(open_ci.get(k) or v, "last_ts")))
    for k, pv in open_ci.items():
        if h := _attr(pv, "head"): get_pr(k)["head"] = (h, _finite(_attr(pv, "last_ts")))
        if type(tk := _attr(pv, "ticket")) is int: ticket_open_prs.setdefault((k[0], tk), set()).add(k[1])
    def mk_tk(st: str = "started", att: Any = None) -> dict[str, Any]: return {"stage": st, "attempt": att, "open_attempt_ts": 0.0, "task_type": None, "last_progress_ts": 0.0, "closed_ts": -math.inf, "merged_ts": None}
    tickets = {k: mk_tk(str(_attr(tv, "stage") or "started"), _attr(tv, "attempt")) for k, tv in tickets_ci.items()}
    for k, pv in merged_ci.items():
        if type(tk := _attr(pv, "ticket")) is int and not _attr(pv, "partial"): tickets.setdefault((k[0], tk), mk_tk())["merged_ts"] = _finite(_attr(pv, "merged_ts")) or _finite(_attr(pv, "last_ts")) or 0.0
    runs: dict[str, dict[str, Any]] = {}; reaped_keys: set[str] = set(); thr_best: dict[str, tuple[float, str]] = {}
    for rid, rv in runs_map.items():
        run_id, started = str(_attr(rv, "run_id") or rid), _finite(_attr(rv, "started_ts")) or _finite(_attr(rv, "last_ts"))
        if (started or 0.0) > now: continue
        raw_e, st = _finite(_attr(rv, "ended_ts")), str(_attr(rv, "status") or "")
        if st == "reaped": reaped_keys.add(run_id)
        if isinstance(th := _attr(rv, "thread"), str) and th and (th not in thr_best or (started or 0.0) >= thr_best[th][0]): thr_best[th] = (started or 0.0, run_id)
        if st in ("ended", "dropped", "failed") and raw_e is not None and raw_e > now: st = "running"
        runs[run_id] = {"run_id": run_id, "status": st, "repo": _attr(rv, "repo"), "ticket": _attr(rv, "ticket"), "pr": _attr(rv, "pr"), "head": _attr(rv, "head"), "thread": th, "kind": _attr(rv, "kind"), "attempt": _attr(rv, "attempt"), "item": _attr(rv, "item"), "title": None, "started_ts": started, "ended_ts": raw_e if raw_e is not None and raw_e <= now else None, "outcome": str(_attr(rv, "outcome") or ""), "reaped": st == "reaped"}
    by_cid = {str(_attr(cv, "claim_id") or ""): cv for cv in claims_map.values() if _attr(cv, "claim_id")}
    pre_claims: list[ClaimToFree] = []; active_claims: list[dict[str, Any]] = []; seen_cids: set[str] = set()
    for cid, rsn in (_attr(state, "stale_claims") or {}).items():
        if isinstance(cid, str) and cid and cid not in seen_cids:
            seen_cids.add(cid); cv = by_cid.get(cid)
            pre_claims.append(ClaimToFree(cid, _nonempty(_attr(cv, "repo")) if cv is not None else None, _attr(cv, "ticket") if cv is not None and type(_attr(cv, "ticket")) is int else None, str(_attr(cv, "owner") or "") if cv is not None else "", str(rsn), _attr(cv, "thread") if cv is not None else None, _attr(cv, "pr") if cv is not None else None))
    for cv in claims_map.values():
        if (cid := str(_attr(cv, "claim_id") or "")) and cid not in seen_cids:
            seen_cids.add(cid); active_claims.append({"cid": cid, "repo": _nonempty(_attr(cv, "repo")), "ticket": _attr(cv, "ticket") if type(_attr(cv, "ticket")) is int else None, "owner": str(_attr(cv, "owner") or ""), "thread": _attr(cv, "thread"), "pr": _attr(cv, "pr"), "exp": _finite(_attr(cv, "expires_at"))})
    return {"is_view": True, "runs": runs, "cur_thr": {th: rid for th, (_, rid) in thr_best.items()}, "reaped_keys": reaped_keys, "prs": prs, "tickets": tickets, "ticket_open_prs": ticket_open_prs, "unk": tuple(_attr(state, "unknown") or ()), "pre_claims": pre_claims, "active_claims": active_claims}

def _fold_events(raw_events: Iterable[Any], now: float) -> dict[str, Any]:
    unk: list[dict[str, Any]] = list(getattr(raw_events, "unknown", ())); ordered: list[tuple[float, int, dict[str, Any]]] = []
    for orig_idx, raw in enumerate(raw_events):
        ev, issue = _coerce_event(raw, orig_idx)
        if issue is not None: unk.append(issue)
        elif ev is not None and ev["ts"] <= now: ordered.append((ev["ts"], orig_idx, ev))
    ordered.sort(key=lambda r: (r[0], r[1]))

    runs: dict[str, dict[str, Any]] = {}; aliases: dict[tuple[str, Any], str] = {}; cur_thr: dict[str, str] = {}; reaped_keys: set[str] = set(); archived: set[str] = set()
    prs: dict[tuple[str, int], dict[str, Any]] = {}; tickets: dict[tuple[str, int], dict[str, Any]] = {}; ticket_open_prs: dict[tuple[str, int], set[int]] = {}
    target_fails: dict[tuple[str, Any], tuple[set[str], dict[str, Any]]] = {}; target_reaped: set[tuple[str, Any]] = set(); early_end: dict[str, list[tuple[float, str]]] = {}
    daily_fails: dict[tuple[str, int, int], set[str]] = {}; claims: dict[str, dict[str, Any]] = {}; claim_cur: dict[tuple[str, int], str] = {}; rel_claims: set[str] = set(); ended: dict[tuple[str, Any], int] = {}; learned_limits: dict[str, float] = {}

    def get_pr(pk: tuple[str, int]) -> dict[str, Any]: return prs.setdefault(pk, {"head": None, "seen": [], "verdicts": [], "status": None, "cap": None, "ticket": None, "merged_seq": -1})
    def get_tk(tk_k: tuple[str, int]) -> dict[str, Any]: return tickets.setdefault(tk_k, {"stage": "todo", "attempt": 0, "open_attempt_ts": None, "saved_open": None, "merged_by_pr": None, "task_type": None, "last_progress_ts": 0.0, "merged": None, "closed_ts": -math.inf})
    def rec_fail(wt: tuple[str, Any], rrec: Mapping[str, Any]) -> None:
        seen, _ = target_fails.setdefault(wt, (set(), {}))
        if (rid := str(rrec["run_id"])) not in seen: seen.add(rid); target_fails[wt] = (seen, dict(rrec))

    for idx, (ts, _, ev) in enumerate(ordered):
        name, d, meta = ev["event"], ev["data"], _parse_attempt_meta(ev["attempt"])
        repo = ev["repo"] or meta.get("repo"); repo_l = repo.lower() if repo else None
        ticket, pr = (ev["ticket"] if ev["ticket"] is not None else meta.get("ticket")), (ev["pr"] if ev["pr"] is not None else meta.get("pr"))
        head, kind = ev["head"] or meta.get("head"), ev["kind"] or meta.get("kind")

        if name == "claim_lease_learned" and isinstance(lim := d.get("limits"), Mapping): learned_limits = {str(k): float(v) for k, v in lim.items() if _finite(v) is not None and float(v) > 0}
        elif name == "thread_archived" and ev["thread"]: archived.add(ev["thread"])
        elif name == "run_reaped":
            reaped_keys.update(v for v in (d.get("run_id"), ev["attempt"]) if isinstance(v, str) and v)
            if ev["thread"] and not (_nonempty(d.get("run_id")) or _nonempty(ev["attempt"])): reaped_keys.add(f"thread:{ev['thread']}")
            if repo_l and ticket is not None and (trec := tickets.get((repo_l, ticket))):
                ea = ev["attempt"] if isinstance(ev["attempt"], int) else _parse_attempt_meta(d.get("run_id") or ev["attempt"]).get("attempt_num")
                if ea is None or trec["attempt"] == 0 or ea == trec["attempt"]: trec["open_attempt_ts"] = None
            if wt := _work_target_key(ev): target_reaped.add(wt)

        if repo_l and pr is not None:
            p = get_pr((repo_l, pr))
            if ticket is not None: p["ticket"] = ticket
            eff_tk = ticket if ticket is not None else p["ticket"]
            if name in _MERGED_EVENTS:
                p["status"], p["merged_seq"], p["cap"] = ("merged", ts), idx, None
                if eff_tk is not None:
                    ticket_open_prs.get((repo_l, eff_tk), set()).discard(pr)
                    trec = get_tk((repo_l, eff_tk)); trec["last_progress_ts"] = max(trec["last_progress_ts"], ts)
                    if name == "partial_merged":
                        if trec["stage"] == "merged" and trec["merged_by_pr"] == pr: trec.update(stage="started", open_attempt_ts=trec["saved_open"], merged_by_pr=None)
                        if trec["merged"] is not None and trec["merged"][2] == pr: trec["merged"] = None
                    else: trec.update(saved_open=trec["open_attempt_ts"], open_attempt_ts=None, stage="merged", merged_by_pr=pr, merged=(idx, ts, pr, d.get("partial") is False))
                if head:
                    for kc in ("gate", "fix", "check"): target_fails.pop(("pr", (kc, repo_l, pr, head.lower()[:7])), None)
            elif name == "pr_closed":
                p["cap"] = None
                if p["status"] is None or p["status"][0] != "merged": p["status"] = ("closed", ts)
                if eff_tk is not None: ticket_open_prs.get((repo_l, eff_tk), set()).discard(pr)
            elif name == "pr_opened" and p["status"] is not None and p["status"][0] == "closed": p["status"] = None
            if name in _AUTHORITATIVE_HEAD_EVENTS and head:
                if (cur_h := p["head"]) is not None and _same_head(cur_h[0], head):
                    if len(head) > len(cur_h[0]): p["head"] = (head, cur_h[1])
                elif name in ("pr_opened", "pr_updated", "pr_new_head") or not any(_same_head(oh, head) for oh in p["seen"]):
                    p["head"] = (head, ts); p["seen"].append(head)
                    if eff_tk is not None:
                        trec = get_tk((repo_l, eff_tk)); trec["last_progress_ts"] = max(trec["last_progress_ts"], ts)
                        target_fails.pop(("ticket", (repo_l, eff_tk)), None); target_reaped.discard(("ticket", (repo_l, eff_tk)))
            if eff_tk is not None and p["status"] is None and (name == "gate_finding" or (name in _AUTHORITATIVE_HEAD_EVENTS and head)): ticket_open_prs.setdefault((repo_l, eff_tk), set()).add(pr)
            if name == "round_cap": p["cap"] = (head, ts)
            elif name in ("gate_cap_waived", "recut") or (name == "round_cap_extended" and p["cap"] is not None and (p["cap"][0] is None or head is None or _same_head(head, p["cap"][0]))): p["cap"] = None
            elif name in ("gate_verdict", "gate", "review") and ev["kind"] != "prereview":
                if head: p["verdicts"].append(head)
                if str(d.get("verdict") or "").upper() == "PASS":
                    if (rc := p["cap"]) is not None and (rc[0] is None or _same_head(head, rc[0]) or (p["head"] is not None and _same_head(head, p["head"][0]))): p["cap"] = None
                    if head: wt_g = ("pr", ("gate", repo_l, pr, head.lower()[:7])); target_fails.pop(wt_g, None); target_reaped.discard(wt_g)

        if repo_l and ticket is not None:
            tkey = (repo_l, ticket)
            if name == "ticket_started":
                trec = get_tk(tkey); att_n = ev["attempt"] if isinstance(ev["attempt"], int) else meta.get("attempt_num") or (trec["attempt"] + 1)
                trec.update(stage="started", attempt=max(trec["attempt"], att_n), open_attempt_ts=ts, last_progress_ts=max(trec["last_progress_ts"], ts))
                if isinstance(d.get("taskType"), str) and d["taskType"]: trec["task_type"] = d["taskType"]
                target_reaped.discard(("ticket", tkey))
            elif name in ("ticket_closed", "issue_already_closed", "ticket_abandoned"): get_tk(tkey).update(stage="abandoned" if name == "ticket_abandoned" else "closed", open_attempt_ts=None, closed_ts=ts)
            elif name == "attempt_ended" and ev["actor"] == "ticket":
                trec = get_tk(tkey); ea = ev["attempt"] if isinstance(ev["attempt"], int) else meta.get("attempt_num")
                st_s, att_id = str(d.get("status") or d.get("outcome") or "").lower(), f"ticket:{repo or repo_l}#{ticket}:a{ea if ea is not None else trec['attempt']}"
                if ea is None or trec["attempt"] == 0 or ea == trec["attempt"]:
                    trec["open_attempt_ts"] = None
                    if st_s in ("failed", "cut", "stalled"): trec["stage"] = "todo"; daily_fails.setdefault((repo_l, ticket, int(ts // 86400)), set()).add(att_id)
                if ea is not None and st_s in ("failed", "cut", "superseded", "completed"): reaped_keys.add(att_id)

        if name in ("run_early_end", "resend") and ev["thread"]:
            ik = _nonempty(d.get("run")) or _nonempty(d.get("key")) or f"ts:{int(ts)}"; hist = early_end.setdefault(ev["thread"], [])
            if not any(pk == ik or (name == "resend" and abs(ts - pts) <= 60.0) for pts, pk in hist): hist.append((ts, ik))

        if name in _RUN_EVENTS:
            att = ev["attempt"]; ev_exp = att if isinstance(att, str) and att else (f"ticket:{repo}#{ticket}:a{att}" if isinstance(att, int) and repo and ticket is not None else None)
            cands = [aliases[("a", ev_exp)]] if ev_exp is not None and ("a", ev_exp) in aliases else []
            for tag, val in (("i", ev["item"]), ("t", ev["thread"])):
                if val not in (None, "") and (tag, val) in aliases and (c := aliases[(tag, val)]) not in cands and (ev_exp is None or runs.get(c, {}).get("explicit_attempt") in (None, ev_exp)): cands.append(c)
            rk = ev_exp or (next((k for k in cands if not k.startswith(("item:", "thread:"))), cands[0]) if cands else (f"thread:{ev['thread']}" if ev["thread"] else (f"item:{ev['item']}" if ev["item"] not in (None, "") else None)))
            if rk is not None:
                is_new = rk not in runs
                rrec = runs.setdefault(rk, {"run_id": rk, "explicit_attempt": ev_exp, "status": "queued", "kind": None, "repo": None, "ticket": None, "pr": None, "head": None, "thread": None, "item": None, "attempt": None, "title": None, "started_ts": None, "ended_ts": None, "outcome": None, "reaped": False})
                if ev_exp is not None: rrec["explicit_attempt"] = ev_exp
                for i_c, other in enumerate(cands):
                    if other == rk or other not in runs or ((orec := runs[other])["explicit_attempt"] is not None and rrec["explicit_attempt"] is not None and orec["explicit_attempt"] != rrec["explicit_attempt"]): continue
                    runs.pop(other)
                    aliases.update({mk: rk for mk, mv in aliases.items() if mv == other}); cur_thr.update({mk: rk for mk, mv in cur_thr.items() if mv == other})
                    if orec["started_ts"] is not None and (rrec["started_ts"] is None or orec["started_ts"] < rrec["started_ts"]): rrec["started_ts"] = orec["started_ts"]
                    if orec["ended_ts"] is not None and (rrec["ended_ts"] is None or orec["ended_ts"] > rrec["ended_ts"]): rrec["ended_ts"] = orec["ended_ts"]
                    promo = is_new and i_c == 0 and other.startswith(("item:", "thread:"))
                    if promo or (orec["status"] in ("ended", "dropped", "failed", "reaped") and rrec["status"] in ("queued", "running")): rrec["status"], rrec["outcome"] = orec["status"], orec["outcome"] or rrec["outcome"]
                    if promo: rrec["reaped"] = orec["reaped"]
                    rrec.update({f: orec[f] for f in ("kind", "repo", "ticket", "pr", "head", "thread", "item", "attempt", "title", "outcome") if rrec[f] is None and orec[f] is not None})
                aliases.update({(t, v): rk for t, v in (("a", ev_exp), ("i", ev["item"]), ("t", ev["thread"])) if v not in (None, "")})
                if ev["thread"] and (name in ("enqueued", "attempt_started", "launched") or ev["thread"] not in cur_thr): cur_thr[ev["thread"]] = rk
                rrec.update({f: v for f, v in (("kind", kind), ("repo", repo), ("ticket", ticket), ("pr", pr), ("head", head), ("thread", ev["thread"]), ("item", ev["item"]), ("attempt", att)) if v is not None})
                if isinstance(d.get("title"), str) and d["title"]: rrec["title"] = d["title"]
                if name == "enqueued" and rrec["status"] not in ("running", "ended", "reaped"): rrec["status"] = "queued"
                elif name in ("attempt_started", "launched"):
                    if rrec["status"] not in ("ended", "dropped", "failed", "reaped"): rrec["status"] = "running"
                    sc = st if (st := _finite(d.get("started"))) is not None and st <= ts else ts
                    if rrec["started_ts"] is None or sc < rrec["started_ts"]: rrec["started_ts"] = sc
                elif name in ("attempt_ended", "job_ended", "thread_ended", "thread_archived"):
                    out_s = str(d.get("status") or d.get("outcome") or ("archived" if name == "thread_archived" else "")).lower()
                    rrec["status"], rrec["ended_ts"] = "ended", ts if rrec["ended_ts"] is None else max(rrec["ended_ts"], ts)
                    if out_s and not (name == "job_ended" and rrec["outcome"] in _FAILED_OUTCOMES): rrec["outcome"] = out_s
                    if out_s in ("completed", "finished", "interrupted", "failed", "stopped", "cancelled", "rolled_back", "archived", "cut"):
                        ended.update({(t, v): idx for t, v in (("t", rrec["thread"]), ("a", rrec["attempt"] if isinstance(rrec["attempt"], str) else None), ("i", rrec["item"] if isinstance(rrec["item"], int) else None)) if v is not None})
                    if out_s in _FAILED_OUTCOMES and ev["actor"] != "ticket":
                        if wt := _work_target_key(ev, rrec): rec_fail(wt, rrec)
                        if rrec["repo"] and rrec["ticket"] is not None and rrec["kind"] == "build": daily_fails.setdefault((rrec["repo"].lower(), rrec["ticket"], int(ts // 86400)), set()).add(rk)
                elif name in ("dropped", "launch_failed"):
                    rrec.update(status="dropped" if name == "dropped" else "failed", ended_ts=ts, outcome=name)
                    ended.update({(t, v): idx for t, v in (("a", rrec["attempt"] if isinstance(rrec["attempt"], str) else None), ("i", rrec["item"] if isinstance(rrec["item"], int) else None)) if v is not None})
                    if wt := _work_target_key(ev, rrec): rec_fail(wt, rrec)
                elif name == "run_reaped": rrec.update(status="reaped", reaped=True, ended_ts=ts)

        if name == "claim":
            cid, act = str(d["claim_id"]), str(d["action"])
            cm = claims.setdefault(cid, {"ev": ev, "acq": -1, "th_seq": -1, "th_val": None, "held": None}); cm["ev"] = ev
            if act == "acquire" and repo_l and ticket is not None: claim_cur[(repo_l, ticket)] = cid; cm.update(acq=idx, th_seq=idx, th_val=d.get("thread"), held=hs if (hs := _finite(d.get("held_since"))) is not None else ts); rel_claims.discard(cid)
            elif act == "handover":
                if d.get("thread") != cm["th_val"]: cm["th_seq"], cm["th_val"] = idx, d.get("thread")
                if cm["held"] is None: cm["held"] = hs if (hs := _finite(d.get("held_since"))) is not None else ts
            elif act == "release": rel_claims.add(cid)
        elif name == "claim_released":
            if isinstance(rc := d.get("claim_id"), str) and rc: rel_claims.add(rc)
            elif repo_l and ticket is not None and (prev := claim_cur.get((repo_l, ticket))): rel_claims.add(prev)

    active_cids = set(claim_cur.values()); pre_claims: list[ClaimToFree] = []; active_claims: list[dict[str, Any]] = []
    for cid, cm in claims.items():
        cev = cm["ev"]; cd = cev["data"]; act = str(cd["action"])
        if cid in rel_claims or act == "release" or (act == "stuck" and "hint" in cd): continue
        crepo, cticket, owner = cev["repo"] or "", cev["ticket"] or 0, str(cd["owner"])
        cpr = cd["pr"] if type(cd.get("pr")) is int else _claim_owner_pr(owner, crepo.lower())
        if cid in active_cids: active_claims.append({"cid": cid, "repo": crepo, "ticket": cticket, "owner": owner, "thread": cd["thread"] if isinstance(cd.get("thread"), str) and cd["thread"] else None, "pr": cpr, "exp": float(cd["expires_at"]), "acq": cm["acq"], "th_seq": cm["th_seq"], "held": cm["held"] if cm["held"] is not None else cev["ts"]})
        else: pre_claims.append(ClaimToFree(cid, crepo, cticket, owner, "superseded", cd.get("thread") if isinstance(cd.get("thread"), str) else None, cpr))
    return {"is_view": False, "runs": runs, "cur_thr": cur_thr, "reaped_keys": reaped_keys, "archived": archived, "prs": prs, "tickets": tickets, "ticket_open_prs": ticket_open_prs, "early_end": early_end, "daily_fails": daily_fails, "target_fails": target_fails, "target_reaped": target_reaped, "learned_limits": learned_limits, "unk": tuple(unk), "pre_claims": pre_claims, "active_claims": active_claims, "ended": ended}

def dead(state: Any, now: float) -> ReapPlan:
    """FR7: find dead, silent, looping, or finished-without-PR runs and claims to free from state alone."""
    now_f = _finite(now)
    if now_f is None or now_f < 0: raise ValueError(f"now must be a non-negative finite number, got {now!r}")
    raw_events, opts = _parse_state(state)
    ctx = _fold_views(state, now_f) if raw_events is None else _fold_events(raw_events, now_f)
    is_view, cur_thr, reaped_keys, prs, tickets = ctx["is_view"], ctx["cur_thr"], ctx["reaped_keys"], ctx["prs"], ctx["tickets"]
    limits, activity, excluded, harness_only, no_pr_grace = opts["limits"], opts["activity"], opts["excluded"], opts["harness_only"], opts["no_pr_grace"]
    dead_runs: list[DeadRun] = []; warnings: list[dict[str, Any]] = []; flagged_ids: set[str] = set(); flagged_threads: dict[str, str] = {}; flagged_items: dict[int, str] = {}; claim_to_run: dict[str, str] = {}

    def matching_claims(rrec: Mapping[str, Any]) -> tuple[str, ...]:
        if is_view: return ()
        r_thr, r_id, r_item = rrec.get("thread"), str(rrec.get("run_id") or ""), rrec.get("item")
        r_id_l, owns_thr = r_id.lower(), isinstance(r_thr, str) and bool(r_thr) and cur_thr.get(r_thr) in (None, r_id)
        return tuple(c["cid"] for c in ctx["active_claims"] if (r_id_l and c["owner"].partition(" (coordq #")[0].lower() == r_id_l) or (owns_thr and c["thread"] == r_thr) or (isinstance(r_item, int) and _owner_coordq_item(c["owner"]) == r_item))

    def flag(rrec: Mapping[str, Any], cat: str, rsn: str, act: str, *, age: float | None = None, sil: float | None = None, cids: tuple[str, ...] = ()) -> None:
        rid = str(rrec["run_id"])
        if rid in flagged_ids: return
        dr = DeadRun(rid, cat, rsn, act, rrec.get("repo"), rrec.get("ticket"), rrec.get("pr"), rrec.get("head"), rrec.get("thread"), rrec.get("attempt"), rrec.get("kind"), None if age is None else round(age, 3), None if sil is None else round(sil, 3), cids)
        flagged_ids.add(rid); dead_runs.append(dr)
        if dr.thread and cur_thr.get(dr.thread) in (None, rid): flagged_threads[dr.thread] = rid
        if isinstance(rrec.get("item"), int): flagged_items[rrec["item"]] = rid
        for cid in cids: claim_to_run[cid] = rid

    day_now, archived = int(now_f // 86400), ctx.get("archived", ())
    for rk, rrec in ctx["runs"].items():
        if rrec["reaped"] or rk in reaped_keys or (rrec["thread"] and rrec["thread"] in archived): continue
        thr = rrec["thread"]; obs = activity.get(rk) or (activity.get(thr) if thr and (is_view or cur_thr.get(thr) in (None, rk)) else None) or {}
        br, title, repo = obs.get("branch"), rrec["title"] or _nonempty(obs.get("title")), rrec["repo"]
        if (repo and repo.lower() in excluded) or (title and _EXEMPT_TITLE_RE.search(title)) or (isinstance(br, str) and br.startswith("herdr/")) or any(obs.get(k) for k in ("pinned", "blockedOnThreadWait", "pendingBackgroundTasks", "waiting_heavy")): continue
        st, ticket, pr, head, kind = rrec["status"], rrec["ticket"], rrec["pr"], rrec["head"], rrec["kind"]
        repo_l, cids = (repo.lower() if isinstance(repo, str) and repo else None), matching_claims(rrec)

        if st in ("running", "queued"):
            if is_view and rrec["started_ts"] is None: continue
            age: float | None = max(0.0, now_f - rrec["started_ts"] - max(0.0, _finite(obs.get("paused_seconds")) or 0.0)) if is_view else None
            if st == "running" and rrec["started_ts"] is not None:
                eff: Mapping[str, Any] = obs if (orid := _nonempty(obs.get("run_id"))) is None or orid == rk else MappingProxyType({})
                age = max(0.0, now_f - float(rrec["started_ts"]) - max(0.0, _finite(eff.get("paused_seconds")) or 0.0))
                if age > WARN_SECONDS: warnings.append({"run_id": rk, "reason": "mis_sized", "age_seconds": round(age, 1)})
                sil: float | None = max(0.0, es) if (es := _finite(eff.get("effective_silence_seconds"))) is not None else (None if (la := _finite(eff.get("last_activity_ts"))) is None else max(0.0, now_f - la - max(0.0, _finite(eff.get("item_paused_seconds")) or 0.0)))
                cmd_k = _nonempty(eff.get("command_kind")) if eff.get("progress_verified") is True and eff.get("workspace_observable", True) is not False else None
                cut, rsn, _, _ = cut_decision(age, sil, bool(eff.get("tool_in_progress")), kind=cmd_k, limits=limits)
                if cut: flag(rrec, "no_progress", rsn, "release", age=age, sil=sil, cids=cids); continue
            if repo_l and pr is not None and (not is_view or head) and (p := prs.get((repo_l, pr))) is not None:
                grace = 0.0 if kind in ("gate", "review") or st == "queued" else SUPERSEDED_GRACE_SECONDS
                if (pst := p["status"]) is not None and now_f - (pst[1] if pst[1] is not None else rrec["started_ts"]) >= grace: flag(rrec, "superseded", f"pr_{pst[0]}", "settle", age=age, cids=cids); continue
                if head and (lh := p["head"]) is not None and not _same_head(head, lh[0]) and now_f - (lh[1] if lh[1] is not None else rrec["started_ts"]) >= grace: flag(rrec, "superseded", "head_moved", "settle", age=age, cids=cids); continue
                if st == "running" and rrec["started_ts"] is not None and (rc := p["cap"]) is not None and kind in ("fix", "gate") and (rc[0] is None or _same_head(head, rc[0])) and rrec["started_ts"] <= rc[1] and (kind != "gate" or not any(_same_head(head, vh) for vh in p["verdicts"])): flag(rrec, "looping", "round_cap", "park", age=age, cids=cids); continue
            if st == "running" and repo_l and ticket is not None and kind == "build" and (trec := tickets.get((repo_l, ticket))) is not None:
                att_n = _att_num(rk, rrec["attempt"])
                if not is_view and trec["stage"] in ("closed", "abandoned", "merged") and now_f - (trec["closed_ts"] if trec["closed_ts"] > -math.inf else trec["last_progress_ts"]) >= SUPERSEDED_GRACE_SECONDS: flag(rrec, "superseded", "ticket_closed", "settle", age=age, cids=cids)
                elif isinstance(trec["attempt"], int) and att_n is not None and trec["attempt"] > att_n: flag(rrec, "superseded", "newer_attempt", "settle", age=age, cids=cids)
        elif st == "ended" or (not is_view and st in ("dropped", "failed")):
            out_s = str(rrec["outcome"] or "")
            if thr and len(ctx.get("early_end", {}).get(thr, ())) >= EARLY_END_LOOP_CAP: flag(rrec, "looping", "early_end_loop", "park", cids=cids); continue
            if kind == "build" and repo_l and ticket is not None:
                tkey = (repo_l, ticket); trec = tickets.get(tkey); att_n = _att_num(rk, rrec["attempt"])
                if trec is not None and (trec["stage"] in ("closed", "abandoned", "merged") or (is_view and trec["merged_ts"] is not None) or (isinstance(trec["attempt"], int) and att_n is not None and trec["attempt"] > att_n) or (not is_view and trec["open_attempt_ts"] is None and not cids and out_s not in _FAILED_OUTCOMES)): continue
                if ctx["ticket_open_prs"].get(tkey) or (not is_view and tkey in opts["extra_open_prs"]): continue
                df, is_fail = len(ctx.get("daily_fails", {}).get((repo_l, ticket, day_now), ())), out_s in _FAILED_OUTCOMES or st in ("dropped", "failed")
                if is_fail or rrec["ended_ts"] is not None:
                    ll = ctx.get("learned_limits", {}); raw_g = no_pr_grace if no_pr_grace is not None else ll.get((trec["task_type"] if trec else None) or "", ll.get("", DEFAULT_NO_PR_GRACE))
                    grace = raw_g if no_pr_grace is not None else min(MAX_NO_PR_GRACE, max(MIN_NO_PR_GRACE, raw_g))
                    ref_ts = 0.0 if rrec["ended_ts"] is None else max(rrec["ended_ts"], trec["last_progress_ts"] if trec else 0.0)
                    if is_fail or now_f - ref_ts > grace:
                        cat, rsn = ("looping", "relaunch_cap") if df >= DAILY_RELAUNCH_CAP else ("finished_no_pr", f"run_{out_s or st}" if is_fail else "finished_without_pr")
                        flag(rrec, cat, rsn, "park" if df >= DAILY_RELAUNCH_CAP or repo_l in harness_only else "relaunch", sil=None if (is_fail or is_view) else now_f - ref_ts, cids=cids)
            elif not is_view and out_s in ("interrupted", "stopped"): flag(rrec, "terminal_dead", f"run_{out_s}", "release", cids=cids)

    for wt, (seen_r, last) in ctx.get("target_fails", {}).items():
        if wt in ctx["target_reaped"] or len(seen_r) < LOOP_FAILURE_CAP: continue
        if wt[0] == "pr" and (p := prs.get((wt[1][1], wt[1][2]))) is not None and (p["status"] is not None or (p["head"] is not None and not _same_head(last.get("head"), p["head"][0]))): continue
        if wt[0] == "ticket" and (trec := tickets.get(wt[1])) is not None and trec["stage"] in ("closed", "abandoned", "merged"): continue
        if str(last["run_id"]) not in reaped_keys and str(last["run_id"]) not in flagged_ids: flag(last, "looping", "retry_loop", "park", cids=matching_claims(last))
    for skey, ticks in opts["stall_ticks"].items():
        if ticks >= STALL_CAP and skey not in reaped_keys and skey not in flagged_ids: flagged_ids.add(skey); dead_runs.append(DeadRun(skey, "looping", "stall_cap", "park"))

    claims_to_free: list[ClaimToFree] = list(ctx["pre_claims"]); all_reaped_l = {k.lower(): k for k in (flagged_ids | reaped_keys)}
    for c in ctx["active_claims"]:
        cid, crepo, cticket, owner, cthr, cpr, exp = c["cid"], c["repo"], c["ticket"], c["owner"], c["thread"], c["pr"], c["exp"]
        crepo_l, own_b, iid, is_tk = (crepo.lower() if crepo else ""), owner.partition(" (coordq #")[0], _owner_coordq_item(owner), owner.lower().startswith("ticket:")
        tk_r = tickets.get((crepo_l, cticket)) if crepo_l and cticket is not None else None
        if is_view:
            fm_ts = tk_r["merged_ts"] if tk_r else None
            pr_m = (cpr is not None and (p := prs.get((crepo_l, cpr))) is not None and p["status"] is not None and p["status"][0] == "merged") or (not is_tk and cpr is None and cticket is not None and (p := prs.get((crepo_l, cticket))) is not None and p["status"] is not None and p["status"][0] == "merged")
            linked = own_b if own_b in flagged_ids else (flagged_threads.get(cthr) if isinstance(cthr, str) else (flagged_items.get(iid) if iid is not None else None))
            c_rsn: str | None = "lease_expired" if exp is not None and exp <= now_f else ("pr_merged" if pr_m or (is_tk and fm_ts is not None and now_f - fm_ts >= PARTIAL_MERGE_GRACE) else ("ticket_closed" if tk_r and tk_r["stage"] in ("closed", "abandoned") else ("run_reaped" if linked is not None else None)))
        else:
            acq, th_s, held, ended = c["acq"], c["th_seq"], c["held"], ctx["ended"]; tm = tk_r["merged"] if tk_r else None
            tk_mr = tm is not None and tm[0] > acq and (tm[3] or now_f - tm[1] >= PARTIAL_MERGE_GRACE)
            pr_mr = (cpr is not None and (p := prs.get((crepo_l, cpr))) is not None and p["merged_seq"] > acq) or (not is_tk and cpr is None and (p := prs.get((crepo_l, cticket))) is not None and p["merged_seq"] > acq)
            linked = claim_to_run.get(cid) or all_reaped_l.get(own_b.lower()) or (flagged_threads.get(cthr) if cthr else None) or (flagged_items.get(iid) if iid is not None else None)
            c_rsn = "pr_merged" if pr_mr or (is_tk and tk_mr) else ("ticket_closed" if (tk_r["closed_ts"] if tk_r else -math.inf) >= held else ("thread_completed" if not is_tk and ((cthr is not None and ended.get(("t", cthr), -1) > th_s) or ended.get(("a", own_b), -1) > acq or (iid is not None and ended.get(("i", iid), -1) > acq)) else ("lease_expired" if exp <= now_f else ("run_reaped" if linked is not None else None))))
        if c_rsn is not None: claims_to_free.append(ClaimToFree(cid, crepo, cticket, owner, c_rsn, cthr, cpr, linked))
    return ReapPlan(tuple(dead_runs), tuple(claims_to_free), _build_events(dead_runs, claims_to_free, now_f), ctx["unk"], tuple(warnings))
