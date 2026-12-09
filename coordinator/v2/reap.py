"""Pure dead/looping run detection and claim release from journal state (Harness v2 FR7)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
import re
from types import MappingProxyType
from typing import Any

FIRST_HEARTBEAT_SECONDS, MODEL_SILENCE_SECONDS, TOOL_SILENCE_SECONDS, BACKSTOP_SECONDS, WARN_SECONDS = 120.0, 600.0, 3000.0, 8100.0, 600.0
DEFAULT_NO_PR_GRACE, MIN_NO_PR_GRACE, MAX_NO_PR_GRACE, SUPERSEDED_GRACE_SECONDS = 300.0, 60.0, 900.0, 300.0
PARTIAL_MERGE_GRACE = 10.0
STALL_CAP, LOOP_FAILURE_CAP, DAILY_RELAUNCH_CAP, EARLY_END_LOOP_CAP = 3, 3, 2, 2
_SEED_TIMEOUTS = MappingProxyType({"first_heartbeat_seconds": FIRST_HEARTBEAT_SECONDS, "model_silence_seconds": MODEL_SILENCE_SECONDS, "tool_silence_seconds": TOOL_SILENCE_SECONDS, "wall_cap_seconds": BACKSTOP_SECONDS})
ACTIVITY_TIMEOUTS: Mapping[str, Mapping[str, float]] = MappingProxyType({k: _SEED_TIMEOUTS for k in ("gate", "fix", "build", "review", "prereview", "vote", "check", "panel", "continue", "default")})

_ACT_ATT_RE = re.compile(r"^([a-z][a-z0-9_-]*):([^#:\s]+)#(\d+):(-|[0-9a-fA-F]{7,40}):a(\d+)$")
_TICKET_ATT_RE = re.compile(r"^ticket:([^#:\s]+)#(\d+):a(\d+)$")
_HEADED_ATT_RE = re.compile(r"^(gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::(.*))?$")
_CLAIM_OWNER_PR_RE = re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")
_HEX_SHA_RE, _RETRY_SUFFIX_RE = re.compile(r"^[0-9a-f]{7,40}$"), re.compile(r"(?::(?:[a-z0-9._-]+:)?retry\d*)+$", re.I)
_COORDQ_ITEM_RE, _EXEMPT_TITLE_RE = re.compile(r"\(coordq #(\d+)\)\s*$"), re.compile(r"ascend|herdr|coordinator|staging test and promote", re.I)
_FAILED_OUTCOMES = frozenset("failed interrupted stopped cut lost timed_out load_timeout".split())
_RUN_EVENTS = frozenset("enqueued attempt_started launched attempt_ended job_ended thread_ended thread_archived dropped launch_failed run_reaped activity_scheduled activity_started activity_heartbeat activity_ended".split())
KNOWN_EVENTS: frozenset[str] = frozenset((
    "action_planned activity_ended activity_heartbeat activity_scheduled activity_started after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned attempt_ended attempt_started auto_release auto_release_blocked auto_release_config_error auto_release_preflight_failed auto_release_reconciled auto_release_reported auto_release_rollback_started auto_release_skipped auto_release_started auto_release_verified auto_revert background_wake_resend backstop_catch board_cli board_refused canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned claim_released close_failed conflict_sent dead_run_reported decision decision_answered decision_cleared decision_expired decision_queue_cleared decision_queue_fallback decision_queue_fallback_failed decision_queued decision_raised decision_shown dispatch_overrun dropped enqueued experiment_needs_click experiment_promoted experiment_promotion_refused experiment_undone fix fix_idle fix_resent fix_sent fix_skipped_owned fix_ticket_opened floor_topup gap "
    "gate gate_cap_waived gate_finding gate_finding_label gate_queued gate_score_dropped gate_skipped gate_tampered gate_verdict inbox_run_failed inbox_would_wake incident_filed incident_invalid incident_open_failed incident_oversize incident_poll_failed incident_reconcile_failed incident_reconciled incident_start_failed incident_started incident_state_unreadable install_verified issue_already_closed job_ended job_started launch_deferred launch_failed launched learner_tick limit_learned main_checked main_refresh_fetch_timeout merge_health_needs_review merge_health_probe merge_health_unreadable merge_held merge_hold merge_intent merged merged_outside_lane observed older_heads owner_grace_expired partial_merged place_wait placed placement pr_closed pr_head pr_new_head pr_opened pr_updated prereview_findings prereview_queued prereview_skipped proof_fetch_failed proof_rescoped proof_run property_healed property_violated provider_blocked provider_exhausted provider_probe_failed provider_rate_limited provider_unblocked queue_fallback recut refused repo_access_alert_failed repo_access_blocked resend resend_no_thread review reviewer_token_missing round_cap round_cap_extended route_observed route_result rule_proposed run_early_end run_reaped runner_health scope_checked scope_read_failed scope_to_builder scorecard_day slots stack_base_unreadable stack_prepared start_deferred start_pass start_refused thread_archived thread_ended tick tick_ended ticket_abandoned ticket_closed ticket_opened ticket_parked ticket_started ticket_unparked ticket_updated verdict_block_missing verify_fix_result wait_cycle_broken wait_source_unreadable worker_timeout"
).split())

@dataclass(frozen=True)
class DeadRun:
    run_id: str; category: str; reason: str; action: str
    repo: str | None = None; ticket: int | None = None; pr: int | None = None; head: str | None = None
    thread: str | None = None; attempt: Any = None; kind: str | None = None
    age_seconds: float | None = None; silence_seconds: float | None = None; claim_ids: tuple[str, ...] = ()

@dataclass(frozen=True)
class ClaimToFree:
    claim_id: str; repo: str | None; ticket: int | None; owner: str; reason: str
    thread: str | None = None; pr: int | None = None; run_id: str | None = None

@dataclass(frozen=True)
class ReapPlan:
    runs: tuple[DeadRun, ...]; claims: tuple[ClaimToFree, ...]; events: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]; warnings: tuple[dict[str, Any], ...] = ()
    unknown_count, run_ids, claim_ids = property(lambda s: len(s.unknown)), property(lambda s: tuple(r.run_id for r in s.runs)), property(lambda s: tuple(c.claim_id for c in s.claims))


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)): return None
    try: f = float(val); return f if math.isfinite(f) else None
    except OverflowError: return None

def _pos_int(val: Any, digits: bool = False) -> tuple[int | None, bool]:
    if val is None: return None, True
    if not isinstance(val, bool) and isinstance(val, int): return (val, True) if val > 0 else (None, False)
    return (int(val), True) if digits and isinstance(val, str) and val.isascii() and val.isdigit() and int(val) > 0 else (None, False)

def _nonempty(val: Any) -> str | None: return val if isinstance(val, str) and val.strip() else None
def _attr(obj: Any, name: str, default: Any = None) -> Any: return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)
def _owner_coordq_item(owner: str) -> int | None: return int(m.group(1)) if (m := _COORDQ_ITEM_RE.search(owner)) else None
def _claim_owner_pr(owner: str, repo_l: str) -> int | None: return int(m.group(2)) if (m := _CLAIM_OWNER_PR_RE.match(owner.partition(" (coordq #")[0])) and m.group(1).lower() == repo_l else None
def _att_num(rk: str, att: Any) -> int | None: return _parse_attempt_meta(rk).get("attempt_num") or (att if isinstance(att, int) and not isinstance(att, bool) else None)
def _same_head(a: str | None, b: str | None) -> bool:
    if not a or not b: return False
    al, bl = a.lower(), b.lower()
    return al == bl or (bool(_HEX_SHA_RE.fullmatch(al) and _HEX_SHA_RE.fullmatch(bl)) and (al.startswith(bl) or bl.startswith(al)))

def _parse_attempt_meta(att: Any) -> dict[str, Any]:
    if not isinstance(att, str) or not att: return {}
    if m := _ACT_ATT_RE.match(att):
        k, r, n, h, a = {"prereview-fix": "fix", "prereview": "review", "vote": "gate"}.get(m.group(1), m.group(1)), m.group(2), int(m.group(3)), m.group(4), int(m.group(5))
        return {"kind": k, "repo": r, "ticket": n, "attempt_num": a} if h == "-" else {"kind": k, "repo": r, "pr": n, "head": h.lower(), "attempt_num": a}
    if m := _TICKET_ATT_RE.match(att): return {"kind": "build", "repo": m.group(1), "ticket": int(m.group(2)), "attempt_num": int(m.group(3))}
    if m := _HEADED_ATT_RE.match(att):
        suf = m.group(5)
        att_n = int(suf[1:]) if suf and suf.startswith("a") and suf[1:].isascii() and suf[1:].isdigit() and int(suf[1:]) > 0 else None
        out: dict[str, Any] = {"kind": {"prereview-fix": "fix", "prereview": "review", "vote": "gate"}.get(m.group(1), m.group(1)), "repo": m.group(2), "pr": int(m.group(3)), "head": m.group(4)}
        if att_n is not None: out["attempt_num"] = att_n
        return out
    return {}

def _exempt_run(title: str | None, obs: Mapping[str, Any], repo: str | None, excluded: frozenset[str]) -> bool:
    br = obs.get("branch")
    return bool((repo and repo.lower() in excluded) or (title and _EXEMPT_TITLE_RE.search(title)) or (isinstance(br, str) and br.startswith("herdr/")) or any(obs.get(k) for k in ("pinned", "blockedOnThreadWait", "pendingBackgroundTasks", "waiting_heavy")))

def _timeout_limits(activity_kind: str | None, limits: Mapping[str, Any] | None) -> tuple[float, float, float, float]:
    seed = ACTIVITY_TIMEOUTS.get(activity_kind or "", ACTIVITY_TIMEOUTS["default"])
    dyn = {
        "first_heartbeat_seconds": float(FIRST_HEARTBEAT_SECONDS) if seed["first_heartbeat_seconds"] == _SEED_TIMEOUTS["first_heartbeat_seconds"] else float(seed["first_heartbeat_seconds"]),
        "model_silence_seconds": float(MODEL_SILENCE_SECONDS) if seed["model_silence_seconds"] == _SEED_TIMEOUTS["model_silence_seconds"] else float(seed["model_silence_seconds"]),
        "tool_silence_seconds": float(TOOL_SILENCE_SECONDS) if seed["tool_silence_seconds"] == _SEED_TIMEOUTS["tool_silence_seconds"] else float(seed["tool_silence_seconds"]),
        "wall_cap_seconds": float(BACKSTOP_SECONDS) if seed["wall_cap_seconds"] == _SEED_TIMEOUTS["wall_cap_seconds"] else float(seed["wall_cap_seconds"]),
    }
    kind_map = limits.get(activity_kind) if limits and activity_kind and isinstance(limits.get(activity_kind), Mapping) else None
    def pick(key: str) -> float:
        if limits:
            if activity_kind and _finite(v := limits.get(f"{activity_kind}:{key}")) is not None and float(v) > 0: return float(v)
            if kind_map is not None and _finite(v := kind_map.get(key)) is not None and float(v) > 0: return float(v)
            if _finite(v := limits.get(key)) is not None and float(v) > 0: return float(v)
        return dyn[key]
    return pick("first_heartbeat_seconds"), pick("model_silence_seconds"), pick("tool_silence_seconds"), pick("wall_cap_seconds")

def cut_decision(age: float, silence: float | None, tool_in_progress: bool = False, *, kind: str | None = None, limits: Mapping[str, Any] | None = None, activity_kind: str | None = None, require_first_heartbeat: bool = False) -> tuple[bool, str, float, float]:
    """Pure turn-cap and S4 activity timeout cut rule."""
    first_hb, model_sil, tool_sil, wall_cap = _timeout_limits(activity_kind, limits)
    if age > wall_cap: return True, "backstop_timeout", wall_cap, age
    if silence is None:
        if require_first_heartbeat and age > first_hb: return True, "first_heartbeat_timeout", first_hb, age
        return False, "backstop_timeout", wall_cap, age
    if limits and kind and _finite(limits.get(kind)):
        lim = float(limits[kind]); return silence > lim, f"learned_{kind}", lim, silence
    lim, rsn = (tool_sil, "tool_silence") if tool_in_progress else (model_sil, "model_silence")
    return silence > lim, rsn, lim, silence

def _coerce_event(raw: Any, idx: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(raw, Mapping): return None, {"index": idx, "event": None, "reason": "not_a_mapping"}
    if (ev := _nonempty(raw.get("event"))) is None: return None, {"index": idx, "event": None, "reason": "missing_event"}
    def err(r: str) -> tuple[None, dict[str, Any]]: return None, {"index": idx, "event": ev, "reason": r}
    if (ts := _finite(raw.get("ts"))) is None: return err("bad_ts")
    if ev not in KNOWN_EVENTS: return err("unknown_event")
    if (raw_data := raw.get("data")) is not None and not isinstance(raw_data, Mapping): return err("bad_data")
    data: Mapping[str, Any] = raw_data or MappingProxyType({})
    (pr, pr_ok), (ticket, tk_ok) = _pos_int(raw.get("pr")), _pos_int(raw.get("ticket"), True)
    if not (pr_ok and tk_ok): return err("bad_target_id")
    strs = {f: raw.get(f) for f in ("actor", "repo", "head", "thread", "kind", "model")}
    if any(v is not None and not isinstance(v, str) for v in strs.values()): return err("bad_field_type")
    item, attempt = raw.get("item"), raw.get("attempt")
    if any(isinstance(x, bool) or (x is not None and not isinstance(x, (int, str))) for x in (item, attempt)): return err("bad_identity")
    if ev in ("attempt_ended", "job_ended", "thread_ended", "activity_ended") and (any((v := data.get(k)) is not None and not isinstance(v, str) for k in ("status", "outcome")) or not (_nonempty(data.get("status")) or _nonempty(data.get("outcome")))): return err("bad_status")
    if ev in ("activity_scheduled", "activity_started", "activity_heartbeat", "activity_ended") and not (_nonempty(attempt) or _nonempty(strs["thread"])): return err("bad_identity")
    if ev == "claim" and not (strs["repo"] and ticket is not None and isinstance(data.get("claim_id"), str) and data["claim_id"] and data.get("action") in ("acquire", "handover", "stuck", "release") and isinstance(data.get("owner"), str) and isinstance((fls := data.get("files")), list) and all(isinstance(p, str) for p in fls) and (exp := _finite(data.get("expires_at"))) is not None and exp > 0 and ("hint" not in data or (isinstance(data["hint"], str) and isinstance(data.get("reason"), str)))): return err("bad_claim_payload")
    if ev == "claim_released" and not ((isinstance((rc := data.get("claim_id")), str) and rc.strip()) if data.get("claim_id") is not None else (bool(strs["repo"]) and ticket is not None)): return err("bad_claim_payload")
    if ev == "run_reaped" and not (_nonempty(data.get("run_id")) or _nonempty(attempt) or _nonempty(strs["thread"])): return err("bad_reap_payload")
    return {"ts": ts, "event": ev, "ticket": ticket, "pr": pr, "item": item, "attempt": attempt, "data": data, **strs}, None

def _work_target_key(ev: Mapping[str, Any], rec: Mapping[str, Any] | None = None) -> tuple[str, Any] | None:
    src, meta = rec or ev, _parse_attempt_meta(ev.get("attempt") or (rec or ev).get("attempt"))
    kind, repo, head = ev.get("kind") or src.get("kind") or meta.get("kind"), ev.get("repo") or src.get("repo") or meta.get("repo"), ev.get("head") or src.get("head") or meta.get("head")
    pr, ticket = (ev.get("pr") if ev.get("pr") is not None else (src.get("pr") or meta.get("pr"))), (ev.get("ticket") if ev.get("ticket") is not None else (src.get("ticket") or meta.get("ticket")))
    if repo and pr is not None and head: return ("pr", (kind or "run", repo.lower(), pr, head.lower()[:7]))
    if repo and ticket is not None: return ("ticket", (repo.lower(), ticket))
    att = att if isinstance((att := ev.get("attempt") or src.get("attempt")), str) and att else (ev.get("data") or {}).get("request")
    return ("att", _RETRY_SUFFIX_RE.sub("", att)) if isinstance(att, str) and att else None

def _make_dead(rrec: Mapping[str, Any], cat: str, rsn: str, act: str, *, age: float | None = None, sil: float | None = None, cids: tuple[str, ...] = ()) -> DeadRun:
    return DeadRun(str(rrec["run_id"]), cat, rsn, act, rrec.get("repo"), rrec.get("ticket"), rrec.get("pr"), rrec.get("head"), rrec.get("thread"), rrec.get("attempt"), rrec.get("kind"), None if age is None else round(age, 3), None if sil is None else round(sil, 3), cids)

def _build_events(runs: Iterable[DeadRun], claims: Iterable[ClaimToFree], now: float) -> tuple[dict[str, Any], ...]:
    run_list = list(runs)
    return tuple(
        [{"v": 1, "ts": now, "event": "run_reaped", "actor": "reap", "repo": dr.repo, "ticket": dr.ticket, "pr": dr.pr, "head": dr.head, "thread": dr.thread, "item": None, "attempt": dr.attempt, "kind": dr.kind, "model": None, "arm": None,
          "data": {"run_id": dr.run_id, "category": dr.category, "reason": dr.reason, "action": dr.action, "claim_ids": list(dr.claim_ids), **({"age_seconds": round(dr.age_seconds, 3)} if dr.age_seconds is not None else {}), **({"silence_seconds": round(dr.silence_seconds, 3)} if dr.silence_seconds is not None else {})}} for dr in run_list]
        + [{"v": 1, "ts": now, "event": "activity_ended", "actor": "reap", "repo": dr.repo, "ticket": dr.ticket, "pr": dr.pr, "head": dr.head, "thread": dr.thread, "item": None, "attempt": dr.attempt or dr.run_id, "kind": dr.kind, "model": None, "arm": None,
            "data": {"run_id": dr.run_id, "outcome": "timed_out", "reason": dr.reason, **({"age_seconds": round(dr.age_seconds, 3)} if dr.age_seconds is not None else {}), **({"silence_seconds": round(dr.silence_seconds, 3)} if dr.silence_seconds is not None else {})}} for dr in run_list if dr.category == "no_progress"]
        + [{"v": 1, "ts": now, "event": "claim_released", "actor": "reap", "repo": cl.repo, "ticket": cl.ticket, "pr": cl.pr, "head": None, "thread": cl.thread, "item": None, "attempt": None, "kind": None, "model": None, "arm": None,
            "data": {"claim_id": cl.claim_id, "owner": cl.owner, "reason": cl.reason, **({"run_id": cl.run_id} if cl.run_id is not None else {})}} for cl in claims]
    )

def _eval_running(rrec: Mapping[str, Any], now: float, obs: Mapping[str, Any], limits: Mapping[str, Any], cids: tuple[str, ...], warnings: list[dict[str, Any]]) -> tuple[DeadRun | None, float]:
    eo: Mapping[str, Any] = obs if (obs_run := _nonempty(obs.get("run_id"))) is None or obs_run == str(rrec["run_id"]) else MappingProxyType({})
    age = max(0.0, now - float(rrec["started_ts"]) - max(0.0, _finite(eo.get("paused_seconds")) or 0.0))
    if age > WARN_SECONDS: warnings.append({"run_id": str(rrec["run_id"]), "reason": "mis_sized", "age_seconds": round(age, 1)})
    eff_sil, la = _finite(eo.get("effective_silence_seconds")), _finite(eo.get("last_activity_ts"))
    hb_ts = _finite(rrec.get("last_hb_ts"))
    if eff_sil is not None or la is not None:
        sil = max(0.0, eff_sil) if eff_sil is not None else max(0.0, now - la - max(0.0, _finite(eo.get("item_paused_seconds")) or 0.0))  # type: ignore[operator]
        tool_in_prog = bool(eo.get("tool_in_progress"))
        cmd = _nonempty(eo.get("command_kind")) if (eo.get("progress_verified") is True and eo.get("workspace_observable", True) is not False) else None
    elif hb_ts is not None:
        sil = max(0.0, now - hb_ts - max(0.0, _finite(eo.get("item_paused_seconds")) or 0.0))
        tool_in_prog = bool(eo.get("tool_in_progress")) or bool(rrec.get("hb_tool"))
        cmd = _nonempty(rrec.get("hb_cmd")) if rrec.get("hb_verified") is True else None
    else:
        sil, tool_in_prog, cmd = None, bool(eo.get("tool_in_progress")), None
    req_first_hb = bool(rrec.get("activity_started")) or bool(eo.get("require_first_heartbeat"))
    cut, rsn, _, _ = cut_decision(age, sil, tool_in_prog, kind=cmd, limits=limits, activity_kind=rrec.get("kind"), require_first_heartbeat=req_first_hb)
    act = "settle" if (rrec.get("activity_started") or hb_ts is not None) else "release"
    sil_out = age if (sil is None and rsn == "first_heartbeat_timeout") else sil
    return (_make_dead(rrec, "no_progress", rsn, act, age=age, sil=sil_out, cids=cids) if cut else None), age

def _eval_runs(ctx: Mapping[str, Any], now: float, from_views: bool) -> tuple[list[DeadRun], list[dict[str, Any]], set[str], dict[str, str], dict[int, str], dict[str, str]]:
    pr_status, pr_head, tickets, reaped_keys, cur_thr_run = ctx["pr_status"], ctx["pr_head"], ctx["tickets"], ctx["reaped_keys"], ctx["cur_thr_run"]
    live_claims, limits, activity, excluded, harness_only, no_pr_grace = ctx.get("live_claims", ()), ctx["limits"], ctx["activity"], ctx["excluded"], ctx["harness_only"], ctx["no_pr_grace"]
    dead_runs, warnings, flagged_ids, flagged_thrs, flagged_items, claim_to_run = [], [], set(), {}, {}, {}

    def match_claims(rrec: Mapping[str, Any]) -> tuple[str, ...]:
        if from_views: return ()
        r_thr, r_id, r_item = rrec.get("thread"), str(rrec.get("run_id") or ""), rrec.get("item")
        r_id_l, owns = r_id.lower(), isinstance(r_thr, str) and bool(r_thr) and cur_thr_run.get(r_thr) in (None, r_id)
        return tuple(cid for cid, cev in live_claims if (r_id_l and str(cev["data"]["owner"]).partition(" (coordq #")[0].lower() == r_id_l) or (owns and cev["data"].get("thread") == r_thr) or (isinstance(r_item, int) and _owner_coordq_item(str(cev["data"]["owner"])) == r_item))

    def add_dead(dr: DeadRun, item_id: Any = None) -> None:
        if dr.run_id in flagged_ids: return
        flagged_ids.add(dr.run_id); dead_runs.append(dr)
        if dr.thread and cur_thr_run.get(dr.thread) in (None, dr.run_id): flagged_thrs[dr.thread] = dr.run_id
        if isinstance(item_id, int): flagged_items[item_id] = dr.run_id
        claim_to_run.update((cid, dr.run_id) for cid in dr.claim_ids)
    def flag(r: Mapping[str, Any], cat: str, rsn: str, act: str, *, age: float | None = None, sil: float | None = None, c: tuple[str, ...] = ()) -> None: add_dead(_make_dead(r, cat, rsn, act, age=age, sil=sil, cids=c), r.get("item"))

    day_now, pr_cap, pr_verdicts, archived_thrs = int(now // 86400), ctx.get("pr_cap", {}), ctx.get("pr_verdicts", {}), ctx.get("archived_thrs", ())
    for rk, rrec in ctx["runs"].items():
        thr = rrec["thread"]
        if rrec.get("reaped") or rk in reaped_keys or (thr and thr in archived_thrs): continue
        obs = activity.get(rk) or (activity.get(thr) if thr and (from_views or cur_thr_run.get(thr) in (None, rk)) else None) or {}
        if _exempt_run(rrec.get("title") or _nonempty(obs.get("title")), obs, rrec["repo"], excluded): continue
        status, repo, ticket, pr, head, kind = rrec["status"], rrec["repo"], rrec["ticket"], rrec["pr"], rrec["head"], rrec["kind"]
        repo_l, cids = (repo.lower() if isinstance(repo, str) and repo else None), match_claims(rrec)
        if status in ("running", "queued"):
            started = rrec["started_ts"]
            if from_views and started is None: continue
            age: float | None = max(0.0, now - started - max(0.0, _finite(obs.get("paused_seconds")) or 0.0)) if from_views and started is not None else None
            if status == "running" and started is not None:
                dr, age = _eval_running(rrec, now, obs, limits, cids, warnings)
                if dr is not None: add_dead(dr, rrec["item"]); continue
            if repo_l and pr is not None and (head or not from_views):
                pkey, grace = (repo_l, pr), (0.0 if kind in ("gate", "review") or status == "queued" else SUPERSEDED_GRACE_SECONDS)
                if (pst := pr_status.get(pkey)) is not None and now - ((pst[1] or started or 0.0) if from_views else pst[1]) >= grace: flag(rrec, "superseded", f"pr_{pst[0]}", "settle", age=age, c=cids); continue
                if head and (lh := pr_head.get(pkey)) is not None and not _same_head(head, lh[0]) and now - ((lh[1] or started or 0.0) if from_views else lh[1]) >= grace: flag(rrec, "superseded", "head_moved", "settle", age=age, c=cids); continue
                if not from_views and status == "running" and started is not None and (rc := pr_cap.get(pkey)) is not None and kind in ("fix", "gate") and (rc[0] is None or _same_head(head, rc[0])) and started <= rc[1] and (kind != "gate" or not any(_same_head(head, vh) for vh in pr_verdicts.get(pkey, ()))): flag(rrec, "looping", "round_cap", "park", age=age, c=cids); continue
            if status == "running" and repo_l and ticket is not None and kind == "build" and (trec := tickets.get((repo_l, ticket))) is not None:
                att_n = _att_num(rk, rrec["attempt"])
                if not from_views and trec["stage"] in ("closed", "abandoned", "merged") and now - (trec["closed_ts"] if trec["closed_ts"] is not None else trec["prog_ts"]) >= SUPERSEDED_GRACE_SECONDS: flag(rrec, "superseded", "ticket_closed", "settle", age=age, c=cids)
                elif att_n is not None and trec["attempt"] > att_n: flag(rrec, "superseded", "newer_attempt", "settle", age=age, c=cids)
        elif status == "ended" or (not from_views and status in ("dropped", "failed")):
            out_s = str(rrec["outcome"] or "")
            if not from_views and thr and kind != "other" and ctx["cur_thr_run"].get(thr) == rk and len(ctx["early_ends"].get(thr, ())) >= EARLY_END_LOOP_CAP: flag(rrec, "looping", "early_end_loop", "park", c=cids); continue
            if kind == "build" and repo_l and ticket is not None:
                tkey = (repo_l, ticket); trec, att_n = tickets.get(tkey), _att_num(rk, rrec["attempt"])
                if (trec is not None and (trec["stage"] in ("closed", "abandoned", "merged") or (att_n is not None and trec["attempt"] > att_n) or (not from_views and trec["open_ts"] is None and not cids and out_s not in _FAILED_OUTCOMES) or (from_views and trec["merged"] is not None))) or ctx["tk_open"].get(tkey) or tkey in ctx.get("extra_open_prs", ()): continue
                df = 0 if from_views else len(ctx["daily_fails"].get((repo_l, ticket, day_now), ()))
                if out_s in _FAILED_OUTCOMES or status in ("dropped", "failed"): rsn_b, sil_v = f"run_{out_s or status}", None
                elif rrec["ended_ts"] is not None:
                    cl = ctx.get("claim_limits", {})
                    raw_g = no_pr_grace if no_pr_grace is not None else cl.get((trec["task_type"] if trec else None) or "", cl.get("", DEFAULT_NO_PR_GRACE))
                    grace = raw_g if (no_pr_grace is not None or from_views) else min(MAX_NO_PR_GRACE, max(MIN_NO_PR_GRACE, raw_g))
                    ref_ts = max(rrec["ended_ts"], trec["prog_ts"] if trec else 0.0)
                    if now - ref_ts <= grace: continue
                    rsn_b, sil_v = "finished_without_pr", (None if from_views else now - ref_ts)
                else: continue
                flag(rrec, "looping" if df >= DAILY_RELAUNCH_CAP else "finished_no_pr", "relaunch_cap" if df >= DAILY_RELAUNCH_CAP else rsn_b, "park" if (df >= DAILY_RELAUNCH_CAP or repo_l in harness_only) else "relaunch", sil=sil_v, c=cids)
            elif not from_views and out_s in ("interrupted", "stopped"): flag(rrec, "terminal_dead", f"run_{out_s}", "release", c=cids)

    for wt, fails in ctx.get("target_fails", {}).items():
        if wt in ctx["target_reaped"] or len(fails) < LOOP_FAILURE_CAP: continue
        last = next(reversed(fails.values()))
        if wt[0] == "pr" and ((pk := (wt[1][1], wt[1][2])) in pr_status or (pk in pr_head and not _same_head(last.get("head"), pr_head[pk][0]))): continue
        if wt[0] == "ticket" and (trec := tickets.get(wt[1])) is not None and trec["stage"] in ("closed", "abandoned", "merged"): continue
        if str(last["run_id"]) not in reaped_keys and str(last["run_id"]) not in flagged_ids: flag(last, "looping", "retry_loop", "park", c=match_claims(last))
    for skey, ticks in ctx["stall_ticks"].items():
        if ticks >= STALL_CAP and skey not in reaped_keys and skey not in flagged_ids: add_dead(DeadRun(skey, "looping", "stall_cap", "park"))
    return dead_runs, warnings, flagged_ids, flagged_thrs, flagged_items, claim_to_run

def _dead_from_views(state: Any, now: float, opts: dict[str, Any]) -> ReapPlan:
    runs_map, claims_map = _attr(state, "runs") or {}, _attr(state, "claims") or {}
    if not isinstance(runs_map, Mapping) or not isinstance(claims_map, Mapping): raise ValueError("state views must expose mapping runs and claims")
    open_ci, merged_ci, closed_ci, tk_ci = ({(str(k[0]).lower(), k[1]): v for k, v in (_attr(state, n) or {}).items() if isinstance(k, tuple) and len(k) == 2} for n in ("open_prs", "merged_prs", "closed_prs", "tickets"))
    pr_status = {**{k: ("closed", _finite(_attr(open_ci.get(k) or v, "last_ts"))) for k, v in closed_ci.items()}, **{k: ("merged", _finite(_attr(open_ci.get(k) or v, "last_ts"))) for k, v in merged_ci.items()}}
    pr_head = {k: (h, _finite(_attr(v, "last_ts"))) for k, v in open_ci.items() if (h := _attr(v, "head"))}
    full_m = {(k[0], tk): _finite(_attr(v, "merged_ts")) or _finite(_attr(v, "last_ts")) or 0.0 for k, v in merged_ci.items() if isinstance((tk := _attr(v, "ticket")), int) and not isinstance(tk, bool) and not _attr(v, "partial")}
    tk_open: dict[tuple[str, int], set[int]] = {}
    for k, pv in open_ci.items():
        if isinstance((tk := _attr(pv, "ticket")), int) and not isinstance(tk, bool): tk_open.setdefault((k[0], tk), set()).add(k[1])
    tickets: dict[tuple[str, int], dict[str, Any]] = {k: {"stage": "started", "attempt": 0, "open_ts": 0.0, "prog_ts": 0.0, "closed_ts": None, "task_type": None, "merged": full_m.get(k)} for k in set(tk_ci) | set(full_m)}
    for tkey, tv in tk_ci.items(): tickets[tkey].update(stage=str(_attr(tv, "stage") or "started"), attempt=att if isinstance((att := _attr(tv, "attempt")), int) and not isinstance(att, bool) else 0)
    runs, reaped_keys, thr_latest = {}, set(), {}
    for rid, rv in runs_map.items():
        started = _finite(_attr(rv, "started_ts")) or _finite(_attr(rv, "last_ts"))
        if started is not None and started > now: continue
        run_id, status, raw_end, th = str(_attr(rv, "run_id") or rid), str(_attr(rv, "status") or ""), _finite(_attr(rv, "ended_ts")), _attr(rv, "thread")
        if status == "reaped": reaped_keys.add(run_id)
        if isinstance(th, str) and th and (th not in thr_latest or (started or 0.0) >= thr_latest[th][0]): thr_latest[th] = (started or 0.0, run_id)
        status, eff_end = ("running", None) if (status in ("ended", "dropped", "failed") and raw_end is not None and raw_end > now) else (status, raw_end if (raw_end is not None and raw_end <= now) else None)
        runs[run_id] = {**{f: _attr(rv, f) for f in ("repo", "ticket", "pr", "head", "kind", "attempt", "item")}, "run_id": run_id, "status": status, "thread": th, "started_ts": started, "ended_ts": eff_end, "outcome": str(_attr(rv, "outcome") or ""), "reaped": status == "reaped"}
    dead_runs, warnings, flagged_ids, flagged_thrs, flagged_items, _ = _eval_runs({**opts, "runs": runs, "pr_status": pr_status, "pr_head": pr_head, "tickets": tickets, "tk_open": tk_open, "reaped_keys": reaped_keys, "cur_thr_run": {k: v[1] for k, v in thr_latest.items()}}, now, True)
    claims_out, seen, by_cid = [], set(), {str(_attr(cv, "claim_id") or ""): cv for cv in claims_map.values() if _attr(cv, "claim_id")}
    for cid, rsn in (_attr(state, "stale_claims") or {}).items():
        if isinstance(cid, str) and cid and cid not in seen:
            seen.add(cid); cv = by_cid.get(cid); tk = _attr(cv, "ticket") if cv is not None else None
            claims_out.append(ClaimToFree(cid, _nonempty(_attr(cv, "repo")) if cv is not None else None, tk if type(tk) is int else None, str(_attr(cv, "owner") or "") if cv is not None else "", str(rsn), _attr(cv, "thread") if cv is not None else None, _attr(cv, "pr") if cv is not None else None))
    for cv in claims_map.values():
        if not (cid := str(_attr(cv, "claim_id") or "")) or cid in seen: continue
        crepo, tk_r, owner, cthr, cpr, exp = _nonempty(_attr(cv, "repo")), _attr(cv, "ticket"), str(_attr(cv, "owner") or ""), _attr(cv, "thread"), _attr(cv, "pr"), _finite(_attr(cv, "expires_at"))
        cticket, crepo_l, own_base, item_id, is_tk = (tk_r if type(tk_r) is int else None), (crepo.lower() if crepo else ""), owner.partition(" (coordq #")[0], _owner_coordq_item(owner), owner.lower().startswith("ticket:")
        fm_ts = full_m.get((crepo_l, cticket)) if (crepo_l and cticket is not None) else None
        linked = own_base if own_base in flagged_ids else (flagged_thrs.get(cthr) if isinstance(cthr, str) else (flagged_items.get(item_id) if item_id is not None else None))
        rsn = ("lease_expired" if exp is not None and exp <= now else "pr_merged" if (cpr is not None and (crepo_l, cpr) in merged_ci) or (not is_tk and cpr is None and cticket is not None and (crepo_l, cticket) in merged_ci) or (is_tk and fm_ts is not None and now - fm_ts >= PARTIAL_MERGE_GRACE) else "ticket_closed" if (crepo_l and cticket is not None and str(_attr(tk_ci.get((crepo_l, cticket)), "stage") or "") in ("closed", "abandoned")) else "run_reaped" if linked is not None else None)
        if rsn is not None: seen.add(cid); claims_out.append(ClaimToFree(cid, crepo, cticket, owner, rsn, cthr, cpr, linked))
    return ReapPlan(tuple(dead_runs), tuple(claims_out), _build_events(dead_runs, claims_out, now), tuple(_attr(state, "unknown") or ()), tuple(warnings))


def dead(state: Any, now: float) -> ReapPlan:
    """FR7: find dead, silent, looping, or finished-without-PR runs and claims to free from state alone."""
    if (now_f := _finite(now)) is None or now_f < 0: raise ValueError(f"now must be a non-negative finite number, got {now!r}")
    opts: dict[str, Any] = {"limits": {}, "activity": {}, "stall_ticks": {}, "excluded": frozenset(), "harness_only": frozenset(), "no_pr_grace": None}
    extra_open_prs: set[tuple[str, int]] = set(); raw_events: Iterable[Any] | None = None
    if isinstance(state, Mapping):
        if "events" in state:
            if not isinstance((raw_events := state["events"]), Iterable) or isinstance(raw_events, (str, bytes, Mapping)): raise ValueError("state['events'] must be an iterable of events")
        elif not ("runs" in state and "claims" in state): raise ValueError("state mapping must contain 'events' or ('runs' and 'claims')")
        if isinstance(m := state.get("limits"), Mapping):
            opts["limits"] = {
                str(k): ({str(sk): float(sv) for sk, sv in v.items() if _finite(sv) is not None and float(sv) > 0} if isinstance(v, Mapping) else float(v))
                for k, v in m.items()
                if isinstance(v, Mapping) or (_finite(v) is not None and float(v) > 0)
            }
        if isinstance(m := state.get("activity"), Mapping): opts["activity"] = {str(k): v for k, v in m.items() if isinstance(v, Mapping)}
        if isinstance(m := state.get("stall_ticks"), Mapping): opts["stall_ticks"] = {str(k): v for k, v in m.items() if isinstance(v, int) and not isinstance(v, bool)}
        for sk, ok in (("excluded_repos", "excluded"), ("harness_only_repos", "harness_only")):
            if isinstance(xs := state.get(sk), Iterable) and not isinstance(xs, (str, bytes)): opts[ok] = frozenset(r.lower() for r in xs if isinstance(r, str))
        if (g := _finite(state.get("no_pr_grace"))) is not None and g >= 0: opts["no_pr_grace"] = g
        if isinstance(xs := state.get("open_prs"), Iterable) and not isinstance(xs, (str, bytes)): extra_open_prs = {(it[0].lower(), it[1]) for it in xs if isinstance(it, tuple) and len(it) == 2 and isinstance(it[0], str) and type(it[1]) is int}
    elif not (hasattr(state, "runs") and hasattr(state, "claims")):
        if isinstance(state, Iterable) and not isinstance(state, (str, bytes)): raw_events = state
        else: raise ValueError(f"unsupported state type: {type(state).__name__}")
    if raw_events is None: return _dead_from_views(state, now_f, opts)

    unk, ordered = list(getattr(raw_events, "unknown", ())), []
    for orig_idx, raw in enumerate(raw_events):
        ev, issue = _coerce_event(raw, orig_idx)
        if issue is not None: unk.append(issue)
        elif ev is not None and ev["ts"] <= now_f: ordered.append((ev["ts"], orig_idx, ev))
    ordered.sort(key=lambda row: (row[0], row[1]))

    runs, run_aliases, cur_thr_run, tickets, tk_open, claims, claim_cur = {}, {}, {}, {}, {}, {}, {}
    pr_head, pr_seen, pr_verdicts, pr_status, pr_cap, pr_tk, pr_mseq = {}, {}, {}, {}, {}, {}, {}
    target_fails, early_ends, daily_fails, ended_seq, claim_limits = {}, {}, {}, {}, {}
    reaped_keys, archived_thrs, target_reaped, rel_claims = set(), set(), set(), set()

    def ensure_tk(tkey: tuple[str, int]) -> dict[str, Any]: return tickets.setdefault(tkey, {"stage": "todo", "attempt": 0, "open_ts": None, "saved_open_ts": None, "merged_by": None, "task_type": None, "prog_ts": 0.0, "merged": None, "closed_ts": None})
    def rebind(old_k: str, new_k: str) -> None:
        for dm in (run_aliases, cur_thr_run): dm.update((k, new_k) for k, v in dm.items() if v == old_k)

    for idx, (ts, _, ev) in enumerate(ordered):
        name, d, meta = ev["event"], ev["data"], _parse_attempt_meta(ev["attempt"])
        repo, head, kind = ev["repo"] or meta.get("repo"), ev["head"] or meta.get("head"), ev["kind"] or meta.get("kind")
        repo_l, ticket, pr = (repo.lower() if repo else None), (ev["ticket"] if ev["ticket"] is not None else meta.get("ticket")), (ev["pr"] if ev["pr"] is not None else meta.get("pr"))

        if name == "claim_lease_learned" and isinstance(lim := d.get("limits"), Mapping): claim_limits = {str(k): float(v) for k, v in lim.items() if _finite(v) is not None and float(v) > 0}
        if name == "thread_archived" and ev["thread"]: archived_thrs.add(ev["thread"])
        if name == "run_reaped":
            reaped_keys.update(v for v in (d.get("run_id"), ev["attempt"]) if isinstance(v, str) and v)
            if ev["thread"] and not (_nonempty(d.get("run_id")) or _nonempty(ev["attempt"])): reaped_keys.add(f"thread:{ev['thread']}")
            if repo_l and ticket is not None and (trec := tickets.get((repo_l, ticket))):
                ev_att = ev["attempt"] if isinstance(ev["attempt"], int) else _parse_attempt_meta(d.get("run_id") or ev["attempt"]).get("attempt_num")
                if ev_att is None or trec["attempt"] == 0 or ev_att == trec["attempt"]: trec["open_ts"] = None
            if wt := _work_target_key(ev): target_reaped.add(wt)

        if repo_l and pr is not None:
            pkey = (repo_l, pr)
            if ticket is not None: pr_tk[pkey] = ticket
            eff_tk = ticket if ticket is not None else pr_tk.get(pkey)
            if name in ("merged", "merged_outside_lane", "partial_merged"):
                pr_status[pkey], pr_mseq[pkey] = ("merged", ts), idx; pr_cap.pop(pkey, None)
                if eff_tk is not None:
                    tk_open.get((repo_l, eff_tk), set()).discard(pr)
                    trec = ensure_tk((repo_l, eff_tk)); trec["prog_ts"] = max(trec["prog_ts"], ts)
                    if name == "partial_merged":
                        if trec["stage"] == "merged" and trec["merged_by"] == pr: trec.update(stage="started", open_ts=trec["saved_open_ts"], merged_by=None)
                        if trec["merged"] is not None and trec["merged"][2] == pr: trec["merged"] = None
                    else: trec.update(saved_open_ts=trec["open_ts"], open_ts=None, stage="merged", merged_by=pr, merged=(idx, ts, pr, d.get("partial") is False))
                if head:
                    for kc in ("gate", "fix", "check"): target_fails.pop(("pr", (kc, repo_l, pr, head.lower()[:7])), None)
            elif name == "pr_closed":
                if pr_status.get(pkey, ("",))[0] != "merged": pr_status[pkey] = ("closed", ts)
                pr_cap.pop(pkey, None)
                if eff_tk is not None: tk_open.get((repo_l, eff_tk), set()).discard(pr)
            elif name == "pr_opened" and pr_status.get(pkey, ("",))[0] == "closed": pr_status.pop(pkey, None)
            if (is_auth_head := bool(head) and name in ("pr_opened", "pr_updated", "pr_new_head", "gate_queued", "scope_checked", "merged", "merged_outside_lane", "partial_merged")):
                seen_hs, cur_h = pr_seen.setdefault(pkey, []), pr_head.get(pkey)
                if cur_h is not None and _same_head(cur_h[0], head):
                    if len(head) > len(cur_h[0]): pr_head[pkey] = (head, cur_h[1])
                elif name in ("pr_opened", "pr_updated", "pr_new_head") or not any(_same_head(oh, head) for oh in seen_hs):
                    pr_head[pkey] = (head, ts); seen_hs.append(head)
                    if eff_tk is not None:
                        trec = ensure_tk((repo_l, eff_tk)); trec["prog_ts"] = max(trec["prog_ts"], ts); wt_tk = ("ticket", (repo_l, eff_tk)); target_fails.pop(wt_tk, None); target_reaped.discard(wt_tk)
            if eff_tk is not None and pr_status.get(pkey, ("open",))[0] == "open" and (is_auth_head or name == "gate_finding"): tk_open.setdefault((repo_l, eff_tk), set()).add(pr)
            if name == "round_cap": pr_cap[pkey] = (head, ts)
            elif name in ("gate_cap_waived", "recut") or (name == "round_cap_extended" and (rc := pr_cap.get(pkey)) is not None and (rc[0] is None or head is None or _same_head(head, rc[0]))): pr_cap.pop(pkey, None)
            elif name in ("gate_verdict", "gate", "review") and ev["kind"] != "prereview":
                if head: pr_verdicts.setdefault(pkey, []).append(head)
                if str(d.get("verdict") or "").upper() == "PASS":
                    rc, cur_h = pr_cap.get(pkey), pr_head.get(pkey)
                    if rc is not None and (rc[0] is None or _same_head(head, rc[0]) or (cur_h is not None and _same_head(head, cur_h[0]))): pr_cap.pop(pkey, None)
                    if head: wt_g = ("pr", ("gate", repo_l, pr, head.lower()[:7])); target_fails.pop(wt_g, None); target_reaped.discard(wt_g)

        if repo_l and ticket is not None:
            tkey = (repo_l, ticket)
            if name == "ticket_started":
                trec = ensure_tk(tkey); att_n = ev["attempt"] if isinstance(ev["attempt"], int) else meta.get("attempt_num") or (trec["attempt"] + 1)
                trec.update(stage="started", attempt=max(trec["attempt"], att_n), open_ts=ts, prog_ts=max(trec["prog_ts"], ts), **({"task_type": d["taskType"]} if isinstance(d.get("taskType"), str) and d["taskType"] else {}))
                target_reaped.discard(("ticket", tkey))
            elif name in ("ticket_closed", "issue_already_closed", "ticket_abandoned"): ensure_tk(tkey).update(stage="abandoned" if name == "ticket_abandoned" else "closed", open_ts=None, closed_ts=ts)
            elif name == "attempt_ended" and ev["actor"] == "ticket":
                trec, ev_att = ensure_tk(tkey), (ev["attempt"] if isinstance(ev["attempt"], int) else meta.get("attempt_num"))
                st_s, att_id = str(d.get("status") or d.get("outcome") or "").lower(), f"ticket:{repo or repo_l}#{ticket}:a{ev_att if ev_att is not None else trec['attempt']}"
                if ev_att is None or trec["attempt"] == 0 or ev_att == trec["attempt"]:
                    trec["open_ts"] = None
                    if st_s in ("failed", "cut", "stalled"): trec["stage"] = "todo"; daily_fails.setdefault((repo_l, ticket, int(ts // 86400)), set()).add(att_id)
                if ev_att is not None and st_s in ("failed", "cut", "superseded", "completed"): reaped_keys.add(att_id)

        if name in ("run_early_end", "resend") and (ek := ev["thread"] or _nonempty(d.get("key")) or _nonempty(ev["attempt"])):
            inc_k, hist = _nonempty(d.get("run")) or _nonempty(d.get("key")) or f"ts:{int(ts)}", early_ends.setdefault(ek, [])
            if not any(pk == inc_k or (name == "resend" and abs(ts - pts) <= 60.0) for pts, pk in hist): hist.append((ts, inc_k))

        if name in _RUN_EVENTS:
            ev_exp = ev["attempt"] if isinstance(ev["attempt"], str) and ev["attempt"] else (f"ticket:{repo}#{ticket}:a{ev['attempt']}" if isinstance(ev["attempt"], int) and repo and ticket is not None else None)
            cands: list[str] = []
            for tag, val in ((("a", ev_exp), ("i", ev["item"]), ("t", ev["thread"])) if ev_exp is not None else (("i", ev["item"]), ("t", ev["thread"]))):
                if val not in (None, "") and (tag, val) in run_aliases and (cand := run_aliases[(tag, val)]) not in cands and (ev_exp is None or tag == "a" or runs.get(cand, {}).get("explicit_attempt") in (None, ev_exp)): cands.append(cand)
            rk = ev_exp if ev_exp is not None else (next((k for k in cands if not k.startswith(("item:", "thread:"))), cands[0]) if cands else (f"thread:{ev['thread']}" if ev["thread"] else (f"item:{ev['item']}" if ev["item"] not in (None, "") else None)))
            if rk is not None:
                if rk not in runs and cands and cands[0].startswith(("item:", "thread:")) and cands[0] in runs:
                    src_k = cands.pop(0); moved = runs.pop(src_k); moved["run_id"], moved["explicit_attempt"] = rk, ev_exp or moved.get("explicit_attempt"); runs[rk] = moved; rebind(src_k, rk)
                rrec = runs.setdefault(rk, {**dict.fromkeys(("kind", "repo", "ticket", "pr", "head", "thread", "item", "attempt", "title", "started_ts", "ended_ts", "outcome", "last_hb_ts", "hb_cmd", "hb_verified")), "run_id": rk, "explicit_attempt": ev_exp, "status": "queued", "reaped": False, "activity_started": False, "hb_tool": False})
                if ev_exp is not None: rrec["explicit_attempt"] = ev_exp
                for other in cands:
                    if other == rk or other not in runs or ((orec := runs[other])["explicit_attempt"] is not None and rrec["explicit_attempt"] is not None and orec["explicit_attempt"] != rrec["explicit_attempt"]): continue
                    runs.pop(other); rebind(other, rk)
                    if orec["started_ts"] is not None and (rrec["started_ts"] is None or orec["started_ts"] < rrec["started_ts"]): rrec["started_ts"] = orec["started_ts"]
                    if orec["ended_ts"] is not None and (rrec["ended_ts"] is None or orec["ended_ts"] > rrec["ended_ts"]): rrec["ended_ts"] = orec["ended_ts"]
                    if orec.get("last_hb_ts") is not None and (rrec["last_hb_ts"] is None or orec["last_hb_ts"] > rrec["last_hb_ts"]):
                        rrec["last_hb_ts"], rrec["hb_tool"], rrec["hb_cmd"], rrec["hb_verified"] = orec["last_hb_ts"], orec.get("hb_tool", False), orec.get("hb_cmd"), orec.get("hb_verified")
                    rrec["activity_started"] = bool(rrec.get("activity_started") or orec.get("activity_started"))
                    if orec["status"] in ("ended", "dropped", "failed", "reaped") and rrec["status"] in ("queued", "running"): rrec["status"], rrec["outcome"] = orec["status"], orec["outcome"] or rrec["outcome"]
                    rrec.update({f: orec[f] for f in ("kind", "repo", "ticket", "pr", "head", "thread", "item", "attempt", "title", "outcome") if rrec[f] is None and orec[f] is not None})
                run_aliases.update(((t, v), rk) for t, v in (("a", ev_exp), ("i", ev["item"]), ("t", ev["thread"])) if v not in (None, ""))
                if ev["thread"] and (name in ("enqueued", "attempt_started", "launched", "activity_scheduled", "activity_started", "activity_heartbeat") or ev["thread"] not in cur_thr_run): cur_thr_run[ev["thread"]] = rk
                rrec.update({f: v for f, v in (("kind", kind), ("repo", repo), ("ticket", ticket), ("pr", pr), ("head", head), ("thread", ev["thread"]), ("item", ev["item"]), ("attempt", ev["attempt"]), ("title", d.get("title") if isinstance(d.get("title"), str) and d["title"] else None)) if v is not None})
                if name in ("enqueued", "activity_scheduled") and rrec["status"] not in ("running", "ended", "reaped"): rrec["status"] = "queued"
                elif name in ("attempt_started", "launched", "activity_started"):
                    if rrec["status"] not in ("ended", "dropped", "failed", "reaped"): rrec["status"] = "running"
                    if name == "activity_started": rrec["activity_started"] = True
                    st_c = st_ts if (st_ts := _finite(d.get("started"))) is not None and st_ts <= ts else ts
                    if rrec["started_ts"] is None or st_c < rrec["started_ts"]: rrec["started_ts"] = st_c
                elif name == "activity_heartbeat":
                    if rrec["status"] not in ("ended", "dropped", "failed", "reaped"): rrec["status"] = "running"
                    if rrec["started_ts"] is None: rrec["started_ts"] = ts
                    if rrec["last_hb_ts"] is None or ts >= rrec["last_hb_ts"]:
                        rrec["last_hb_ts"] = ts
                        rrec["hb_tool"] = bool(d.get("tool_in_progress") or d.get("in_tool") or d.get("tool"))
                        rrec["hb_cmd"] = _nonempty(d.get("command_kind"))
                        if "progress_verified" in d: rrec["hb_verified"] = d.get("progress_verified")
                elif name in ("attempt_ended", "activity_ended", "job_ended", "thread_ended", "thread_archived", "dropped", "launch_failed"):
                    is_drop = name in ("dropped", "launch_failed")
                    out_s = name if is_drop else str(d.get("status") or d.get("outcome") or ("archived" if name == "thread_archived" else "")).lower()
                    rrec["status"], rrec["ended_ts"] = ("dropped" if name == "dropped" else ("failed" if name == "launch_failed" else "ended")), (ts if is_drop or rrec["ended_ts"] is None else max(rrec["ended_ts"], ts))
                    if is_drop or (out_s and not (name == "job_ended" and rrec["outcome"] in _FAILED_OUTCOMES)): rrec["outcome"] = out_s
                    if is_drop or out_s in ("ok", "completed", "finished", "interrupted", "failed", "stopped", "cancelled", "rolled_back", "archived", "cut", "lost", "timed_out", "load_timeout", "refused"):
                        if not is_drop and rrec["thread"]: ended_seq[("t", rrec["thread"])] = idx
                        if isinstance(rrec["attempt"], str): ended_seq[("a", rrec["attempt"])] = idx
                        if isinstance(rrec["item"], int): ended_seq[("i", rrec["item"])] = idx
                    if is_drop or (out_s in _FAILED_OUTCOMES and ev["actor"] != "ticket"):
                        if wt := _work_target_key(ev, rrec): target_fails.setdefault(wt, {}).setdefault(rk, dict(rrec))
                        if not is_drop and rrec["repo"] and rrec["ticket"] is not None and rrec["kind"] == "build": daily_fails.setdefault((rrec["repo"].lower(), rrec["ticket"], int(ts // 86400)), set()).add(rk)
                elif name == "run_reaped": rrec.update(status="reaped", reaped=True, ended_ts=ts)

        if name == "claim":
            cid, act, hs = str(d["claim_id"]), str(d["action"]), _finite(d.get("held_since"))
            c = claims.setdefault(cid, {"ev": ev, "acq": -1, "th_seq": None, "th": None, "held": None}); c["ev"] = ev
            if act == "acquire" and repo_l and ticket is not None: claim_cur[(repo_l, ticket)] = cid; c.update(acq=idx, th_seq=idx, th=d.get("thread"), held=hs if hs is not None else ts); rel_claims.discard(cid)
            elif act == "handover":
                if d.get("thread") != c["th"]: c["th_seq"], c["th"] = idx, d.get("thread")
                if c["held"] is None: c["held"] = hs if hs is not None else ts
            elif act == "release": rel_claims.add(cid)
        elif name == "claim_released":
            if isinstance(rcid := d.get("claim_id"), str) and rcid: rel_claims.add(rcid)
            elif repo_l and ticket is not None and (prev := claim_cur.get((repo_l, ticket))): rel_claims.add(prev)

    active_cids, live_claims, sup_claims = set(claim_cur.values()), [], []
    for cid, c in claims.items():
        cev = c["ev"]; cd, act = cev["data"], str(cev["data"]["action"])
        if cid not in rel_claims and act != "release" and not (act == "stuck" and "hint" in cd): (live_claims if cid in active_cids else sup_claims).append((cid, cev))
    ctx = {**opts, "runs": runs, "pr_status": pr_status, "pr_head": pr_head, "pr_cap": pr_cap, "pr_verdicts": pr_verdicts, "tickets": tickets, "tk_open": tk_open, "extra_open_prs": extra_open_prs, "reaped_keys": reaped_keys,
           "archived_thrs": archived_thrs, "cur_thr_run": cur_thr_run, "early_ends": early_ends, "daily_fails": daily_fails, "target_fails": target_fails, "target_reaped": target_reaped, "claim_limits": claim_limits, "live_claims": live_claims}
    dead_runs, warnings, flagged_ids, flagged_thrs, flagged_items, claim_to_run = _eval_runs(ctx, now_f, False)
    all_reaped_l, claims_out, seen = {k.lower(): k for k in (flagged_ids | reaped_keys)}, [], set()
    for cid, cev in sup_claims:
        cd, crepo = cev["data"], cev["repo"] or ""; seen.add(cid)
        claims_out.append(ClaimToFree(cid, crepo, cev["ticket"] or 0, str(cd["owner"]), "superseded", cd.get("thread") if isinstance(cd.get("thread"), str) else None, cd.get("pr") if type(cd.get("pr")) is int else _claim_owner_pr(str(cd["owner"]), crepo.lower())))
    for cid, cev in live_claims:
        if cid in seen: continue
        c, cd, crepo, cticket = claims[cid], cev["data"], cev["repo"] or "", cev["ticket"] or 0
        crepo_l, owner, own_base = crepo.lower(), str(cd["owner"]), str(cd["owner"]).partition(" (coordq #")[0]
        cthr, cpr = (cd.get("thread") if isinstance(cd.get("thread"), str) and cd["thread"] else None), (cd.get("pr") if type(cd.get("pr")) is int else _claim_owner_pr(owner, crepo_l))
        acq, th_seq, held = c["acq"], (c["th_seq"] if c["th_seq"] is not None else c["acq"]), (c["held"] if c["held"] is not None else cev["ts"])
        is_tk, item_id, trec = owner.lower().startswith("ticket:"), _owner_coordq_item(owner), tickets.get((crepo_l, cticket))
        tm = trec["merged"] if trec else None
        pr_ok = (cpr is not None and pr_mseq.get((crepo_l, cpr), -1) > acq) or (not is_tk and cpr is None and pr_mseq.get((crepo_l, cticket), -1) > acq) or (is_tk and tm is not None and tm[0] > acq and (tm[3] or now_f - tm[1] >= PARTIAL_MERGE_GRACE))
        linked = claim_to_run.get(cid) or all_reaped_l.get(own_base.lower()) or (flagged_thrs.get(cthr) if cthr is not None else None) or (flagged_items.get(item_id) if item_id is not None else None)
        rsn = ("pr_merged" if pr_ok else "ticket_closed" if (trec is not None and trec["closed_ts"] is not None and trec["closed_ts"] >= held)
               else "thread_completed" if not is_tk and ((cthr is not None and ended_seq.get(("t", cthr), -1) > th_seq) or ended_seq.get(("a", own_base), -1) > acq or (item_id is not None and ended_seq.get(("i", item_id), -1) > acq))
               else "lease_expired" if float(cd["expires_at"]) <= now_f else "run_reaped" if linked is not None else None)
        if rsn is not None: seen.add(cid); claims_out.append(ClaimToFree(cid, crepo, cticket, owner, rsn, cthr, cpr, linked))
    return ReapPlan(tuple(dead_runs), tuple(claims_out), _build_events(dead_runs, claims_out, now_f), tuple(unk), tuple(warnings))
