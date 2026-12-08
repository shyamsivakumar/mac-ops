"""Shared journal reader, pure state views, and FR1 merge recording (Harness v2)."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
import json
import math
import os
from pathlib import Path
import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

JOURNAL_VERSION = 1
COMMON_FIELDS: tuple[str, ...] = ("repo", "ticket", "pr", "head", "thread", "item", "attempt", "kind", "model", "arm")
_ROW_KEYS: tuple[str, ...] = ("v", "ts", "event", "actor") + COMMON_FIELDS + ("data",)
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TICKET_REQ_RE = re.compile(r"^ticket:([^#:\s]+)#(\d+):a(\d+)$")
_CLAIM_OWNER_PR = re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")
_CLAIM_ACTIONS = frozenset("acquire handover stuck release".split())
MERGED_EVENTS = frozenset("merged merged_outside_lane partial_merged".split())
TERMINAL_STATUSES = frozenset("completed interrupted failed cancelled rolled_back archived".split())
_REQ_PR_EVENTS = frozenset("merged merged_outside_lane partial_merged pr_opened pr_updated pr_closed gate_verdict gate review".split())
_REQ_TICKET_EVENTS = frozenset("ticket_opened ticket_started ticket_closed ticket_abandoned ticket_stage".split())
_RUN_STATUS_RANK: dict[str, int] = {"queued": 0, "running": 1, "ended": 2, "dropped": 2, "failed": 2, "reaped": 2}
_GATE_CLEARS = frozenset("merged merged_outside_lane partial_merged round_cap recut fix_sent fix gate_skipped".split())
_CAP_CLEARS = frozenset("merged merged_outside_lane partial_merged gate_cap_waived recut".split())
_PR_ACTIVE_EVENTS = frozenset(
    "pr_opened pr_updated gate_queued gate_verdict gate review gate_finding gate_skipped gate_cap_waived "
    "prereview_queued prereview_findings prereview_skipped fix fix_sent fix_resent fix_skipped_owned fix_idle "
    "conflict_sent merge_intent merge_held merge_hold round_cap round_cap_extended scope_checked scope_read_failed "
    "scope_to_builder proof_run proof_fetch_failed proof_rescoped older_heads enqueued launched attempt_started "
    "attempt_ended job_ended dropped launch_failed recut refused resend stack_prepared stack_base_unreadable "
    "backstop_catch verdict_block_missing reviewer_token_missing".split()
)
_TICKET_EVENTS = frozenset(
    "ticket_opened ticket_started ticket_closed ticket_abandoned ticket_stage issue_already_closed "
    "start_deferred start_refused assigned recut merged merged_outside_lane partial_merged "
    "attempt_ended card_stopped close_failed".split()
)
_RUN_EVENTS = frozenset(
    "enqueued attempt_started launched attempt_ended job_ended thread_ended thread_archived dropped launch_failed run_reaped".split()
)
KNOWN_EVENTS: frozenset[str] = frozenset((
    "auto_revert launch_deferred resend_no_thread "  # old-harness kinds added 2026-12-06/07; v2 records, never acts
    "after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned "
    "attempt_ended attempt_started auto_release auto_release_blocked auto_release_config_error auto_release_preflight_failed auto_release_reconciled auto_release_reported auto_release_rollback_started auto_release_skipped auto_release_started auto_release_verified auto_revert background_wake_resend backstop_catch "
    "board_cli board_refused canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned close_failed "
    "conflict_sent dead_run_reported decision decision_answered decision_cleared decision_expired "
    "decision_queue_cleared decision_queue_fallback decision_queue_fallback_failed decision_queued decision_shown "
    "dispatch_overrun dropped enqueued experiment_needs_click experiment_promoted experiment_promotion_refused "
    "experiment_undone fix_idle fix_resent fix_sent fix_skipped_owned floor_topup gap gate_cap_waived gate_finding "
    "gate_finding_label gate_queued gate_score_dropped gate_skipped gate_tampered gate_verdict inbox_run_failed inbox_would_wake "
    "incident_filed incident_invalid incident_open_failed incident_oversize incident_poll_failed "
    "incident_reconcile_failed incident_reconciled incident_start_failed incident_started incident_state_unreadable "
    "install_verified issue_already_closed job_ended launch_failed launched learner_tick main_refresh_fetch_timeout "
    "merge_health_needs_review merge_health_probe merge_health_unreadable merge_held merge_intent merged "
    "merged_outside_lane older_heads owner_grace_expired partial_merged placement prereview_findings prereview_queued prereview_skipped "
    "proof_fetch_failed proof_rescoped proof_run provider_blocked provider_exhausted provider_probe_failed "
    "provider_rate_limited provider_unblocked queue_fallback recut refused repo_access_alert_failed repo_access_blocked resend reviewer_token_missing round_cap "
    "round_cap_extended route_observed rule_proposed run_early_end scope_checked scope_read_failed scope_to_builder "
    "slots stack_base_unreadable stack_prepared start_deferred thread_archived thread_ended ticket_abandoned "
    "ticket_closed ticket_opened ticket_started verdict_block_missing verify_fix_result wait_cycle_broken "
    "wait_source_unreadable worker_timeout "
    "claim_released gate review fix merge_hold pr_opened pr_updated pr_closed ticket_stage run_reaped "
    "decision_raised limit_learned start_refused job_started pr_head pr_new_head start_pass tick "
    "ticket_parked ticket_unparked ticket_updated launch_deferred route_result "
    "activity_scheduled activity_started activity_heartbeat activity_ended runner_health placed place_wait "
    "observed action_planned tick_ended property_violated property_healed fix_ticket_opened main_checked scorecard_day"
).split())
_EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "attempt_started": ("ts", "event", "attempt"), "attempt_ended": ("ts", "event", "attempt"),
    "gate": ("ts", "event", "repo", "pr", "head"), "gate_verdict": ("ts", "event", "repo", "pr", "head"),
    "gate_finding": ("ts", "event", "repo", "pr", "head"), "merged": ("ts", "event", "repo", "pr", "head"),
    "ticket_opened": ("ts", "event", "repo", "ticket"), "ticket_started": ("ts", "event", "repo", "ticket"),
    "activity_scheduled": ("ts", "event", "attempt"), "activity_started": ("ts", "event", "attempt"),
    "activity_heartbeat": ("ts", "event", "attempt"), "activity_ended": ("ts", "event", "attempt"),
    "runner_health": ("ts", "event"), "placed": ("ts", "event", "attempt"), "place_wait": ("ts", "event"),
    "observed": ("ts", "event"), "action_planned": ("ts", "event"), "tick_ended": ("ts", "event"),
    "property_violated": ("ts", "event"), "property_healed": ("ts", "event"),
    "fix_ticket_opened": ("ts", "event", "repo", "ticket"), "main_checked": ("ts", "event"), "scorecard_day": ("ts", "event"),
}
EVENT_REGISTRY: Mapping[str, tuple[str, ...]] = MappingProxyType({ev: _EVENT_FIELDS.get(ev, ("ts", "event")) for ev in sorted(KNOWN_EVENTS)})


def dump_registry() -> dict[str, Any]:
    return {"version": JOURNAL_VERSION, "events": {ev: list(fields) for ev, fields in EVENT_REGISTRY.items()}}


def _reject_constant(token: str) -> Any:
    raise ValueError(f"invalid JSON constant: {token}")

def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)): return None
    f = float(val)
    return f if math.isfinite(f) else None

def _opt_str(val: Any) -> tuple[str | None, bool]:
    return (None, True) if val is None else ((val, True) if isinstance(val, str) else (None, False))

def _opt_pos_int(val: Any, *, allow_digits: bool = False) -> tuple[int | None, bool]:
    if val is None: return None, True
    if isinstance(val, bool): return None, False
    if isinstance(val, int): return (val, True) if val > 0 else (None, False)
    if allow_digits and isinstance(val, str) and val.isascii() and val.isdigit():
        num = int(val)
        return (num, True) if num > 0 else (None, False)
    return None, False

def _nonempty_str(val: Any) -> str | None:
    return val if isinstance(val, str) and val.strip() else None


@dataclass(frozen=True)
class Event(Mapping[str, Any]):
    """Typed journal event that also exposes the Mapping interface."""
    ts: float; event: str; actor: str | None = None; repo: str | None = None
    ticket: int | None = None; pr: int | None = None; head: str | None = None
    thread: str | None = None; item: Any = None; attempt: Any = None
    kind: str | None = None; model: str | None = None; arm: str | None = None
    data: Mapping[str, Any] = MappingProxyType({})
    v: int = JOURNAL_VERSION; job: str | None = None; source: str | None = None

    def _keys(self) -> tuple[str, ...]: return _ROW_KEYS + (("job",) if self.job is not None else ())
    def __getitem__(self, key: str) -> Any:
        if key in self._keys(): return getattr(self, key)
        raise KeyError(key)
    def __iter__(self) -> Iterator[str]: return iter(self._keys())
    def __len__(self) -> int: return len(self._keys())
    def to_dict(self) -> dict[str, Any]:
        return {k: (dict(self.data) if k == "data" else getattr(self, k)) for k in self._keys()}


if TYPE_CHECKING:
    _EventTupleBase = tuple[Event, ...]
else:
    _EventTupleBase = tuple

class EventStream(_EventTupleBase):
    """Tuple of typed Events with counted/reported unknown shapes and errors."""
    unknown: tuple[dict[str, Any], ...]
    unreadable: int

    def __new__(cls, events: Iterable[Event], *, unknown: Iterable[dict[str, Any]] = (), unreadable: int = 0) -> EventStream:
        obj = super().__new__(cls, events)
        obj.unknown, obj.unreadable = tuple(unknown), int(unreadable)
        return obj


@dataclass(frozen=True)
class PRView:
    repo: str; pr: int; status: str; head: str | None = None; heads: tuple[str, ...] = ()
    base: str | None = None; landed_base: str | None = None; ticket: int | None = None
    gate: str | None = None; gate_head: str | None = None; at_gate: bool = False; round_cap: bool = False
    held_reason: str | None = None; merge_intent: bool = False; partial: bool = False
    outside_lane: bool = False; full_merged: bool = False; merged_ts: float | None = None
    actor: str | None = None; last_ts: float = 0.0

@dataclass(frozen=True)
class TicketView:
    repo: str; ticket: int; stage: str; key: str | None = None; labels: tuple[str, ...] = ()
    attempt: int | None = None; open_attempt_ts: float | None = None; prs: tuple[int, ...] = ()
    merged_prs: tuple[int, ...] = (); partial_merges: int = 0; stalled: bool = False
    deferred: bool = False; last_ts: float = 0.0

@dataclass(frozen=True)
class RunView:
    run_id: str; status: str; kind: str | None = None; repo: str | None = None
    ticket: int | None = None; pr: int | None = None; head: str | None = None
    thread: str | None = None; item: Any = None; attempt: Any = None; model: str | None = None
    started_ts: float | None = None; ended_ts: float | None = None; outcome: str | None = None; last_ts: float = 0.0

@dataclass(frozen=True)
class ClaimView:
    claim_id: str; repo: str; ticket: int; owner: str; files: tuple[str, ...]
    expires_at: float; action: str; thread: str | None = None; pr: int | None = None; ts: float = 0.0

@dataclass(frozen=True)
class DecisionView:
    subject: str; status: str; title: str | None = None; default: str | None = None
    deadline: float | None = None; answer: str | None = None; by: str | None = None
    source: str | None = None; owner: str | None = None; since_ts: float = 0.0; resolved_ts: float | None = None

@dataclass(frozen=True)
class JournalState:
    open_prs: Mapping[tuple[str, int], PRView]
    merged_prs: Mapping[tuple[str, int], PRView]
    closed_prs: Mapping[tuple[str, int], PRView]
    tickets: Mapping[tuple[str, int], TicketView]
    runs: Mapping[str, RunView]
    claims: Mapping[tuple[str, int], ClaimView]
    stale_claims: Mapping[str, str]
    decisions: Mapping[str, DecisionView]
    findings: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]
    unreadable: int = 0

    @property
    def unknown_count(self) -> int: return len(self.unknown)
    @property
    def active_runs(self) -> dict[str, RunView]: return {k: r for k, r in self.runs.items() if r.status in ("queued", "running")}
    @property
    def queued_items(self) -> dict[str, RunView]: return {k: r for k, r in self.runs.items() if r.status == "queued"}
    @property
    def pending_decisions(self) -> dict[str, DecisionView]: return {k: d for k, d in self.decisions.items() if d.status == "pending"}
    @property
    def prs_at_gate(self) -> dict[tuple[str, int], PRView]: return {k: p for k, p in self.open_prs.items() if p.at_gate}
    @property
    def round_cap_prs(self) -> dict[tuple[str, int], PRView]: return {k: p for k, p in self.open_prs.items() if p.round_cap}
    @property
    def stalled_tickets(self) -> dict[tuple[str, int], TicketView]: return {k: t for k, t in self.tickets.items() if t.stalled}


def _coerce_event(raw: Any, *, source: str | None = None, line: int | None = None) -> tuple[Event | None, dict[str, Any] | None]:
    def err(reason: str, ev_name: Any = None) -> tuple[None, dict[str, Any]]:
        return None, {"source": source, "line": line, "event": ev_name, "reason": reason}
    if isinstance(raw, Event):
        if raw.event not in KNOWN_EVENTS: return err("unknown_event", raw.event)
        if (raw.event in _REQ_PR_EVENTS and (not raw.repo or raw.pr is None)) or (raw.event in _REQ_TICKET_EVENTS and (not raw.repo or raw.ticket is None)):
            return err("missing_required_fields", raw.event)
        return raw, None
    if not isinstance(raw, Mapping): return err("not_a_mapping")
    if (ev := _nonempty_str(raw.get("event"))) is None: return err("missing_event")
    if (ts := _finite(raw.get("ts"))) is None: return err("bad_ts", ev)
    if ev not in KNOWN_EVENTS: return err("unknown_event", ev)
    if (raw_data := raw.get("data")) is not None and not isinstance(raw_data, Mapping): return err("bad_data", ev)
    if isinstance(v_val := raw.get("v", JOURNAL_VERSION), bool) or not isinstance(v_val, int): return err("bad_version", ev)
    pr, pr_ok = _opt_pos_int(raw.get("pr"))
    ticket, tk_ok = _opt_pos_int(raw.get("ticket"), allow_digits=True)
    if not pr_ok or not tk_ok: return err("bad_target_id", ev)
    strs: dict[str, str | None] = {}
    for k in ("actor", "repo", "head", "thread", "kind", "model", "arm", "job"):
        val, ok = _opt_str(raw.get(k))
        if not ok: return err(f"bad_{k}", ev)
        strs[k] = val
    item, attempt = raw.get("item"), raw.get("attempt")
    if isinstance(item, bool) or (item is not None and not isinstance(item, (int, str))): return err("bad_item", ev)
    if isinstance(attempt, bool) or (attempt is not None and not isinstance(attempt, (int, str))): return err("bad_attempt", ev)
    if (ev in _REQ_PR_EVENTS and (not strs["repo"] or pr is None)) or (ev in _REQ_TICKET_EVENTS and (not strs["repo"] or ticket is None)):
        return err("missing_required_fields", ev)
    return Event(
        ts=ts, event=ev, actor=strs["actor"], repo=strs["repo"], ticket=ticket, pr=pr, head=strs["head"],
        thread=strs["thread"], item=item, attempt=attempt, kind=strs["kind"], model=strs["model"], arm=strs["arm"],
        data=MappingProxyType(dict(raw_data)) if raw_data else MappingProxyType({}), v=v_val, job=strs["job"],
        source=f"{source}:{line}" if source and line is not None else source,
    ), None


def parse(lines: Iterable[str | bytes], *, source: str | None = None, unknown: list[dict[str, Any]] | None = None,
          since: float | None = None, until: float | None = None) -> EventStream:
    """Parse raw JSONL lines into typed Events without any I/O."""
    events: list[Event] = []; unk: list[dict[str, Any]] = []; unreadable = 0
    for lineno, raw in enumerate(lines, 1):
        if isinstance(raw, bytes):
            try: text = raw.decode("utf-8")
            except UnicodeDecodeError:
                unreadable += 1; unk.append({"source": source, "line": lineno, "event": None, "reason": "invalid_utf8"}); continue
        elif isinstance(raw, str): text = raw
        else:
            unreadable += 1; unk.append({"source": source, "line": lineno, "event": None, "reason": "bad_line_type"}); continue
        if not text.strip(): continue
        try: row = json.loads(text, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            unreadable += 1; unk.append({"source": source, "line": lineno, "event": None, "reason": "invalid_json"}); continue
        if isinstance(row, Mapping) and (row_ts := _finite(row.get("ts"))) is not None:
            if (since is not None and row_ts < since) or (until is not None and row_ts > until): continue
        ev, issue = _coerce_event(row, source=source, line=lineno)
        if issue is not None or ev is None:
            if issue is not None:
                if issue["reason"] in ("not_a_mapping", "missing_event", "bad_ts"): unreadable += 1
                unk.append(issue)
            continue
        events.append(ev)
    if unknown is not None: unknown.extend(unk)
    return EventStream(events, unknown=unk, unreadable=unreadable)


def read(paths: str | os.PathLike[str] | Iterable[str | os.PathLike[str]], *, unknown: list[dict[str, Any]] | None = None,
         since: float | None = None, until: float | None = None) -> EventStream:
    """Read one or more journal files (read-only) into chronologically ordered Events."""
    raw_items: list[str | os.PathLike[str]] = [paths] if isinstance(paths, (str, os.PathLike)) else list(paths)
    expanded: list[Path] = []
    for item in raw_items:
        p = Path(os.path.expanduser(os.fspath(item)))
        expanded.extend(sorted(p.glob("events-*.jsonl")) if p.is_dir() else [p])
    indexed: list[tuple[float, int, Event]] = []; unk: list[dict[str, Any]] = []; unreadable, seq = 0, 0
    for path in expanded:
        try:
            with open(path, "rb") as fh: stream = parse(fh, source=path.name, since=since, until=until)
        except OSError:
            unreadable += 1; unk.append({"source": str(path), "line": None, "event": None, "reason": "unreadable_file"}); continue
        unk.extend(stream.unknown); unreadable += stream.unreadable
        for ev in stream: indexed.append((ev.ts, seq, ev)); seq += 1
    indexed.sort(key=lambda pair: (pair[0], pair[1]))
    if unknown is not None: unknown.extend(unk)
    return EventStream((ev for _, _, ev in indexed), unknown=unk, unreadable=unreadable)


def serialize(event: Event | Mapping[str, Any]) -> str:
    """Encode an Event as one compact JSONL line (no I/O)."""
    return json.dumps(event.to_dict() if isinstance(event, Event) else dict(event), default=str, separators=(",", ":")) + "\n"


def record_merge(events_or_state: JournalState | Iterable[Any], repo: str, pr: int, head: str, *,
                 ticket: int | None = None, base: str | None = None, landed_base: str | None = None,
                 actor: str = "land", ts: float = 0.0, partial: bool = False, outside_lane: bool = False) -> Event | None:
    """FR1: build a deduplicated merge event from state/events alone (no I/O)."""
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo): raise ValueError(f"invalid repo: {repo!r}")
    if isinstance(pr, bool) or not isinstance(pr, int) or pr <= 0: raise ValueError(f"invalid pr: {pr!r}")
    if not isinstance(head, str) or not head.strip(): raise ValueError(f"invalid head: {head!r}")
    if (ts_num := _finite(ts)) is None or ts_num < 0: raise ValueError(f"invalid ts: {ts!r}")
    tk, tk_ok = _opt_pos_int(ticket)
    if not tk_ok: raise ValueError(f"invalid ticket: {ticket!r}")
    st = events_or_state if isinstance(events_or_state, JournalState) else state(events_or_state)
    existing = st.merged_prs.get((repo, pr))
    if (partial and existing is not None and existing.partial) or (not partial and existing is not None and existing.full_merged):
        return None
    ev_name = "partial_merged" if partial else ("merged_outside_lane" if outside_lane else "merged")
    data = {k: v for k, v in (("base", base), ("landed_base", landed_base)) if v is not None}
    return Event(ts=ts_num, event=ev_name, actor=actor, repo=repo, ticket=tk, pr=pr, head=head, data=MappingProxyType(data))


def _valid_claim_data(ev: Event) -> bool:
    if not ev.repo or ev.ticket is None: return False
    d, expires, files = ev.data, _finite(ev.data.get("expires_at")), ev.data.get("files")
    return (isinstance(d.get("claim_id"), str) and bool(d["claim_id"]) and isinstance(d.get("action"), str) and d["action"] in _CLAIM_ACTIONS
            and isinstance(d.get("owner"), str) and isinstance(files, list) and all(isinstance(p, str) for p in files)
            and expires is not None and expires > 0
            and ("hint" not in d or (isinstance(d["hint"], str) and isinstance(d.get("reason"), str))))

def _claim_owner_pr(owner: str, repo_lower: str) -> int | None:
    m = _CLAIM_OWNER_PR.match(owner)
    return int(m.group(2)) if m and m.group(1).lower() == repo_lower else None

def _stage_from_labels(labels: Any) -> str:
    if isinstance(labels, list):
        for lbl in labels:
            if isinstance(lbl, str) and lbl.startswith("stage:"): return lbl.split(":", 1)[1] or "todo"
    return "todo"

def _event_attempt_num(ev: Event) -> int | None:
    if isinstance(ev.attempt, int) and not isinstance(ev.attempt, bool): return ev.attempt
    if isinstance(ev.attempt, str) and (m := _TICKET_REQ_RE.match(ev.attempt)): return int(m.group(3))
    return None

def _run_alias_keys(ev: Event) -> list[tuple[str, Any]]:
    keys: list[tuple[str, Any]] = []
    if isinstance(ev.attempt, str) and ev.attempt:
        keys.append(("a", ev.attempt))
        if m := _TICKET_REQ_RE.match(ev.attempt): keys.append(("rt", (m.group(1), int(m.group(2)), int(m.group(3)))))
    elif isinstance(ev.attempt, int) and ev.repo and ev.ticket is not None:
        keys.append(("rt", (ev.repo, ev.ticket, ev.attempt)))
    if ev.thread: keys.append(("t", ev.thread))
    if ev.item not in (None, ""): keys.append(("i", ev.item))
    return keys


def state(events: Iterable[Any], *, now: float | None = None, stall_minutes: float = 120.0) -> JournalState:
    """Compute open PRs, merged PRs, ticket stages, runs, claims, and decisions from events alone."""
    unk: list[dict[str, Any]] = list(getattr(events, "unknown", ()))
    unreadable = int(getattr(events, "unreadable", 0))
    prs: dict[tuple[str, int], dict[str, Any]] = {}
    tickets: dict[tuple[str, int], dict[str, Any]] = {}
    runs: dict[str, dict[str, Any]] = {}; run_aliases: dict[tuple[str, Any], str] = {}
    decisions: dict[str, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []; finding_idx: dict[tuple[str, int, str, int], int] = {}
    claim_latest: dict[str, tuple[Event, int]] = {}; claim_current: dict[tuple[str, int], str] = {}
    acq_seq: dict[str, int] = {}; th_seq: dict[str, int] = {}; th_val: dict[str, Any] = {}
    merged_seq: dict[tuple[str, int], int] = {}; ended_threads: dict[str, int] = {}; released_ids: set[str] = set()

    def ensure_pr(repo: str, pr: int, ts: float) -> dict[str, Any]:
        rec = prs.setdefault((repo, pr), {"repo": repo, "pr": pr, "status": "open", "heads": [], "last_ts": ts})
        rec["last_ts"] = max(rec["last_ts"], ts)
        return rec

    def ensure_ticket(repo: str, ticket: int, ts: float) -> dict[str, Any]:
        rec = tickets.setdefault((repo, ticket), {"repo": repo, "ticket": ticket, "stage": "todo", "prs": [], "merged_prs": [], "last_ts": ts})
        rec["last_ts"] = max(rec["last_ts"], ts)
        return rec

    for seq, raw in enumerate(events):
        ev, issue = _coerce_event(raw, source=None, line=seq)
        if issue is not None or ev is None:
            if issue is not None: unk.append(issue)
            continue
        name, d = ev.event, ev.data

        if ev.repo and ev.pr is not None:
            if name in MERGED_EVENTS:
                rec = ensure_pr(ev.repo, ev.pr, ev.ts)
                rec.update(status="merged", at_gate=False, round_cap=False, merge_intent=False)
                if ev.head:
                    rec["head"] = ev.head
                    if ev.head not in rec["heads"]: rec["heads"].append(ev.head)
                if ev.ticket is not None: rec["ticket"] = ev.ticket
                for fld in ("base", "landed_base"):
                    if isinstance(d.get(fld), str): rec[fld] = d[fld]
                if rec.get("merged_ts") is None: rec["merged_ts"], rec["actor"] = ev.ts, ev.actor
                if name == "partial_merged": rec["partial"] = True
                else:
                    rec["full_merged"] = True
                    if name == "merged_outside_lane": rec["outside_lane"] = True
            elif name == "pr_closed":
                rec = ensure_pr(ev.repo, ev.pr, ev.ts)
                if rec["status"] != "merged": rec.update(status="closed", at_gate=False, round_cap=False)
            elif name in _PR_ACTIVE_EVENTS and (prs.get((ev.repo, ev.pr)) is None or prs[(ev.repo, ev.pr)]["status"] == "open"):
                rec = ensure_pr(ev.repo, ev.pr, ev.ts)
                if ev.ticket is not None: rec["ticket"] = ev.ticket
                if isinstance(d.get("base"), str): rec["base"] = d["base"]
                stale_head = False
                if ev.head:
                    is_new = ev.head not in rec["heads"] or (name in ("pr_opened", "pr_updated") and rec.get("head") != ev.head)
                    if is_new:
                        if rec.get("head") and rec["head"] != ev.head:
                            rec.update(gate=None, gate_head=None, at_gate=False, held_reason=None, merge_intent=False)
                        rec["head"] = ev.head
                        if ev.head not in rec["heads"]: rec["heads"].append(ev.head)
                    elif rec.get("head") and ev.head != rec["head"]:
                        stale_head = True
                if not stale_head:
                    if name == "gate_queued": rec.update(at_gate=True, gate_head=ev.head, gate="queued")
                    elif name in ("gate_verdict", "gate", "review") and ev.kind != "prereview":
                        verdict = str(d.get("verdict") or "").upper()
                        if verdict: rec["gate"], rec["gate_head"] = verdict, ev.head or rec.get("head")
                        if rec.get("at_gate") and (not ev.head or not rec.get("gate_head") or ev.head == rec["gate_head"]): rec["at_gate"] = False
                        if verdict == "PASS" and rec.get("round_cap") and (not ev.head or not rec.get("cap_head") or ev.head == rec["cap_head"]): rec["round_cap"] = False
                    elif name in _GATE_CLEARS:
                        rec["at_gate"] = False
                        if name == "gate_skipped": rec["gate"] = "skipped"
                    if name in ("merge_held", "merge_hold") and isinstance(d.get("reason"), str): rec["held_reason"] = d["reason"]
                    elif name == "merge_intent": rec["merge_intent"] = True
                if name == "round_cap": rec.update(round_cap=True, cap_head=ev.head)
                elif name in _CAP_CLEARS: rec["round_cap"] = False

        if ev.repo and ev.ticket is not None and name in _TICKET_EVENTS:
            trec = ensure_ticket(ev.repo, ev.ticket, ev.ts)
            if ev.pr is not None and ev.pr not in trec["prs"]: trec["prs"].append(ev.pr)
            if name == "ticket_opened":
                trec["stage"] = _stage_from_labels(d.get("labels"))
                if isinstance(d.get("key"), str): trec["key"] = d["key"]
                if isinstance(d.get("labels"), list): trec["labels"] = tuple(x for x in d["labels"] if isinstance(x, str))
            elif name == "ticket_stage" and isinstance(d.get("stage"), str) and d["stage"]: trec["stage"] = d["stage"]
            elif name == "ticket_started":
                trec.update(stage="started", open_attempt_ts=ev.ts, stalled=False, deferred=False)
                if isinstance(ev.attempt, int): trec["attempt"] = ev.attempt
            elif name in ("start_deferred", "start_refused"): trec["deferred"] = True
            elif name in ("attempt_ended", "card_stopped"):
                ev_att = _event_attempt_num(ev)
                if name == "attempt_ended" and ev_att is not None and trec.get("attempt") is not None and ev_att != trec["attempt"]:
                    pass
                else:
                    trec["open_attempt_ts"] = None
                    st_str, rsn_str = str(d.get("status") or "").lower(), str(d.get("reason") or "").lower()
                    if (name == "attempt_ended" and st_str in ("cut", "stalled")) or "stall" in rsn_str: trec["stalled"] = True
                    elif name == "attempt_ended": trec["stalled"] = False
                    if trec["stage"] == "started" and st_str in ("failed", "cut", "stalled"): trec["stage"] = "todo"
            elif name in MERGED_EVENTS:
                trec["open_attempt_ts"], trec["stalled"] = None, False
                if name == "partial_merged": trec["partial_merges"] = trec.get("partial_merges", 0) + 1
                if ev.pr is not None and ev.pr not in trec["merged_prs"]: trec["merged_prs"].append(ev.pr)
            elif name in ("ticket_closed", "issue_already_closed", "ticket_abandoned"):
                trec.update(stage="abandoned" if name == "ticket_abandoned" else "closed", open_attempt_ts=None, stalled=False)

        if name in _RUN_EVENTS:
            akeys = _run_alias_keys(ev)
            matched = list(dict.fromkeys(run_aliases[k] for k in akeys if k in run_aliases))
            rk: str | None = None
            if matched:
                primary = next((k for k in matched if not k.startswith(("item:", "thread:"))), matched[0])
                rk = primary
                for other in matched:
                    if other == primary or other not in runs: continue
                    orec, keep = runs.pop(other), runs[primary]
                    keep["last_ts"] = max(keep["last_ts"], orec["last_ts"])
                    if orec.get("started_ts") is not None and (keep.get("started_ts") is None or orec["started_ts"] < keep["started_ts"]):
                        keep["started_ts"] = orec["started_ts"]
                    if orec.get("ended_ts") is not None and (keep.get("ended_ts") is None or orec["ended_ts"] > keep["ended_ts"]):
                        keep["ended_ts"] = orec["ended_ts"]
                    if _RUN_STATUS_RANK.get(orec["status"], 0) > _RUN_STATUS_RANK.get(keep["status"], 0):
                        keep["status"] = orec["status"]
                        if orec.get("outcome") is not None: keep["outcome"] = orec["outcome"]
                    for attr in ("kind", "repo", "ticket", "pr", "head", "thread", "item", "attempt", "model", "outcome"):
                        if keep.get(attr) is None and orec.get(attr) is not None: keep[attr] = orec[attr]
                    for ak, av in list(run_aliases.items()):
                        if av == other: run_aliases[ak] = primary
            else:
                if isinstance(ev.attempt, str) and ev.attempt: rk = ev.attempt
                elif ev.thread: rk = f"thread:{ev.thread}"
                elif ev.item not in (None, ""): rk = f"item:{ev.item}"
                elif isinstance(ev.attempt, int) and ev.repo and ev.ticket is not None: rk = f"ticket:{ev.repo}#{ev.ticket}:a{ev.attempt}"
            if rk is not None:
                rrec = runs.setdefault(rk, {"run_id": rk, "status": "queued", "last_ts": ev.ts})
                for k in akeys: run_aliases[k] = rk
                rrec["last_ts"] = max(rrec["last_ts"], ev.ts)
                for attr in ("kind", "repo", "ticket", "pr", "head", "thread", "item", "attempt", "model"):
                    if (val := getattr(ev, attr)) is not None: rrec[attr] = val
                if name == "enqueued" and rrec["status"] not in ("running", "ended", "reaped"): rrec["status"] = "queued"
                elif name in ("attempt_started", "launched"):
                    rrec["status"] = "running"
                    if rrec.get("started_ts") is None: rrec["started_ts"] = ev.ts
                elif name in ("attempt_ended", "job_ended", "thread_ended", "thread_archived"):
                    rrec.update(status="ended", ended_ts=ev.ts)
                    if isinstance(out := d.get("status") or d.get("outcome"), str): rrec["outcome"] = out
                elif name in ("dropped", "launch_failed", "run_reaped"):
                    rrec.update(status={"dropped": "dropped", "launch_failed": "failed", "run_reaped": "reaped"}[name], ended_ts=ev.ts)
                    if name == "run_reaped" and isinstance(d.get("reason"), str): rrec["outcome"] = d["reason"]

        if name == "claim":
            if not _valid_claim_data(ev): unk.append({"source": ev.source, "line": seq, "event": name, "reason": "bad_claim_payload"})
            else:
                cid, act = str(d["claim_id"]), str(d["action"])
                claim_latest[cid] = (ev, seq)
                if act == "acquire" and ev.repo and ev.ticket is not None:
                    claim_current[(ev.repo.lower(), ev.ticket)] = cid
                    acq_seq[cid] = th_seq[cid] = seq; th_val[cid] = d.get("thread"); released_ids.discard(cid)
                elif act == "handover" and d.get("thread") != th_val.get(cid):
                    th_seq[cid], th_val[cid] = seq, d.get("thread")
        elif name == "claim_released":
            rel_cid = d.get("claim_id")
            if isinstance(rel_cid, str) and rel_cid: released_ids.add(rel_cid)
            elif ev.repo and ev.ticket is not None and (prev := claim_current.get((ev.repo.lower(), ev.ticket))): released_ids.add(prev)
        elif name in MERGED_EVENTS and ev.repo:
            repo_l = ev.repo.lower()
            if ev.pr is not None: merged_seq[(repo_l, ev.pr)] = seq
            if name != "partial_merged" and ev.ticket is not None: merged_seq[(repo_l, ev.ticket)] = seq
        elif name in ("thread_ended", "attempt_ended") and ev.thread and isinstance(st_val := d.get("status") or d.get("outcome"), str) and st_val in TERMINAL_STATUSES:
            ended_threads[ev.thread] = seq

        if name in ("decision_queued", "decision_raised", "decision_shown", "decision", "decision_answered", "decision_expired", "decision_cleared"):
            if subj := (_nonempty_str(d.get("subject")) or _nonempty_str(ev.item)):
                drec = decisions.setdefault(subj, {"subject": subj, "status": "pending", "since_ts": ev.ts})
                if name in ("decision_queued", "decision_raised", "decision_shown"):
                    if drec["status"] != "pending": drec = decisions[subj] = {"subject": subj, "status": "pending", "since_ts": ev.ts}
                    for fld in ("title", "default"):
                        if isinstance(d.get(fld), str): drec[fld] = d[fld]
                    if (dl := _finite(d.get("deadline"))) is not None: drec["deadline"] = dl
                else:
                    drec.update(status={"decision": "answered", "decision_answered": "answered",
                                        "decision_expired": "expired", "decision_cleared": "cleared"}[name], resolved_ts=ev.ts)
                    for fld in ("answer", "by", "source"):
                        if (txt := _nonempty_str(d.get(fld))) is not None: drec[fld] = txt
        elif name == "approval_wait_started" and (wid := _nonempty_str(d.get("wait_id")) or _nonempty_str(ev.item)):
            decisions[wid] = {"subject": wid, "status": "pending", "owner": str(d.get("owner") or "shyam").lower(), "since_ts": ev.ts}
        elif name == "approval_wait_ended" and (wid := _nonempty_str(d.get("wait_id")) or _nonempty_str(ev.item)) and wid in decisions:
            decisions[wid].update(status="answered", resolved_ts=ev.ts)

        if name == "gate_finding" and ev.repo and ev.pr is not None and ev.head:
            if isinstance(fi := d.get("finding_index"), int) and not isinstance(fi, bool):
                finding_idx[(ev.repo, ev.pr, ev.head, fi)] = len(findings)
            findings.append({"repo": ev.repo, "pr": ev.pr, "head": ev.head, "ts": ev.ts, **dict(d)})
        elif name == "gate_finding_label" and ev.repo and ev.pr is not None and ev.head:
            fi, mode = d.get("finding_index"), d.get("mode")
            if isinstance(fi, int) and isinstance(mode, str) and (pos := finding_idx.get((ev.repo, ev.pr, ev.head, fi))) is not None:
                findings[pos]["mode"] = mode

    open_prs: dict[tuple[str, int], PRView] = {}; merged_prs: dict[tuple[str, int], PRView] = {}; closed_prs: dict[tuple[str, int], PRView] = {}
    for key, rec in prs.items():
        pr_kw: dict[str, Any] = {k: v for k, v in rec.items() if k != "cap_head"}
        pr_kw["heads"] = tuple(rec["heads"])
        view = PRView(**pr_kw)
        (merged_prs if view.status == "merged" else closed_prs if view.status == "closed" else open_prs)[key] = view

    ticket_views = {
        key: TicketView(**{
            **rec, "prs": tuple(rec["prs"]), "merged_prs": tuple(rec["merged_prs"]),
            "stalled": bool(rec.get("stalled") or (now is not None and rec.get("open_attempt_ts") is not None and now - rec["open_attempt_ts"] >= stall_minutes * 60.0)),
        })
        for key, rec in tickets.items()
    }
    live_claims: dict[tuple[str, int], ClaimView] = {}; stale_claims: dict[str, str] = {}
    for ckey, cid in claim_current.items():
        if cid in released_ids or cid not in claim_latest: continue
        cev, _ = claim_latest[cid]
        cd, act = cev.data, str(cev.data["action"])
        if act == "release" or (act == "stuck" and "hint" in cd): continue
        repo_l, acq = (cev.repo or "").lower(), acq_seq.get(cid, -1)
        cpr = cd.get("pr") if type(cd.get("pr")) is int else _claim_owner_pr(str(cd["owner"]), repo_l)
        stale: str | None = None
        if (cev.ticket is not None and merged_seq.get((repo_l, cev.ticket), -1) > acq) or (cpr is not None and merged_seq.get((repo_l, cpr), -1) > acq):
            stale = "pr_merged"
        elif isinstance(ct := cd.get("thread"), str) and ct and not str(cd["owner"]).lower().startswith("ticket:") and ended_threads.get(ct, -1) > th_seq.get(cid, acq):
            stale = "thread_completed"
        expires_at = float(cd["expires_at"])
        if stale is None and now is not None and expires_at <= now: stale = "lease_expired"
        if stale is not None: stale_claims[cid] = stale; continue
        live_claims[ckey] = ClaimView(
            claim_id=cid, repo=cev.repo or "", ticket=cev.ticket or 0, owner=str(cd["owner"]),
            files=tuple(cd["files"]), expires_at=expires_at, action=act,
            thread=cd.get("thread") if isinstance(cd.get("thread"), str) else None, pr=cpr, ts=cev.ts,
        )

    return JournalState(
        open_prs=MappingProxyType(open_prs), merged_prs=MappingProxyType(merged_prs),
        closed_prs=MappingProxyType(closed_prs), tickets=MappingProxyType(ticket_views),
        runs=MappingProxyType({k: RunView(**rec) for k, rec in runs.items()}),
        claims=MappingProxyType(live_claims), stale_claims=MappingProxyType(stale_claims),
        decisions=MappingProxyType({k: DecisionView(**rec) for k, rec in decisions.items()}),
        findings=tuple(findings), unknown=tuple(unk), unreadable=unreadable,
    )


def reconcile(jstate: JournalState, current: Mapping[str, Any]) -> JournalState:
    """Project historical JournalState onto current open PRs, open issues, and unsettled T3 threads."""
    cur_prs, cur_issues, unsettled = current.get("open_prs") or {}, current.get("open_issues") or {}, current.get("unsettled_threads") or {}
    open_prs: dict[tuple[str, int], PRView] = {}
    for key, info in cur_prs.items():
        if not isinstance(info, Mapping) or info.get("draft"): continue
        head, base = _nonempty_str(info.get("head")), _nonempty_str(info.get("base")) or "main"
        tnum, _ = _opt_pos_int(info.get("ticket"), allow_digits=True)
        prev = jstate.open_prs.get(key)
        if prev is not None and head and prev.head == head and (not prev.base or prev.base == base):
            open_prs[key] = replace(prev, status="open", base=base, ticket=tnum if tnum is not None else prev.ticket)
        elif head:
            heads = (prev.heads if prev else ()) + ((head,) if not prev or head not in prev.heads else ())
            open_prs[key] = PRView(key[0], key[1], "open", head=head, heads=heads, base=base, ticket=tnum if tnum is not None else (prev.ticket if prev else None), round_cap=prev.round_cap if prev else False, last_ts=prev.last_ts if prev else 0.0)
    tickets: dict[tuple[str, int], TicketView] = {k: (tv if tv.stage in ("closed", "abandoned") else replace(tv, stage="closed", open_attempt_ts=None, stalled=False)) for k, tv in jstate.tickets.items() if k not in cur_issues}
    for key, info in cur_issues.items():
        if not isinstance(info, Mapping): continue
        lbls = tuple(x for x in (info.get("labels") or ()) if isinstance(x, str))
        prev_t = jstate.tickets.get(key)
        tkey, stg = _nonempty_str(info.get("key")) or (prev_t.key if prev_t else None), _stage_from_labels(list(lbls))
        tickets[key] = replace(prev_t, stage=stg, key=tkey, labels=lbls) if prev_t is not None else TicketView(key[0], key[1], stg, key=tkey, labels=lbls)
    runs = {rk: (rv if not rv.thread or rv.thread in unsettled or rv.status not in ("queued", "running") else replace(rv, status="ended", outcome=rv.outcome or "settled")) for rk, rv in jstate.runs.items()}
    return replace(jstate, open_prs=MappingProxyType(open_prs), tickets=MappingProxyType(tickets), runs=MappingProxyType(runs))


if __name__ == "__main__":
    print(json.dumps(dump_registry(), indent=2, sort_keys=True))
