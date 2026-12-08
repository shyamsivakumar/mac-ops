"""Pure model routing and learned provider limits from journal events (Harness v2 FR9)."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import re
from types import MappingProxyType
from typing import Any, NamedTuple

LISTS: tuple[str, ...] = ("build", "fix", "review", "panel")
COOLDOWN_BASE_SECONDS, COOLDOWN_MAX_SECONDS, QUOTA_BLOCK_SECONDS = 180.0, 900.0, 3600.0
_MAX_TS = 253402300799.0
_VENDORS = (("claude", "anthropic"), ("gpt", "openai"), ("o3", "openai"), ("o4", "openai"), ("kimi", "moonshot"), ("gemini", "google"), ("grok", "xai"), ("deepseek", "deepseek"), ("glm", "zai"), ("qwen", "qwen"), ("minimax", "minimax"), ("cursor", "cursor"))
_QUOTA_WORDS = ("spend limit", "usage limit", "quota exhausted", "quota exceeded", "insufficient_quota", "exceeded your current quota", "no credits remaining", "credit balance", "insufficient balance")
_RATE_LIMIT_WORDS = ("rate limit", "rate_limit", "too many requests", "service_overloaded", "overloaded", "retry delay", "try again later")
_REVIEW_KINDS, _FIX_KINDS = frozenset(("review", "gate", "prereview", "vote")), frozenset(("fix", "check", "prereview-fix"))
_EV_KIND = {"provider_exhausted": "exhausted", "provider_blocked": "blocked", "provider_rate_limited": "rate_limit", "provider_probe_failed": "probe_failed"}
_REFUSAL_KINDS, _LEARNED_KINDS = frozenset(_EV_KIND.values()), frozenset(_EV_KIND.values()) | {"capacity"}
_KNOWN_ROUTE_EVS = _EV_KIND.keys() | {"provider_unblocked", "route_observed", "route_result", "limit_learned"}
_END_EVS = frozenset(("attempt_ended", "job_ended", "launch_failed", "dropped", "thread_ended", "run_reaped"))
_STATUS_RE, _RETRY_DELAY_RE, _RESETS_UTC_RE = re.compile(r"^[1-5][0-9]{2}$"), re.compile(r"requested\s+(\d+)\s*s\s+retry delay"), re.compile(r"resets at\s+(\d{1,2}):(\d{2})\s*UTC")
_SOL_OPT, _LIGHT, _HARD = ({"id": "reasoningEffort", "value": "max"},), ("quick", "chore", "standard", "ui", "research"), ("rca", "risky", "design", "hard")

def _m(eid: str, inst: str, model: str, opt: tuple[dict[str, Any], ...] = (), leads: tuple[str, ...] = (), only: tuple[str, ...] = ()) -> dict[str, Any]:
    sel: dict[str, Any] = {"instanceId": inst, "model": model, **({"options": [dict(o) for o in opt]} if opt else {})}
    return {"id": eid, "selection": sel, "vendor": next((v for p, v in _VENDORS if model.rsplit("/", 1)[-1].lower().startswith(p)), inst), **({"leads": list(leads)} if leads else {}), **({"only": list(only)} if only else {})}

DEFAULT_MODELS: Mapping[str, tuple[dict[str, Any], ...]] = MappingProxyType({
    "build": (_m("neon", "antigravity", "gemini-4-neon", leads=_HARD), _m("cursor", "cursor", "default"), _m("terra", "codex", "gpt-6.1-terra", only=_LIGHT), _m("sonnet", "claudeAgent", "claude-sonnet-5-5", only=_LIGHT), _m("carbon", "antigravity", "gemini-4-carbon", only=_LIGHT), _m("sol", "codex", "gpt-6.2-sol", _SOL_OPT, _HARD, _HARD), _m("opus", "claudeAgent", "claude-opus-5-5", leads=_HARD, only=_HARD)),
    "fix": (_m("neon", "antigravity", "gemini-4-neon"), _m("sol-max", "codex", "gpt-6.2-sol", _SOL_OPT), _m("cursor", "cursor", "default"), _m("sonnet", "claudeAgent", "claude-sonnet-5-5"), _m("carbon", "antigravity", "gemini-4-carbon")),
    "review": (_m("astra-api", "openai-api", "openai/gpt-6.2-astra"), _m("astra-sub", "codex", "gpt-6.2-astra"), _m("opus-api", "anthropic-api", "anthropic/claude-opus-5-5"), _m("opus-sub", "claudeAgent", "claude-opus-5-5"), _m("neon", "antigravity", "gemini-4-neon"), _m("sol", "codex", "gpt-6.2-sol")),
    "panel": (_m("fable", "claudeAgent", "claude-fable-5-2"), _m("astra", "codex", "gpt-6.2-astra"), _m("grok", "cursor", "grok-4.7"), _m("sonnet", "claudeAgent", "claude-sonnet-5-5")),
})

class ProviderLimit(NamedTuple):
    provider: str; kind: str; until: float; since: float; strikes: int; reason: str | None = None

class OpenRun(NamedTuple):
    attempt: str; identity: str; item: Any; thread: str | None

class RouteState(NamedTuple):
    models: Mapping[str, tuple[Mapping[str, Any], ...]]; limits: Mapping[str, ProviderLimit]; capacity: Mapping[str, float]
    active_counts: Mapping[str, int]; now: float; unknown: tuple[dict[str, Any], ...]
    open_runs: Mapping[str, OpenRun] = MappingProxyType({}); stats: Mapping[tuple[str, str | None, str], tuple[int, int, int, float, float]] = MappingProxyType({}); events_seen: int = 0

class RouteDecision(NamedTuple):
    entry_id: str; selection: Mapping[str, Any]; vendor: str; identity: str; list_name: str
    task_type: str; fallback: bool; reason: str; why: Mapping[str, Any]; unknown: tuple[dict[str, Any], ...]

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _leaf(s: str) -> str: return s.rsplit("/", 1)[-1]
def _is_seq(v: Any) -> bool: return isinstance(v, Iterable) and not isinstance(v, (str, bytes))
def _item_key(v: Any) -> int | str | None: return v if (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, str) and bool(v)) else None
def _first_num(d: Mapping[str, Any], *keys: str) -> float | None: return next((v for k in keys if (v := _finite(d.get(k))) is not None), None)
def _cooldown_delay(strikes: int) -> float: return min(COOLDOWN_MAX_SECONDS, COOLDOWN_BASE_SECONDS * (1 << min(max(0, strikes - 1), 6)))
def _next_cooldown(limits: Mapping[str, ProviderLimit], prov: str, now: float) -> float: return _cooldown_delay((p.strikes if (p := limits.get(prov)) and p.until > now else 0) + 1)
def _pos_counts(raw: Mapping[str, Any]) -> dict[str, int]: return {k: int(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v > 0}
def _copy_sel(sel: Mapping[str, Any]) -> dict[str, Any]: return {"instanceId": sel["instanceId"], "model": sel["model"], **({"options": [dict(o) if isinstance(o, Mapping) else o for o in sel["options"]]} if isinstance(sel.get("options"), list) else {})}
def _bad_nums(d: Mapping[str, Any], nonneg: tuple[str, ...] = (), pos: tuple[str, ...] = (), any_f: tuple[str, ...] = ()) -> bool: return any(k in d and d[k] is not None and ((v := _finite(d[k])) is None or (k in nonneg and v < 0) or (k in pos and v <= 0)) for k in nonneg + pos + any_f)

def _finite(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)): return None
    try: return n if math.isfinite(n := float(v)) else None
    except OverflowError: return None

def _moment(v: Any) -> float | None:
    if not _s(v): return None
    try: s = datetime.fromisoformat(re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], v[:-1] + "+00:00" if v.endswith("Z") else v, count=1))
    except ValueError: return None
    return (s.replace(tzinfo=timezone.utc) if s.tzinfo is None else s).timestamp()

def _norm_task_type(kind: Any, task_type: Any) -> str:
    rt, rk = (_s(task_type) or "").strip().lower(), (_s(kind) or "").strip().lower()
    return "review" if (rt in _REVIEW_KINDS or rk in _REVIEW_KINDS) else ("fix" if (rt in _FIX_KINDS or rk in _FIX_KINDS) else ("panel" if "panel" in (rt, rk) else (rt if rt and rt != "build" else "standard")))

def identity(selection: Any) -> str:
    return f"{inst}:{_leaf(model)}" if isinstance(selection, Mapping) and (inst := _s(selection.get("instanceId"))) and (model := _s(selection.get("model"))) else ""

def is_retired_morph(value: Any) -> bool:
    inst, model = (str(value.get("instanceId") or "").lower(), str(value.get("model") or "").lower()) if isinstance(value, Mapping) else (tuple(p.lower() for p in value.partition(":")[::2]) if isinstance(value, str) else ("", ""))
    return inst == "morph" or model.startswith(("morph/", "morph-")) or (isinstance(value, Mapping) and "/morph-" in model)

def vendor_of(model: Any, models: Mapping[str, Any] = DEFAULT_MODELS) -> str | None:
    if isinstance(model, Mapping): want_id, low, names = identity(model).lower(), (m := (_s(model.get("model")) or "").strip().lower()), (_leaf(m).split(":")[0],) if m else ()
    else:
        low = (_s(model) or "").strip().lower()
        inst, sep, rest = low.partition(":")
        want_id, names = (f"{inst}:{_leaf(rest)}" if sep and inst and _leaf(rest) else ""), ((_leaf(rest), _leaf(inst)) if sep else ((_leaf(low),) if low else ()))
    entries = [e for g in models.values() if _is_seq(g) for e in g if isinstance(e, Mapping) and isinstance(e.get("selection"), Mapping)]
    return (want_id and next((_s(e.get("vendor")) for e in entries if identity(e["selection"]).lower() == want_id), None)) or next((_s(e.get("vendor")) for n in names if n for e in entries if _leaf(str(e["selection"].get("model") or "")).lower() == n), None) or next((v for n in names if n for p, v in _VENDORS if n.startswith(p)), None) or ("cursor" if (want_id.startswith("cursor:") or low.startswith(("cursor:", "cursor/"))) else None)

def _normalize_models(raw: Any) -> Mapping[str, tuple[Mapping[str, Any], ...]]:
    return MappingProxyType({ln: (tuple(e for e in raw[ln] if isinstance(e, Mapping) and _s(e.get("id")) and _s(e.get("vendor")) and identity(e.get("selection"))) if _is_seq(raw.get(ln)) else ()) or DEFAULT_MODELS[ln] for ln in LISTS}) if isinstance(raw, Mapping) else DEFAULT_MODELS

def _record_limit(limits: dict[str, ProviderLimit], prov: str, kind: str, until: float, since: float, reason: str | None = None, *, escalate: bool = False) -> None:
    if not prov or is_retired_morph(prov): return
    active = prev if (prev := limits.get(prov)) is not None and prev.until > since else None
    if active and active.until > until: until, kind = active.until, active.kind
    strikes = (active.strikes + 1) if (active and (escalate or kind == active.kind)) else 1
    limits[prov] = ProviderLimit(prov, kind, until, max(since, active.since) if active else since, strikes, reason or (active.reason if active else None))

def _seed_blocked(blocked: Any, limits: dict[str, ProviderLimit], now: float) -> None:
    items = (blocked["blocked"] if isinstance(blocked.get("blocked"), Mapping) else blocked).items() if isinstance(blocked, Mapping) else (((p, None) for p in blocked) if _is_seq(blocked) else ())
    for prov, e in items:
        if not _s(prov): continue
        if isinstance(e, Mapping):
            exp = f if (f := _finite(e.get("expires_at"))) is not None else _moment(e.get("until"))
            _record_limit(limits, prov, "rate_limit" if e.get("cooldown") else "blocked", math.inf if exp is None else exp, _finite(e.get("blocked_at")) or now, _s(e.get("reason")))
        else: _record_limit(limits, prov, "blocked", math.inf, now)

def _check_shape(raw: Any) -> tuple[str | None, Mapping[str, Any], float | None, str | None]:
    if not isinstance(raw, Mapping): return None, {}, None, "not_a_mapping"
    ts_raw, ev, data = raw.get("ts"), _s(raw.get("event")), raw.get("data")
    ts = _finite(ts_raw) if ts_raw is not None else None
    if ts_raw is not None and ts is None: return ev, {}, None, "bad_ts"
    if ev is None: return ("_quota_reset", raw, ts, None) if raw.get("kind") == "reset" and _s(raw.get("provider")) and _finite(raw.get("at")) is not None else (None, {}, ts, "missing_event")
    if data is not None and not isinstance(data, Mapping): return ev, {}, ts, "bad_data"
    for fld, chk, err in (("item", _item_key, "bad_item"), ("attempt", _item_key, "bad_attempt"), ("thread", _s, "bad_thread")):
        if raw.get(fld) is not None and chk(raw[fld]) is None: return ev, {}, ts, err
    d: Mapping[str, Any] = data or {}
    has_prov, err = (_s(d.get("provider")) or _s(raw.get("provider"))) is not None, None
    if ev not in _KNOWN_ROUTE_EVS and any(w in ev for w in ("route", "provider", "limit", "quota")): err = "unknown_route_event"
    elif ev in _EV_KIND or ev == "provider_unblocked": err = "bad_provider_event" if not has_prov else ("bad_limit_value" if _bad_nums(d, ("seconds",), (), ("reset_at", "expires_at")) else None)
    elif ev == "route_observed" and (_s(d.get("provider")) is None or not isinstance(d.get("success"), bool) or _bad_nums(d, (), ("demand",))): err = "bad_route_observed"
    elif ev == "limit_learned" and (not has_prov or (d.get("kind") is not None and d.get("kind") not in _LEARNED_KINDS) or _bad_nums(d, ("seconds",), ("capacity", "demand"), ("reset_at", "expires_at")) or (_first_num(d, "capacity", "demand", "reset_at", "expires_at", "seconds") is None and d.get("kind") not in _REFUSAL_KINDS)): err = "bad_limit_learned"
    elif ev == "route_result" and (("verified" in d and not isinstance(d["verified"], bool)) or _bad_nums(d, ("cost_usd", "seconds"))): err = "bad_route_result"
    elif ev == "job_ended" and d.get("outcome") == "refused" and d.get("kind") in ("quota_or_billing", "rate_limit") and _bad_nums(d, (), (), ("reset",)): err = "bad_limit_value"
    return ev, d, ts, err

def fold(events: Iterable[Any], *, models: Mapping[str, Any] | None = None, now: float | None = None, blocked: Any = None, active_counts: Mapping[str, Any] | None = None, base: RouteState | None = None) -> RouteState:
    """Fold journal events into an immutable RouteState (pure, zero I/O)."""
    catalog = _normalize_models(models if models is not None else (base.models if base else DEFAULT_MODELS))
    limits, capacity, open_runs, stats = (dict(base.limits), dict(base.capacity), dict(base.open_runs), dict(base.stats)) if base else ({}, {}, {}, {})
    unk, max_ts, seen = (list(base.unknown), base.now, base.events_seen) if base else ([], 0.0, 0)
    item_to_run, thread_to_run = {r.item: a for a, r in open_runs.items() if r.item is not None}, {r.thread: a for a, r in open_runs.items() if r.thread}
    seed_now = _finite(now)
    if blocked is not None: _seed_blocked(blocked, limits, seed_now if seed_now is not None else max_ts)

    def _unlink(run: OpenRun) -> None:
        if item_to_run.get(run.item) == run.attempt: item_to_run.pop(run.item, None)
        if thread_to_run.get(run.thread) == run.attempt: thread_to_run.pop(run.thread, None)

    def _find_run(att: Any, item: Any, thr: Any) -> OpenRun | None: return open_runs.get(att) if _s(att) else open_runs.get(item_to_run.get(item) or thread_to_run.get(thr) or "")

    for raw in events:
        ev, d, ts, err = _check_shape(raw)
        if err is not None or ev is None: unk.append({"index": seen, "event": ev, "reason": err}); seen += 1; continue
        seen += 1
        if ts is not None and ts > max_ts: max_ts = ts
        ev_ts, prov_d = (ts if ts is not None else max_ts), (_s(d.get("provider")) or _s(raw.get("provider")) or "")

        if ev == "_quota_reset": _record_limit(limits, raw["provider"], "exhausted", float(raw["at"]), ev_ts, "quota_reset")
        elif ev == "provider_unblocked": limits.pop(prov_d, None)
        elif ev == "provider_probe_failed": _record_limit(limits, prov_d, "probe_failed", math.inf, ev_ts, _s(d.get("error")), escalate=True)
        elif ev in _EV_KIND or ev == "limit_learned":
            if ev == "limit_learned" and (cap := _first_num(d, "capacity", "demand")) is not None: capacity[prov_d.partition(":")[0]] = cap
            reset, secs, raw_k = _first_num(d, "reset_at", "expires_at"), _finite(d.get("seconds")), _s(d.get("kind"))
            if ev != "limit_learned" or reset is not None or secs is not None or raw_k in _REFUSAL_KINDS:
                lkind = raw_k if raw_k in _REFUSAL_KINDS else _EV_KIND.get(ev, "rate_limit" if secs is not None else ("exhausted" if reset is not None else "blocked"))
                until = (ev_ts + (secs if secs and secs > 0 else _next_cooldown(limits, prov_d, ev_ts))) if (lkind == "rate_limit" and reset is None) else (reset if reset is not None else (ev_ts + secs if secs and secs > 0 else math.inf))
                _record_limit(limits, prov_d, lkind, until, ev_ts, _s(d.get("reason")) or (lkind if ev == "provider_exhausted" else None), escalate=(lkind == "rate_limit"))
        elif ev == "route_observed":
            prov, dem, ok = d["provider"], _finite(d.get("demand")), bool(d["success"])
            if dem and dem > 0: capacity[prov] = max(capacity.get(prov, dem), dem) if ok else max(1.0, min(capacity.get(prov, dem), dem - 1.0))
            if not ok:
                mod, reset, secs = _s(raw.get("model")) or _s(d.get("model")), _first_num(d, "reset_at", "expires_at"), _finite(d.get("seconds"))
                if reset is not None or (secs is not None and secs > 0): _record_limit(limits, f"{prov}:{_leaf(mod)}" if mod and ":" not in prov else prov, "rate_limit", reset if reset is not None else ev_ts + (secs or 0.0), ev_ts, _s(d.get("reason")), escalate=True)
        elif ev == "route_result" and (mod := _s(raw.get("model")) or _s(d.get("model"))):
            key = (_norm_task_type(raw.get("kind"), d.get("taskType") or d.get("task_type")), prov_d or None, _leaf(mod))
            c, v, cp, cost, sec = stats.get(key, (0, 0, 0, 0.0, 0.0))
            passed = d.get("verified") is True
            stats[key] = (c + 1, v + int(passed), cp + int(passed or d.get("outcome") == "completed"), cost + (_finite(d.get("cost_usd")) or 0.0), sec + (_finite(d.get("seconds")) or 0.0))
        elif ev == "attempt_started" and (att := _s(raw.get("attempt"))) and (mod := _s(raw.get("model"))) and prov_d:
            if att in open_runs: _unlink(open_runs[att])
            thr, item = _s(raw.get("thread")), _item_key(raw.get("item"))
            open_runs[att] = OpenRun(att, f"{prov_d}:{_leaf(mod)}", item, thr)
            if item is not None: item_to_run[item] = att
            if thr: thread_to_run[thr] = att
        elif ev == "launched" and (thr := _s(raw.get("thread"))) and (run := _find_run(raw.get("attempt"), _item_key(raw.get("item")), None)):
            if thread_to_run.get(run.thread) == run.attempt: thread_to_run.pop(run.thread, None)
            open_runs[run.attempt], thread_to_run[thr] = run._replace(thread=thr), run.attempt
        elif ev in _END_EVS:
            if (run := _find_run(raw.get("attempt"), _item_key(raw.get("item")), raw.get("thread"))): open_runs.pop(run.attempt, None); _unlink(run)
            if ev == "job_ended" and d.get("outcome") == "refused" and d.get("kind") in ("quota_or_billing", "rate_limit") and prov_d:
                reset = _finite(d.get("reset"))
                if reset is not None and ev_ts < reset <= _MAX_TS: _record_limit(limits, prov_d, "exhausted", reset, ev_ts, d["kind"])
                elif d["kind"] == "quota_or_billing": _record_limit(limits, prov_d, "blocked", math.inf, ev_ts, "quota_or_billing")
                else: _record_limit(limits, prov_d, "rate_limit", ev_ts + _next_cooldown(limits, prov_d, ev_ts), ev_ts, "rate_limit", escalate=True)

    eff_counts = _pos_counts(active_counts) if isinstance(active_counts, Mapping) else dict(Counter(r.identity for r in open_runs.values() if r.identity))
    return RouteState(catalog, MappingProxyType(limits), MappingProxyType(capacity), MappingProxyType(eff_counts), seed_now if seed_now is not None else max_ts, tuple(unk), MappingProxyType(open_runs), MappingProxyType(stats), seen)

def _as_state(state: Any) -> RouteState:
    if isinstance(state, RouteState): return state
    if isinstance(state, Mapping):
        raw_ev = state.get("events", ())
        st = fold(raw_ev if _is_seq(raw_ev) else (), models=state.get("models") if isinstance(state.get("models"), Mapping) else None, now=_finite(state.get("now")), blocked=state.get("blocked"), active_counts=state.get("active_counts") if isinstance(state.get("active_counts"), Mapping) else None)
        return st if _is_seq(raw_ev) else st._replace(unknown=({"index": -1, "event": None, "reason": "bad_events"},) + st.unknown)
    if _is_seq(getattr(state, "events", None)): return fold(state.events)
    if _is_seq(state): return fold(state)
    return RouteState(DEFAULT_MODELS, MappingProxyType({}), MappingProxyType({}), MappingProxyType({}), 0.0, ({"index": -1, "event": None, "reason": "bad_state"},))

def pick(state: Any, task: Any) -> RouteDecision:
    """Pick a model from coordinator/models.json using learned limits alone; never drops a task."""
    st, t = _as_state(state), {"task_type": task.strip().lower()} if isinstance(task, str) and task.strip() else (task if isinstance(task, Mapping) else {})
    explicit, raw_kind = _s(t.get("list")) or _s(t.get("list_name")), (_s(t.get("kind")) or "").strip().lower()
    raw_type = (_s(t.get("task_type")) or _s(t.get("taskType")) or _s(t.get("type")) or raw_kind or "").strip().lower()
    list_name = explicit if explicit in LISTS else (nt if (nt := _norm_task_type(raw_kind, raw_type)) in ("review", "fix", "panel") else "build")
    task_type = list_name if list_name != "build" else ("standard" if raw_type in ("", "build") else raw_type)
    preferred = _s(t.get("preferred")) or _s(t.get("builder")) or _s(t.get("reviewer"))
    now = t_now if (t_now := _finite(t.get("now"))) is not None else st.now
    counts = _pos_counts(t["active_counts"]) if isinstance(t.get("active_counts"), Mapping) else st.active_counts

    pool = [e for e in st.models.get(list_name, DEFAULT_MODELS[list_name]) if not is_retired_morph(e["selection"]) and not (list_name in ("build", "fix") and e["selection"]["instanceId"] == "openai-api")] or list(DEFAULT_MODELS[list_name])
    excluded_by: str | None = None
    if list_name == "review":
        bmods = (list(t["builder_models"]) if _is_seq(t.get("builder_models")) else []) + ([t["builder_model"]] if t.get("builder_model") is not None else [])
        builder_v = ({t["builder_vendor"]} if _s(t.get("builder_vendor")) else set()) | {v for bm in bmods if (v := vendor_of(bm, st.models))}
        exclude_v = {v for v in (t["exclude_vendors"] if _is_seq(t.get("exclude_vendors")) else ()) if _s(v)}
        if builder_v or exclude_v:
            pool = [e for e in pool if e["vendor"] not in (builder_v | exclude_v)] or [e for e in pool if e["vendor"] not in builder_v]
            if not pool: excluded_by = "builder_vendor_independence"
    eligible = ([e for e in pool if e["id"] == preferred or not _is_seq(e.get("only")) or task_type in e["only"]] or list(pool)) if pool else []
    if eligible and callable(allow_fn := t.get("allow")) and not (eligible := [e for e in eligible if allow_fn(e)]): excluded_by = "allow_predicate"
    if not eligible: return RouteDecision("", MappingProxyType({}), "", "", list_name, task_type, True, "no_permitted_model", MappingProxyType({"queued": True, "excluded_by": excluded_by or "empty_catalog"}), st.unknown)

    ref_raw = t.get("refused") if t.get("refused") is not None else t.get("tried")
    refused = {ident for r in (ref_raw if _is_seq(ref_raw) else ()) if (ident := identity(r) if isinstance(r, Mapping) else (_s(r) or ""))}
    ranked = [e for _, e in sorted(enumerate(eligible), key=lambda it: (0 if it[1]["id"] == preferred else (1 if _is_seq(it[1].get("leads")) and task_type in it[1]["leads"] else 2), it[0]))]
    unblocked, blocked_info = [], []
    for rank, entry in enumerate(ranked):
        ident, inst = identity(entry["selection"]), str(entry["selection"]["instanceId"])
        lim = max((lim for k in (ident, inst, str(entry["vendor"])) if (lim := st.limits.get(k)) is not None and lim.until > now), key=lambda x: x.until, default=None)
        is_ref = ident in refused or inst in refused
        if lim is None and not is_ref: unblocked.append((rank, entry))
        else: blocked_info.append((rank, entry, is_ref, lim.until if lim else math.inf, lim.since if lim else now, lim.kind if lim else "task_refused"))

    def _score(rank: int, entry: Mapping[str, Any]) -> tuple[tuple[Any, ...], dict[str, Any]]:
        prov, mod, ident = str(entry["selection"]["instanceId"]), _leaf(str(entry["selection"]["model"])), identity(entry["selection"])
        cnt, ver, comp, cost, sec = st.stats.get((task_type, prov, mod), st.stats.get((task_type, None, mod), (0, 0, 0, 0.0, 0.0)))
        cap, pload = st.capacity.get(prov), sum(c for k, c in counts.items() if k.partition(":")[0] == prov and c > 0)
        pressure, load = ((pload / cap) if (cap is not None and cap > 0) else 0.0), counts.get(ident, 0)
        key = (pressure >= 1.0, 0 if _is_seq(entry.get("leads")) and task_type in entry["leads"] else 1, -(ver / cost) if cost > 0 else 0.0, ((cnt - comp) / cnt) if cnt > 0 else 0.0, -(ver / cnt) if cnt > 0 else 0.0, (sec / cnt) if (cnt > 0 and sec > 0) else math.inf, pressure, load, rank)
        return key, {"provider": prov, "capacity": cap, "provider_load": pload, "provider_pressure": pressure, "active_on_route": load, "observations": cnt, "verified": ver, "completed": comp, "cost_usd": cost, "seconds": sec, "blocked_skipped": len(blocked_info)}

    if unblocked:
        fallback = False
        if preferred is not None and unblocked[0][1]["id"] == preferred: chosen_rank, chosen, reason = unblocked[0][0], unblocked[0][1], "preferred"; _, why = _score(chosen_rank, chosen)
        else: chosen_rank, chosen, _, why = min(((r, e, *_score(r, e)) for r, e in unblocked), key=lambda x: x[2]); reason = "rerouted_past_limit" if blocked_info else "ranked"
    else:
        chosen_rank, chosen, is_ref, until, _, b_reason = min(blocked_info, key=lambda x: (x[3], x[2], x[4], x[0]))
        _, why = _score(chosen_rank, chosen)
        why.update(fallback_limit=b_reason, fallback_until=None if until == math.inf else until, retry_after=None if until == math.inf else max(0.0, until - now), refused_retry=is_ref)
        reason, fallback = ("all_blocked_earliest_expiry" if until < math.inf else "all_blocked_indefinite"), True
    return RouteDecision(str(chosen["id"]), MappingProxyType(_copy_sel(chosen["selection"])), str(chosen["vendor"]), identity(chosen["selection"]), list_name, task_type, fallback, reason, MappingProxyType(why), st.unknown)

def observe_event(selection: Mapping[str, Any], *, demand: int = 1, success: bool = True, ts: float | None = None, actor: str = "route") -> dict[str, Any]:
    """Build a pure `route_observed` journal event for tick.py to append."""
    if not identity(selection): raise ValueError("selection requires non-empty instanceId and model")
    if type(demand) is not int or demand < 1 or type(success) is not bool or (ts is not None and _finite(ts) is None): raise ValueError("invalid observe_event arguments")
    return {"v": 1, "event": "route_observed", "actor": actor, "model": str(selection["model"]), "data": {"provider": str(selection["instanceId"]), "demand": demand, "success": success}, **({"ts": float(ts)} if ts is not None else {})}

def learn_refusal(selection: Mapping[str, Any], failure: Any, *, now: float, prev_strikes: int = 0, actor: str = "route") -> dict[str, Any] | None:
    """Parse a provider failure into a pure `limit_learned` journal event, or None if not a limit."""
    ident = identity(selection)
    if not ident or is_retired_morph(selection) or _finite(now) is None: return None
    try: parsed = json.loads(failure) if isinstance(failure, str) else failure
    except ValueError: parsed = failure
    status, reset = None, None
    if isinstance(parsed, Mapping):
        if isinstance(thr := parsed.get("thread"), Mapping):
            runs = parsed["recentRuns"] if _is_seq(parsed.get("recentRuns")) else ()
            parsed = next((r for r in runs if isinstance(r, Mapping) and r.get("runId") == thr.get("latestRunId")), thr)
            if parsed.get("status") != "failed": return None
        err = parsed.get("error") if isinstance(parsed.get("error"), Mapping) else {}
        status = next((int(c) for p in (parsed, err) for k in ("statusCode", "status", "code") if _STATUS_RE.match(c := str(p.get(k)))), None)
        if status in (400, 422): return None
        if status == 429 and isinstance(hdrs := (parsed.get("headers") or err.get("headers")), Mapping):
            low_h = {k.lower(): v for k, v in hdrs.items() if isinstance(k, str)}
            retry = low_h.get("retry-after")
            cands: list[tuple[Any, float]] = [(retry, now), (low_h.get("x-ratelimit-reset"), 0.0)]
            if isinstance(retry, str) and "," in retry:
                try: cands[0] = (stamp.timestamp() if (stamp := parsedate_to_datetime(retry)).tzinfo is not None else None, 0.0)
                except (ValueError, OverflowError, OSError): cands[0] = (None, 0.0)
            for val, off in cands:
                if not isinstance(val, bool) and val is not None:
                    try:
                        if math.isfinite(cand := off + float(val)) and now < cand <= _MAX_TS: reset = cand; break
                    except (TypeError, ValueError, OverflowError): pass
        text = json.dumps(parsed, default=lambda o: dict(o) if isinstance(o, Mapping) else str(o))
    else: text = failure if isinstance(failure, str) else str(parsed or "")
    if reset is None:
        if (m := _RETRY_DELAY_RE.search(text)) and (int(m.group(1)) > COOLDOWN_BASE_SECONDS or re.search(r"daily (usage )?limit", text, re.I)):
            reset = cand if (cand := now + int(m.group(1))) <= _MAX_TS else None
        elif (m2 := _RESETS_UTC_RE.search(text)) and 0 <= (h := int(m2.group(1))) <= 23 and 0 <= (mn := int(m2.group(2))) <= 59 and 0.0 <= now <= _MAX_TS:
            at = datetime.fromtimestamp(now, timezone.utc).replace(hour=h, minute=mn, second=0, microsecond=0).timestamp()
            reset = cand if (cand := at if at > now else at + 86400.0) <= _MAX_TS else None
    low = text.lower()
    if reset is not None: data: dict[str, Any] = {"kind": "exhausted", "reset_at": reset, "reason": "reported_reset"}
    elif (w := next((w for w in _QUOTA_WORDS if w in low), None)) is not None: data = {"kind": "blocked", "seconds": QUOTA_BLOCK_SECONDS, "reason": w}
    elif (w := next((w for w in _RATE_LIMIT_WORDS if w in low), None) or ("http_429" if status == 429 else None)) is not None: data = {"kind": "rate_limit", "seconds": _cooldown_delay(prev_strikes + 1), "reason": w}
    else: return None
    return {"v": 1, "ts": now, "event": "limit_learned", "actor": actor, "data": {"provider": ident, **data}}
