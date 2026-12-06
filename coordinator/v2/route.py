"""Pure model routing and learned provider limits from journal events (Harness v2 FR9)."""
from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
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
_VENDORS = (
    ("claude", "anthropic"), ("gpt", "openai"), ("o3", "openai"), ("o4", "openai"),
    ("kimi", "moonshot"), ("gemini", "google"), ("grok", "xai"), ("deepseek", "deepseek"),
    ("glm", "zai"), ("qwen", "qwen"), ("minimax", "minimax"), ("cursor", "cursor"),
)
_QUOTA_WORDS = (
    "spend limit", "usage limit", "quota exhausted", "quota exceeded",
    "insufficient_quota", "exceeded your current quota",
    "no credits remaining", "credit balance", "insufficient balance",
)
_RATE_LIMIT_WORDS = (
    "rate limit", "rate_limit", "too many requests", "service_overloaded",
    "overloaded", "retry delay", "try again later",
)
_REVIEW_KINDS, _FIX_KINDS = frozenset({"review", "gate", "prereview", "vote"}), frozenset({"fix", "check", "prereview-fix"})
_PROVIDER_BLOCK_EVS = frozenset({"provider_blocked", "provider_exhausted", "provider_rate_limited", "provider_probe_failed"})
_REFUSAL_KINDS = frozenset({"blocked", "exhausted", "rate_limit", "probe_failed"})
_LEARNED_KINDS = _REFUSAL_KINDS | frozenset({"capacity"})
_KNOWN_ROUTE_EVS = _PROVIDER_BLOCK_EVS | frozenset({"provider_unblocked", "route_observed", "route_result", "limit_learned"})
_DOMAIN_WORDS = ("route", "provider", "limit", "quota")
_END_EVS = frozenset({"attempt_ended", "job_ended", "launch_failed", "dropped", "thread_ended", "run_reaped"})
_STATUS_RE, _FRACTION_RE = re.compile(r"^[1-5][0-9]{2}$"), re.compile(r"\.(\d+)")
_RETRY_DELAY_RE = re.compile(r"requested\s+(\d+)\s*s\s+retry delay")
_DAILY_LIMIT_RE, _RESETS_UTC_RE = re.compile(r"daily (usage )?limit", re.I), re.compile(r"resets at\s+(\d{1,2}):(\d{2})\s*UTC")
_SOL_OPT, _LIGHT, _HARD = ({"id": "reasoningEffort", "value": "max"},), ("quick", "chore", "standard", "ui", "research"), ("rca", "risky", "design", "hard")

def _m(eid: str, inst: str, model: str, vendor: str, opt: tuple[dict[str, Any], ...] = (),
       leads: tuple[str, ...] = (), only: tuple[str, ...] = ()) -> dict[str, Any]:
    sel: dict[str, Any] = {"instanceId": inst, "model": model, **({"options": [dict(o) for o in opt]} if opt else {})}
    return {"id": eid, "selection": sel, "vendor": vendor, **({"leads": list(leads)} if leads else {}), **({"only": list(only)} if only else {})}

DEFAULT_MODELS: Mapping[str, tuple[dict[str, Any], ...]] = MappingProxyType({
    "build": (
        _m("neon", "antigravity", "gemini-4-neon", "google", leads=_HARD), _m("cursor", "cursor", "default", "cursor"),
        _m("terra", "codex", "gpt-6.1-terra", "openai", only=_LIGHT), _m("sonnet", "claudeAgent", "claude-sonnet-5-5", "anthropic", only=_LIGHT),
        _m("carbon", "antigravity", "gemini-4-carbon", "google", only=_LIGHT), _m("sol", "codex", "gpt-6.2-sol", "openai", _SOL_OPT, _HARD, _HARD),
        _m("opus", "claudeAgent", "claude-opus-5-5", "anthropic", leads=_HARD, only=_HARD),
    ),
    "fix": (
        _m("neon", "antigravity", "gemini-4-neon", "google"), _m("sol-max", "codex", "gpt-6.2-sol", "openai", _SOL_OPT),
        _m("cursor", "cursor", "default", "cursor"), _m("sonnet", "claudeAgent", "claude-sonnet-5-5", "anthropic"), _m("carbon", "antigravity", "gemini-4-carbon", "google"),
    ),
    "review": (
        _m("astra-api", "openai-api", "openai/gpt-6.2-astra", "openai"), _m("astra-sub", "codex", "gpt-6.2-astra", "openai"),
        _m("opus-api", "anthropic-api", "anthropic/claude-opus-5-5", "anthropic"), _m("opus-sub", "claudeAgent", "claude-opus-5-5", "anthropic"),
        _m("neon", "antigravity", "gemini-4-neon", "google"), _m("sol", "codex", "gpt-6.2-sol", "openai"),
    ),
    "panel": (
        _m("fable", "claudeAgent", "claude-fable-5-2", "anthropic"), _m("astra", "codex", "gpt-6.2-astra", "openai"),
        _m("grok", "cursor", "grok-4.7", "xai"), _m("sonnet", "claudeAgent", "claude-sonnet-5-5", "anthropic"),
    ),
})

class ProviderLimit(NamedTuple):
    provider: str; kind: str; until: float; since: float; strikes: int; reason: str | None = None

class OpenRun(NamedTuple):
    attempt: str; identity: str; item: Any; thread: str | None

class RouteState(NamedTuple):
    models: Mapping[str, tuple[Mapping[str, Any], ...]]; limits: Mapping[str, ProviderLimit]; capacity: Mapping[str, float]
    active_counts: Mapping[str, int]; now: float; unknown: tuple[dict[str, Any], ...]
    open_runs: Mapping[str, OpenRun] = MappingProxyType({})
    stats: Mapping[tuple[str, str | None, str], tuple[int, int, int, float, float]] = MappingProxyType({})
    events_seen: int = 0

class RouteDecision(NamedTuple):
    entry_id: str; selection: Mapping[str, Any]; vendor: str; identity: str
    list_name: str; task_type: str; fallback: bool; reason: str
    why: Mapping[str, Any]; unknown: tuple[dict[str, Any], ...]

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _is_seq(v: Any) -> bool: return isinstance(v, Iterable) and not isinstance(v, (str, bytes))
def _item_key(v: Any) -> int | str | None: return v if (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, str) and bool(v)) else None
def _first_num(d: Mapping[str, Any], *keys: str) -> float | None: return next((v for k in keys if (v := _finite(d.get(k))) is not None), None)
def _cooldown_delay(strikes: int, base: float = COOLDOWN_BASE_SECONDS, cap: float = COOLDOWN_MAX_SECONDS) -> float: return min(cap, base * (1 << min(max(0, strikes - 1), 6)))
def _copy_sel(sel: Mapping[str, Any]) -> dict[str, Any]: return {"instanceId": sel["instanceId"], "model": sel["model"], **({"options": [dict(o) if isinstance(o, Mapping) else o for o in sel["options"]]} if _is_seq(sel.get("options")) else {})}

def _finite(v: Any) -> float | None:
    if not isinstance(v, (int, float)) or isinstance(v, bool): return None
    try: n = float(v)
    except OverflowError: return None
    return n if math.isfinite(n) else None

def _moment(v: Any) -> float | None:
    if not isinstance(v, str) or not v: return None
    try: stamp = datetime.fromisoformat(_FRACTION_RE.sub(lambda m: "." + (m.group(1) + "000000")[:6], v[:-1] + "+00:00" if v.endswith("Z") else v, count=1))
    except ValueError: return None
    return (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp).timestamp()

def _norm_task_type(kind: Any, task_type: Any) -> str:
    rt, rk = (_s(task_type) or "").strip().lower(), (_s(kind) or "").strip().lower()
    return "review" if (rt in _REVIEW_KINDS or rk in _REVIEW_KINDS) else ("fix" if (rt in _FIX_KINDS or rk in _FIX_KINDS) else ("panel" if (rt == "panel" or rk == "panel") else (rt if rt and rt != "build" else "standard")))

def identity(selection: Any) -> str:
    if not isinstance(selection, Mapping): return ""
    inst, model = _s(selection.get("instanceId")), _s(selection.get("model"))
    return f"{inst}:{model.rsplit('/', 1)[-1]}" if inst and model else ""

def is_retired_morph(value: Any) -> bool:
    if isinstance(value, Mapping):
        inst, model = str(value.get("instanceId") or "").lower(), str(value.get("model") or "").lower()
        return inst == "morph" or model.startswith(("morph/", "morph-")) or "/morph-" in model
    if isinstance(value, str):
        inst, _, model = value.partition(":")
        return inst.lower() == "morph" or model.lower().startswith(("morph/", "morph-"))
    return False

def vendor_of(model: Any, models: Mapping[str, Any] = DEFAULT_MODELS) -> str | None:
    if isinstance(model, Mapping):
        want_id, low = identity(model).lower(), (_s(model.get("model")) or "").strip().lower()
        names: tuple[str, ...] = (low.rsplit("/", 1)[-1].split(":")[0],) if low else ()
    else:
        low = (_s(model) or "").strip().lower()
        inst, sep, rest = low.partition(":")
        leaf = rest.rsplit("/", 1)[-1]
        want_id, names = (f"{inst}:{leaf}" if sep and inst and leaf else ""), ((leaf, inst.rsplit("/", 1)[-1]) if sep else ((low.rsplit("/", 1)[-1],) if low else ()))
    entries = [e for g in models.values() if _is_seq(g) for e in g if isinstance(e, Mapping) and isinstance(e.get("selection"), Mapping)]
    hit = (want_id and next((_s(e.get("vendor")) for e in entries if identity(e["selection"]).lower() == want_id), None)) or next((_s(e.get("vendor")) for n in names if n for e in entries if str(e["selection"].get("model") or "").rsplit("/", 1)[-1].lower() == n), None) or next((v for n in names if n for prefix, v in _VENDORS if n.startswith(prefix)), None)
    return hit or ("cursor" if (want_id.startswith("cursor:") or low.startswith(("cursor:", "cursor/"))) else None)

def _freeze_entry(e: Mapping[str, Any]) -> Mapping[str, Any]:
    s = e["selection"]
    sel = MappingProxyType({"instanceId": str(s["instanceId"]), "model": str(s["model"]), **({"options": tuple(MappingProxyType(dict(o)) if isinstance(o, Mapping) else o for o in s["options"])} if _is_seq(s.get("options")) else {})})
    return MappingProxyType({"id": str(e["id"]), "selection": sel, "vendor": str(e["vendor"]), **{k: tuple(str(x) for x in e[k] if _s(x)) for k in ("leads", "only") if _is_seq(e.get(k))}})
_FROZEN_DEFAULTS: Mapping[str, tuple[Mapping[str, Any], ...]] = MappingProxyType({ln: tuple(_freeze_entry(e) for e in DEFAULT_MODELS[ln]) for ln in LISTS})
def _normalize_models(raw: Any) -> Mapping[str, tuple[Mapping[str, Any], ...]]:
    if not isinstance(raw, Mapping): return _FROZEN_DEFAULTS
    return MappingProxyType({ln: (tuple(_freeze_entry(e) for e in raw[ln] if isinstance(e, Mapping) and _s(e.get("id")) and _s(e.get("vendor")) and isinstance(e.get("selection"), Mapping) and bool(identity(e["selection"]))) if _is_seq(raw.get(ln)) else ()) or _FROZEN_DEFAULTS[ln] for ln in LISTS})

def _record_limit(limits: dict[str, ProviderLimit], prov: str, kind: str, until: float, since: float,
                  reason: str | None = None, *, escalate: bool = False) -> None:
    if not prov or is_retired_morph(prov): return
    prev = limits.get(prov)
    active = prev if (prev is not None and prev.until > since) else None
    if active is not None and active.until > until: until, kind, reason = active.until, active.kind, active.reason or reason
    strikes = (active.strikes + 1) if (active is not None and (escalate or kind == active.kind)) else 1
    limits[prov] = ProviderLimit(prov, kind, until, max(since, active.since) if active else since, strikes, reason or (active.reason if active else None))

def _seed_blocked(blocked: Any, limits: dict[str, ProviderLimit], now: float) -> None:
    if isinstance(blocked, Mapping):
        inner = blocked.get("blocked")
        src: Mapping[Any, Any] = inner if isinstance(inner, Mapping) else blocked
        for prov, entry in src.items():
            if _s(prov) and not is_retired_morph(prov):
                if isinstance(entry, Mapping):
                    exp = _finite(entry.get("expires_at"))
                    exp = _moment(entry.get("until")) if exp is None else exp
                    _record_limit(limits, prov, "rate_limit" if entry.get("cooldown") else "blocked", math.inf if exp is None else exp, _finite(entry.get("blocked_at")) or now, _s(entry.get("reason")))
                else: _record_limit(limits, prov, "blocked", math.inf, now)
    elif isinstance(blocked, Iterable) and not isinstance(blocked, (str, bytes)):
        for prov in blocked:
            if _s(prov): _record_limit(limits, prov, "blocked", math.inf, now)

def _bad_nums(d: Mapping[str, Any], nonneg: tuple[str, ...] = (), pos: tuple[str, ...] = (), any_f: tuple[str, ...] = ()) -> bool:
    return (any(k in d and d[k] is not None and ((v := _finite(d[k])) is None or v < 0) for k in nonneg)
            or any(k in d and d[k] is not None and ((v := _finite(d[k])) is None or v <= 0) for k in pos)
            or any(k in d and d[k] is not None and _finite(d[k]) is None for k in any_f))

def _check_shape(raw: Any) -> tuple[str | None, Mapping[str, Any], float | None, str | None]:
    if not isinstance(raw, Mapping): return None, {}, None, "not_a_mapping"
    ts_raw = raw.get("ts")
    ts = _finite(ts_raw) if ts_raw is not None else None
    if ts_raw is not None and ts is None: return _s(raw.get("event")), {}, None, "bad_ts"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None:
        if raw.get("kind") == "reset" and _s(raw.get("provider")) and _finite(raw.get("at")) is not None: return "_quota_reset", raw, ts, None
        return None, {}, ts, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, ts, "bad_data"
    if "item" in raw and raw["item"] is not None and _item_key(raw["item"]) is None: return ev, {}, ts, "bad_item"
    if "attempt" in raw and raw["attempt"] is not None and _item_key(raw["attempt"]) is None: return ev, {}, ts, "bad_attempt"
    if "thread" in raw and raw["thread"] is not None and _s(raw["thread"]) is None: return ev, {}, ts, "bad_thread"
    d: Mapping[str, Any] = data or {}
    if ev not in _KNOWN_ROUTE_EVS and any(w in ev for w in _DOMAIN_WORDS): return ev, d, ts, "unknown_route_event"
    if ev in _PROVIDER_BLOCK_EVS or ev == "provider_unblocked":
        if _s(d.get("provider")) is None and _s(raw.get("provider")) is None: return ev, d, ts, "bad_provider_event"
        if _bad_nums(d, nonneg=("seconds",), any_f=("reset_at", "expires_at")): return ev, d, ts, "bad_limit_value"
    elif ev == "route_observed" and (_s(d.get("provider")) is None or not isinstance(d.get("success"), bool) or _bad_nums(d, pos=("demand",))): return ev, d, ts, "bad_route_observed"
    elif ev == "limit_learned":
        lkind = d.get("kind")
        if ((_s(d.get("provider")) is None and _s(raw.get("provider")) is None) or (lkind is not None and (not isinstance(lkind, str) or lkind not in _LEARNED_KINDS)) or _bad_nums(d, nonneg=("seconds",), pos=("capacity", "demand"), any_f=("reset_at", "expires_at")) or not (_first_num(d, "capacity", "demand", "reset_at", "expires_at", "seconds") is not None or (isinstance(lkind, str) and lkind in _REFUSAL_KINDS))): return ev, d, ts, "bad_limit_learned"
    elif ev == "route_result" and (("verified" in d and not isinstance(d["verified"], bool)) or _bad_nums(d, nonneg=("cost_usd", "seconds"))): return ev, d, ts, "bad_route_result"
    elif ev == "job_ended" and d.get("outcome") == "refused" and d.get("kind") in ("quota_or_billing", "rate_limit") and _bad_nums(d, any_f=("reset",)): return ev, d, ts, "bad_limit_value"
    return ev, d, ts, None

def fold(events: Iterable[Any], *, models: Mapping[str, Any] | None = None, now: float | None = None,
         blocked: Any = None, active_counts: Mapping[str, Any] | None = None,
         base: RouteState | None = None) -> RouteState:
    """Fold journal events into an immutable RouteState (pure, zero I/O)."""
    catalog = _normalize_models(models if models is not None else (base.models if base is not None else DEFAULT_MODELS))
    limits, capacity, open_runs = (dict(base.limits), dict(base.capacity), dict(base.open_runs)) if base is not None else ({}, {}, {})
    stats: defaultdict[tuple[str, str | None, str], list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
    if base is not None:
        for sk, sv in base.stats.items(): stats[sk] = [float(x) for x in sv]
    unk, max_ts, base_seen, seen_here = (list(base.unknown) if base is not None else []), (base.now if base is not None else 0.0), (base.events_seen if base is not None else 0), 0
    item_to_run: dict[Any, str] = {r.item: att for att, r in open_runs.items() if r.item is not None}
    thread_to_run: dict[str, str] = {r.thread: att for att, r in open_runs.items() if r.thread}
    seed_now = _finite(now)
    if blocked is not None: _seed_blocked(blocked, limits, seed_now if seed_now is not None else max_ts)

    def _unlink(run: OpenRun) -> None:
        if run.item is not None and item_to_run.get(run.item) == run.attempt: item_to_run.pop(run.item, None)
        if run.thread and thread_to_run.get(run.thread) == run.attempt: thread_to_run.pop(run.thread, None)

    def _find_run(att: Any, item: Any, thr: Any) -> OpenRun | None:
        if (ak := _item_key(att)) is not None: return open_runs.get(str(ak))
        rkey = (item_to_run.get(item) if item is not None else None) or (thread_to_run.get(str(thr)) if _s(thr) else None)
        return open_runs.get(rkey) if rkey else None

    for idx, raw in enumerate(events):
        seen_here += 1
        ev, d, ts, err = _check_shape(raw)
        if err is not None or ev is None: unk.append({"index": base_seen + idx, "event": ev, "reason": err}); continue
        if ts is not None and ts > max_ts: max_ts = ts
        ev_ts, prov_d = (ts if ts is not None else max_ts), (_s(d.get("provider")) or _s(raw.get("provider")) or "")

        if ev == "_quota_reset": _record_limit(limits, str(raw["provider"]), "exhausted", float(raw["at"]), ev_ts, "quota_reset")
        elif ev == "provider_unblocked": limits.pop(prov_d, None)
        elif ev == "provider_probe_failed": _record_limit(limits, prov_d, "probe_failed", math.inf, ev_ts, _s(d.get("error")), escalate=True)
        elif ev in ("provider_exhausted", "provider_blocked", "provider_rate_limited", "limit_learned"):
            if ev == "limit_learned" and (cap := _first_num(d, "capacity", "demand")) is not None: capacity[prov_d.partition(":")[0]] = cap
            reset, secs, raw_k = _first_num(d, "reset_at", "expires_at"), _finite(d.get("seconds")), _s(d.get("kind"))
            has_refusal = (ev != "limit_learned") or (reset is not None) or (secs is not None) or (raw_k in _REFUSAL_KINDS)
            if has_refusal:
                lkind = raw_k if raw_k in _REFUSAL_KINDS else {"provider_exhausted": "exhausted", "provider_blocked": "blocked", "provider_rate_limited": "rate_limit"}.get(ev, "rate_limit" if secs is not None else ("exhausted" if reset is not None else "blocked"))
                if lkind == "rate_limit" and reset is None:
                    prev = limits.get(prov_d)
                    until = ev_ts + (secs if (secs is not None and secs > 0) else _cooldown_delay((prev.strikes if prev and prev.until > ev_ts else 0) + 1))
                else: until = reset if reset is not None else ((ev_ts + secs) if (secs is not None and secs > 0) else math.inf)
                _record_limit(limits, prov_d, lkind, until, ev_ts, _s(d.get("reason")) or (lkind if ev == "provider_exhausted" else None), escalate=(lkind == "rate_limit"))
        elif ev == "route_observed":
            prov, dem, ok = str(d["provider"]), _finite(d.get("demand")), bool(d["success"])
            if dem is not None and dem > 0:
                prev_cap = capacity.get(prov, dem)
                capacity[prov] = max(prev_cap, dem) if ok else max(1.0, min(prev_cap, dem - 1.0))
            if not ok:
                mod = _s(raw.get("model")) or _s(d.get("model"))
                key = f"{prov}:{mod.rsplit('/', 1)[-1]}" if mod and ":" not in prov else prov
                reset, secs = _first_num(d, "reset_at", "expires_at"), _finite(d.get("seconds"))
                if reset is not None or (secs is not None and secs > 0):
                    _record_limit(limits, key, "rate_limit", reset if reset is not None else ev_ts + (secs or 0.0), ev_ts, _s(d.get("reason")), escalate=True)
        elif ev == "route_result":
            mod = _s(raw.get("model")) or _s(d.get("model"))
            if mod:
                tt = _norm_task_type(raw.get("kind"), d.get("taskType") or d.get("task_type"))
                agg = stats[(tt, prov_d or None, mod.rsplit("/", 1)[-1])]
                passed = d.get("verified") is True
                agg[0] += 1; agg[1] += int(passed); agg[2] += int(passed or d.get("outcome") == "completed")
                agg[3] += _finite(d.get("cost_usd")) or 0.0; agg[4] += _finite(d.get("seconds")) or 0.0
        elif ev == "attempt_started":
            att, mod = (str(ak) if (ak := _item_key(raw.get("attempt"))) is not None else None), _s(raw.get("model"))
            if att and mod and prov_d:
                if att in open_runs: _unlink(open_runs[att])
                thr, item = _s(raw.get("thread")), _item_key(raw.get("item"))
                open_runs[att] = OpenRun(att, f"{prov_d}:{mod.rsplit('/', 1)[-1]}", item, thr)
                if item is not None: item_to_run[item] = att
                if thr: thread_to_run[thr] = att
        elif ev == "launched":
            run, thr = _find_run(raw.get("attempt"), _item_key(raw.get("item")), None), _s(raw.get("thread"))
            if run is not None and thr:
                if run.thread and thread_to_run.get(run.thread) == run.attempt: thread_to_run.pop(run.thread, None)
                open_runs[run.attempt] = run._replace(thread=thr); thread_to_run[thr] = run.attempt
        elif ev in _END_EVS:
            if (run := _find_run(raw.get("attempt"), _item_key(raw.get("item")), raw.get("thread"))) is not None:
                open_runs.pop(run.attempt, None); _unlink(run)
            if ev == "job_ended" and d.get("outcome") == "refused" and d.get("kind") in ("quota_or_billing", "rate_limit") and prov_d:
                reset = _finite(d.get("reset"))
                if reset is not None and ev_ts < reset <= _MAX_TS: _record_limit(limits, prov_d, "exhausted", reset, ev_ts, str(d["kind"]))
                elif d["kind"] == "quota_or_billing": _record_limit(limits, prov_d, "blocked", math.inf, ev_ts, "quota_or_billing")
                else:
                    prev = limits.get(prov_d)
                    _record_limit(limits, prov_d, "rate_limit", ev_ts + _cooldown_delay((prev.strikes if prev and prev.until > ev_ts else 0) + 1), ev_ts, "rate_limit", escalate=True)

    eff_now = seed_now if seed_now is not None else max_ts
    eff_counts = ({str(k): int(v) for k, v in active_counts.items() if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v > 0} if isinstance(active_counts, Mapping) else dict(Counter(r.identity for r in open_runs.values() if r.identity)))
    frozen_stats = MappingProxyType({k: (int(v[0]), int(v[1]), int(v[2]), float(v[3]), float(v[4])) for k, v in stats.items()})
    return RouteState(catalog, MappingProxyType(limits), MappingProxyType(capacity), MappingProxyType(eff_counts), eff_now, tuple(unk), MappingProxyType(open_runs), frozen_stats, base_seen + seen_here)

def _as_state(state: Any) -> RouteState:
    if isinstance(state, RouteState): return state
    if isinstance(state, Mapping):
        raw_events = state.get("events", ())
        bad_ev = isinstance(raw_events, (str, bytes)) or not isinstance(raw_events, Iterable)
        st = fold(() if bad_ev else raw_events, models=state.get("models") if isinstance(state.get("models"), Mapping) else None, now=_finite(state.get("now")), blocked=state.get("blocked"), active_counts=state.get("active_counts") if isinstance(state.get("active_counts"), Mapping) else None)
        return st._replace(unknown=({"index": -1, "event": None, "reason": "bad_events"},) + st.unknown) if bad_ev else st
    if hasattr(state, "events") and isinstance(state.events, Iterable) and not isinstance(state.events, (str, bytes)): return fold(state.events)
    if isinstance(state, Iterable) and not isinstance(state, (str, bytes)): return fold(state)
    return RouteState(_FROZEN_DEFAULTS, MappingProxyType({}), MappingProxyType({}), MappingProxyType({}), 0.0, ({"index": -1, "event": None, "reason": "bad_state"},))

def _active_limit(entry: Mapping[str, Any], limits: Mapping[str, ProviderLimit], now: float) -> ProviderLimit | None:
    best: ProviderLimit | None = None
    for key in (identity(entry["selection"]), str(entry["selection"]["instanceId"]), str(entry["vendor"])):
        lim = limits.get(key)
        if lim is not None and lim.until > now and (best is None or lim.until > best.until): best = lim
    return best

def _resolve_task(task: Any) -> dict[str, Any]:
    t: Mapping[str, Any] = {"task_type": task.strip().lower()} if isinstance(task, str) and task.strip() else (task if isinstance(task, Mapping) else {})
    explicit, raw_kind = _s(t.get("list")) or _s(t.get("list_name")), (_s(t.get("kind")) or "").strip().lower()
    raw_type = (_s(t.get("task_type")) or _s(t.get("taskType")) or _s(t.get("type")) or raw_kind or "").strip().lower()
    list_name = str(explicit) if explicit in LISTS else ("review" if raw_type in _REVIEW_KINDS or raw_kind in _REVIEW_KINDS else "fix" if raw_type in _FIX_KINDS or raw_kind in _FIX_KINDS else "panel" if raw_type == "panel" or raw_kind == "panel" else "build")
    task_type = list_name if list_name != "build" else ("standard" if raw_type in ("", "build") else raw_type)
    bmods_raw, exv_raw = t.get("builder_models"), t.get("exclude_vendors")
    bmods = (list(bmods_raw) if isinstance(bmods_raw, Iterable) and not isinstance(bmods_raw, (str, bytes)) else []) + ([t["builder_model"]] if t.get("builder_model") is not None else [])
    ref_raw = t.get("refused") if t.get("refused") is not None else t.get("tried")
    return {
        "list_name": list_name, "task_type": task_type, "preferred": _s(t.get("preferred")) or _s(t.get("builder")) or _s(t.get("reviewer")),
        "builder_models": bmods, "builder_vendors": {str(t["builder_vendor"])} if _s(t.get("builder_vendor")) else set(),
        "exclude_vendors": {str(v) for v in exv_raw if _s(v)} if isinstance(exv_raw, Iterable) and not isinstance(exv_raw, (str, bytes)) else set(),
        "refused": {ident for r in (ref_raw if isinstance(ref_raw, Iterable) and not isinstance(ref_raw, (str, bytes)) else ()) for ident in (identity(r) if isinstance(r, Mapping) else (_s(r) or ""),) if ident},
        "allow": t.get("allow") if callable(t.get("allow")) else None,
        "active_counts": t.get("active_counts") if isinstance(t.get("active_counts"), Mapping) else None, "now": _finite(t.get("now")),
    }

def pick(state: Any, task: Any) -> RouteDecision:
    """Pick a model from coordinator/models.json using learned limits alone; never drops a task."""
    st, req = _as_state(state), _resolve_task(task)
    list_name, task_type, preferred = req["list_name"], req["task_type"], req["preferred"]
    now = req["now"] if req["now"] is not None else st.now
    counts: Mapping[str, int] = ({str(k): int(v) for k, v in req["active_counts"].items() if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v > 0} if req["active_counts"] is not None else st.active_counts)
    pool = [e for e in st.models.get(list_name, _FROZEN_DEFAULTS[list_name]) if not is_retired_morph(e["selection"]) and not (list_name in ("build", "fix") and e["selection"]["instanceId"] == "openai-api")] or list(_FROZEN_DEFAULTS[list_name])
    builder_vendors = set(req["builder_vendors"]) | {v for bm in req["builder_models"] if (v := vendor_of(bm, st.models))}
    excluded_by: str | None = None
    soft_ex = req["exclude_vendors"] if list_name == "review" else set()
    if list_name == "review" and builder_vendors:
        pool = [e for e in pool if e["vendor"] not in builder_vendors]
        if not pool: excluded_by = "builder_vendor_independence"
    eligible = ([e for e in pool if e["id"] == preferred or not _is_seq(e.get("only")) or task_type in e["only"]] or list(pool)) if pool else []
    allow_fn: Callable[[Mapping[str, Any]], Any] | None = req["allow"]
    if eligible and allow_fn is not None:
        eligible = [e for e in eligible if allow_fn(e)]
        if not eligible: excluded_by = "allow_predicate"
    if not eligible:
        return RouteDecision("", MappingProxyType({}), "", "", list_name, task_type, True, "no_permitted_model", MappingProxyType({"queued": True, "excluded_by": excluded_by or "empty_catalog"}), st.unknown)
    ranked = [e for _, e in sorted(enumerate(eligible), key=lambda it: (0 if it[1]["id"] == preferred else (1 if _is_seq(it[1].get("leads")) and task_type in it[1]["leads"] else 2), it[0]))]

    unblocked: list[tuple[int, Mapping[str, Any]]] = []
    blocked_info: list[tuple[int, Mapping[str, Any], bool, float, float, str]] = []
    for rank, entry in enumerate(ranked):
        ident, inst, lim = identity(entry["selection"]), str(entry["selection"]["instanceId"]), _active_limit(entry, st.limits, now)
        is_ref = ident in req["refused"] or inst in req["refused"]
        if lim is None and not is_ref: unblocked.append((rank, entry))
        else: blocked_info.append((rank, entry, is_ref, lim.until if lim else math.inf, lim.since if lim else now, lim.kind if lim else "task_refused"))

    def _score(rank: int, entry: Mapping[str, Any]) -> tuple[tuple[Any, ...], dict[str, Any]]:
        prov, mod, ident = str(entry["selection"]["instanceId"]), str(entry["selection"]["model"]).rsplit("/", 1)[-1], identity(entry["selection"])
        cnt, ver, comp, cost, sec = st.stats.get((task_type, prov, mod), st.stats.get((task_type, None, mod), (0, 0, 0, 0.0, 0.0)))
        cap, pload = st.capacity.get(prov), sum(c for k, c in counts.items() if k.partition(":")[0] == prov and c > 0)
        pressure, load = ((pload / cap) if (cap is not None and cap > 0) else 0.0), counts.get(ident, 0)
        key = (pressure >= 1.0, 0 if _is_seq(entry.get("leads")) and task_type in entry["leads"] else 1, -(ver / cost) if cost > 0 else 0.0, ((cnt - comp) / cnt) if cnt > 0 else 0.0, -(ver / cnt) if cnt > 0 else 0.0, (sec / cnt) if (cnt > 0 and sec > 0) else math.inf, pressure, load, rank)
        return key, {"provider": prov, "capacity": cap, "provider_load": pload, "provider_pressure": pressure, "active_on_route": load, "observations": cnt, "verified": ver, "completed": comp, "cost_usd": cost, "seconds": sec, "blocked_skipped": len(blocked_info)}

    if unblocked:
        if soft_ex: unblocked = [x for x in unblocked if x[1]["vendor"] not in soft_ex] or unblocked
        if preferred is not None and unblocked[0][1]["id"] == preferred:
            chosen_rank, chosen, reason = unblocked[0][0], unblocked[0][1], "preferred"
            _, why = _score(chosen_rank, chosen)
        else:
            chosen_rank, chosen, _, why = min(((r, e, *_score(r, e)) for r, e in unblocked), key=lambda x: x[2])
            reason = "rerouted_past_limit" if blocked_info else "ranked"
        return RouteDecision(str(chosen["id"]), MappingProxyType(_copy_sel(chosen["selection"])), str(chosen["vendor"]), identity(chosen["selection"]), list_name, task_type, False, reason, MappingProxyType(why), st.unknown)

    chosen_rank, chosen, is_ref, until, _, b_reason = min(blocked_info, key=lambda x: (x[3], x[2], x[4], x[0]))
    _, why = _score(chosen_rank, chosen)
    why.update(fallback_limit=b_reason, fallback_until=None if until == math.inf else until, retry_after=None if until == math.inf else max(0.0, until - now), refused_retry=is_ref)
    reason = "all_blocked_earliest_expiry" if until < math.inf else "all_blocked_indefinite"
    return RouteDecision(str(chosen["id"]), MappingProxyType(_copy_sel(chosen["selection"])), str(chosen["vendor"]), identity(chosen["selection"]), list_name, task_type, True, reason, MappingProxyType(why), st.unknown)

def observe_event(selection: Mapping[str, Any], *, demand: int = 1, success: bool = True, ts: float | None = None, actor: str = "route") -> dict[str, Any]:
    """Build a pure `route_observed` journal event for tick.py to append."""
    if not isinstance(selection, Mapping) or not _s(selection.get("instanceId")) or not _s(selection.get("model")): raise ValueError("selection requires non-empty instanceId and model")
    if type(demand) is not int or demand < 1: raise ValueError("demand must be a positive integer")
    if type(success) is not bool: raise ValueError("success must be a bool")
    if ts is not None and _finite(ts) is None: raise ValueError("ts must be a finite number")
    row: dict[str, Any] = {"v": 1, "event": "route_observed", "actor": actor, "model": str(selection["model"]), "data": {"provider": str(selection["instanceId"]), "demand": demand, "success": success}}
    if ts is not None: row["ts"] = float(ts)
    return row

def _parse_refusal(failure: Any, now: float) -> tuple[str, int | None, float | None]:
    raw_text = failure if isinstance(failure, str) else ""
    try: parsed = json.loads(failure) if isinstance(failure, str) else failure
    except ValueError: parsed = failure
    status, reset = None, None
    if isinstance(parsed, Mapping):
        if isinstance(parsed.get("thread"), Mapping):
            thr = parsed["thread"]
            raw_runs = parsed.get("recentRuns")
            runs: Iterable[Any] = raw_runs if isinstance(raw_runs, Iterable) and not isinstance(raw_runs, (str, bytes)) else ()
            parsed = next((r for r in runs if isinstance(r, Mapping) and r.get("runId") == thr.get("latestRunId")), thr)
            if parsed.get("status") != "failed": return "", None, None
        err = parsed.get("error")
        parts = (parsed, err if isinstance(err, Mapping) else {})
        status = next((int(c) for p in parts for k in ("statusCode", "status", "code") for c in (str(p.get(k)),) if _STATUS_RE.match(c)), None)
        if status == 429 and isinstance(hdrs := (parsed.get("headers") or (err.get("headers") if isinstance(err, Mapping) else None)), Mapping):
            low_h = {k.lower(): v for k, v in hdrs.items() if isinstance(k, str)}
            retry: Any = low_h.get("retry-after")
            if isinstance(retry, str) and "," in retry:
                try:
                    stamp = parsedate_to_datetime(retry)
                    retry = (stamp.timestamp() - now) if stamp.tzinfo is not None else None
                except (ValueError, OverflowError, OSError): retry = None
            for val, offset in ((retry, now), (low_h.get("x-ratelimit-reset"), 0.0)):
                if not isinstance(val, bool) and val is not None:
                    try:
                        cand = offset + float(val)
                        if math.isfinite(cand) and now < cand <= _MAX_TS: reset = cand; break
                    except (TypeError, ValueError, OverflowError): continue
        text = json.dumps(parsed, default=lambda o: dict(o) if isinstance(o, Mapping) else str(o))
    else: text = raw_text or str(parsed or "")
    if reset is None:
        m = _RETRY_DELAY_RE.search(text)
        if m and (int(m.group(1)) > COOLDOWN_BASE_SECONDS or _DAILY_LIMIT_RE.search(text)):
            reset = (now + int(m.group(1))) if now + int(m.group(1)) <= _MAX_TS else None
        elif (m2 := _RESETS_UTC_RE.search(text)):
            hour, minute = int(m2.group(1)), int(m2.group(2))
            if 0 <= hour <= 23 and 0 <= minute <= 59 and 0.0 <= now <= _MAX_TS:
                g = datetime.fromtimestamp(now, timezone.utc).timetuple()
                at = float(calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, hour, minute, 0)))
                reset = cand if (cand := (at if at > now else at + 86400.0)) <= _MAX_TS else None
    return text.lower(), status, reset

def learn_refusal(selection: Mapping[str, Any], failure: Any, *, now: float, prev_strikes: int = 0, actor: str = "route") -> dict[str, Any] | None:
    """Parse a provider failure into a pure `limit_learned` journal event, or None if not a limit."""
    ident = identity(selection)
    if not ident or is_retired_morph(selection) or _finite(now) is None: return None
    low, status, reset = _parse_refusal(failure, now)
    if status in (400, 422): return None
    if reset is not None: return {"v": 1, "ts": now, "event": "limit_learned", "actor": actor, "data": {"provider": ident, "kind": "exhausted", "reset_at": reset, "reason": "reported_reset"}}
    if (qword := next((w for w in _QUOTA_WORDS if w in low), None)) is not None: return {"v": 1, "ts": now, "event": "limit_learned", "actor": actor, "data": {"provider": ident, "kind": "blocked", "seconds": QUOTA_BLOCK_SECONDS, "reason": qword}}
    if (rword := next((w for w in _RATE_LIMIT_WORDS if w in low), None) or ("http_429" if status == 429 else None)) is not None:
        secs = float(int(m.group(1))) if ((m := _RETRY_DELAY_RE.search(low)) and int(m.group(1)) > 0) else _cooldown_delay(prev_strikes + 1)
        return {"v": 1, "ts": now, "event": "limit_learned", "actor": actor, "data": {"provider": ident, "kind": "rate_limit", "seconds": secs, "reason": rword}}
    return None
