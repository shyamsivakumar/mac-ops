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
PARTIAL_MERGE_GRACE = 10.0
STALL_CAP, LOOP_FAILURE_CAP, DAILY_RELAUNCH_CAP, EARLY_END_LOOP_CAP = 3, 3, 2, 2

_TICKET_ATT_RE = re.compile(r"^ticket:([^#:\s]+)#(\d+):a(\d+)$")
_HEADED_ATT_RE = re.compile(r"^(gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::.*)?$")
_CLAIM_OWNER_PR_RE = re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")
_HEX_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_RETRY_SUFFIX_RE = re.compile(r"(?::(?:[a-z0-9._-]+:)?retry\d*)+$", re.I)
_COORDQ_ITEM_RE = re.compile(r"\(coordq #(\d+)\)\s*$")
_EXEMPT_TITLE_RE = re.compile(r"ascend|herdr|coordinator|staging test and promote", re.I)

_CLAIM_ACTIONS = frozenset("acquire handover stuck release".split())
_MERGED_EVENTS = frozenset("merged merged_outside_lane partial_merged".split())
_CLOSED_EVENTS = frozenset("ticket_closed issue_already_closed ticket_abandoned".split())
_TERMINAL_OUTCOMES = frozenset("completed finished interrupted failed stopped cancelled rolled_back archived cut".split())
_FAILED_OUTCOMES = frozenset("failed interrupted stopped cut".split())
_RUN_EVENTS = frozenset("enqueued attempt_started launched attempt_ended job_ended thread_ended thread_archived dropped launch_failed run_reaped".split())
_AUTHORITATIVE_HEAD_EVENTS = frozenset("pr_opened pr_updated pr_new_head gate_queued scope_checked merged merged_outside_lane partial_merged".split())
_REOPEN_EXPLICIT_HEAD_EVENTS = frozenset("pr_opened pr_updated pr_new_head".split())
KNOWN_EVENTS: frozenset[str] = frozenset((
    "launch_deferred resend_no_thread "  # old-harness kinds added 2026-12-07; recorded, never acted on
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
    "wait_source_unreadable worker_timeout claim_released gate review fix merge_hold pr_opened pr_updated pr_new_head "
    "pr_closed ticket_stage run_reaped decision_raised limit_learned start_refused"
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
    claim_id: str; repo: str | None; ticket: int | None; owner: str; reason: str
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
    try: f = float(val)
    except OverflowError: return None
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

def _same_head(a: str | None, b: str | None) -> bool:
    if not a or not b: return False
    al, bl = a.lower(), b.lower()
    if al == bl: return True
    if _HEX_SHA_RE.fullmatch(al) and _HEX_SHA_RE.fullmatch(bl):
        return al.startswith(bl) or bl.startswith(al)
    return False

def _parse_attempt_meta(att: Any) -> dict[str, Any]:
    if not isinstance(att, str) or not att: return {}
    if m := _TICKET_ATT_RE.match(att):
        return {"kind": "build", "repo": m.group(1), "ticket": int(m.group(2)), "attempt_num": int(m.group(3))}
    if m := _HEADED_ATT_RE.match(att):
        k = {"prereview-fix": "fix", "prereview": "review", "vote": "gate"}.get(m.group(1), m.group(1))
        return {"kind": k, "repo": m.group(2), "pr": int(m.group(3)), "head": m.group(4)}
    return {}

def _claim_owner_pr(owner: str, repo_l: str) -> int | None:
    m = _CLAIM_OWNER_PR_RE.match(owner.partition(" (coordq #")[0])
    return int(m.group(2)) if m and m.group(1).lower() == repo_l else None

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

def _valid_claim_released(repo: str | None, ticket: int | None, data: Mapping[str, Any]) -> bool:
    raw_cid = data.get("claim_id")
    if raw_cid is not None: return isinstance(raw_cid, str) and bool(raw_cid.strip())
    return bool(repo) and ticket is not None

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
    if ev in ("attempt_ended", "job_ended", "thread_ended"):
        sv, ov = data.get("status"), data.get("outcome")
        if (sv is not None and not isinstance(sv, str)) or (ov is not None and not isinstance(ov, str)):
            return err("bad_status", ev)
        if not (_nonempty(sv) or _nonempty(ov)):
            return err("bad_status", ev)
    if ev == "claim" and not _valid_claim(strs["repo"], ticket, data): return err("bad_claim_payload", ev)
    if ev == "claim_released" and not _valid_claim_released(strs["repo"], ticket, data): return err("bad_claim_payload", ev)
    if ev == "run_reaped" and not (_nonempty(data.get("run_id")) or _nonempty(attempt) or _nonempty(strs["thread"])):
        return err("bad_reap_payload", ev)
    return {"ts": ts, "event": ev, "actor": strs["actor"], "repo": strs["repo"], "ticket": ticket, "pr": pr,
            "head": strs["head"], "thread": strs["thread"], "item": item, "attempt": attempt,
            "kind": strs["kind"], "model": strs["model"], "data": data}, None

def _explicit_attempt_id(ev: Mapping[str, Any], repo: str | None, ticket: int | None) -> str | None:
    att = ev["attempt"]
    if isinstance(att, str) and att: return att
    if isinstance(att, int) and repo and ticket is not None: return f"ticket:{repo}#{ticket}:a{att}"
    return None

def _work_target_key(ev: Mapping[str, Any], rec: Mapping[str, Any] | None = None) -> tuple[str, Any] | None:
    src = rec or ev
    meta = _parse_attempt_meta(ev.get("attempt") or src.get("attempt"))
    kind, repo = ev.get("kind") or src.get("kind") or meta.get("kind"), ev.get("repo") or src.get("repo") or meta.get("repo")
    pr = ev.get("pr") if ev.get("pr") is not None else (src.get("pr") or meta.get("pr"))
    head = ev.get("head") or src.get("head") or meta.get("head")
    ticket = ev.get("ticket") if ev.get("ticket") is not None else (src.get("ticket") or meta.get("ticket"))
    if repo and pr is not None and head: return ("pr", (kind or "run", repo.lower(), pr, head.lower()[:7]))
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
    obs_run = _nonempty(obs.get("run_id"))
    eff_obs: Mapping[str, Any] = obs if obs_run is None or obs_run == str(rrec["run_id"]) else MappingProxyType({})
    age = max(0.0, now - float(rrec["started_ts"]) - max(0.0, _finite(eff_obs.get("paused_seconds")) or 0.0))
    if age > WARN_SECONDS: warnings.append({"run_id": str(rrec["run_id"]), "reason": "mis_sized", "age_seconds": round(age, 1)})
    eff_sil = _finite(eff_obs.get("effective_silence_seconds"))
    if eff_sil is not None:
        silence: float | None = max(0.0, eff_sil)
    else:
        last_act = _finite(eff_obs.get("last_activity_ts"))
        silence = None if last_act is None else max(0.0, now - last_act - max(0.0, _finite(eff_obs.get("item_paused_seconds")) or 0.0))
    can_use_learned = eff_obs.get("progress_verified") is True and eff_obs.get("workspace_observable", True) is not False
    cmd_kind = _nonempty(eff_obs.get("command_kind")) if can_use_learned else None
    should_cut, cut_reason, _, _ = cut_decision(age, silence, bool(eff_obs.get("tool_in_progress")), kind=cmd_kind, limits=limits)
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

    open_pr_ci = {(str(k[0]).lower(), k[1]): v for k, v in open_prs.items() if isinstance(k, tuple) and len(k) == 2}
    merged_pr_ci = {(str(k[0]).lower(), k[1]): v for k, v in merged_prs.items() if isinstance(k, tuple) and len(k) == 2}
    closed_pr_ci = {(str(k[0]).lower(), k[1]): v for k, v in closed_prs.items() if isinstance(k, tuple) and len(k) == 2}
    tickets_ci = {(str(k[0]).lower(), k[1]): v for k, v in tickets_map.items() if isinstance(k, tuple) and len(k) == 2}
    open_tk_prs = {(k[0], tk) for k, pv in open_pr_ci.items() if isinstance((tk := _attr(pv, "ticket")), int) and not isinstance(tk, bool)}
    full_merged_tks = {(k[0], tk): _finite(_attr(pv, "merged_ts")) or _finite(_attr(pv, "last_ts")) or 0.0
                       for k, pv in merged_pr_ci.items() if isinstance((tk := _attr(pv, "ticket")), int) and not isinstance(tk, bool) and not _attr(pv, "partial")}

    # Track already-reaped runs & newest thread owner so stale views never re-emit or steal claims
    already_reaped: set[str] = set()
    thread_latest_run: dict[str, tuple[float, str]] = {}
    for rid, rv in runs_map.items():
        run_id = str(_attr(rv, "run_id") or rid)
        started_v = _finite(_attr(rv, "started_ts")) or _finite(_attr(rv, "last_ts")) or 0.0
        if started_v > now: continue
        if str(_attr(rv, "status") or "") == "reaped": already_reaped.add(run_id)
        if isinstance((th := _attr(rv, "thread")), str) and th:
            if th not in thread_latest_run or started_v >= thread_latest_run[th][0]: thread_latest_run[th] = (started_v, run_id)

    dead_runs: list[DeadRun] = []; warnings: list[dict[str, Any]] = []
    reaped_ids: set[str] = set(already_reaped); flagged_ids: set[str] = set()
    flagged_threads: dict[str, str] = {}; flagged_items: dict[int, str] = {}

    for rid, rv in runs_map.items():
        started = _finite(_attr(rv, "started_ts")) or _finite(_attr(rv, "last_ts"))
        if started is not None and started > now: continue
        raw_ended = _finite(_attr(rv, "ended_ts"))
        eff_ended = raw_ended if (raw_ended is not None and raw_ended <= now) else None
        status = str(_attr(rv, "status") or "")
        if status in ("ended", "dropped", "failed") and raw_ended is not None and raw_ended > now:
            status = "running"
        rrec = {
            "run_id": str(_attr(rv, "run_id") or rid), "status": status, "repo": _attr(rv, "repo"),
            "ticket": _attr(rv, "ticket"), "pr": _attr(rv, "pr"), "head": _attr(rv, "head"),
            "thread": _attr(rv, "thread"), "kind": _attr(rv, "kind"), "attempt": _attr(rv, "attempt"),
            "item": _attr(rv, "item"), "started_ts": started, "ended_ts": eff_ended,
            "outcome": str(_attr(rv, "outcome") or ""),
        }
        run_id, repo, ticket, pr, head, thread, kind = (
            rrec["run_id"], rrec["repo"], rrec["ticket"], rrec["pr"], rrec["head"], rrec["thread"], rrec["kind"],
        )
        repo_l = repo.lower() if isinstance(repo, str) and repo else None
        obs = activity.get(run_id) or (activity.get(thread) if thread else None) or {}
        if status == "reaped" or _exempt_run(_nonempty(obs.get("title")), obs, repo, excluded): continue
        dr: DeadRun | None = None
        if status in ("running", "queued") and started is not None:
            age_v = max(0.0, now - started - max(0.0, _finite(obs.get("paused_seconds")) or 0.0))
            if status == "running": dr, age_v = _eval_running(rrec, now, obs, limits, (), warnings)
            if dr is None and repo_l and pr is not None and head:
                pkey = (repo_l, pr)
                pv = open_pr_ci.get(pkey)
                cur_h = _attr(pv, "head") if pv is not None else None
                if pkey in merged_pr_ci or pkey in closed_pr_ci or (cur_h and not _same_head(head, cur_h)):
                    grace = 0.0 if kind in ("gate", "review") or status == "queued" else SUPERSEDED_GRACE_SECONDS
                    moved_at = _finite(_attr(pv or merged_pr_ci.get(pkey) or closed_pr_ci.get(pkey), "last_ts")) or started
                    if now - moved_at >= grace:
                        rsn = "pr_merged" if pkey in merged_pr_ci else ("pr_closed" if pkey in closed_pr_ci else "head_moved")
                        dr = _make_dead(rrec, "superseded", rsn, "settle", age=age_v)
            if dr is None and status == "running" and repo_l and ticket is not None and kind == "build":
                tv = tickets_ci.get((repo_l, ticket))
                t_att = _attr(tv, "attempt")
                att_num = _parse_attempt_meta(run_id).get("attempt_num") or (rrec["attempt"] if isinstance(rrec["attempt"], int) else None)
                if isinstance(t_att, int) and att_num is not None and t_att > att_num:
                    dr = _make_dead(rrec, "superseded", "newer_attempt", "settle", age=age_v)
        elif status == "ended" and kind == "build" and repo_l and ticket is not None:
            tv = tickets_ci.get((repo_l, ticket))
            tstage = str(_attr(tv, "stage") or "started")
            t_att = _attr(tv, "attempt")
            att_num = _parse_attempt_meta(run_id).get("attempt_num") or (rrec["attempt"] if isinstance(rrec["attempt"], int) else None)
            is_done = tstage in ("closed", "abandoned", "merged") or (repo_l, ticket) in full_merged_tks or (isinstance(t_att, int) and att_num is not None and t_att > att_num)
            if not is_done and (repo_l, ticket) not in open_tk_prs:
                grace = no_pr_grace if no_pr_grace is not None else DEFAULT_NO_PR_GRACE
                if rrec["outcome"] in _FAILED_OUTCOMES or (eff_ended is not None and now - eff_ended > grace):
                    dr = _make_dead(rrec, "finished_no_pr", f"run_{rrec['outcome']}" if rrec["outcome"] in _FAILED_OUTCOMES else "finished_without_pr",
                                    "park" if repo_l in harness_only else "relaunch")
        if dr is not None:
            dead_runs.append(dr); reaped_ids.add(run_id); flagged_ids.add(run_id)
            if thread and thread_latest_run.get(thread, (0.0, run_id))[1] == run_id: flagged_threads[thread] = run_id
            if isinstance(rrec["item"], int): flagged_items[rrec["item"]] = run_id

    for skey, ticks in stall_ticks.items():
        if ticks >= STALL_CAP and skey not in reaped_ids:
            dead_runs.append(DeadRun(skey, "looping", "stall_cap", "park")); reaped_ids.add(skey); flagged_ids.add(skey)

    claims_to_free: list[ClaimToFree] = []; seen_cids: set[str] = set()
    claims_by_cid = {str(_attr(cv, "claim_id") or ""): cv for cv in claims_map.values() if _attr(cv, "claim_id")}
    for cid, reason in stale_map.items():
        if isinstance(cid, str) and cid and cid not in seen_cids:
            seen_cids.add(cid)
            cv = claims_by_cid.get(cid)
            claims_to_free.append(ClaimToFree(
                cid, _nonempty(_attr(cv, "repo")) if cv is not None else None,
                _attr(cv, "ticket") if cv is not None and type(_attr(cv, "ticket")) is int else None,
                str(_attr(cv, "owner") or "") if cv is not None else "", str(reason),
                _attr(cv, "thread") if cv is not None else None, _attr(cv, "pr") if cv is not None else None,
            ))
    for cv in claims_map.values():
        cid = str(_attr(cv, "claim_id") or "")
        if not cid or cid in seen_cids: continue
        crepo, cticket = _nonempty(_attr(cv, "repo")), _attr(cv, "ticket") if type(_attr(cv, "ticket")) is int else None
        crepo_l, owner, cthr, cpr = (crepo.lower() if crepo else ""), str(_attr(cv, "owner") or ""), _attr(cv, "thread"), _attr(cv, "pr")
        own_base, item_id, is_tk = owner.partition(" (coordq #")[0], _owner_coordq_item(owner), owner.lower().startswith("ticket:")
        exp = _finite(_attr(cv, "expires_at"))
        fm_ts = full_merged_tks.get((crepo_l, cticket)) if (crepo_l and cticket is not None) else None
        linked_run: str | None = (
            own_base if own_base in flagged_ids else flagged_threads.get(cthr) if isinstance(cthr, str) else flagged_items.get(item_id) if item_id is not None else None
        )
        claim_rsn: str | None = (
            "lease_expired" if exp is not None and exp <= now
            else "pr_merged" if (cpr is not None and (crepo_l, cpr) in merged_pr_ci) or (not is_tk and cpr is None and cticket is not None and (crepo_l, cticket) in merged_pr_ci) or (is_tk and fm_ts is not None and now - fm_ts >= PARTIAL_MERGE_GRACE)
            else "ticket_closed" if (crepo_l and cticket is not None and str(_attr(tickets_ci.get((crepo_l, cticket)), "stage") or "") in ("closed", "abandoned"))
            else "run_reaped" if linked_run is not None else None
        )
        if claim_rsn is not None:
            seen_cids.add(cid); claims_to_free.append(ClaimToFree(cid, crepo, cticket, owner, claim_rsn, cthr, cpr, linked_run))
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

    # Coerce, preserve unknowns, filter to <= now, and stable-sort chronologically by (ts, input_index)
    unk: list[dict[str, Any]] = list(getattr(raw_events, "unknown", ()))
    ordered: list[tuple[float, int, dict[str, Any]]] = []
    for orig_idx, raw in enumerate(raw_events):
        ev, issue = _coerce_event(raw, orig_idx)
        if issue is not None or ev is None:
            if issue is not None: unk.append(issue)
            continue
        if ev["ts"] <= now_f:
            ordered.append((ev["ts"], orig_idx, ev))
    ordered.sort(key=lambda row: (row[0], row[1]))

    runs: dict[str, dict[str, Any]] = {}; run_aliases: dict[tuple[str, Any], str] = {}
    current_thread_run: dict[str, str] = {}; reaped_keys: set[str] = set(); archived_threads: set[str] = set()
    pr_latest_head: dict[tuple[str, int], tuple[str, float]] = {}; pr_seen_heads: dict[tuple[str, int], list[str]] = {}
    pr_verdict_heads: dict[tuple[str, int], list[str]] = {}
    pr_status: dict[tuple[str, int], tuple[str, float]] = {}; pr_round_cap: dict[tuple[str, int], tuple[str | None, float]] = {}
    ticket_state: dict[tuple[str, int], dict[str, Any]] = {}; ticket_open_prs: dict[tuple[str, int], set[int]] = {}
    pr_to_ticket: dict[tuple[str, int], int] = {}; target_failures: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    counted_target_runs: dict[tuple[str, Any], set[str]] = {}; target_reaped: set[tuple[str, Any]] = set()
    early_end_incidents: dict[str, list[tuple[float, str]]] = {}
    ticket_daily_fail_runs: dict[tuple[str, int, int], set[str]] = {}
    claim_latest: dict[str, tuple[dict[str, Any], int]] = {}; claim_current: dict[tuple[str, int], str] = {}
    claim_acq_seq: dict[str, int] = {}; claim_th_seq: dict[str, int] = {}; claim_th_val: dict[str, Any] = {}
    claim_held_since: dict[str, float] = {}; released_claims: set[str] = set()
    pr_merged_seq: dict[tuple[str, int], int] = {}; ticket_merged: dict[tuple[str, int], tuple[int, float, int | None, bool]] = {}
    closed_ts: dict[tuple[str, int], float] = {}; ended_threads: dict[str, int] = {}
    ended_attempts: dict[str, int] = {}; ended_items: dict[int, int] = {}; learned_claim_limits: dict[str, float] = {}

    def ensure_ticket(repo_s: str, tk: int) -> dict[str, Any]:
        return ticket_state.setdefault((repo_s.lower(), tk), {
            "repo": repo_s, "ticket": tk, "stage": "todo", "attempt": 0, "open_attempt_ts": None,
            "saved_open_attempt_ts": None, "merged_by_pr": None, "task_type": None, "last_progress_ts": 0.0,
        })

    def record_target_fail(wt: tuple[str, Any], rrec: Mapping[str, Any], ts_v: float, out_s: str) -> None:
        rid = str(rrec["run_id"])
        seen = counted_target_runs.setdefault(wt, set())
        if rid in seen: return
        seen.add(rid)
        target_failures.setdefault(wt, []).append({**rrec, "ts": ts_v, "outcome": out_s})

    for idx, (ts, _, ev) in enumerate(ordered):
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
            for rk_val in (d.get("run_id"), ev["attempt"]):
                if isinstance(rk_val, str) and rk_val: reaped_keys.add(rk_val)
            if ev["thread"] and not (_nonempty(d.get("run_id")) or _nonempty(ev["attempt"])):
                reaped_keys.add(f"thread:{ev['thread']}")
            if repo_l and ticket is not None and (trec := ticket_state.get((repo_l, ticket))):
                ev_att = ev["attempt"] if isinstance(ev["attempt"], int) else _parse_attempt_meta(d.get("run_id") or ev["attempt"]).get("attempt_num")
                if ev_att is None or trec["attempt"] == 0 or ev_att == trec["attempt"]:
                    trec["open_attempt_ts"] = None
            if wt := _work_target_key(ev): target_reaped.add(wt)

        if repo_l and pr is not None:
            pkey = (repo_l, pr)
            if ticket is not None: pr_to_ticket[pkey] = ticket
            eff_tk = ticket if ticket is not None else pr_to_ticket.get(pkey)
            if name in _MERGED_EVENTS:
                pr_status[pkey], pr_merged_seq[pkey] = ("merged", ts), idx
                pr_round_cap.pop(pkey, None)
                if eff_tk is not None:
                    ticket_open_prs.get((repo_l, eff_tk), set()).discard(pr)
                    trec = ensure_ticket(repo or repo_l, eff_tk)
                    trec["last_progress_ts"] = max(trec["last_progress_ts"], ts)
                    if name == "partial_merged":
                        if trec["stage"] == "merged" and trec.get("merged_by_pr") == pr:
                            trec.update(stage="started", open_attempt_ts=trec.get("saved_open_attempt_ts"), merged_by_pr=None)
                        if (tm := ticket_merged.get((repo_l, eff_tk))) is not None and tm[2] == pr:
                            ticket_merged.pop((repo_l, eff_tk), None)
                    else:
                        ticket_merged[(repo_l, eff_tk)] = (idx, ts, pr, d.get("partial") is False)
                        trec.update(saved_open_attempt_ts=trec["open_attempt_ts"], open_attempt_ts=None, stage="merged", merged_by_pr=pr)
                if head:
                    for k_clr in ("gate", "fix", "check"):
                        wt_clr = ("pr", (k_clr, repo_l, pr, head.lower()[:7]))
                        target_failures.pop(wt_clr, None); counted_target_runs.pop(wt_clr, None)
            elif name == "pr_closed":
                if pr_status.get(pkey, ("", 0.0))[0] != "merged": pr_status[pkey] = ("closed", ts)
                pr_round_cap.pop(pkey, None)
                if eff_tk is not None: ticket_open_prs.get((repo_l, eff_tk), set()).discard(pr)
            elif name == "pr_opened" and pr_status.get(pkey, ("", 0.0))[0] == "closed":
                pr_status.pop(pkey, None)
            if name in _AUTHORITATIVE_HEAD_EVENTS and head:
                seen_hs = pr_seen_heads.setdefault(pkey, [])
                cur_h = pr_latest_head.get(pkey)
                if cur_h is not None and _same_head(cur_h[0], head):
                    if len(head) > len(cur_h[0]): pr_latest_head[pkey] = (head, cur_h[1])
                elif name in _REOPEN_EXPLICIT_HEAD_EVENTS or not any(_same_head(old_h, head) for old_h in seen_hs):
                    pr_latest_head[pkey] = (head, ts)
                    seen_hs.append(head)
                    if eff_tk is not None:
                        trec = ensure_ticket(repo or repo_l, eff_tk)
                        trec["last_progress_ts"] = max(trec["last_progress_ts"], ts)
                        wt_tk = ("ticket", (repo_l, eff_tk))
                        target_failures.pop(wt_tk, None); counted_target_runs.pop(wt_tk, None); target_reaped.discard(wt_tk)
                if eff_tk is not None and pr_status.get(pkey, ("open", 0.0))[0] == "open":
                    ticket_open_prs.setdefault((repo_l, eff_tk), set()).add(pr)
            if name == "gate_finding" and eff_tk is not None and pr_status.get(pkey, ("open", 0.0))[0] == "open":
                ticket_open_prs.setdefault((repo_l, eff_tk), set()).add(pr)
            if name == "round_cap": pr_round_cap[pkey] = (head, ts)
            elif name in ("gate_cap_waived", "recut"): pr_round_cap.pop(pkey, None)
            elif name == "round_cap_extended":
                rc = pr_round_cap.get(pkey)
                if rc is not None and (rc[0] is None or head is None or _same_head(head, rc[0])): pr_round_cap.pop(pkey, None)
            elif name in ("gate_verdict", "gate", "review") and ev["kind"] != "prereview":
                if head: pr_verdict_heads.setdefault(pkey, []).append(head)
                if str(d.get("verdict") or "").upper() == "PASS":
                    rc = pr_round_cap.get(pkey)
                    cur_h = pr_latest_head.get(pkey)
                    if rc is not None and (rc[0] is None or _same_head(head, rc[0]) or (cur_h is not None and _same_head(head, cur_h[0]))):
                        pr_round_cap.pop(pkey, None)
                    if head:
                        wt_g = ("pr", ("gate", repo_l, pr, head.lower()[:7]))
                        target_failures.pop(wt_g, None); counted_target_runs.pop(wt_g, None); target_reaped.discard(wt_g)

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
                att_id = f"ticket:{repo or repo_l}#{ticket}:a{ev_att}" if ev_att is not None else f"ticket:{repo or repo_l}#{ticket}:a{trec['attempt']}"
                if ev_att is None or trec["attempt"] == 0 or ev_att == trec["attempt"]:
                    trec["open_attempt_ts"] = None
                    if st_str in ("failed", "cut", "stalled"):
                        trec["stage"] = "todo"
                        ticket_daily_fail_runs.setdefault((repo_l, ticket, int(ts // 86400)), set()).add(att_id)
                if ev_att is not None and st_str in ("failed", "cut", "superseded", "completed"):
                    reaped_keys.add(att_id)

        if name in ("run_early_end", "resend") and (ek := ev["thread"] or _nonempty(d.get("key")) or _nonempty(ev["attempt"])):
            inc_key = _nonempty(d.get("run")) or _nonempty(d.get("key")) or f"ts:{int(ts)}"
            hist = early_end_incidents.setdefault(ek, [])
            if not any(prev_k == inc_key or (name == "resend" and abs(ts - prev_ts) <= 60.0) for prev_ts, prev_k in hist):
                hist.append((ts, inc_key))

        if name in _RUN_EVENTS:
            ev_explicit = _explicit_attempt_id(ev, repo, ticket)
            rk: str | None = None
            merge_candidates: list[str] = []
            if ev_explicit is not None:
                rk = ev_explicit
                if ("a", ev_explicit) in run_aliases:
                    merge_candidates.append(run_aliases[("a", ev_explicit)])
                if ev["item"] not in (None, "") and ("i", ev["item"]) in run_aliases:
                    cand = run_aliases[("i", ev["item"])]
                    if cand not in merge_candidates and (runs.get(cand, {}).get("explicit_attempt") in (None, ev_explicit)):
                        merge_candidates.append(cand)
                if ev["thread"] and ("t", ev["thread"]) in run_aliases:
                    cand = run_aliases[("t", ev["thread"])]
                    if cand not in merge_candidates and (runs.get(cand, {}).get("explicit_attempt") in (None, ev_explicit)):
                        merge_candidates.append(cand)
            else:
                for tag, val in (("i", ev["item"]), ("t", ev["thread"])):
                    if val not in (None, "") and (tag, val) in run_aliases:
                        cand = run_aliases[(tag, val)]
                        if cand not in merge_candidates: merge_candidates.append(cand)
                if merge_candidates:
                    rk = next((k for k in merge_candidates if not k.startswith(("item:", "thread:"))), merge_candidates[0])
                elif ev["thread"]: rk = f"thread:{ev['thread']}"
                elif ev["item"] not in (None, ""): rk = f"item:{ev['item']}"

            if rk is not None:
                if rk not in runs and merge_candidates and merge_candidates[0].startswith(("item:", "thread:")) and merge_candidates[0] in runs:
                    src_k = merge_candidates.pop(0)
                    moved = runs.pop(src_k); moved["run_id"] = rk; moved["explicit_attempt"] = ev_explicit or moved.get("explicit_attempt"); runs[rk] = moved
                    for ak, av in list(run_aliases.items()):
                        if av == src_k: run_aliases[ak] = rk
                    for tk_th, tv_rk in list(current_thread_run.items()):
                        if tv_rk == src_k: current_thread_run[tk_th] = rk
                rrec = runs.setdefault(rk, {
                    "run_id": rk, "explicit_attempt": ev_explicit, "status": "queued", "kind": None, "repo": None,
                    "ticket": None, "pr": None, "head": None, "thread": None, "item": None, "attempt": None,
                    "title": None, "started_ts": None, "ended_ts": None, "outcome": None, "last_ts": ts, "reaped": False,
                })
                if ev_explicit is not None: rrec["explicit_attempt"] = ev_explicit
                for other in merge_candidates:
                    if other == rk or other not in runs: continue
                    orec = runs[other]
                    if orec.get("explicit_attempt") is not None and rrec.get("explicit_attempt") is not None and orec["explicit_attempt"] != rrec["explicit_attempt"]:
                        continue
                    runs.pop(other)
                    rrec["last_ts"] = max(rrec["last_ts"], orec["last_ts"])
                    if orec.get("started_ts") is not None and (rrec.get("started_ts") is None or orec["started_ts"] < rrec["started_ts"]): rrec["started_ts"] = orec["started_ts"]
                    if orec.get("ended_ts") is not None and (rrec.get("ended_ts") is None or orec["ended_ts"] > rrec["ended_ts"]): rrec["ended_ts"] = orec["ended_ts"]
                    if orec["status"] in ("ended", "dropped", "failed", "reaped") and rrec["status"] in ("queued", "running"):
                        rrec["status"] = orec["status"]
                        if orec.get("outcome"): rrec["outcome"] = orec["outcome"]
                    for fld in ("kind", "repo", "ticket", "pr", "head", "thread", "item", "attempt", "title", "outcome"):
                        if rrec.get(fld) is None and orec.get(fld) is not None: rrec[fld] = orec[fld]
                    for ak, av in list(run_aliases.items()):
                        if av == other: run_aliases[ak] = rk
                    for tk_th, tv_rk in list(current_thread_run.items()):
                        if tv_rk == other: current_thread_run[tk_th] = rk

                if ev_explicit is not None: run_aliases[("a", ev_explicit)] = rk
                if ev["item"] not in (None, ""): run_aliases[("i", ev["item"])] = rk
                if ev["thread"]:
                    run_aliases[("t", ev["thread"])] = rk
                    if name in ("enqueued", "attempt_started", "launched") or ev["thread"] not in current_thread_run:
                        current_thread_run[ev["thread"]] = rk
                rrec["last_ts"] = max(rrec["last_ts"], ts)
                for fld, val in (("kind", kind), ("repo", repo), ("ticket", ticket), ("pr", pr), ("head", head),
                                 ("thread", ev["thread"]), ("item", ev["item"]), ("attempt", ev["attempt"])):
                    if val is not None: rrec[fld] = val
                if isinstance(d.get("title"), str) and d["title"]: rrec["title"] = d["title"]
                if name == "enqueued" and rrec["status"] not in ("running", "ended", "reaped"): rrec["status"] = "queued"
                elif name in ("attempt_started", "launched"):
                    if rrec["status"] not in ("ended", "dropped", "failed", "reaped"): rrec["status"] = "running"
                    start_cand = st_ts if (st_ts := _finite(d.get("started"))) is not None and st_ts <= ts else ts
                    if rrec["started_ts"] is None or start_cand < rrec["started_ts"]: rrec["started_ts"] = start_cand
                elif name in ("attempt_ended", "job_ended", "thread_ended", "thread_archived"):
                    out_str = str(d.get("status") or d.get("outcome") or ("archived" if name == "thread_archived" else "")).lower()
                    rrec["status"], rrec["ended_ts"] = "ended", ts if rrec["ended_ts"] is None else max(rrec["ended_ts"], ts)
                    if out_str and not (name == "job_ended" and rrec.get("outcome") in _FAILED_OUTCOMES): rrec["outcome"] = out_str
                    if out_str in _TERMINAL_OUTCOMES:
                        if rrec["thread"]: ended_threads[rrec["thread"]] = idx
                        if isinstance(rrec["attempt"], str): ended_attempts[rrec["attempt"]] = idx
                        if isinstance(rrec["item"], int): ended_items[rrec["item"]] = idx
                    if out_str in _FAILED_OUTCOMES and ev["actor"] != "ticket":
                        if wt := _work_target_key(ev, rrec): record_target_fail(wt, rrec, ts, out_str)
                        if rrec["repo"] and rrec["ticket"] is not None and rrec["kind"] == "build":
                            ticket_daily_fail_runs.setdefault((rrec["repo"].lower(), rrec["ticket"], int(ts // 86400)), set()).add(rk)
                elif name in ("dropped", "launch_failed"):
                    rrec.update(status="dropped" if name == "dropped" else "failed", ended_ts=ts, outcome=name)
                    if isinstance(rrec["attempt"], str): ended_attempts[rrec["attempt"]] = idx
                    if isinstance(rrec["item"], int): ended_items[rrec["item"]] = idx
                    if wt := _work_target_key(ev, rrec): record_target_fail(wt, rrec, ts, name)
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
    flagged_ids: set[str] = set(); flagged_threads: dict[str, str] = {}; flagged_items: dict[int, str] = {}
    claim_to_run: dict[str, str] = {}
    live_claims: list[tuple[str, dict[str, Any]]] = []; superseded_claims: list[tuple[str, dict[str, Any]]] = []
    active_cids = set(claim_current.values())
    for cid, (cev, _) in claim_latest.items():
        cd, act = cev["data"], str(cev["data"]["action"])
        if cid in released_claims or act == "release" or (act == "stuck" and "hint" in cd): continue
        (live_claims if cid in active_cids else superseded_claims).append((cid, cev))

    def matching_claims(rrec: Mapping[str, Any]) -> tuple[str, ...]:
        r_thr = rrec.get("thread")
        r_id, r_item = str(rrec.get("run_id") or ""), rrec.get("item")
        r_id_l = r_id.lower()
        owns_thr = isinstance(r_thr, str) and bool(r_thr) and current_thread_run.get(r_thr) in (None, r_id)
        return tuple(
            cid for cid, cev in live_claims
            if (r_id_l and str(cev["data"]["owner"]).partition(" (coordq #")[0].lower() == r_id_l)
            or (owns_thr and cev["data"].get("thread") == r_thr)
            or (isinstance(r_item, int) and _owner_coordq_item(str(cev["data"]["owner"])) == r_item)
        )

    def add_dead(dr: DeadRun, *, item_id: Any = None) -> None:
        if dr.run_id in flagged_ids: return
        flagged_ids.add(dr.run_id)
        if dr.thread and current_thread_run.get(dr.thread) in (None, dr.run_id): flagged_threads[dr.thread] = dr.run_id
        if isinstance(item_id, int): flagged_items[item_id] = dr.run_id
        for cid in dr.claim_ids: claim_to_run[cid] = dr.run_id
        dead_runs.append(dr)

    day_now = int(now_f // 86400)
    for rk, rrec in runs.items():
        if rrec["reaped"] or rk in reaped_keys or (rrec["thread"] and rrec["thread"] in archived_threads): continue
        obs = activity.get(rk) or (activity.get(rrec["thread"]) if rrec["thread"] and current_thread_run.get(rrec["thread"]) in (None, rk) else None) or {}
        if _exempt_run(rrec["title"] or _nonempty(obs.get("title")), obs, rrec["repo"], excluded): continue
        status, repo, ticket, pr, head, kind = rrec["status"], rrec["repo"], rrec["ticket"], rrec["pr"], rrec["head"], rrec["kind"]
        repo_l, cids = (repo.lower() if repo else None), matching_claims(rrec)

        if status in ("running", "queued"):
            age: float | None = None
            if status == "running" and rrec["started_ts"] is not None:
                dr, age = _eval_running(rrec, now_f, obs, limits, cids, warnings)
                if dr is not None: add_dead(dr, item_id=rrec["item"]); continue
            if repo_l and pr is not None:
                pkey, grace = (repo_l, pr), (0.0 if kind in ("gate", "review") or status == "queued" else SUPERSEDED_GRACE_SECONDS)
                if (pst := pr_status.get(pkey)) is not None and now_f - pst[1] >= grace:
                    add_dead(_make_dead(rrec, "superseded", f"pr_{pst[0]}", "settle", age=age, claim_ids=cids), item_id=rrec["item"]); continue
                if head and (lh := pr_latest_head.get(pkey)) is not None and not _same_head(head, lh[0]) and now_f - lh[1] >= grace:
                    add_dead(_make_dead(rrec, "superseded", "head_moved", "settle", age=age, claim_ids=cids), item_id=rrec["item"]); continue
                if status == "running" and rrec["started_ts"] is not None and (rc := pr_round_cap.get(pkey)) is not None and kind in ("fix", "gate") and (rc[0] is None or _same_head(head, rc[0])) and rrec["started_ts"] <= rc[1]:
                    if kind != "gate" or not any(_same_head(head, vh) for vh in pr_verdict_heads.get(pkey, ())):
                        add_dead(_make_dead(rrec, "looping", "round_cap", "park", age=age, claim_ids=cids), item_id=rrec["item"]); continue
            if status == "running" and repo_l and ticket is not None and kind == "build" and (trec := ticket_state.get((repo_l, ticket))) is not None:
                att_num = _parse_attempt_meta(rk).get("attempt_num") or (rrec["attempt"] if isinstance(rrec["attempt"], int) else None)
                if trec["stage"] in ("closed", "abandoned", "merged") and now_f - closed_ts.get((repo_l, ticket), trec["last_progress_ts"]) >= SUPERSEDED_GRACE_SECONDS:
                    add_dead(_make_dead(rrec, "superseded", "ticket_closed", "settle", age=age, claim_ids=cids), item_id=rrec["item"])
                elif att_num is not None and trec["attempt"] > att_num:
                    add_dead(_make_dead(rrec, "superseded", "newer_attempt", "settle", age=age, claim_ids=cids), item_id=rrec["item"])
        elif status in ("ended", "dropped", "failed"):
            out_str = str(rrec["outcome"] or "")
            if rrec["thread"] and len(early_end_incidents.get(rrec["thread"], ())) >= EARLY_END_LOOP_CAP:
                add_dead(_make_dead(rrec, "looping", "early_end_loop", "park", claim_ids=cids), item_id=rrec["item"]); continue
            if kind == "build" and repo_l and ticket is not None:
                tkey = (repo_l, ticket); trec = ticket_state.get(tkey)
                att_num = _parse_attempt_meta(rk).get("attempt_num") or (rrec["attempt"] if isinstance(rrec["attempt"], int) else None)
                if trec is not None and (trec["stage"] in ("closed", "abandoned", "merged") or (att_num is not None and trec["attempt"] > att_num)
                                         or (trec["open_attempt_ts"] is None and not cids and out_str not in _FAILED_OUTCOMES)): continue
                if ticket_open_prs.get(tkey) or tkey in extra_open_prs: continue
                daily_fails = len(ticket_daily_fail_runs.get((repo_l, ticket, day_now), ()))
                if out_str in _FAILED_OUTCOMES or status in ("dropped", "failed"):
                    cat, rsn = ("looping", "relaunch_cap") if daily_fails >= DAILY_RELAUNCH_CAP else ("finished_no_pr", f"run_{out_str or status}")
                    add_dead(_make_dead(rrec, cat, rsn, "park" if (daily_fails >= DAILY_RELAUNCH_CAP or repo_l in harness_only) else "relaunch", claim_ids=cids), item_id=rrec["item"])
                elif rrec["ended_ts"] is not None:
                    tt = trec["task_type"] if trec else None
                    raw_g = no_pr_grace if no_pr_grace is not None else learned_claim_limits.get(tt or "", learned_claim_limits.get("", DEFAULT_NO_PR_GRACE))
                    grace = raw_g if no_pr_grace is not None else min(MAX_NO_PR_GRACE, max(MIN_NO_PR_GRACE, raw_g))
                    ref_ts = max(rrec["ended_ts"], trec["last_progress_ts"] if trec else 0.0)
                    if now_f - ref_ts > grace:
                        cat, rsn = ("looping", "relaunch_cap") if daily_fails >= DAILY_RELAUNCH_CAP else ("finished_no_pr", "finished_without_pr")
                        add_dead(_make_dead(rrec, cat, rsn, "park" if (daily_fails >= DAILY_RELAUNCH_CAP or repo_l in harness_only) else "relaunch",
                                            silence=now_f - ref_ts, claim_ids=cids), item_id=rrec["item"])
            elif out_str in ("interrupted", "stopped"):
                add_dead(_make_dead(rrec, "terminal_dead", f"run_{out_str}", "release", claim_ids=cids), item_id=rrec["item"])

    for wt, fails in target_failures.items():
        if wt in target_reaped or len(fails) < LOOP_FAILURE_CAP: continue
        last = fails[-1]
        if wt[0] == "pr":
            pkey_w = (wt[1][1], wt[1][2])
            if pkey_w in pr_status or (pkey_w in pr_latest_head and not _same_head(last.get("head"), pr_latest_head[pkey_w][0])): continue
        if wt[0] == "ticket" and (trec := ticket_state.get(wt[1])) is not None and trec["stage"] in ("closed", "abandoned", "merged"): continue
        if str(last["run_id"]) not in reaped_keys and str(last["run_id"]) not in flagged_ids:
            add_dead(_make_dead(last, "looping", "retry_loop", "park", claim_ids=matching_claims(last)), item_id=last.get("item"))
    for skey, ticks in stall_ticks.items():
        if ticks >= STALL_CAP and skey not in reaped_keys and skey not in flagged_ids:
            add_dead(DeadRun(skey, "looping", "stall_cap", "park"))

    # Any run already reaped in the journal whose claim still lacks a claim_released receipt
    all_reaped_lower = {k.lower(): k for k in (flagged_ids | reaped_keys)}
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
        is_tk_claim, item_id = owner.lower().startswith("ticket:"), _owner_coordq_item(owner)
        tm = ticket_merged.get((crepo_l, cticket))
        tk_merge_ready = tm is not None and tm[0] > acq and (tm[3] or now_f - tm[1] >= PARTIAL_MERGE_GRACE)
        pr_merge_ready = (cpr is not None and pr_merged_seq.get((crepo_l, cpr), -1) > acq) or (not is_tk_claim and cpr is None and pr_merged_seq.get((crepo_l, cticket), -1) > acq)
        linked_run: str | None = (
            claim_to_run.get(cid)
            or all_reaped_lower.get(own_base.lower())
            or (flagged_threads.get(cthr) if cthr is not None else None)
            or (flagged_items.get(item_id) if item_id is not None else None)
        )
        reason: str | None = (
            "pr_merged" if (pr_merge_ready or (is_tk_claim and tk_merge_ready))
            else "ticket_closed" if closed_ts.get((crepo_l, cticket), -math.inf) >= held_since
            else "thread_completed" if not is_tk_claim and (
                (cthr is not None and ended_threads.get(cthr, -1) > th_seq)
                or ended_attempts.get(own_base, -1) > acq or (item_id is not None and ended_items.get(item_id, -1) > acq))
            else "lease_expired" if exp <= now_f
            else "run_reaped" if linked_run is not None
            else None
        )
        if reason is not None:
            seen_cids.add(cid); claims_to_free.append(ClaimToFree(cid, crepo, cticket, owner, reason, cthr, cpr, linked_run))
    return ReapPlan(tuple(dead_runs), tuple(claims_to_free), _build_events(dead_runs, claims_to_free, now_f), tuple(unk), tuple(warnings))
