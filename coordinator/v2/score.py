"""Pure daily A++ 12-metric scorecard and target evaluator (Harness v2 A++ S8)."""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import datetime
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

from coordinator.v2 import journal, props

UNKNOWN = "unknown"

METRIC_ORDER: tuple[str, ...] = (
    "human_relays_per_day",
    "red_main_per_day",
    "stuck_states",
    "request_id_reuse",
    "ticket_to_merge",
    "tick_p95_ms",
    "harness_lines",
    "tests_reading_live_state",
    "load_induced_failures",
    "vacuous_proofs_merged",
    "auto_handled_share",
    "merges_per_day",
)

_DAY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_APLUS_TELEMETRY_EVS = frozenset(
    {
        "tick_ended",
        "property_violated",
        "property_healed",
        "fix_ticket_opened",
        "main_checked",
        "runner_health",
        "placed",
        "place_wait",
        "activity_scheduled",
        "activity_started",
        "activity_heartbeat",
        "activity_ended",
        "scorecard_day",
    }
)
_ATTEMPT_EVIDENCE_EVS = frozenset(
    {"activity_scheduled", "activity_started", "attempt_started", "launched", "enqueued", "resend"}
)


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _nonempty(val: Any) -> str | None:
    return val.strip() if isinstance(val, str) and val.strip() else None


def _day_bounds(day: str) -> tuple[float, float]:
    m = _DAY_RE.fullmatch(day.strip() if isinstance(day, str) else "")
    if not m:
        raise ValueError(f"day must be YYYY-MM-DD, got {day!r}")
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    start = datetime.datetime(y, mo, d, 0, 0, 0, tzinfo=datetime.timezone.utc)
    sod = start.timestamp()
    return sod, sod + 86400.0


def _percentile(sorted_vals: list[float], q: float) -> float | None:
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return round(float(sorted_vals[0]), 3)
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return round(float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac), 3)


@dataclass(frozen=True)
class APlusResult:
    """Result of evaluating a DayScorecard against A++ §1 targets."""

    ok: bool
    failures: tuple[dict[str, Any], ...]
    failed_rows: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "failed_rows": list(self.failed_rows),
            "failures": list(self.failures),
        }


@dataclass(frozen=True)
class DayScorecard:
    """Structured 12-row daily A++ scorecard and scorecard_day journal event."""

    day: str
    now: float
    metrics: Mapping[str, Any]
    details: Mapping[str, Any]
    event: Mapping[str, Any]
    unknown: tuple[dict[str, Any], ...] = ()

    def __getitem__(self, key: str) -> Any:
        return self.metrics[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.metrics.get(key, default)

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "now": self.now,
            "metrics": dict(self.metrics),
            "details": dict(self.details),
            "event": dict(self.event),
            "unknown_count": len(self.unknown),
        }


def score_day(
    stream: Iterable[Any],
    day: str,
    *,
    now: float | None = None,
    lines: int | Mapping[str, int] | None = None,
    live_read_tests: int | None = None,
) -> DayScorecard:
    """Compute all 12 A++ §1 metrics for UTC `day` (YYYY-MM-DD) without live I/O."""
    sod, eod = _day_bounds(day)
    if now is not None:
        now_f = _finite(now)
        if now_f is None or now_f < 0:
            raise ValueError(f"now must be a non-negative finite number, got {now!r}")
        eff_now = min(now_f, eod) if now_f >= sod else now_f
    else:
        eff_now = eod

    events, unk, _ = props._normalize_stream(stream)
    events.sort(key=lambda e: e.ts)
    prior_and_day = [ev for ev in events if ev.ts < eod and (now is None or ev.ts <= eff_now)]
    day_events = [ev for ev in prior_and_day if ev.ts >= sod]

    pr_to_ticket: dict[tuple[str, int], int] = {}
    ticket_started_ts: dict[tuple[str, int], float] = {}
    for ev in prior_and_day:
        if ev.repo and ev.pr is not None and ev.ticket is not None:
            pr_to_ticket[(ev.repo, ev.pr)] = ev.ticket
        if ev.event == "ticket_started" and ev.repo and ev.ticket is not None:
            key = (ev.repo, ev.ticket)
            if key not in ticket_started_ts or ev.ts < ticket_started_ts[key]:
                ticket_started_ts[key] = ev.ts

    has_day = len(day_events) > 0
    has_aplus_telemetry = any(ev.event in _APLUS_TELEMETRY_EVS for ev in day_events)
    props_res = props.check(prior_and_day, now=eff_now) if has_day else None

    # 1. human_relays_per_day
    operational_relays = 0
    real_decisions = 0
    for ev in day_events:
        if ev.event in ("alarm_raised", "decision_raised"):
            raw_cat = ev.data.get("category") or ev.kind
            norm_cat = props._norm_cat(raw_cat)
            if norm_cat is not None and norm_cat in props.IRREVERSIBLE_CATEGORIES:
                if ev.event == "decision_raised":
                    real_decisions += 1
            else:
                operational_relays += 1
    human_relays_val: Any = operational_relays if has_day else UNKNOWN

    # 2. red_main_per_day
    main_checked_rows = [ev for ev in day_events if ev.event == "main_checked"]
    auto_revert_count = sum(1 for ev in day_events if ev.event == "auto_revert")
    if main_checked_rows:
        red_main_val: Any = sum(
            1
            for ev in main_checked_rows
            if str(ev.data.get("state") or ev.data.get("status") or "").lower() == "red"
        )
    else:
        red_main_val = UNKNOWN

    # 3. stuck_states (open_count, max_age_s)
    recorded_l123_viols = [
        ev
        for ev in prior_and_day
        if ev.event == "property_violated" and str(ev.data.get("property") or "") in ("L1", "L2", "L3")
    ]
    if recorded_l123_viols:
        open_l123: dict[tuple[str, str], float] = {}
        sig_map: dict[tuple[str, str], set[tuple[str, str]]] = {}
        for ev in prior_and_day:
            prop = str(ev.data.get("property") or "")
            subj = _nonempty(ev.data.get("subject")) or ""
            sig = _nonempty(ev.data.get("signature")) or ""
            if ev.event == "property_violated" and prop in ("L1", "L2", "L3") and subj:
                k = (prop, subj)
                open_l123.setdefault(k, ev.ts)
                if sig:
                    sig_map.setdefault((prop, sig), set()).add(k)
            elif ev.event in ("property_healed", "fix_ticket_opened") and prop in ("L1", "L2", "L3"):
                if subj and (prop, subj) in open_l123:
                    open_l123.pop((prop, subj), None)
                elif sig and (prop, sig) in sig_map:
                    for k in sig_map.pop((prop, sig), set()):
                        open_l123.pop(k, None)
            elif ev.event == "wait_cycle_broken":
                for k in [k for k in open_l123 if k[0] == "L2"]:
                    if subj and subj in k[1]:
                        open_l123.pop(k, None)
        stuck_val: Any = {
            "open_count": len(open_l123),
            "max_age_s": round(max((max(0.0, eff_now - ts) for ts in open_l123.values()), default=0.0), 3),
        }
    elif props_res is not None:
        l123_live = [
            v
            for v in props_res.violations
            if str((v.get("data") or {}).get("property") or "") in ("L1", "L2", "L3")
        ]
        if l123_live:
            ages = [
                max(0.0, float((v.get("data") or {}).get("age_s") or (v.get("data") or {}).get("silence_s") or 0.0))
                for v in l123_live
            ]
            stuck_val = {"open_count": len(l123_live), "max_age_s": round(max(ages), 3)}
        elif has_aplus_telemetry:
            stuck_val = {"open_count": 0, "max_age_s": 0.0}
        else:
            stuck_val = UNKNOWN
    else:
        stuck_val = UNKNOWN

    # 4. request_id_reuse
    rec_s4_subjs = {
        _nonempty(ev.data.get("subject")) or f"seq:{idx}"
        for idx, ev in enumerate(day_events)
        if ev.event == "property_violated" and ev.data.get("property") == "S4"
    }
    live_s4_subjs = (
        {
            _nonempty((v.get("data") or {}).get("subject")) or f"live:{idx}"
            for idx, v in enumerate(props_res.by_property("S4"))
            if float(v.get("ts") or 0.0) >= sod
        }
        if props_res is not None
        else set()
    )
    all_s4 = rec_s4_subjs | live_s4_subjs
    has_attempts = any(ev.event in _ATTEMPT_EVIDENCE_EVS for ev in day_events)
    if all_s4:
        req_reuse_val: Any = len(all_s4)
    elif has_day and (has_attempts or has_aplus_telemetry):
        req_reuse_val = 0
    else:
        req_reuse_val = UNKNOWN

    # 5. ticket_to_merge (median_s, p90_s, n)
    ttm_samples: list[float] = []
    merged_tickets_seen: set[tuple[str, int]] = set()
    for ev in day_events:
        if ev.event in ("merged", "merged_outside_lane") and ev.repo:
            tk = ev.ticket if ev.ticket is not None else (pr_to_ticket.get((ev.repo, ev.pr)) if ev.pr is not None else None)
            if tk is not None:
                tkey = (ev.repo, tk)
                if tkey not in merged_tickets_seen and tkey in ticket_started_ts:
                    dur = ev.ts - ticket_started_ts[tkey]
                    if dur >= 0.0:
                        merged_tickets_seen.add(tkey)
                        ttm_samples.append(dur)
    ttm_samples.sort()
    if ttm_samples:
        ttm_val: Any = {
            "median_s": _percentile(ttm_samples, 0.5),
            "p90_s": _percentile(ttm_samples, 0.9),
            "n": len(ttm_samples),
        }
    else:
        ttm_val = UNKNOWN

    # 6. tick_p95_ms (plus supplementary reaction_p95_s)
    tick_ms_vals: list[float] = []
    reaction_vals: list[float] = []
    last_observed_ts: float | None = None
    for ev in day_events:
        if ev.event == "tick_ended":
            ms_val = _finite(ev.data.get("ms") if ev.data.get("ms") is not None else ev.data.get("duration_ms"))
            if ms_val is not None and ms_val >= 0.0:
                tick_ms_vals.append(ms_val)
        elif ev.event == "observed":
            last_observed_ts = ev.ts
        elif ev.event == "activity_scheduled":
            obs_ts = _finite(ev.data.get("observed_ts"))
            if obs_ts is not None and ev.ts >= obs_ts:
                reaction_vals.append(ev.ts - obs_ts)
            elif last_observed_ts is not None and ev.ts >= last_observed_ts:
                reaction_vals.append(ev.ts - last_observed_ts)
    tick_ms_vals.sort()
    reaction_vals.sort()
    tick_p95_val: Any = _percentile(tick_ms_vals, 0.95) if tick_ms_vals else UNKNOWN
    reaction_p95_val: Any = _percentile(reaction_vals, 0.95) if reaction_vals else UNKNOWN

    # 7. harness_lines
    recorded_lines: Any = None
    recorded_live_reads: int | None = None
    for ev in day_events:
        if ev.event == "scorecard_day":
            if ev.data.get("lines") is not None:
                recorded_lines = ev.data.get("lines")
            elif ev.data.get("harness_lines") is not None:
                recorded_lines = ev.data.get("harness_lines")
            lrt = ev.data.get("live_read_tests") if ev.data.get("live_read_tests") is not None else ev.data.get("tests_reading_live_state")
            if isinstance(lrt, int) and not isinstance(lrt, bool) and lrt >= 0:
                recorded_live_reads = lrt
        elif ev.event == "observed":
            lrt = ev.data.get("live_read_tests") if ev.data.get("live_read_tests") is not None else ev.data.get("tests_reading_live_state")
            if isinstance(lrt, int) and not isinstance(lrt, bool) and lrt >= 0:
                recorded_live_reads = lrt

    eff_lines_raw = lines if lines is not None else recorded_lines
    old_lines_val: int | None = None
    if isinstance(eff_lines_raw, int) and not isinstance(eff_lines_raw, bool) and eff_lines_raw >= 0:
        lines_val: Any = eff_lines_raw
    elif isinstance(eff_lines_raw, Mapping):
        rt = eff_lines_raw.get("runtime")
        ol = eff_lines_raw.get("old", 0)
        if isinstance(rt, int) and not isinstance(rt, bool) and rt >= 0:
            lines_val = rt
            if isinstance(ol, int) and not isinstance(ol, bool) and ol >= 0:
                old_lines_val = ol
        else:
            lines_val = UNKNOWN
    else:
        lines_val = UNKNOWN

    # 8. tests_reading_live_state
    eff_live_reads = live_read_tests if live_read_tests is not None else recorded_live_reads
    if isinstance(eff_live_reads, int) and not isinstance(eff_live_reads, bool) and eff_live_reads >= 0:
        live_reads_val: Any = eff_live_reads
    else:
        live_reads_val = UNKNOWN

    # 9. load_induced_failures
    worker_timeouts = 0
    load_timeout_verdicts = 0
    m4_loads: list[float] = []
    ios_on_m4 = 0
    has_load_telemetry = False
    for ev in day_events:
        if ev.event == "worker_timeout":
            worker_timeouts += 1
        elif ev.event == "activity_ended":
            has_load_telemetry = True
            out_s = str(ev.data.get("outcome") or ev.data.get("status") or "").lower()
            if out_s == "load_timeout" and (
                ev.data.get("changed_verdict") is True
                or ev.data.get("verdict_changed") is True
                or ev.data.get("refused") is True
            ):
                load_timeout_verdicts += 1
        elif ev.event == "runner_health":
            has_load_telemetry = True
            runner_name = str(ev.data.get("runner") or ev.actor or ev.item or "m4").lower()
            if runner_name == "m4":
                ld = _finite(ev.data.get("load") if ev.data.get("load") is not None else ev.data.get("load1"))
                if ld is not None and ld >= 0.0:
                    m4_loads.append(ld)
        elif ev.event == "placed":
            has_load_telemetry = True
            runner_name = str(ev.data.get("runner") or "").lower()
            needs = ev.data.get("needs")
            needs_str = " ".join(str(x).lower() for x in needs) if isinstance(needs, (list, tuple)) else str(needs or "").lower()
            if runner_name == "m4" and ("ios" in needs_str or "xcode" in needs_str or "ios" in str(ev.kind or "").lower()):
                ios_on_m4 += 1
    m4_loads.sort()
    m4_load_p95: Any = _percentile(m4_loads, 0.95) if m4_loads else UNKNOWN
    if worker_timeouts > 0 or load_timeout_verdicts > 0:
        load_fail_val: Any = worker_timeouts + load_timeout_verdicts
    elif has_load_telemetry:
        load_fail_val = 0
    else:
        load_fail_val = UNKNOWN

    # 10. vacuous_proofs_merged
    day_merges = [ev for ev in day_events if ev.event in journal.MERGED_EVENTS]
    day_verdicts = [ev for ev in day_events if ev.event in ("gate", "gate_verdict", "review") and ev.kind != "prereview"]
    s5_targets: set[tuple[str, int, str]] = set()
    if props_res is not None:
        for v in props_res.by_property("S5"):
            if v.get("repo") and v.get("pr") is not None and v.get("head"):
                s5_targets.add((str(v["repo"]), int(v["pr"]), str(v["head"])))
    for ev in day_events:
        if ev.event == "property_violated" and ev.data.get("property") == "S5" and ev.repo and ev.pr is not None and ev.head:
            s5_targets.add((ev.repo, ev.pr, ev.head))
    if day_merges or day_verdicts or s5_targets:
        vacuous_merged_val: Any = sum(
            1 for ev in day_merges if ev.repo and ev.pr is not None and ev.head and (ev.repo, ev.pr, ev.head) in s5_targets
        )
    else:
        vacuous_merged_val = UNKNOWN

    # 11. auto_handled_share
    day_viols = [ev for ev in day_events if ev.event == "property_violated"]
    if day_viols:
        handled_evs = [
            ev for ev in prior_and_day if ev.event in ("property_healed", "fix_ticket_opened", "wait_cycle_broken")
        ]
        handled_count = 0
        for vev in day_viols:
            v_prop = str(vev.data.get("property") or "")
            v_subj = _nonempty(vev.data.get("subject")) or ""
            v_sig = _nonempty(vev.data.get("signature")) or ""
            matched = False
            for hev in handled_evs:
                if hev.ts < vev.ts or hev.ts > vev.ts + 600.0:
                    continue
                if hev.event == "wait_cycle_broken" and v_prop == "L2":
                    matched = True
                    break
                h_prop = str(hev.data.get("property") or "")
                h_subj = _nonempty(hev.data.get("subject")) or ""
                h_sig = _nonempty(hev.data.get("signature")) or ""
                if h_prop == v_prop and ((v_subj and h_subj == v_subj) or (v_sig and h_sig == v_sig)):
                    matched = True
                    break
            if matched:
                handled_count += 1
        auto_share_val: Any = round(handled_count / len(day_viols), 4)
    elif props_res is not None:
        if has_aplus_telemetry and len(props_res.violations) == 0:
            auto_share_val = 1.0
        elif len(props_res.violations) > 0 and has_aplus_telemetry:
            auto_share_val = 0.0
        else:
            auto_share_val = UNKNOWN
    else:
        auto_share_val = UNKNOWN

    # 12. merges_per_day
    if has_day:
        seen_merges: set[tuple[str | None, int | None, str | None, str]] = set()
        for ev in day_events:
            if ev.event in ("merged", "partial_merged"):
                seen_merges.add((ev.repo, ev.pr, ev.head, ev.event))
        merges_val: Any = len(seen_merges)
    else:
        merges_val = UNKNOWN

    metrics: dict[str, Any] = {
        "human_relays_per_day": human_relays_val,
        "red_main_per_day": red_main_val,
        "stuck_states": stuck_val,
        "request_id_reuse": req_reuse_val,
        "ticket_to_merge": ttm_val,
        "tick_p95_ms": tick_p95_val,
        "harness_lines": lines_val,
        "tests_reading_live_state": live_reads_val,
        "load_induced_failures": load_fail_val,
        "vacuous_proofs_merged": vacuous_merged_val,
        "auto_handled_share": auto_share_val,
        "merges_per_day": merges_val,
    }
    details: dict[str, Any] = {
        "real_decisions_per_day": real_decisions if has_day else UNKNOWN,
        "auto_revert_count": auto_revert_count if has_day else UNKNOWN,
        "worker_timeout_count": worker_timeouts if has_day else UNKNOWN,
        "alarm_raised_count": sum(1 for ev in day_events if ev.event == "alarm_raised") if has_day else UNKNOWN,
        "runner_health_m4_p95": m4_load_p95,
        "ios_on_m4": ios_on_m4 if has_load_telemetry else UNKNOWN,
        "reaction_p95_s": reaction_p95_val,
        "old_harness_lines": old_lines_val if old_lines_val is not None else UNKNOWN,
    }
    event_data: dict[str, Any] = {
        "day": day,
        "metrics": dict(metrics),
        "details": dict(details),
    }
    if lines_val != UNKNOWN:
        event_data["lines"] = lines_val
    if live_reads_val != UNKNOWN:
        event_data["live_read_tests"] = live_reads_val

    score_ev: dict[str, Any] = {
        "v": journal.JOURNAL_VERSION,
        "ts": eff_now,
        "event": "scorecard_day",
        "actor": "score",
        "data": event_data,
    }
    return DayScorecard(
        day=day,
        now=eff_now,
        metrics=metrics,
        details=details,
        event=score_ev,
        unknown=tuple(unk),
    )


def assert_aplus(scorecard: DayScorecard | Mapping[str, Any]) -> APlusResult:
    """Evaluate a DayScorecard (or metrics mapping) against all 12 A++ §1 targets."""
    if isinstance(scorecard, DayScorecard):
        m = scorecard.metrics
        det = scorecard.details
    elif isinstance(scorecard, Mapping):
        if isinstance(scorecard.get("data"), Mapping) and isinstance(scorecard["data"].get("metrics"), Mapping):
            m = scorecard["data"]["metrics"]
            det = scorecard["data"].get("details") or {}
        elif isinstance(scorecard.get("metrics"), Mapping):
            m = scorecard["metrics"]
            det = scorecard.get("details") or {}
        else:
            m = scorecard
            det = {}
    else:
        raise TypeError(f"unsupported scorecard type: {type(scorecard).__name__}")

    failures: list[dict[str, Any]] = []

    def fail(row: int, metric: str, actual: Any, target: str, reason: str) -> None:
        failures.append({"row": row, "metric": metric, "actual": actual, "target": target, "reason": reason})

    # 1. human_relays_per_day
    v1 = m.get("human_relays_per_day", UNKNOWN)
    rdec = det.get("real_decisions_per_day", UNKNOWN)
    if v1 == UNKNOWN or _finite(v1) is None:
        fail(1, "human_relays_per_day", v1, "0 operational (<=3 real decisions)", "missing_evidence")
    elif float(v1) != 0.0 or (rdec != UNKNOWN and _finite(rdec) is not None and float(rdec) > 3.0):
        fail(1, "human_relays_per_day", v1, "0 operational (<=3 real decisions)", "above_target")

    # 2. red_main_per_day
    v2 = m.get("red_main_per_day", UNKNOWN)
    if v2 == UNKNOWN or _finite(v2) is None:
        fail(2, "red_main_per_day", v2, "0", "missing_evidence")
    elif float(v2) != 0.0:
        fail(2, "red_main_per_day", v2, "0", "above_target")

    # 3. stuck_states
    v3 = m.get("stuck_states", UNKNOWN)
    if not isinstance(v3, Mapping):
        fail(3, "stuck_states", v3, "open_count=0, max_age_s<=900", "missing_evidence")
    else:
        oc, ma = _finite(v3.get("open_count")), _finite(v3.get("max_age_s"))
        if oc is None or ma is None:
            fail(3, "stuck_states", dict(v3), "open_count=0, max_age_s<=900", "missing_evidence")
        elif oc != 0.0 or ma > 900.0:
            fail(3, "stuck_states", dict(v3), "open_count=0, max_age_s<=900", "above_target")

    # 4. request_id_reuse
    v4 = m.get("request_id_reuse", UNKNOWN)
    if v4 == UNKNOWN or _finite(v4) is None:
        fail(4, "request_id_reuse", v4, "0", "missing_evidence")
    elif float(v4) != 0.0:
        fail(4, "request_id_reuse", v4, "0", "above_target")

    # 5. ticket_to_merge
    v5 = m.get("ticket_to_merge", UNKNOWN)
    if not isinstance(v5, Mapping):
        fail(5, "ticket_to_merge", v5, "median_s<=1800, p90_s<=7200, n>0", "missing_evidence")
    else:
        med, p90, n = _finite(v5.get("median_s")), _finite(v5.get("p90_s")), _finite(v5.get("n"))
        if med is None or p90 is None or n is None or n <= 0:
            fail(5, "ticket_to_merge", dict(v5), "median_s<=1800, p90_s<=7200, n>0", "missing_evidence")
        elif med > 1800.0 or p90 > 7200.0:
            fail(5, "ticket_to_merge", dict(v5), "median_s<=1800, p90_s<=7200, n>0", "above_target")

    # 6. tick_p95_ms
    v6 = m.get("tick_p95_ms", UNKNOWN)
    react = det.get("reaction_p95_s", UNKNOWN)
    if v6 == UNKNOWN or _finite(v6) is None:
        fail(6, "tick_p95_ms", v6, "<=2000 ms (reaction<=10s)", "missing_evidence")
    elif float(v6) > 2000.0 or (react != UNKNOWN and _finite(react) is not None and float(react) > 10.0):
        fail(6, "tick_p95_ms", v6, "<=2000 ms (reaction<=10s)", "above_target")

    # 7. harness_lines
    v7 = m.get("harness_lines", UNKNOWN)
    old_l = det.get("old_harness_lines", UNKNOWN)
    if v7 == UNKNOWN or _finite(v7) is None:
        fail(7, "harness_lines", v7, "<=5000 (old=0)", "missing_evidence")
    elif float(v7) > 5000.0 or (old_l != UNKNOWN and _finite(old_l) is not None and float(old_l) != 0.0):
        fail(7, "harness_lines", v7, "<=5000 (old=0)", "above_target")

    # 8. tests_reading_live_state
    v8 = m.get("tests_reading_live_state", UNKNOWN)
    if v8 == UNKNOWN or _finite(v8) is None:
        fail(8, "tests_reading_live_state", v8, "0", "missing_evidence")
    elif float(v8) != 0.0:
        fail(8, "tests_reading_live_state", v8, "0", "above_target")

    # 9. load_induced_failures
    v9 = m.get("load_induced_failures", UNKNOWN)
    m4p = det.get("runner_health_m4_p95", UNKNOWN)
    ios_m4 = det.get("ios_on_m4", UNKNOWN)
    if v9 == UNKNOWN or _finite(v9) is None:
        fail(9, "load_induced_failures", v9, "0 (m4_p95<=28, ios_on_m4=0)", "missing_evidence")
    elif (
        float(v9) != 0.0
        or (m4p != UNKNOWN and _finite(m4p) is not None and float(m4p) > 28.0)
        or (ios_m4 != UNKNOWN and _finite(ios_m4) is not None and float(ios_m4) != 0.0)
    ):
        fail(9, "load_induced_failures", v9, "0 (m4_p95<=28, ios_on_m4=0)", "above_target")

    # 10. vacuous_proofs_merged
    v10 = m.get("vacuous_proofs_merged", UNKNOWN)
    if v10 == UNKNOWN or _finite(v10) is None:
        fail(10, "vacuous_proofs_merged", v10, "0", "missing_evidence")
    elif float(v10) != 0.0:
        fail(10, "vacuous_proofs_merged", v10, "0", "above_target")

    # 11. auto_handled_share
    v11 = m.get("auto_handled_share", UNKNOWN)
    if v11 == UNKNOWN or _finite(v11) is None:
        fail(11, "auto_handled_share", v11, ">=1.0 (100%)", "missing_evidence")
    elif float(v11) < 1.0:
        fail(11, "auto_handled_share", v11, ">=1.0 (100%)", "below_target")

    # 12. merges_per_day (guard)
    v12 = m.get("merges_per_day", UNKNOWN)
    if v12 == UNKNOWN or _finite(v12) is None:
        fail(12, "merges_per_day", v12, ">=150", "missing_evidence")
    elif float(v12) < 150.0:
        fail(12, "merges_per_day", v12, ">=150", "below_target")

    failed_rows = tuple(f["row"] for f in failures)
    return APlusResult(ok=(len(failures) == 0), failures=tuple(failures), failed_rows=failed_rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute daily 12-row A++ scorecard from a v2 journal.")
    parser.add_argument("--day", required=True, help="UTC day (YYYY-MM-DD).")
    parser.add_argument("--journal", required=True, help="Path to JSONL journal file or directory.")
    parser.add_argument("--now", type=float, default=None, help="Optional evaluation timestamp.")
    parser.add_argument("--lines", type=int, default=None, help="Optional harness runtime line count.")
    parser.add_argument("--live-read-tests", type=int, default=None, help="Optional live-read test count.")
    parser.add_argument("--assert-aplus", action="store_true", dest="assert_aplus_flag", help="Exit 1 unless all 12 rows meet A++ targets.")
    parser.add_argument("--json", action="store_true", dest="json_out", help="Output JSON report.")
    args = parser.parse_args(argv)

    try:
        _day_bounds(args.day)
    except ValueError as exc:
        print(f"score: {exc}", file=sys.stderr)
        return 1

    jpath = Path(args.journal)
    if not jpath.exists():
        print(f"score: journal path not found: {args.journal}", file=sys.stderr)
        return 1

    stream = journal.read(jpath)
    if stream.unreadable and len(stream) == 0:
        print(f"score: unreadable journal: {args.journal}", file=sys.stderr)
        return 1

    card = score_day(stream, args.day, now=args.now, lines=args.lines, live_read_tests=args.live_read_tests)
    aplus = assert_aplus(card)

    if args.json_out:
        out = card.to_dict()
        out["aplus"] = aplus.to_dict()
        print(json.dumps(out, sort_keys=True))
    else:
        print(f"scorecard {card.day} (now={card.now}):")
        for idx, name in enumerate(METRIC_ORDER, 1):
            print(f"  {idx:2d}. {name}: {card.metrics[name]}")
        if args.assert_aplus_flag:
            if aplus.ok:
                print("assert_aplus: PASS")
            else:
                row_str = ", ".join(f"row {f['row']} ({f['metric']}: {f['actual']} [{f['reason']}])" for f in aplus.failures)
                print(f"assert_aplus: FAIL -> {row_str}")

    if args.assert_aplus_flag and not aplus.ok:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
