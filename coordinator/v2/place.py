"""Pure capability- and load-based job placement over journal runner_health rows (Harness v2 S7)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Any

DEFAULT_STALE_AFTER = 90.0
DEFAULT_ORDER: tuple[str, ...] = ("m4", "m1", "cloud")
IOS_REPOS: frozenset[str] = frozenset({
    "shyamsivakumar/scripture-scroll", "scripture-scroll",
    "shyamsivakumar/cinejar", "cinejar",
    "shyamsivakumar/openscan", "openscan",
    "shyamsivakumar/recoup", "recoup",
    "shyamsivakumar/catalouge", "catalouge",
    "shyamsivakumar/tunerise", "tunerise",
})
LOCAL_REPOS: frozenset[str] = IOS_REPOS | frozenset({"shyamsivakumar/mac-ops", "mac-ops"})
_WAIT_PRIORITY: dict[str, int] = {
    "over_admission_line": 0,
    "heavy_slots_full": 1,
    "runner_stale": 2,
    "runner_unhealthy": 3,
    "capacity_zero": 4,
    "no_health": 5,
    "missing_capability": 6,
}


@dataclass(frozen=True)
class RunnerHealth:
    runner: str
    ts: float
    load: float | None = None
    cpus: float | None = None
    admission_load: float | None = None
    free_memory_mb: float | None = None
    processes: int | None = None
    heavy_live: int | None = None
    heavy_cap: int | None = None
    heavy_free: int | None = None
    capacity: float | None = None
    available: bool = True
    overloaded: bool = False


@dataclass(frozen=True)
class Placement:
    status: str
    runner: str | None
    reason: str
    required_capabilities: tuple[str, ...] = ()
    candidates_checked: tuple[str, ...] = ()
    rejected: Mapping[str, str] = MappingProxyType({})
    ts: float | None = None

    @property
    def is_wait(self) -> bool:
        return self.status == "wait"


def _s(v: Any) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _int(v: Any, lo: int = 0) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= lo else None


def _iter_events(stream: Any) -> tuple[Iterable[Any], float | None]:
    if isinstance(stream, Mapping):
        raw = stream["events"] if "events" in stream else stream.get("rows", ())
        st_now = _num(stream.get("now"))
        return (raw if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)) else ()), st_now
    if hasattr(stream, "events") and not isinstance(stream, (str, bytes)):
        raw = getattr(stream, "events", ())
        return (raw if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)) else ()), _num(getattr(stream, "now", None))
    if isinstance(stream, Iterable) and not isinstance(stream, (str, bytes)):
        return stream, None
    return (), None


def _parse_slots(d: Mapping[str, Any]) -> tuple[int | None, int | None, int | None]:
    hs = d.get("heavy_slots") if "heavy_slots" in d else d.get("slots")
    live = next((v for k in ("heavy_live", "heavy_used", "slots_live", "slots_used") if (v := _int(d.get(k))) is not None), None)
    cap = next((v for k in ("heavy_cap", "heavy_limit", "slots_cap") if (v := _int(d.get(k))) is not None), None)
    free = next((v for k in ("heavy_free", "slots_free") if (v := _int(d.get(k))) is not None), None)
    if isinstance(hs, Mapping):
        if live is None:
            live = next((v for k in ("live", "used") if (v := _int(hs.get(k))) is not None), None)
        if cap is None:
            cap = next((v for k in ("cap", "limit", "total") if (v := _int(hs.get(k))) is not None), None)
        if free is None:
            free = _int(hs.get("free"))
    elif (hs_int := _int(hs)) is not None:
        if cap is None and live is not None:
            cap = hs_int
        elif free is None and cap is None:
            free = hs_int
    if free is None and live is not None and cap is not None:
        free = max(0, cap - live)
    return live, cap, free


def _parse_health_row(raw: Any) -> RunnerHealth | None:
    if not isinstance(raw, Mapping) or raw.get("event") != "runner_health":
        return None
    ts = _num(raw.get("ts"))
    if ts is None:
        return None
    d: Mapping[str, Any] = raw["data"] if isinstance(raw.get("data"), Mapping) else {}
    runner = _s(d.get("runner")) or _s(raw.get("runner")) or _s(raw.get("actor")) or _s(raw.get("arm"))
    if not runner:
        return None
    load = next((v for k in ("load", "load1", "load5") if (v := _num(d.get(k) if k in d else raw.get(k))) is not None), None)
    cpus = _num(d.get("cpus"))
    adm = next((v for k in ("admission_load", "admission_line", "admission_threshold", "max_load") if (v := _num(d.get(k))) is not None), None)
    free_mem = next((v for k in ("free_memory_mb", "free_memory", "memory_free") if (v := _num(d.get(k))) is not None), None)
    procs = next((v for k in ("processes", "process_count") if (v := _int(d.get(k))) is not None), None)
    live, cap, free = _parse_slots(d)
    capacity = next((v for k in ("capacity", "quota") if (v := _num(d.get(k))) is not None), None)
    available = d.get("available") is not False and d.get("healthy") is not False
    overloaded = d.get("overloaded") is True or d.get("over_admission") is True
    return RunnerHealth(
        runner=runner, ts=ts, load=load, cpus=cpus, admission_load=adm,
        free_memory_mb=free_mem, processes=procs, heavy_live=live,
        heavy_cap=cap, heavy_free=free, capacity=capacity,
        available=available, overloaded=overloaded,
    )


def latest_health(stream: Any, *, now: float | None = None) -> tuple[dict[str, RunnerHealth], float]:
    """Return latest RunnerHealth per runner and effective timestamp from a stream."""
    raw_events, st_now = _iter_events(stream)
    latest: dict[str, tuple[float, int, RunnerHealth]] = {}
    max_ts = 0.0
    for idx, raw in enumerate(raw_events):
        if isinstance(raw, Mapping) and (rts := _num(raw.get("ts"))) is not None and rts > max_ts:
            max_ts = rts
        rh = _parse_health_row(raw)
        if rh is None:
            continue
        prev = latest.get(rh.runner)
        if prev is None or (rh.ts, idx) >= (prev[0], prev[1]):
            latest[rh.runner] = (rh.ts, idx, rh)
    eff_now = _num(now)
    if eff_now is None:
        eff_now = st_now if st_now is not None else max_ts
    return {k: v[2] for k, v in latest.items()}, eff_now


def _job_get(job: Any, key: str, default: Any = None) -> Any:
    return job.get(key, default) if isinstance(job, Mapping) else getattr(job, key, default)


def required_capabilities(job: Any) -> tuple[str, ...]:
    """Derive required runner capabilities from a job dict or object."""
    caps: list[str] = []
    for key in ("required_capabilities", "capabilities", "needs"):
        raw = _job_get(job, key)
        if isinstance(raw, (list, tuple, set, frozenset)):
            for item in raw:
                if s := _s(item):
                    caps.append(s)
    repo = (_s(_job_get(job, "repo")) or "").lower()
    short_repo = repo.rsplit("/", 1)[-1] if repo else ""
    platform = (_s(_job_get(job, "platform")) or "").lower()
    kind = (_s(_job_get(job, "kind")) or "").lower()
    workspace = (_s(_job_get(job, "workspace")) or "").lower()
    if platform == "ios" or _job_get(job, "ios") is True or repo in IOS_REPOS or short_repo in IOS_REPOS:
        caps.extend(("ios_sim", "xcode"))
        if _job_get(job, "signing") is True:
            caps.append("signing")
    if workspace == "local" or (kind in ("build", "fix", "proof") and workspace not in ("cloud", "amp", "remote") and (repo in LOCAL_REPOS or short_repo in LOCAL_REPOS)):
        caps.append("local_workspace")
    if not caps:
        if kind == "follow_up":
            caps.append("follow_up")
        elif kind in ("gate", "review", "prereview", "vote", "read_only"):
            caps.append("read_only")
    return tuple(dict.fromkeys(caps))


def _normalize_runners(runners: Any) -> tuple[dict[str, Mapping[str, Any]], tuple[str, ...], float]:
    if not isinstance(runners, Mapping):
        return {}, (), DEFAULT_STALE_AFTER
    stale = _num(runners.get("stale_after_seconds")) or DEFAULT_STALE_AFTER
    raw_map = runners["runners"] if isinstance(runners.get("runners"), Mapping) else runners
    manifests = {k: v for k, v in raw_map.items() if isinstance(k, str) and k and isinstance(v, Mapping)}
    raw_order = runners.get("order")
    order_list = [r for r in raw_order if isinstance(r, str) and r in manifests] if isinstance(raw_order, (list, tuple)) else []
    for r in DEFAULT_ORDER:
        if r in manifests and r not in order_list:
            order_list.append(r)
    for r in manifests:
        if r not in order_list:
            order_list.append(r)
    return manifests, tuple(order_list), stale


def _check_runner(
    name: str,
    cfg: Mapping[str, Any],
    health: RunnerHealth | None,
    req_caps: frozenset[str],
    need_slots: int,
    eff_now: float,
    default_stale: float,
) -> str | None:
    rcaps = {s for c in (cfg.get("capabilities") or ()) if (s := _s(c))}
    if not req_caps.issubset(rcaps):
        return "missing_capability"
    cfg_cap = _num(cfg.get("capacity"))
    cfg_quota = _num(cfg.get("quota"))
    cfg_slots = _int(cfg.get("heavy_slots"))
    if cfg.get("enabled") is False or (cfg_cap is not None and cfg_cap <= 0) or (cfg_quota is not None and cfg_quota <= 0) or (cfg_slots is not None and cfg_slots <= 0):
        return "capacity_zero"
    if health is None:
        return "no_health"
    stale_after = _num(cfg.get("stale_after_seconds")) or default_stale
    if (eff_now - health.ts) > stale_after:
        return "runner_stale"
    if not health.available:
        return "runner_unhealthy"
    if health.capacity is not None and health.capacity <= 0:
        return "capacity_zero"
    cpus = health.cpus or _num(cfg.get("cpus"))
    adm = (
        health.admission_load
        or _num(cfg.get("admission_load"))
        or _num(cfg.get("admission_threshold"))
        or _num(cfg.get("max_load"))
        or (2.0 * cpus if cpus and cpus > 0 else None)
    )
    if health.overloaded or (health.load is not None and adm is not None and health.load > adm):
        return "over_admission_line"
    cap = health.heavy_cap if health.heavy_cap is not None else cfg_slots
    if cap is not None and cap <= 0:
        return "capacity_zero"
    if health.heavy_free is not None and health.heavy_free < need_slots:
        return "heavy_slots_full"
    if health.heavy_live is not None and cap is not None and (health.heavy_live + need_slots) > cap:
        return "heavy_slots_full"
    return None


def place(stream: Any, job: Any, runners: Any = None, *, now: float | None = None) -> Placement:
    """Place a job onto a capable, fresh, under-admission runner, or return wait(reason)."""
    manifests, order, default_stale = _normalize_runners(runners)
    if not manifests:
        return Placement("wait", None, "no_runners")
    if job is None or isinstance(job, (str, bytes, int, float, bool)):
        return Placement("wait", None, "invalid_job")

    req_caps = required_capabilities(job)
    req_set = frozenset(req_caps)
    need_slots = _int(_job_get(job, "slots"), 1) or 1
    health_map, eff_now = latest_health(stream, now=now)

    pref = _s(_job_get(job, "preferred_runner"))
    if pref and pref in manifests:
        order = (pref,) + tuple(r for r in order if r != pref)

    rejected: dict[str, str] = {}
    for name in order:
        err = _check_runner(name, manifests[name], health_map.get(name), req_set, need_slots, eff_now, default_stale)
        if err is None:
            return Placement("placed", name, "ok", req_caps, order, MappingProxyType(rejected), eff_now)
        rejected[name] = err

    capable_reasons = [rsn for rsn in rejected.values() if rsn != "missing_capability"]
    if not capable_reasons:
        wait_reason = "no_capable_runner"
    else:
        wait_reason = min(capable_reasons, key=lambda r: _WAIT_PRIORITY.get(r, 99))
    return Placement("wait", None, wait_reason, req_caps, order, MappingProxyType(rejected), eff_now)
