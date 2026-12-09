#!/usr/bin/env python3
"""Single-process Harness v2 tick: runs every pure v2 module in tier order and performs all I/O."""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from types import MappingProxyType
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from coordinator.v2 import ask, claims, fix, gate, ids, journal, land, launch, place, props, reap, route, runner as runner_port, start  # noqa: E402
from coordinator.v2.runners import t3 as t3_adapter  # noqa: E402

TIERS: tuple[str, ...] = ("journal", "claims", "route", "launch", "gate", "fix", "land", "reap", "start", "ask")
DEFAULT_JOURNAL_DIR = Path(os.environ.get("COORD_JOURNAL_DIR", "~/.local/state/coordinator/journal")).expanduser()
DEFAULT_DECISIONS_PATH = Path(os.environ.get("COORDINATOR_DECISIONS", "~/Code/coordinator/decisions.json")).expanduser()
DEFAULT_GH, CMD_TIMEOUT = os.environ.get("COORD_GH_BIN", "gh"), 60

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HEAD_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")
_ATT_PR_RE = re.compile(r"^(?:gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+/[^#:\s]+)#(\d+):")
_TITLE_TK_RE = re.compile(r"\b[A-Z]{2,6}-(\d+)\s+review\s+#(\d+)\b")
_PR_REF_RE = re.compile(r"(?i)\b(?:refs?|fixes|fixed|closes?|closed|resolves?|resolved)\s*:?\s*(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)")
_CLIMB_READY = "climb:ready"
_CLIMB_TITLE_RE = re.compile(r"(?i)\bdesign passes\b|\bhill climb\b")
_LIVE_T3_STATUSES = runner_port.LIVE_STATUSES

_LAUNCH_EXTRA_KEYS = ("stopped", "kill_switch", "m1_available", "cap", "review_max", "review_reserve", "local_slots", "load", "cpus", "blocked")
_REAP_EXTRA_KEYS = ("limits", "activity", "stall_ticks", "excluded_repos", "harness_only_repos", "no_pr_grace", "open_prs")
_START_EXTRA_KEYS = (
    "tickets", "candidates", "issues", "prs", "pulls", "open_prs", "merged_prs", "claims", "runs", "ref_states",
    "load", "load1", "load5", "max_starts_per_pass", "max_builders", "kill_switch", "dispatch_stopped", "hold_starts",
    "frozen", "plan_tickets", "live_builders", "used_slots", "slot_cap", "cap", "build_slots", "build_cap",
    "park_after", "park_label", "pass_no", "strict_repos", "enforce_attempt_cap",
)
WORKFLOW_STATES: frozenset[str] = frozenset({"queued", "placed", "building", "gating", "fixing", "landing", "closed", "waiting"})
_DEFAULT_RUNNERS_CFG: Mapping[str, Any] = MappingProxyType({
    "runners": {
        "m4": {"capabilities": ("local_workspace", "follow_up", "read_only"), "cpus": 14, "memory_gb": 48, "admission_load": 28.0, "heavy_slots": 4, "stale_after_seconds": 90},
        "m1": {"capabilities": ("ios_sim", "xcode", "signing", "local_workspace", "follow_up", "read_only"), "cpus": 8, "memory_gb": 16, "admission_load": 12.0, "heavy_slots": 2, "stale_after_seconds": 90},
        "cloud": {"capabilities": ("follow_up", "read_only"), "cpus": 8, "memory_gb": 16, "admission_load": 100.0, "heavy_slots": 8, "stale_after_seconds": 90},
    },
    "order": ("m4", "m1", "cloud"),
    "stale_after_seconds": 90,
})


@dataclass(frozen=True)
class WorkflowState:
    repo: str
    ticket: int
    key: str
    state: str
    reason: str | None = None
    owner: str | None = None
    deadline: float | None = None
    runner: str | None = None
    pr: int | None = None
    head: str | None = None
    attempt: str | None = None
    last_ts: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "ticket": self.ticket,
            "key": self.key,
            "state": self.state,
            "reason": self.reason,
            "owner": self.owner,
            "deadline": self.deadline,
            "runner": self.runner,
            "pr": self.pr,
            "head": self.head,
            "attempt": self.attempt,
            "last_ts": self.last_ts,
        }


def _s_opt(val: Any) -> str | None:
    return val.strip() if isinstance(val, str) and val.strip() else None


def _coerce_workflow_events(stream: Any) -> list[journal.Event]:
    raw_items: Iterable[Any]
    if isinstance(stream, Mapping):
        raw_items = stream.get("events", ())
    elif hasattr(stream, "events") and isinstance(stream.events, Iterable) and not isinstance(stream.events, (str, bytes)):
        raw_items = stream.events
    elif isinstance(stream, Iterable) and not isinstance(stream, (str, bytes)):
        raw_items = stream
    else:
        return []
    out: list[journal.Event] = []
    for idx, item in enumerate(raw_items):
        if isinstance(item, journal.Event):
            out.append(item)
        elif isinstance(item, (str, bytes)):
            out.extend(journal.parse([item], source=f"wf:{idx}"))
        else:
            ev, err = journal._coerce_event(item, source=None, line=idx)
            if err is None and ev is not None:
                out.append(ev)
    return out


def workflow_state(stream: Any, repo: str, ticket: int, *, now: float | None = None) -> WorkflowState:
    """Compute durable per-ticket workflow state from journal events alone (A++ S10)."""
    if not _valid_repo(repo) or _valid_pos_int(ticket) is None:
        raise ValueError(f"invalid workflow target: repo={repo!r}, ticket={ticket!r}")
    now_f: float | None = None
    if now is not None:
        now_f = _finite(now)
        if now_f is None or now_f < 0:
            raise ValueError(f"now must be a non-negative finite number, got {now!r}")

    events = _coerce_workflow_events(stream)
    ordered = sorted(
        ((idx, ev) for idx, ev in enumerate(events) if now_f is None or ev.ts <= now_f),
        key=lambda pair: (pair[1].ts, pair[0]),
    )
    pr_to_tk: dict[int, int] = {}
    ticket_prs: set[int] = set()
    for _, ev in ordered:
        if ev.repo != repo:
            continue
        if ev.pr is not None and ev.ticket is not None:
            pr_to_tk[ev.pr] = ev.ticket
            if ev.ticket == ticket:
                ticket_prs.add(ev.pr)
        elif ev.pr is not None and ev.event in ("launched", "enqueued") and isinstance(ev.data.get("title"), str):
            m = _TITLE_TK_RE.search(ev.data["title"])
            if m and int(m.group(2)) == ev.pr:
                tk_num = int(m.group(1))
                pr_to_tk.setdefault(ev.pr, tk_num)
                if tk_num == ticket:
                    ticket_prs.add(ev.pr)

    state = "queued"
    reason: str | None = None
    owner: str | None = None
    deadline: float | None = None
    runner: str | None = None
    cur_pr: int | None = None
    cur_head: str | None = None
    cur_att: str | None = None
    last_ts: float | None = None

    for _, ev in ordered:
        parsed_att = ids.parse_activity_id(ev.attempt) if isinstance(ev.attempt, str) else None
        att_matches = False
        if parsed_att is not None and str(parsed_att.get("repo") or "").lower() == repo.lower():
            pnum = parsed_att.get("number")
            if parsed_att.get("head") is None and pnum == ticket:
                att_matches = True
            elif parsed_att.get("head") is not None and pnum in ticket_prs:
                att_matches = True

        if ev.repo is not None and ev.repo != repo:
            continue
        if ev.ticket is not None and ev.ticket != ticket:
            continue
        ev_matches = (
            ev.ticket == ticket
            or (ev.pr is not None and ev.pr in ticket_prs)
            or att_matches
        )
        if not ev_matches:
            continue

        d = ev.data
        name = ev.event
        last_ts = ev.ts
        if ev.pr is not None:
            cur_pr = ev.pr
        if ev.head:
            cur_head = ev.head
        if isinstance(ev.attempt, str) and ev.attempt:
            cur_att = ev.attempt

        if name in ("ticket_opened", "ticket_unparked", "decision_answered", "decision_cleared", "approval_wait_ended"):
            state, reason, owner, deadline = "queued", None, None, None
        elif name == "ticket_stage":
            stg = (_s_opt(d.get("stage")) or "").lower()
            if stg in ("closed", "abandoned"):
                state = "closed"
            elif stg == "started":
                state = "building"
            elif stg == "todo":
                state = "queued"
            reason = owner = deadline = None
        elif name == "placed":
            state = "placed"
            runner = _s_opt(d.get("runner")) or _s_opt(ev.arm) or runner
            reason = owner = deadline = None
        elif name in (
            "place_wait", "ticket_parked", "start_deferred", "start_refused",
            "approval_wait_started", "decision_queued", "decision_raised",
            "merge_held", "merge_hold", "round_cap", "close_failed",
            "fix_idle", "repo_access_blocked", "partial_merged",
        ):
            state = "waiting"
            reason = _s_opt(d.get("reason")) or _s_opt(d.get("wait")) or name
            default_owner = (
                "human" if name in ("approval_wait_started", "decision_queued", "decision_raised", "merge_held", "merge_hold", "round_cap", "close_failed")
                else ("builder" if name == "partial_merged" else (_s_opt(ev.actor) or "harness"))
            )
            owner = _s_opt(d.get("owner")) or default_owner
            deadline = _finite(d.get("deadline"))
        elif name == "ticket_started":
            state, reason, owner, deadline = "building", None, None, None
        elif name in ("activity_scheduled", "enqueued"):
            if state not in ("placed", "building", "gating", "fixing", "landing", "closed"):
                state, reason, owner, deadline = "queued", None, None, None
        elif name in ("activity_started", "attempt_started", "launched", "activity_heartbeat"):
            akind = (_s_opt(ev.kind) or _s_opt(d.get("kind")) or (str(parsed_att["kind"]) if parsed_att else "") or "build").lower()
            if akind in ("gate", "review", "prereview", "vote"):
                state = "gating"
            elif akind in ("fix", "prereview-fix", "check"):
                state = "fixing"
            elif akind in ("land", "merge"):
                state = "landing"
            else:
                state = "building"
            runner = _s_opt(d.get("runner")) or runner
            reason = owner = deadline = None
        elif name in ("pr_opened", "pr_updated", "pr_new_head", "scope_checked", "gate_queued"):
            state, reason, owner, deadline = "gating", None, None, None
        elif name in ("fix_sent", "fix_resent", "conflict_sent"):
            state, reason, owner, deadline = "fixing", None, None, None
        elif name in ("gate_verdict", "gate", "review") and ev.kind != "prereview":
            rtxt = next((d[k] for k in ("reply", "text", "lines") if isinstance(d.get(k), str)), None)
            pv = gate.parse_reply(rtxt, ev.head) if rtxt is not None and ev.head else None
            eff_v = pv if pv in ("PASS", "FAIL", "CONFLICT") else (str(d.get("verdict") or "").upper() or None)
            if eff_v == "PASS":
                state, reason, owner, deadline = "landing", None, None, None
            elif eff_v == "FAIL":
                state, reason, owner, deadline = "fixing", None, None, None
            elif eff_v in ("SPLIT", "CONFLICT"):
                state, reason, owner, deadline = "waiting", "gate_split", "human", None
        elif name in ("merge_intent", "merged", "merged_outside_lane"):
            state, reason, owner, deadline = "landing", None, None, None
        elif name == "main_checked" and (d.get("state") == "red" or d.get("ok") is False):
            state, reason, owner, deadline = "waiting", "merge_candidate_red", "human", None
        elif name in ("activity_ended", "attempt_ended", "job_ended", "run_reaped"):
            out_s = str(d.get("outcome") or d.get("status") or d.get("reason") or "").strip().lower()
            if out_s in ("timed_out", "lost", "failed", "load_timeout", "reaped", "interrupted") and state not in ("landing", "closed", "waiting"):
                state, reason, owner, deadline = "queued", out_s, None, None
        elif name in ("ticket_closed", "issue_already_closed", "ticket_abandoned"):
            state, reason, owner, deadline = "closed", None, None, None

    return WorkflowState(
        repo=repo,
        ticket=ticket,
        key=f"{repo}#{ticket}",
        state=state,
        reason=reason,
        owner=owner,
        deadline=deadline,
        runner=runner,
        pr=cur_pr,
        head=cur_head,
        attempt=cur_att,
        last_ts=last_ts,
    )

GhFn = Callable[[Sequence[str]], tuple[int, str]]
T3Fn = t3_adapter.T3Fn
AppendFn = Callable[[Mapping[str, Any]], None]
BoardSyncFn = Callable[[str, Sequence[ask.Card], Sequence[ask.Withdrawal]], bool]


@dataclass(frozen=True)
class Action:
    kind: str
    target: str
    detail: str
    payload: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True)
class ActionResult:
    action: Action
    ok: bool
    output: str = ""
    events: tuple[dict[str, Any], ...] = ()
    skipped: bool = False


@dataclass(frozen=True)
class TickResult:
    ts: float
    elapsed_seconds: float
    dry_run: bool
    tiers: tuple[str, ...]
    actions: tuple[Action, ...]
    results: tuple[ActionResult, ...]
    appended: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]
    unreadable: int
    counts: Mapping[str, int]
    error: str | None = None


def _valid_repo(v: Any) -> str | None: return v if isinstance(v, str) and not v.startswith("-") and _REPO_RE.fullmatch(v) else None
def _valid_head(v: Any) -> str | None: return v if isinstance(v, str) and _HEAD_RE.fullmatch(v) else None
def _valid_pos_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _valid_label(v: Any) -> str | None: return v if isinstance(v, str) and not v.startswith("-") and _LABEL_RE.fullmatch(v) else None
def _valid_thread(v: Any) -> str | None: return runner_port.valid_session_id(v)


def _finite(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _load_json_optional(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _default_config() -> Any:
    env_p = os.environ.get("COORDQ_TICKETS_CONFIG")
    for p in (Path(env_p).expanduser() if env_p else None, Path.home() / ".coordinator" / "tickets.json", _ROOT / "coordinator" / "config" / "tickets.json"):
        if p is not None and p.is_file(): return _load_json_optional(p)
    return None

def _resolve_runners(
    runner: runner_port.Runner | None = None,
    runners: Mapping[str, runner_port.Runner] | None = None,
    t3: T3Fn | None = None,
) -> dict[str, runner_port.Runner]:
    if runners is not None:
        reg = dict(runners)
        if t3 is not None and runner_port.DEFAULT_RUNNER not in reg:
            reg[runner_port.DEFAULT_RUNNER] = t3_adapter.T3Runner(t3=t3)
        return reg
    if runner is not None:
        reg = {runner_port.DEFAULT_RUNNER: runner}
        r_name = getattr(runner, "name", None)
        if isinstance(r_name, str) and r_name.strip():
            reg[r_name.strip()] = runner
        return reg
    return {runner_port.DEFAULT_RUNNER: t3_adapter.T3Runner(t3=t3)}

def _conn_nodes(conn: Any, label: str) -> tuple[list[Any] | None, str | None]:
    if not isinstance(conn, Mapping): return None, f"{label} missing mapping"
    pi, nodes = conn.get("pageInfo"), conn.get("nodes")
    if not isinstance(pi, Mapping) or not isinstance(pi.get("hasNextPage"), bool) or not isinstance(nodes, list):
        return None, f"{label} malformed connection"
    if pi["hasNextPage"]: return None, f"{label} truncated"
    return nodes, None

def _extract_labels(raw: Any, label: str) -> tuple[tuple[str, ...] | None, str | None]:
    nodes, err = _conn_nodes(raw, label)
    if err is not None or nodes is None: return None, err
    out: list[str] = []
    for n in nodes:
        if not isinstance(n, Mapping) or not isinstance(n.get("name"), str) or not n["name"]:
            return None, f"{label} malformed label row"
        out.append(n["name"])
    return tuple(out), None

def _read_current_state(repos_cfg: Mapping[str, Any], *, gh: GhFn, runners: Mapping[str, runner_port.Runner] | None = None, t3: T3Fn | None = None) -> tuple[dict[str, Any] | None, str | None]:
    repos = [r for r in repos_cfg if _valid_repo(r)]
    if not repos: return None, "no valid configured repositories for current state"
    q_body = " ".join(
        f'r{i}: repository(owner:"{r.split("/", 1)[0]}",name:"{r.split("/", 1)[1]}"){{'
        'pullRequests(states:OPEN,first:100){pageInfo{hasNextPage}nodes{number headRefOid baseRefName headRefName isDraft title body createdAt labels(first:100){pageInfo{hasNextPage}nodes{name}}closingIssuesReferences(first:50){pageInfo{hasNextPage}nodes{number repository{nameWithOwner}}}}}'
        'issues(states:OPEN,first:100){pageInfo{hasNextPage}nodes{number title body state labels(first:100){pageInfo{hasNextPage}nodes{name}}blockedBy(first:20){totalCount nodes{number state repository{nameWithOwner}}}}}}'
        for i, r in enumerate(repos)
    )
    rc, out = gh(["api", "graphql", "-f", f"query=query{{{q_body}}}"])
    if rc != 0: return None, f"github current state read failed: {out[:200] or f'exit {rc}'}"
    try: gql = json.loads(out)
    except ValueError: return None, "github current state returned malformed JSON"
    if not isinstance(gql, Mapping) or gql.get("errors") or not isinstance(gql.get("data"), Mapping):
        return None, f"github current state error: {str((gql or {}).get('errors') if isinstance(gql, Mapping) else 'bad response')[:200]}"
    open_prs: dict[tuple[str, int], dict[str, Any]] = {}
    open_issues: dict[tuple[str, int], dict[str, Any]] = {}
    for i, r in enumerate(repos):
        rd = gql["data"].get(f"r{i}")
        if not isinstance(rd, Mapping): return None, f"github current state malformed for {r}"
        pr_nodes, err = _conn_nodes(rd.get("pullRequests"), f"github {r} pullRequests")
        if err is not None or pr_nodes is None: return None, err
        iss_nodes, err = _conn_nodes(rd.get("issues"), f"github {r} issues")
        if err is not None or iss_nodes is None: return None, err
        for pr in pr_nodes:
            if not isinstance(pr, Mapping) or (pn := _valid_pos_int(pr.get("number"))) is None:
                return None, f"github current state malformed PR row in {r}"
            if not pr.get("isDraft") and not _valid_head(pr.get("headRefOid")):
                return None, f"github current state missing headRefOid for {r}#{pn}"
            lbls, lerr = _extract_labels(pr.get("labels"), f"github {r}#{pn} labels")
            if lerr is not None or lbls is None: return None, lerr
            c_nodes, cerr = _conn_nodes(pr.get("closingIssuesReferences"), f"github {r}#{pn} closingIssuesReferences")
            if cerr is not None or c_nodes is None: return None, cerr
            body, title = str(pr.get("body") or ""), str(pr.get("title") or "")
            tks = [int(m.group(2)) for m in _PR_REF_RE.finditer(re.sub(r"```.*?```", " ", f"{title}\n{body}", flags=re.S)) if (not m.group(1) or m.group(1).lower() == r.lower()) and int(m.group(2)) > 0]
            for cn in c_nodes:
                if not isinstance(cn, Mapping) or (cnum := _valid_pos_int(cn.get("number"))) is None:
                    return None, f"github current state malformed closing issue ref in {r}#{pn}"
                crepo = (cn.get("repository") or {}).get("nameWithOwner") if isinstance(cn.get("repository"), Mapping) else None
                if not crepo or str(crepo).lower() == r.lower(): tks.append(cnum)
            uniq_tks = tuple(dict.fromkeys(tks))
            open_prs[(r, pn)] = {"repo": r, "number": pn, "state": "open", "head": pr.get("headRefOid"), "base": pr.get("baseRefName") or "main", "branch": pr.get("headRefName"), "draft": bool(pr.get("isDraft")), "title": title, "body": body, "createdAt": pr.get("createdAt"), "labels": lbls, "ticket": uniq_tks[0] if uniq_tks else None, "tickets": uniq_tks}
        for iss in iss_nodes:
            if not isinstance(iss, Mapping) or (inum := _valid_pos_int(iss.get("number"))) is None:
                return None, f"github current state malformed issue row in {r}"
            lbls, lerr = _extract_labels(iss.get("labels"), f"github {r}#{inum} labels")
            if lerr is not None or lbls is None: return None, lerr
            open_issues[(r, inum)] = {"repo": r, "number": inum, "state": str(iss.get("state") or "OPEN").upper(), "title": str(iss.get("title") or ""), "body": str(iss.get("body") or ""), "labels": lbls, "blockedBy": iss.get("blockedBy")}
    eff_runners = runners if runners is not None else _resolve_runners(t3=t3)
    unsettled: dict[str, dict[str, Any]] = {}
    seen_runners: set[int] = set()
    for adapter in eff_runners.values():
        if id(adapter) in seen_runners: continue
        seen_runners.add(id(adapter))
        try: sessions = adapter.list()
        except Exception as exc: return None, str(exc)
        if not isinstance(sessions, Mapping): return None, f"{adapter.name} current state missing sessions map"
        for sid, st in sessions.items():
            if not (tid := _valid_thread(sid)) or not isinstance(st, runner_port.SessionStatus) or not st.status:
                return None, f"{adapter.name} current state malformed session row"
            if not st.settled:
                unsettled[tid] = {"status": st.status, "title": st.title, "projectId": st.project_id, "updatedAt": st.updated_at, "runner": st.runner or adapter.name}
    return {"open_prs": open_prs, "open_issues": open_issues, "unsettled_threads": unsettled}, None


def _unresolved_text_blocker_refs(tickets: Iterable[Any], cur: Mapping[str, Any], stream: journal.Stream, repos_cfg: Mapping[str, Any]) -> list[tuple[str, int]]:
    """Collect text-blocker issue/PR refs on todo candidates not yet known open or closed."""
    key_map: dict[tuple[str, str], int] = {}
    journal_closed: set[tuple[str, int]] = set()
    for ev in stream:
        if not ev.repo: continue
        if ev.event == "ticket_opened" and ev.ticket is not None:
            journal_closed.discard((ev.repo, ev.ticket))
            if isinstance(k := ev.data.get("key"), str) and k: key_map[(ev.repo, k)] = ev.ticket
        elif ev.event == "ticket_updated" and ev.ticket is not None and str(ev.data.get("state") or "").upper() == "OPEN":
            journal_closed.discard((ev.repo, ev.ticket))
        elif ev.event == "ticket_closed" and ev.ticket is not None:
            journal_closed.add((ev.repo, ev.ticket))
        elif ev.event in ("pr_opened", "pr_head") and ev.pr is not None:
            journal_closed.discard((ev.repo, ev.pr))
        elif ev.event in ("pr_closed", "merged", "merged_outside_lane") and ev.pr is not None:
            journal_closed.add((ev.repo, ev.pr))
    open_lower = {(k[0].lower(), k[1]) for k in cur["open_issues"]} | {(k[0].lower(), k[1]) for k in cur["open_prs"]}
    refs: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for t in tickets:
        if not isinstance(t, Mapping): continue
        lbls = set(t.get("labels") or ())
        if "stage:todo" not in lbls or ({"stage:started", "stage:backlog"} & lbls): continue
        repo, body = t.get("repo"), t.get("body")
        if not isinstance(repo, str) or not repo or not isinstance(body, str) or not body: continue
        rcfg = (repos_cfg.get(repo) if isinstance(repos_cfg, Mapping) else None) or start.DEFAULT_REPOS.get(repo) or {}
        rkey = rcfg.get("key") if isinstance(rcfg, Mapping) else None
        for tr, tn, _ in start.text_blocker_refs(repo, body, repo_key=rkey if isinstance(rkey, str) and rkey else None, key_map=key_map):
            if tr is None or tn is None or (tr, tn) in seen: continue
            if (tr.lower(), tn) in open_lower or (tr, tn) in journal_closed: continue
            seen.add((tr, tn)); refs.append((tr, tn))
    return refs


def _read_ref_states(refs: Sequence[tuple[str, int]], *, gh: GhFn) -> dict[tuple[str, int], str]:
    """Batch-query GitHub issue/PR states for unresolved text-blocker refs (fail closed on error)."""
    by_repo: dict[str, list[int]] = {}
    for r, n in refs:
        if _valid_repo(r) and n > 0:
            nums = by_repo.setdefault(r, [])
            if n not in nums: nums.append(n)
    if not by_repo: return {}
    q_body = " ".join(
        f'r{i}: repository(owner:"{r.split("/", 1)[0]}",name:"{r.split("/", 1)[1]}"){{'
        + " ".join(f'n{j}: issueOrPullRequest(number:{n}){{... on Issue{{state}} ... on PullRequest{{state}}}}' for j, n in enumerate(nums))
        + "}"
        for i, (r, nums) in enumerate(by_repo.items())
    )
    rc, out = gh(["api", "graphql", "-f", f"query=query{{{q_body}}}"])
    if rc != 0: return {}
    try: gql = json.loads(out)
    except ValueError: return {}
    data = gql.get("data") if isinstance(gql, Mapping) else None
    if not isinstance(data, Mapping): return {}
    states: dict[tuple[str, int], str] = {}
    for i, (r, nums) in enumerate(by_repo.items()):
        rd = data.get(f"r{i}")
        if not isinstance(rd, Mapping): continue
        for j, n in enumerate(nums):
            node = rd.get(f"n{j}")
            if isinstance(node, Mapping) and isinstance(st := node.get("state"), str) and st.strip():
                states[(r, n)] = st.strip().lower()
    return states

def _can_park(cur: Mapping[str, Any] | None, repo: str, ticket: int, label: str, live_tks: set[tuple[str, int]], open_pr_tks: set[tuple[str, int]]) -> bool:
    if cur is None: return True
    info = cur["open_issues"].get((repo, ticket))
    if not isinstance(info, Mapping) or (repo, ticket) in live_tks or (repo, ticket) in open_pr_tks: return False
    lbls = set(info.get("labels") or ())
    return label not in lbls and "stage:started" not in lbls

def _live_targets(cur: Mapping[str, Any], jstate: journal.JournalState, repos_cfg: Mapping[str, Any]) -> tuple[dict[str, Mapping[str, Any]], set[tuple[str, int]], set[tuple[str, int]], set[tuple[str, int]]]:
    live_thrs = {tid: t for tid, t in cur["unsettled_threads"].items() if isinstance(t, Mapping) and t.get("status") in _LIVE_T3_STATUSES}
    pid_repo = {v["projectId"]: r for r, v in repos_cfg.items() if isinstance(v, Mapping) and isinstance(v.get("projectId"), str)}
    live_tks = {(rv.repo, rv.ticket) for rv in jstate.runs.values() if rv.thread in live_thrs and rv.repo and rv.ticket is not None}
    live_prs = {(rv.repo, rv.pr) for rv in jstate.runs.values() if rv.thread in live_thrs and rv.repo and rv.pr is not None}
    for t in live_thrs.values():
        repo, title = pid_repo.get(t.get("projectId")), str(t.get("title") or "")
        if not repo or not title: continue
        # A design climb mid-pass (running, not waiting between passes) is pushing to its repo's PRs: gating
        # each push runs a second iOS proof beside the climb's own build (2026-12-08 20:58Z, M1 load 161).
        # While a design climb thread is open for a repo (any status: climbs sit "waiting" on heavy jobs for hours),
        # its PRs are mid-climb and are not gated until the climb labels them `climb:ready` (2026-12-09: openscan#38
        # was gated 8 times overnight under the 30-minute rule).
        if _CLIMB_TITLE_RE.search(title):
            live_prs.update(k for k, p in cur["open_prs"].items() if k[0] == repo and not (isinstance(p, Mapping) and _CLIMB_READY in (p.get("labels") or ())))
        for m in re.finditer(r"#(\d+)", title):
            if (repo, int(m.group(1))) in cur["open_prs"]: live_prs.add((repo, int(m.group(1))))
            if (repo, int(m.group(1))) in cur["open_issues"]: live_tks.add((repo, int(m.group(1))))
        if km := re.match(r"^([A-Za-z][A-Za-z0-9]*-\d+)\b", title):
            kpat = re.compile(rf"^{re.escape(km.group(1))}\b")
            live_tks.update((ir, inum) for (ir, inum), info in cur["open_issues"].items() if ir == repo and isinstance(info, Mapping) and kpat.match(str(info.get("title") or "")))
    open_pr_tks: set[tuple[str, int]] = set()
    for (r, _), p in cur["open_prs"].items():
        if not isinstance(p, Mapping): continue
        for tn in (p.get("tickets") or ()) or ((p.get("ticket"),) if p.get("ticket") is not None else ()):
            if (ti := _valid_pos_int(tn)) is not None: open_pr_tks.add((r, ti))
    return live_thrs, live_tks, live_prs, open_pr_tks


def _run_gh(args: Sequence[str], *, gh_bin: str = DEFAULT_GH, timeout: int = CMD_TIMEOUT) -> tuple[int, str]:
    try:
        proc = subprocess.run([gh_bin, *[str(a) for a in args]], capture_output=True, text=True, timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        return 1, f"gh timed out after {timeout}s"
    except OSError as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else (proc.stderr or proc.stdout)).strip()


def _journal_target(base_path: Path, ts: float) -> Path:
    if base_path.suffix == ".jsonl":
        return base_path
    return base_path / f"events-{datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m')}.jsonl"


def _append_journal_rows(base_path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    if not rows:
        return
    by_target: dict[Path, list[bytes]] = {}
    for row in rows:
        ts = _finite(row.get("ts"))
        target = _journal_target(base_path, ts if ts is not None else time.time())
        by_target.setdefault(target, []).append(journal.serialize(row).encode("utf-8"))
    for target, chunks in by_target.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = b"".join(chunks)
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            view, written = memoryview(raw), 0
            while written < len(raw):
                written += os.write(fd, view[written:])
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)


def _board_path_for(board: str, decisions_path: Path, owner_path: Path | None) -> Path:
    return (owner_path if owner_path is not None else decisions_path.with_name("mac-ops-owner.json")) if board == "owner" else decisions_path


def _read_board_items(path: Path) -> list[dict[str, Any]] | None:
    if not path.exists():
        return []
    raw = _load_json_optional(path)
    return [dict(it) for it in raw["items"] if isinstance(it, Mapping)] if isinstance(raw, Mapping) and isinstance(raw.get("items"), list) else None


def _reconcile_board(existing: Sequence[dict[str, Any]], cards: Sequence[ask.Card], withdrawals: Sequence[ask.Withdrawal]) -> tuple[list[dict[str, Any]], bool]:
    withdrawn = {w.id for w in withdrawals}
    legacy = {lid: c.id for c in cards for lid in c.legacy_ids}
    desired = {c.id: c.to_board_dict() for c in cards}
    kept: list[dict[str, Any]] = []
    placed: set[str] = set()
    for item in existing:
        cid = item.get("id")
        if not isinstance(cid, str):
            kept.append(item); continue
        if cid in withdrawn:
            continue
        mapped = legacy.get(cid, cid)
        if mapped in desired:
            if mapped not in placed:
                kept.append(desired[mapped]); placed.add(mapped)
        else:
            kept.append(item)
    for c in cards:
        if c.id not in placed:
            kept.append(desired[c.id]); placed.add(c.id)
    return kept, kept != list(existing)


def _sync_board_file(path: Path, cards: Sequence[ask.Card], withdrawals: Sequence[ask.Withdrawal], *, now: float) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    lfd = os.open(f"{path}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lfd, fcntl.LOCK_EX)
        existing = _read_board_items(path)
        if existing is None:
            raise OSError(f"unreadable or malformed board file: {path}")
        items, changed = _reconcile_board(existing, cards, withdrawals)
        if not changed:
            return False
        body = json.dumps({"updated": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "items": items}, indent=2) + "\n"
        fd_tmp, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd_tmp, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.replace(tmp_name, path)
        except OSError:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lfd)


def _norm_row(row: Mapping[str, Any], *, now: float, actor: str = "tick") -> dict[str, Any]:
    out = dict(row)
    out.setdefault("v", journal.JOURNAL_VERSION)
    if _finite(out.get("ts")) is None:
        out["ts"] = now
    if not isinstance(out.get("actor"), str) or not out["actor"]:
        out["actor"] = actor
    for fld in journal.COMMON_FIELDS:
        out.setdefault(fld, None)
    out["data"] = dict(out["data"]) if isinstance(out.get("data"), Mapping) else {}
    return out


def _build_pr_index(events: Sequence[journal.Event]) -> Callable[[str, int], tuple[list[journal.Event], list[int]]]:
    pr_idx: dict[tuple[str, int], list[int]] = {}
    tk_idx: dict[tuple[str, int], list[int]] = {}
    tk_prs: dict[tuple[str, int], set[tuple[str, int]]] = {}
    thr_idx: dict[str, list[int]] = {}
    item_idx: dict[Any, list[int]] = {}
    att_idx: dict[str, list[int]] = {}
    row_links: list[tuple[tuple[str, int] | None, tuple[str, int] | None, str | None, Any, str | None]] = []
    for i, ev in enumerate(events):
        pk: tuple[str, int] | None = (ev.repo, ev.pr) if ev.repo and ev.pr is not None else None
        if pk is None and isinstance(ev.attempt, str) and (m := _ATT_PR_RE.match(ev.attempt)):
            pk = (m.group(1), int(m.group(2)))
        tk_key: tuple[str, int] | None = None
        if pk is not None:
            pr_idx.setdefault(pk, []).append(i)
            tk_num = ev.ticket
            if tk_num is None and isinstance(ev.data.get("title"), str) and (tm := _TITLE_TK_RE.search(ev.data["title"])) and int(tm.group(2)) == pk[1]:
                tk_num = int(tm.group(1))
            if tk_num is not None:
                tk_key = (pk[0], tk_num)
                tk_prs.setdefault(tk_key, set()).add(pk)
        elif ev.repo and ev.ticket is not None:
            tk_key = (ev.repo, ev.ticket)
        att_s = ev.attempt if isinstance(ev.attempt, str) and ev.attempt else None
        item_k = ev.item if ev.item not in (None, "") else None
        if tk_key is not None: tk_idx.setdefault(tk_key, []).append(i)
        if ev.thread: thr_idx.setdefault(ev.thread, []).append(i)
        if item_k is not None: item_idx.setdefault(item_k, []).append(i)
        if att_s is not None: att_idx.setdefault(att_s, []).append(i)
        row_links.append((pk, tk_key, ev.thread, item_k, att_s))

    def slice_for(repo: str, pr_num: int) -> tuple[list[journal.Event], list[int]]:
        pk = (repo, pr_num)
        seen_idx: set[int] = set()
        seen_thr: set[str] = set()
        seen_item: set[Any] = set()
        seen_att: set[str] = set()
        pr_tks: set[tuple[str, int]] = set()
        queue: list[int] = list(pr_idx.get(pk, ()))
        while queue:
            i = queue.pop()
            if i in seen_idx:
                continue
            seen_idx.add(i)
            r_pk, r_tk, r_thr, r_item, r_att = row_links[i]
            if r_pk is not None and r_pk != pk:
                continue
            if r_tk is not None:
                pr_tks.add(r_tk)
            if r_thr is not None and r_thr not in seen_thr:
                seen_thr.add(r_thr); queue.extend(thr_idx.get(r_thr, ()))
            if r_item is not None and r_item not in seen_item:
                seen_item.add(r_item); queue.extend(item_idx.get(r_item, ()))
            if r_att is not None and r_att not in seen_att:
                seen_att.add(r_att); queue.extend(att_idx.get(r_att, ()))
        for tk_key in pr_tks:
            seen_idx.update(tk_idx.get(tk_key, ()))
            for sib in tk_prs.get(tk_key, ()):
                if sib != pk:
                    for j in pr_idx.get(sib, ()):
                        if events[j].event in ("merged", "gate_verdict", "gate", "review"):
                            seen_idx.add(j)
        ordered = sorted(seen_idx)
        return [events[i] for i in ordered], ordered

    return slice_for


def _remap_unknowns(items: Iterable[Mapping[str, Any]], orig_indices: Sequence[int], events: Sequence[journal.Event]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        row = dict(item)
        idx = row.get("index")
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(orig_indices):
            g_idx = orig_indices[idx]
            row["index"] = g_idx
            if row.get("source") is None and events[g_idx].source is not None:
                row["source"] = events[g_idx].source
        out.append(row)
    return out


def _dedup_unknowns(*groups: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for grp in groups:
        for item in grp:
            if isinstance(item, Mapping):
                if item.get("reason") in ("unknown_event", "unknown_launch_event") and item.get("event") in journal.KNOWN_EVENTS:
                    continue
                loc = item.get("source") if item.get("source") is not None else item.get("index")
                key = (loc, item.get("line"), item.get("event"), item.get("reason"))
                if key not in seen:
                    seen.add(key); out.append(dict(item))
    return tuple(out)


def _plan_runner_action(req: launch.LaunchRequest, att_row: Mapping[str, Any] | None, extra: Mapping[str, Any], *, runner_name: str = runner_port.DEFAULT_RUNNER, placed: Mapping[str, Any] | None = None) -> Action:
    kind = "t3_send" if runner_port.is_send_request(req) else "t3_launch"
    target = str(req.thread_id) if kind == "t3_send" else req.attempt
    mod = req.model_selection["model"] if req.model_selection else "default"
    detail = f"send {req.attempt} -> thread {req.thread_id}" if kind == "t3_send" else f"launch {req.kind} {req.attempt} on {req.workspace} ({mod})"
    return Action(kind, target, detail, MappingProxyType({"req": req, "attempt_row": dict(att_row) if att_row else None, "extra": dict(extra), "runner": runner_name, "placed": dict(placed) if placed else None}))


def _verify_pr_state(gh: GhFn, repo: str, pr: int) -> tuple[bool, Mapping[str, Any] | None, str]:
    rc, out = gh(["pr", "view", str(pr), "-R", repo, "--json", "state,mergedAt,baseRefName,headRefOid"])
    if rc != 0:
        return False, None, out or f"exit {rc}"
    try:
        obj = json.loads(out)
    except ValueError:
        return False, None, f"malformed gh pr view output: {out[:160]}"
    return (True, obj, out) if isinstance(obj, Mapping) else (False, None, "non-object gh pr view output")


def _confirm_merge(
    action: Action, *, gh: GhFn, jstate: journal.JournalState, repo: str, pr: int, head: str,
    ticket: int | None, base: str, now: float, append_batch: Callable[[Sequence[Mapping[str, Any]]], None],
    prior_events: tuple[dict[str, Any], ...] = (), view: Mapping[str, Any] | None = None,
) -> ActionResult:
    if view is None:
        v_ok, view, v_out = _verify_pr_state(gh, repo, pr)
        if not v_ok or view is None:
            return ActionResult(action, False, f"merge state unverified: {v_out}", prior_events)
    state_s = str(view.get("state") or "").upper()
    actual_head = _valid_head(view.get("headRefOid"))
    raw_base = view.get("baseRefName")
    landed_base = raw_base.strip() if isinstance(raw_base, str) and raw_base.strip() else None
    if state_s == "MERGED" or bool(view.get("mergedAt")):
        if not actual_head or not landed_base:
            return ActionResult(action, False, "merge state unverified: missing baseRefName or headRefOid", prior_events)
        merged_ev = journal.record_merge(jstate, repo, pr, actual_head, ticket=ticket, base=base, landed_base=landed_base, actor="tick", ts=now)
        batch: list[dict[str, Any]] = [merged_ev.to_dict()] if merged_ev is not None else []
        ok = True
        if landed_base != base:
            ok = False
            batch.append(_norm_row({"event": "merge_held", "repo": repo, "pr": pr, "head": actual_head, "ticket": ticket,
                                    "data": {"reason": f"base_moved:{landed_base}"}}, now=now))
        append_batch(batch)
        return ActionResult(action, ok, f"merged into {landed_base}", prior_events + tuple(batch))
    if state_s == "CLOSED":
        ev = _norm_row({"event": "pr_closed", "repo": repo, "pr": pr, "head": actual_head or head, "ticket": ticket, "data": {}}, now=now)
        append_batch((ev,))
        return ActionResult(action, False, "pr closed without merge", prior_events + (ev,))
    return ActionResult(action, True, f"merge pending (state={state_s or 'OPEN'})", prior_events)


def _exec_runner_launch_or_send(
    action: Action, *, now: float, route_state: route.RouteState, in_tick_prov: Counter[str],
    failed_keys: set[str], runners: Mapping[str, runner_port.Runner], session_runners: dict[str, str],
    append_batch: Callable[[Sequence[Mapping[str, Any]]], None],
) -> ActionResult:
    p = action.payload
    req: launch.LaunchRequest = p["req"]
    extra: Mapping[str, Any] = p.get("extra") or {}
    att_row: Mapping[str, Any] | None = p.get("attempt_row")
    r_name = str(p.get("runner") or runner_port.DEFAULT_RUNNER)
    sel = req.model_selection
    mod, prov = (sel["model"], sel["instanceId"]) if isinstance(sel, Mapping) else (None, None)
    evs: list[dict[str, Any]] = []
    if action.kind == "t3_send":
        tid = _valid_thread(req.thread_id)
        if not tid:
            failed_keys.add(req.attempt); return ActionResult(action, False, "invalid thread id")
    adapter = runners.get(r_name)
    err_code: str | None = None
    out = ""
    tid_out: str | None = None
    if adapter is None:
        err_code, out = "unknown_runner", f"unknown runner: {r_name}"
    else:
        try:
            if action.kind == "t3_send":
                tid = str(req.thread_id)
                res = adapter.send(tid, req.brief, request_id=req.attempt)
                out = res if isinstance(res, str) else "sent"
                tid_out = tid
            else:
                job = runner_port.job_from_request(req, runner=r_name, extra=extra)
                raw_sid = adapter.start(job)
                tid_out = _valid_thread(raw_sid)
                if tid_out is None:
                    raise runner_port.RunnerError("missing session id in runner start response", code="missing_thread_id_in_launch_response", output=str(raw_sid or ""))
                out = tid_out
        except runner_port.RunnerError as exc:
            err_code, out = exc.code, exc.output or str(exc)
        except Exception as exc:
            err_code, out = "adapter_error", str(exc)
    if err_code is None and tid_out is not None:
        session_runners[tid_out] = r_name
        placed_info = p.get("placed") if isinstance(p.get("placed"), Mapping) else None
        placed_runner = str(placed_info.get("runner") or r_name) if placed_info else r_name
        if action.kind == "t3_launch":
            if placed_info is not None:
                evs.append(_norm_row({"event": "placed", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                                      "ticket": req.ticket, "pr": req.pr, "head": req.head, "arm": placed_runner,
                                      "data": {"runner": placed_runner, "reason": placed_info.get("reason") or "ok", "capabilities": list(placed_info.get("capabilities") or ())}}, now=now))
            evs.append(_norm_row({"event": "activity_scheduled", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                                  "ticket": req.ticket, "pr": req.pr, "head": req.head, "model": mod,
                                  "data": {"runner": placed_runner, "workspace": req.workspace}}, now=now))
        if att_row is not None:
            ar = _norm_row(att_row, now=now)
            ar["thread"] = tid_out
            evs.append(ar)
        if action.kind == "t3_launch":
            evs.append(_norm_row({"event": "activity_started", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                                  "ticket": req.ticket, "pr": req.pr, "head": req.head, "thread": tid_out, "model": mod,
                                  "data": {"runner": placed_runner, "workspace": req.workspace}}, now=now))
        evs.append(_norm_row({"event": "launched", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                              "ticket": req.ticket, "pr": req.pr, "head": req.head, "thread": tid_out, "model": mod,
                              "data": {"request": req.attempt, "provider": prov, "workspace": req.workspace, "title": req.title, "runner": placed_runner}}, now=now))
        if isinstance(sel, Mapping) and prov and mod:
            in_tick_prov[prov] += 1
            dem = max(1, sum(v for k, v in route_state.active_counts.items() if k.partition(":")[0] == prov) + in_tick_prov[prov])
            evs.append(_norm_row(route.observe_event(sel, demand=dem, success=True, ts=now, actor="tick"), now=now))
        if req.kind == "gate" and req.repo and req.pr and req.head:
            evs.append(_norm_row({"event": "gate_queued", "repo": req.repo, "pr": req.pr, "head": req.head, "thread": tid_out,
                                  "attempt": req.attempt, "kind": "gate", "model": mod, "data": {"base": extra.get("base") or "main"}}, now=now))
        elif req.kind == "fix" and req.repo and req.pr and req.head:
            evs.append(_norm_row({"event": "fix_sent", "repo": req.repo, "pr": req.pr, "head": req.head, "thread": tid_out,
                                  "attempt": req.attempt, "kind": "fix", "model": mod, "data": {"reason": extra.get("fix_reason") or "failed_gate"}}, now=now))
        elif req.kind == "build" and req.repo and req.ticket is not None:
            scope = list(extra.get("scope") or ())
            evs.append(_norm_row({"event": "ticket_started", "repo": req.repo, "ticket": req.ticket, "attempt": _valid_pos_int(extra.get("attempt_num")) or 1,
                                  "thread": tid_out, "kind": "build", "model": mod, "data": {"taskType": req.task_type or "standard", "scope": scope}}, now=now))
            if scope:
                lease_s = float(extra.get("lease_seconds") or claims.DEFAULT_LEASE)
                evs.append(_norm_row({"event": "claim", "repo": req.repo, "ticket": req.ticket, "thread": tid_out,
                                      "data": {"claim_id": f"claim:{req.attempt}", "action": "acquire", "owner": req.attempt,
                                               "files": scope, "expires_at": now + lease_s, "thread": tid_out}}, now=now))
        append_batch(evs)
        return ActionResult(action, True, out, tuple(evs))
    failed_keys.add(req.attempt)
    err_reason = "missing_thread_id_in_launch_response" if err_code == "missing_thread_id_in_launch_response" else (out[:300] or err_code or "adapter_error")
    evs.append(_norm_row({"event": "launch_failed", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                          "ticket": req.ticket, "pr": req.pr, "head": req.head, "model": mod,
                          "data": {"error": err_reason, "request": req.attempt, "runner": r_name}}, now=now))
    if action.kind == "t3_launch":
        evs.append(_norm_row({"event": "activity_ended", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                              "ticket": req.ticket, "pr": req.pr, "head": req.head, "model": mod,
                              "data": {"outcome": "failed", "reason": err_reason, "runner": r_name}}, now=now))
    if err_code != "missing_thread_id_in_launch_response" and isinstance(sel, Mapping) and prov and mod:
        dem = max(1, sum(v for k, v in route_state.active_counts.items() if k.partition(":")[0] == prov) + in_tick_prov[prov] + 1)
        evs.append(_norm_row(route.observe_event(sel, demand=dem, success=False, ts=now, actor="tick"), now=now))
        prev_lim = route_state.limits.get(route.identity(sel)) or route_state.limits.get(prov)
        if (refusal := route.learn_refusal(sel, out, now=now, prev_strikes=(prev_lim.strikes if prev_lim else 0), actor="tick")) is not None:
            evs.append(_norm_row(refusal, now=now))
    append_batch(evs)
    return ActionResult(action, False, out or err_reason, tuple(evs))


def _execute_action(
    action: Action, *, now: float, jstate: journal.JournalState, route_state: route.RouteState,
    in_tick_prov: Counter[str], failed_keys: set[str], gh: GhFn, t3: T3Fn | None = None,
    runners: Mapping[str, runner_port.Runner] | None = None, session_runners: dict[str, str] | None = None,
    sync_board: BoardSyncFn, append_batch: Callable[[Sequence[Mapping[str, Any]]], None],
) -> ActionResult:
    p = action.payload
    if isinstance(rk := p.get("require_key"), str) and rk in failed_keys:
        if isinstance(pk := p.get("provides_key"), str): failed_keys.add(pk)
        return ActionResult(action, False, f"skipped: dependency {rk} failed", (), skipped=True)
    if action.kind in ("journal_event", "claim_release"):
        row = _norm_row(p["event"], now=now)
        extra_rows = tuple(_norm_row(e, now=now) for e in (p.get("extra_events") or ()))
        append_batch((row,) + extra_rows)
        return ActionResult(action, True, row["event"] if action.kind == "journal_event" else f"released {p.get('claim_id', '')}", (row,) + extra_rows)
    if action.kind == "gh_merge":
        repo, pr, head = _valid_repo(p.get("repo")), _valid_pos_int(p.get("pr")), _valid_head(p.get("head"))
        ticket, base = _valid_pos_int(p.get("ticket")), str(p.get("base") or "main")
        if not repo or pr is None or not head or base.startswith("-"):
            return ActionResult(action, False, "invalid merge target")
        intent = _norm_row({"event": "merge_intent", "repo": repo, "pr": pr, "head": head, "ticket": ticket, "data": {"base": base, "reason": p.get("reason")}}, now=now)
        append_batch((intent,))
        rc, out = gh(["pr", "merge", str(pr), "-R", repo, "--squash", "--match-head-commit", head])
        if rc != 0:
            held = _norm_row({"event": "merge_held", "repo": repo, "pr": pr, "head": head, "ticket": ticket,
                              "data": {"reason": f"merge_failed: {out[:160] or f'exit {rc}'}"}}, now=now)
            append_batch((held,))
            return ActionResult(action, False, out, (intent, held))
        return _confirm_merge(action, gh=gh, jstate=jstate, repo=repo, pr=pr, head=head, ticket=ticket, base=base, now=now, append_batch=append_batch, prior_events=(intent,))
    if action.kind == "gh_reconcile_merge":
        repo, pr, head = _valid_repo(p.get("repo")), _valid_pos_int(p.get("pr")), _valid_head(p.get("head"))
        ticket, base = _valid_pos_int(p.get("ticket")), str(p.get("base") or "main")
        if not repo or pr is None or not head or base.startswith("-"):
            return ActionResult(action, False, "invalid reconcile target")
        v_ok, view, v_out = _verify_pr_state(gh, repo, pr)
        if not v_ok or view is None:
            return ActionResult(action, False, f"reconcile unreadable: {v_out}")
        state_s, actual_head = str(view.get("state") or "").upper(), _valid_head(view.get("headRefOid"))
        raw_base = view.get("baseRefName")
        actual_base = raw_base.strip() if isinstance(raw_base, str) and raw_base.strip() else None
        if state_s in ("MERGED", "CLOSED") or bool(view.get("mergedAt")):
            return _confirm_merge(action, gh=gh, jstate=jstate, repo=repo, pr=pr, head=head, ticket=ticket, base=base, now=now, append_batch=append_batch, view=view)
        if actual_head and actual_head != head:
            ev = _norm_row({"event": "merge_held", "repo": repo, "pr": pr, "head": head, "ticket": ticket, "data": {"reason": "head_moved"}}, now=now)
            append_batch((ev,)); return ActionResult(action, True, f"head moved to {actual_head[:8]}", (ev,))
        if actual_base and actual_base != base:
            ev = _norm_row({"event": "merge_held", "repo": repo, "pr": pr, "head": head, "ticket": ticket, "data": {"reason": f"base_moved:{actual_base}"}}, now=now)
            append_batch((ev,)); return ActionResult(action, True, f"base moved to {actual_base}", (ev,))
        if p.get("retry_eligible"):
            if state_s != "OPEN" or not actual_base or not actual_head:
                return ActionResult(action, False, f"reconcile not open/verified (state={state_s or 'missing'})")
            rc, out = gh(["pr", "merge", str(pr), "-R", repo, "--squash", "--match-head-commit", head])
            if rc != 0:
                held = _norm_row({"event": "merge_held", "repo": repo, "pr": pr, "head": head, "ticket": ticket,
                                  "data": {"reason": f"merge_failed: {out[:160] or f'exit {rc}'}"}}, now=now)
                append_batch((held,)); return ActionResult(action, False, out, (held,))
            return _confirm_merge(action, gh=gh, jstate=jstate, repo=repo, pr=pr, head=head, ticket=ticket, base=base, now=now, append_batch=append_batch)
        return ActionResult(action, True, "merge_intent still open (not retry-eligible)")
    if action.kind == "gh_close":
        repo, ticket, pr, head = _valid_repo(p.get("repo")), _valid_pos_int(p.get("ticket")), _valid_pos_int(p.get("pr")), _valid_head(p.get("head"))
        if not repo or ticket is None:
            return ActionResult(action, False, "invalid close target")
        rc, out = gh(["issue", "close", str(ticket), "-R", repo, "--comment", str(p.get("comment") or f"Closed after PR #{pr} merged.")])
        if rc == 0:
            ev = _norm_row({"event": "ticket_closed", "repo": repo, "ticket": ticket, "pr": pr, "head": head, "data": {"reason": p.get("reason")}}, now=now)
            append_batch((ev,)); return ActionResult(action, True, out, (ev,))
        if "already closed" in out.lower():
            ev = _norm_row({"event": "issue_already_closed", "repo": repo, "ticket": ticket, "pr": pr, "head": head, "data": {}}, now=now)
            append_batch((ev,)); return ActionResult(action, True, out, (ev,))
        ev = _norm_row({"event": "close_failed", "repo": repo, "ticket": ticket, "pr": pr, "head": head,
                        "data": {"check": "gh_close", "error": out[:200] or f"exit {rc}"}}, now=now)
        append_batch((ev,)); return ActionResult(action, False, out, (ev,))
    if action.kind == "gh_label":
        repo, ticket, label = _valid_repo(p.get("repo")), _valid_pos_int(p.get("ticket")), _valid_label(p.get("label"))
        if not repo or ticket is None or not label:
            if isinstance(pk := p.get("provides_key"), str): failed_keys.add(pk)
            return ActionResult(action, False, "invalid label target")
        argv = ["issue", "edit", str(ticket), "-R", repo, "--add-label", label]
        if (rem := _valid_label(p.get("remove_label"))) is not None: argv.extend(["--remove-label", rem])
        rc, out = gh(argv)
        if rc != 0 and isinstance(pk := p.get("provides_key"), str): failed_keys.add(pk)
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ())) if rc == 0 else ()
        append_batch(evs)
        return ActionResult(action, rc == 0, out, evs)
    if action.kind == "gh_comment":
        repo, body, pr, ticket = _valid_repo(p.get("repo")), str(p.get("body") or ""), _valid_pos_int(p.get("pr")), _valid_pos_int(p.get("ticket"))
        if not repo or not body or (pr is None and ticket is None):
            return ActionResult(action, False, "invalid comment target")
        marker = f"\n<!-- v2-tick:{p['action_id']} -->" if isinstance(p.get("action_id"), str) and p["action_id"] else ""
        argv = ["pr", "comment", str(pr), "-R", repo, "--body", body + marker] if pr is not None else ["issue", "comment", str(ticket), "-R", repo, "--body", body + marker]
        rc, out = gh(argv)
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ())) if rc == 0 else ()
        append_batch(evs)
        return ActionResult(action, rc == 0, out, evs)
    if action.kind == "t3_settle":
        tid = _valid_thread(p.get("thread"))
        if not tid:
            if isinstance(p.get("run_id"), str): failed_keys.add(p["run_id"])
            return ActionResult(action, False, "invalid thread id")
        eff_runners = runners if runners is not None else _resolve_runners(t3=t3)
        smap = session_runners if session_runners is not None else {}
        r_name = str(p.get("runner") or smap.get(tid) or runner_port.DEFAULT_RUNNER)
        adapter = eff_runners.get(r_name)
        if adapter is None:
            if isinstance(p.get("run_id"), str): failed_keys.add(p["run_id"])
            return ActionResult(action, False, f"unknown runner: {r_name}")
        try:
            st = adapter.status(tid)
        except Exception:
            st = None
        if isinstance(st, runner_port.SessionStatus) and st.is_live:
            return ActionResult(action, True, f"skipped: thread is live ({st.status})", skipped=True)
        try:
            res_out = adapter.stop(tid)
        except Exception as exc:
            err_out = exc.output if isinstance(exc, runner_port.RunnerError) and exc.output else str(exc)
            if isinstance(p.get("run_id"), str): failed_keys.add(p["run_id"])
            return ActionResult(action, False, err_out)
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ()))
        append_batch(evs)
        return ActionResult(action, True, res_out if isinstance(res_out, str) else "stopped", evs)
    if action.kind in ("t3_launch", "t3_send"):
        eff_runners = runners if runners is not None else _resolve_runners(t3=t3)
        smap = session_runners if session_runners is not None else {}
        return _exec_runner_launch_or_send(action, now=now, route_state=route_state, in_tick_prov=in_tick_prov, failed_keys=failed_keys, runners=eff_runners, session_runners=smap, append_batch=append_batch)
    if action.kind == "board_sync":
        try:
            wrote = sync_board(str(p["board"]), p["cards"], p["withdrawals"])
        except OSError as exc:
            return ActionResult(action, False, str(exc))
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ()))
        append_batch(evs)
        return ActionResult(action, True, "wrote" if wrote else "unchanged", evs)
    return ActionResult(action, False, f"unknown action kind: {action.kind}")


def _resolve_journal_paths(
    journal_path: str | os.PathLike[str] | Iterable[str | os.PathLike[str]], *, dry_run: bool, now: float, has_custom_append: bool
) -> tuple[tuple[Path, ...], Path, Path]:
    raw = [journal_path] if isinstance(journal_path, (str, os.PathLike)) else list(journal_path)
    jpaths = tuple(Path(os.fspath(p)).expanduser() for p in raw)
    if not jpaths:
        raise ValueError("journal_path must contain at least one path")
    if len(jpaths) == 1:
        jbase = jpaths[0]
        lock_dir = jbase if jbase.is_dir() else jbase.parent
        return jpaths, jbase, lock_dir
    dirs = [p for p in jpaths if p.is_dir()]
    jbase = dirs[-1] if dirs else jpaths[-1].parent
    lock_dir = jbase
    if not dry_run and not has_custom_append:
        target = _journal_target(jbase, now).resolve()
        visible = any(target == p.resolve() or (p.is_dir() and target.parent == p.resolve()) for p in jpaths)
        if not visible:
            raise ValueError(f"live multi-file tick target {target} is not among input journal paths; pass a directory or append_event")
    return jpaths, jbase, lock_dir


def run_tick(
    journal_path: str | os.PathLike[str] | Iterable[str | os.PathLike[str]] = DEFAULT_JOURNAL_DIR,
    *, dry_run: bool = False, now: float | None = None, since: float | None = None, until: float | None = None,
    wants: Sequence[Mapping[str, Any]] = (), models: Mapping[str, Any] | None = None, config: Mapping[str, Any] | None = None,
    decisions_path: str | os.PathLike[str] = DEFAULT_DECISIONS_PATH, owner_board_path: str | os.PathLike[str] | None = None,
    gh: GhFn | None = None, t3: T3Fn | None = None, runner: runner_port.Runner | None = None,
    runners: Mapping[str, runner_port.Runner] | None = None, append_event: AppendFn | None = None, sync_board: BoardSyncFn | None = None,
    extra_state: Mapping[str, Any] | None = None, on_tier: Callable[[str], None] | None = None,
    current_state: Mapping[str, Any] | None = None, fetch_current: bool = False,
    loadavg: Sequence[float] | None = None,
) -> TickResult:
    """Run all Harness v2 modules in axiomatic tier order, perform I/O, and journal every action."""
    t0 = time.monotonic()
    eff_now = _finite(now) if now is not None else time.time()
    if eff_now is None or eff_now < 0:
        raise ValueError(f"now must be a non-negative finite number, got {now!r}")
    if not dry_run and (since is not None or until is not None):
        raise ValueError("live tick forbids --since/--until; use --dry-run for bounded replay")
    jpaths, jbase, lock_dir = _resolve_journal_paths(journal_path, dry_run=dry_run, now=eff_now, has_custom_append=(append_event is not None))

    lock_fd: int | None = None
    if not dry_run:
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(lock_dir / ".v2-tick.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
    try:
        return _run_tick_locked(
            jpaths=jpaths, jbase=jbase, t0=t0, eff_now=eff_now, dry_run=dry_run, since=since, until=until,
            wants=wants, models=models, config=config, decisions_path=decisions_path, owner_board_path=owner_board_path,
            gh=gh, t3=t3, runner=runner, runners=runners, append_event=append_event, sync_board=sync_board, extra_state=extra_state, on_tier=on_tier,
            current_state=current_state, fetch_current=fetch_current, loadavg=loadavg,
        )
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)


_HEAVY_STATE_DIR = Path("~/.local/state/mac-ops").expanduser()
_GATE_FAIL_OUTCOMES = frozenset({"reaped", "timed_out", "failed", "lost", "dropped", "launch_failed", "interrupted", "cut", "stopped"})


def _collect_m4_health(eff_now: float, *, state_dir: Path | None = None) -> dict[str, Any]:
    """Collect local M4 load, CPU admission threshold, and active heavy slot counts."""
    sdir = state_dir if state_dir is not None else _HEAVY_STATE_DIR
    load1 = round(float(os.getloadavg()[0]), 2)
    cpus = int(os.cpu_count() or 1)
    admission_load = float(2 * cpus)
    heavy_cap: int | None = None
    heavy_live = 0
    cap_path = sdir / "capacity.json"
    if cap_path.is_file():
        try:
            cap_data = json.loads(cap_path.read_text(encoding="utf-8"))
            if isinstance(cap_data, Mapping) and isinstance(cap_data.get("heavy_slots"), int):
                heavy_cap = int(cap_data["heavy_slots"])
        except (OSError, ValueError):
            pass
    jobs_dir = sdir / "heavy-jobs"
    if jobs_dir.is_dir():
        try:
            for entry in jobs_dir.iterdir():
                rec_p = entry / "record.json" if entry.is_dir() else None
                if rec_p is not None and rec_p.is_file():
                    try:
                        rec = json.loads(rec_p.read_text(encoding="utf-8"))
                        if isinstance(rec, Mapping) and rec.get("state") == "running":
                            heavy_live += 1
                    except (OSError, ValueError):
                        pass
        except OSError:
            pass
    data: dict[str, Any] = {
        "runner": "m4",
        "load": load1,
        "cpus": cpus,
        "admission_load": admission_load,
        "overloaded": load1 > admission_load,
    }
    if heavy_cap is not None:
        data["heavy_limit"] = heavy_cap
        data["heavy_live"] = heavy_live
        data["heavy_free"] = max(0, heavy_cap - heavy_live)
    return {"v": 1, "ts": eff_now, "event": "runner_health", "actor": "tick", "data": data}


def _gate_retry_state(
    sub: Sequence[journal.Event], repo: str, pr_num: int, head: str, models: Mapping[str, Any]
) -> tuple[tuple[str, ...], int]:
    """Return (refused_identities, failed_attempt_count) for prior failed/reaped gate attempts on head."""
    rev_entries = models.get("review") if isinstance(models.get("review"), Sequence) else ()
    leaf_to_ident: dict[str, str] = {}
    for entry in rev_entries:
        if isinstance(entry, Mapping) and isinstance(entry.get("selection"), Mapping):
            ident = route.identity(entry["selection"])
            mod = str(entry["selection"].get("model") or "")
            leaf = mod.rsplit("/", 1)[-1].lower()
            if leaf and leaf not in leaf_to_ident:
                leaf_to_ident[leaf] = ident
    att_ident: dict[str, str] = {}
    thr_key: dict[str, str] = {}
    failed_keys: list[str] = []
    seen_failed: set[str] = set()
    for idx, ev in enumerate(sub):
        if ev.repo != repo or ev.pr != pr_num or (ev.head is not None and ev.head != head):
            continue
        is_gate_hint = ev.kind == "gate" or (isinstance(ev.attempt, str) and ev.attempt.startswith("gate:"))
        att_k = ev.attempt if isinstance(ev.attempt, str) and ev.attempt else (f"thr:{ev.thread}" if ev.thread else None)
        if ev.event in ("launched", "attempt_started", "activity_started") and is_gate_hint:
            prov = _s_opt((ev.data or {}).get("provider"))
            mod = _s_opt(ev.model) or _s_opt((ev.data or {}).get("model"))
            ident = ""
            if prov and mod:
                ident = route.identity({"instanceId": prov, "model": mod})
            elif mod:
                ident = leaf_to_ident.get(mod.rsplit("/", 1)[-1].lower(), mod)
            if ident and att_k:
                att_ident[att_k] = ident
            if ev.thread and att_k:
                thr_key[ev.thread] = att_k
        is_reap = ev.event == "run_reaped" and (
            is_gate_hint or (ev.thread and ev.thread in thr_key) or (ev.attempt and ev.attempt in att_ident)
        )
        out_s = str((ev.data or {}).get("outcome") or (ev.data or {}).get("status") or "").strip().lower()
        is_fail_end = ev.event in ("activity_ended", "attempt_ended", "job_ended", "launch_failed", "dropped") and (
            is_gate_hint or (ev.thread and ev.thread in thr_key) or (ev.attempt and ev.attempt in att_ident)
        ) and (ev.event in ("launch_failed", "dropped") or out_s in _GATE_FAIL_OUTCOMES)
        if is_reap or is_fail_end:
            key = att_k or (thr_key.get(ev.thread) if ev.thread else None) or f"idx:{idx}"
            if key not in seen_failed:
                seen_failed.add(key)
                failed_keys.append(key)
    fail_counts: Counter[str] = Counter()
    for key in failed_keys:
        ident = att_ident.get(key)
        if ident:
            fail_counts[ident] += 1
    refused = tuple(ident for ident, cnt in sorted(fail_counts.items()) if cnt >= 2)
    return refused, len(failed_keys)


def _run_tick_locked(
    *, jpaths: tuple[Path, ...], jbase: Path, t0: float, eff_now: float, dry_run: bool, since: float | None, until: float | None,
    wants: Sequence[Mapping[str, Any]], models: Mapping[str, Any] | None, config: Mapping[str, Any] | None,
    decisions_path: str | os.PathLike[str], owner_board_path: str | os.PathLike[str] | None,
    gh: GhFn | None, t3: T3Fn | None, runner: runner_port.Runner | None, runners: Mapping[str, runner_port.Runner] | None, append_event: AppendFn | None, sync_board: BoardSyncFn | None,
    extra_state: Mapping[str, Any] | None, on_tier: Callable[[str], None] | None,
    current_state: Mapping[str, Any] | None, fetch_current: bool, loadavg: Sequence[float] | None,
) -> TickResult:
    cfg_raw = _default_config() if config is None else config
    cfg: Mapping[str, Any] = cfg_raw if isinstance(cfg_raw, Mapping) else {}
    mod_raw = _load_json_optional(_ROOT / "coordinator" / "models.json") if models is None else models
    eff_models: Mapping[str, Any] = mod_raw if isinstance(mod_raw, Mapping) else route.DEFAULT_MODELS
    extra, tiers_ran = extra_state or {}, []
    run_cfg_raw = _load_json_optional(_ROOT / "coordinator" / "config" / "runners.json") if (config is None and "runners_config" not in extra) else extra.get("runners_config")
    eff_runners_cfg: Mapping[str, Any] = run_cfg_raw if isinstance(run_cfg_raw, Mapping) else (cfg.get("runners") if isinstance(cfg.get("runners"), Mapping) else _DEFAULT_RUNNERS_CFG)
    repos_cfg = cfg.get("repos") if isinstance(cfg.get("repos"), Mapping) else launch.DEFAULT_REPOS
    gh_fn, eff_runners = (gh if gh is not None else _run_gh), _resolve_runners(runner=runner, runners=runners, t3=t3)

    cur: Mapping[str, Any] | None = None
    cur_err: str | None = None
    if current_state is not None:
        if not isinstance(current_state, Mapping) or current_state.get("error") or not all(isinstance(current_state.get(k), Mapping) for k in ("open_prs", "open_issues", "unsettled_threads")):
            cur_err = str(current_state["error"]) if isinstance(current_state, Mapping) and current_state.get("error") else "invalid current_state"
        else: cur = current_state
    elif fetch_current:
        cur, cur_err = _read_current_state(repos_cfg, gh=gh_fn, runners=eff_runners)
    if cur_err is not None:
        return TickResult(eff_now, round(time.monotonic() - t0, 4), dry_run, (), (), (), (), (), 0, MappingProxyType({}), error=cur_err)

    def mark_tier(name: str) -> None:
        tiers_ran.append(name)
        if on_tier is not None: on_tier(name)

    # Tier 1: journal
    mark_tier("journal")
    stream = journal.read(jpaths[0] if len(jpaths) == 1 else jpaths, since=since, until=until)
    if not dry_run and any(u.get("reason") == "unreadable_file" for u in stream.unknown):
        raise OSError("live tick aborted: unreadable journal file")
    raw_jstate = journal.state(stream, now=eff_now)
    raw_closed_tks = {k for k, tv in raw_jstate.tickets.items() if tv.stage in ("closed", "abandoned")}
    jstate = journal.reconcile(raw_jstate, cur) if cur is not None else raw_jstate
    live_thrs, live_tks, live_prs, open_pr_tks = _live_targets(cur, jstate, repos_cfg) if cur is not None else ({}, set(), set(), set())
    session_runners: dict[str, str] = {ev.thread: str(ev.data["runner"]).strip() for ev in stream if ev.thread and isinstance(ev.data.get("runner"), str) and ev.data["runner"].strip()}
    if cur is not None:
        for tid, info in cur["unsettled_threads"].items():
            if isinstance(info, Mapping) and isinstance(info.get("runner"), str) and info["runner"].strip():
                session_runners[tid] = info["runner"].strip()
    want_runners: dict[str, str] = {}
    for w in wants:
        if isinstance(w, Mapping) and isinstance(w.get("runner"), str) and w["runner"].strip():
            wk = w.get("clientRequestId") or w.get("request") or w.get("attempt")
            if isinstance(wk, str) and wk: want_runners[wk] = w["runner"].strip()
    def _runner_name_for(req: launch.LaunchRequest) -> str:
        if req.attempt in want_runners: return want_runners[req.attempt]
        if runner_port.is_send_request(req):
            return session_runners.get(str(req.thread_id), runner_port.DEFAULT_RUNNER) if req.thread_id else runner_port.DEFAULT_RUNNER
        return runner_port.runner_for_selection(eff_models, req.model_selection, kind=req.kind, task_type=req.task_type)
    def _ui_visual_for_pr(repo: str, pv: journal.PRView) -> bool:
        rcfg = repos_cfg.get(repo) if isinstance(repos_cfg, Mapping) else None
        if not (isinstance(rcfg, Mapping) and rcfg.get("uiVisualGate")) or pv.ticket is None:
            return False
        tv = jstate.tickets.get((repo, pv.ticket))
        return tv is not None and any(isinstance(lbl, str) and lbl.strip().lower() == "type:ui" for lbl in tv.labels)
    slice_for_pr = _build_pr_index(stream)
    emit_health = (not dry_run) and (fetch_current or bool(extra.get("emit_runner_health")))
    emit_props = (not dry_run) and (fetch_current or bool(extra.get("run_props")))
    pending_telemetry: list[dict[str, Any]] = []
    if emit_health:
        m4_health_row = _collect_m4_health(eff_now)
        last_m4_ts = max(
            (ev.ts for ev in stream if ev.event == "runner_health" and (ev.data.get("runner") or ev.actor) == "m4"),
            default=-1.0,
        )
        if last_m4_ts < 0 or (eff_now - last_m4_ts) >= 30.0:
            pending_telemetry.append(m4_health_row)
        place_stream: Any = list(stream) + [m4_health_row]
    else:
        place_stream = stream
    health_map, _ = place.latest_health(place_stream, now=eff_now)
    active_place_waits: dict[tuple[str | None, int | None, int | None, str], float | None] = {}
    for ev in stream:
        if ev.event == "place_wait":
            w_rsn = str((ev.data or {}).get("reason") or "")
            w_dl = _finite((ev.data or {}).get("deadline"))
            active_place_waits[(ev.repo, ev.ticket, ev.pr, w_rsn)] = w_dl
        elif ev.event in ("placed", "launched", "activity_started", "ticket_started", "ticket_closed"):
            for k in [k for k in active_place_waits if k[0] == ev.repo and ((ev.ticket is not None and k[1] == ev.ticket) or (ev.pr is not None and k[2] == ev.pr))]:
                active_place_waits.pop(k, None)

    def _plan_with_placement(
        req: launch.LaunchRequest,
        att_row: Mapping[str, Any] | None,
        req_extra: Mapping[str, Any],
        *,
        out_actions: list[Action],
        label_action: Action | None = None,
    ) -> None:
        if runner_port.is_send_request(req):
            out_actions.append(_plan_runner_action(req, att_row, req_extra, runner_name=_runner_name_for(req)))
            if label_action is not None:
                out_actions.append(label_action)
            return
        pref_runner = _runner_name_for(req)
        runners_map = eff_runners_cfg.get("runners") if isinstance(eff_runners_cfg.get("runners"), Mapping) else eff_runners_cfg
        job_dict: dict[str, Any] = {
            "repo": req.repo,
            "kind": req.kind,
            "workspace": req.workspace,
            "task_type": req.task_type,
        }
        if isinstance(runners_map, Mapping) and pref_runner in runners_map:
            job_dict["preferred_runner"] = pref_runner
        pl = place.place(place_stream, job_dict, eff_runners_cfg, now=eff_now)
        enforce_place = bool(
            any(rsn not in ("missing_capability", "no_health") for rsn in pl.rejected.values())
            or pl.reason == "no_capable_runner"
            or cfg.get("require_runner_health")
            or extra.get("require_runner_health")
        )
        if pl.is_wait and enforce_place:
            w_key = (req.repo, req.ticket, req.pr, pl.reason)
            prev_dl = active_place_waits.get(w_key)
            if w_key in active_place_waits and (prev_dl is None or prev_dl > eff_now):
                return
            wait_row = {
                "event": "place_wait",
                "actor": "place",
                "repo": req.repo,
                "ticket": req.ticket,
                "pr": req.pr,
                "head": req.head,
                "kind": req.kind,
                "attempt": req.attempt,
                "data": {
                    "reason": pl.reason,
                    "owner": "place",
                    "deadline": eff_now + 300.0,
                    "required_capabilities": list(pl.required_capabilities),
                    "rejected": dict(pl.rejected),
                },
            }
            out_actions.append(Action("journal_event", req.attempt, f"place_wait {req.attempt} ({pl.reason})", MappingProxyType({"event": wait_row})))
            return
        eff_runner = pl.runner if (pl.status == "placed" and pl.runner in eff_runners) else pref_runner
        placed_info = {
            "runner": pl.runner or eff_runner,
            "reason": pl.reason if pl.status == "placed" else "no_health_fallback",
            "capabilities": list(pl.required_capabilities),
        }
        out_actions.append(_plan_runner_action(req, att_row, req_extra, runner_name=eff_runner, placed=placed_info))
        if label_action is not None:
            out_actions.append(label_action)

    # Tier 2: claims, route
    mark_tier("claims")
    claims_state = claims.reduce(stream, now=eff_now)
    expired_claims = claims.release_events(claims_state)
    mark_tier("route")
    route_state = route.fold(stream, models=eff_models, now=eff_now)

    # Tier 3: launch
    mark_tier("launch")
    base_launch = {"events": stream, "models": eff_models, "repos": repos_cfg, "now": eff_now, **{k: extra[k] for k in _LAUNCH_EXTRA_KEYS if k in extra}}
    tier3_plan = launch.plan(base_launch, wants)
    actions: list[Action] = []
    for ev in tier3_plan.attempts:
        if ev.get("event") == "attempt_ended" and (cur is None or ev.get("thread") in cur["unsettled_threads"]):
            act_end = {"event": "activity_ended", "attempt": ev.get("attempt"), "kind": ev.get("kind"), "repo": ev.get("repo"), "ticket": ev.get("ticket"), "pr": ev.get("pr"), "head": ev.get("head"), "thread": ev.get("thread"), "data": {"outcome": ((ev.get("data") or {}).get("outcome") or "ended")}}
            actions.append(Action("journal_event", str(ev.get("attempt") or "attempt"), f"reconcile attempt_ended {ev.get('attempt')}", MappingProxyType({"event": ev, "extra_events": (act_end,)})))
    t3_atts = {ev.get("attempt"): ev for ev in tier3_plan.attempts if ev.get("event") == "attempt_started" and ev.get("attempt")}
    for req in tier3_plan.requests:
        _plan_with_placement(req, t3_atts.get(req.attempt), {}, out_actions=actions)

    # Tier 4: gate
    mark_tier("gate")
    gate_decs: dict[tuple[str, int], gate.Decision] = {}
    pr_slices: dict[tuple[str, int], tuple[list[journal.Event], list[int]]] = {}
    pr_unk: list[dict[str, Any]] = []
    for (repo, pr_num), pv in sorted(jstate.open_prs.items()):
        if not pv.head: continue
        sub, orig_idxs = slice_for_pr(repo, pr_num)
        pr_slices[(repo, pr_num)] = (sub, orig_idxs)
        gd = gate.decide(sub, repo, pr_num, pv.head, base=pv.base, ui_visual=_ui_visual_for_pr(repo, pv))
        gate_decs[(repo, pr_num)] = gd
        pr_unk.extend(_remap_unknowns(gd.unknown, orig_idxs, stream))

    # Tier 5: fix, land
    mark_tier("fix")
    fix_decs: dict[tuple[str, int], fix.Decision] = {}
    for (repo, pr_num), pv in sorted(jstate.open_prs.items()):
        if not pv.head: continue
        sub, orig_idxs = pr_slices[(repo, pr_num)]
        fd = fix.decide(sub, {"repo": repo, "pr": pr_num, "head": pv.head, "base": pv.base}, ui_visual=_ui_visual_for_pr(repo, pv))
        fix_decs[(repo, pr_num)] = fd
        pr_unk.extend(_remap_unknowns(fd.unknown, orig_idxs, stream))

    mark_tier("land")
    gen_wants: list[dict[str, Any]] = []
    want_extras: dict[str, dict[str, Any]] = {}
    start_labels: dict[str, Action] = {}
    mo_merged_this_tick = False
    for (repo, pr_num), pv in sorted(jstate.open_prs.items()):
        if not pv.head: continue
        (sub, orig_idxs), gd, fd = pr_slices[(repo, pr_num)], gate_decs[(repo, pr_num)], fix_decs[(repo, pr_num)]
        is_ui = _ui_visual_for_pr(repo, pv)
        ld = land.decide(sub, repo, pr_num, head=pv.head, base=pv.base, ui_visual=is_ui)
        pr_unk.extend(_remap_unknowns(ld.unknown, orig_idxs, stream))
        if ld.action == "wait" and ld.reason == "merge_in_flight" and pv.merge_intent:
            retry_ok = gd.verdict == "PASS" or (gd.verdict == "FAIL" and repo == "shyamsivakumar/mac-ops" and (ld.ticket or pv.ticket) is not None)
            actions.append(Action("gh_reconcile_merge", f"{repo}#{pr_num}", f"reconcile merge_intent {repo}#{pr_num} at {pv.head[:8]}",
                                  MappingProxyType({"repo": repo, "pr": pr_num, "head": pv.head, "ticket": ld.ticket or pv.ticket, "base": pv.base or "main", "retry_eligible": retry_ok})))
            continue
        if ld.action == "merge" and ld.head:
            if repo == "shyamsivakumar/mac-ops" and mo_merged_this_tick:
                continue
            if repo == "shyamsivakumar/mac-ops":
                mo_merged_this_tick = True
            actions.append(Action("gh_merge", f"{repo}#{pr_num}", f"merge {repo}#{pr_num} at {ld.head[:8]} ({ld.reason})",
                                  MappingProxyType({"repo": repo, "pr": pr_num, "head": ld.head, "ticket": ld.ticket or pv.ticket, "base": pv.base or "main", "reason": ld.reason})))
        elif fd.action == "send-fix" and fd.head and fd.brief and (repo, pr_num) not in live_prs:
            rd = route.pick(route_state, {"kind": "fix", "now": eff_now})
            f_info = ids.inspect_attempts(stream, "fix", repo, pr_num, head=fd.head)
            f_retry = f_info["next_attempt"] > 1 and (
                f_info["latest_outcome"] in (ids.RETRYABLE_OUTCOMES | frozenset({"reaped", "interrupted", "stopped", "cut", "dropped", "refused"}))
                or any(e.thread and e.attempt == f_info["latest_id"] for e in stream)
            )
            att_id = ids.format_activity_id("fix", repo, pr_num, head=fd.head, attempt=f_info["next_attempt"]) if f_retry else f"fix:{repo}#{pr_num}:{fd.head}"
            gen_wants.append({"kind": "fix", "taskType": "fix", "repo": repo, "pr": pr_num, "head": fd.head, "base": pv.base or "main",
                              "clientRequestId": att_id, "title": f"Fix {repo}#{pr_num}", "brief": fd.brief, "priority": 2,
                              **({"preferred": rd.entry_id} if not rd.fallback and rd.entry_id else {})})
            want_extras[att_id] = {"fix_reason": fd.reason}
        elif ld.action == "hold" and ld.head and pv.held_reason != ld.reason:
            actions.append(Action("journal_event", f"{repo}#{pr_num}", f"hold {repo}#{pr_num} ({ld.reason})",
                                  MappingProxyType({"event": {"event": "merge_held", "repo": repo, "pr": pr_num, "head": ld.head, "ticket": ld.ticket or pv.ticket, "data": {"reason": ld.reason}}})))
        elif gd.verdict == "none" and not pv.held_reason and (repo, pr_num) not in live_prs:
            refused_idents, gate_fails = _gate_retry_state(sub, repo, pr_num, pv.head, eff_models)
            route_req: dict[str, Any] = {"kind": "gate", "now": eff_now}
            if refused_idents:
                route_req["refused"] = refused_idents
            rd = route.pick(route_state, route_req)
            if gate_fails >= 6 or (rd.fallback and rd.why.get("refused_retry")):
                held_ev = {"event": "merge_held", "repo": repo, "pr": pr_num, "head": pv.head, "ticket": ld.ticket or pv.ticket, "data": {"reason": "gate_retry_cap", "failed_attempts": gate_fails}}
                actions.append(Action("journal_event", f"{repo}#{pr_num}", f"hold {repo}#{pr_num} (gate_retry_cap)", MappingProxyType({"event": held_ev})))
                if not any(e.event == "fix_ticket_opened" and (e.data or {}).get("signature") == "gate_retry_cap" and e.head == pv.head for e in sub):
                    fix_ev = {"event": "fix_ticket_opened", "actor": "tick", "repo": repo, "pr": pr_num, "head": pv.head, "ticket": ld.ticket or pv.ticket,
                              "data": {"property": "L1", "subject": f"{repo}#{pr_num}@{pv.head}", "signature": "gate_retry_cap", "failed_attempts": gate_fails}}
                    actions.append(Action("journal_event", f"{repo}#{pr_num}", f"fix_ticket_opened {repo}#{pr_num} (gate_retry_cap)", MappingProxyType({"event": fix_ev})))
                continue
            g_info = ids.inspect_attempts(stream, "gate", repo, pr_num, head=pv.head)
            g_retry = g_info["next_attempt"] > 1 and (
                g_info["latest_outcome"] in (ids.RETRYABLE_OUTCOMES | frozenset({"reaped", "interrupted", "stopped", "cut", "dropped", "refused"}))
                or any(e.thread and e.attempt == g_info["latest_id"] for e in stream)
            )
            att_id = ids.format_activity_id("gate", repo, pr_num, head=pv.head, attempt=g_info["next_attempt"]) if g_retry else f"gate:{repo}#{pr_num}:{pv.head}"
            ui_note = f" Verify UI screenshots via scripts/ui_evidence.py and end with UI_VISUAL: PASS {pv.head}." if is_ui else ""
            gen_wants.append({"kind": "gate", "taskType": "review", "repo": repo, "pr": pr_num, "head": pv.head, "base": pv.base or "main",
                              "clientRequestId": att_id, "title": f"Gate {repo}#{pr_num}", "brief": f"Gate review {repo}#{pr_num} head {pv.head} against {pv.base or 'main'}.{ui_note}",
                              "priority": 3, **({"preferred": rd.entry_id} if not rd.fallback and rd.entry_id else {})})
            want_extras[att_id] = {"base": pv.base or "main"}
        if fd.action == "give-up" and fd.head and ld.action != "merge":
            if fd.reason == "round_cap" and not pv.round_cap:
                ev = {"event": "round_cap", "repo": repo, "pr": pr_num, "head": fd.head, "ticket": pv.ticket, "data": {"reviews": fd.rounds}}
                actions.append(Action("gh_comment", f"{repo}#{pr_num}", f"comment round_cap on {repo}#{pr_num}",
                                      MappingProxyType({"repo": repo, "pr": pr_num, "action_id": f"round_cap:{repo}#{pr_num}:{fd.head}",
                                                        "body": f"Gate round cap reached on {fd.head[:8]} ({fd.rounds} rounds). Stopping automatic fixes.", "events": (ev,)})))
            elif fd.reason == "fix_idle_exhausted" and not any(e.event == "fix_idle" and e.head == fd.head for e in sub):
                ev = {"event": "fix_idle", "repo": repo, "pr": pr_num, "head": fd.head, "ticket": pv.ticket, "data": {"reason": "fix_idle_exhausted"}}
                actions.append(Action("gh_comment", f"{repo}#{pr_num}", f"comment fix_idle on {repo}#{pr_num}",
                                      MappingProxyType({"repo": repo, "pr": pr_num, "action_id": f"fix_idle:{repo}#{pr_num}:{fd.head}",
                                                        "body": f"Fixer stopped on {fd.head[:8]}: fix_idle_exhausted.", "events": (ev,)})))
            elif fd.reason == "repo_access_blocked" and pv.held_reason != "repo_access_blocked":
                ev = {"event": "merge_held", "repo": repo, "pr": pr_num, "head": fd.head, "ticket": pv.ticket, "data": {"reason": "repo_access_blocked"}}
                actions.append(Action("gh_comment", f"{repo}#{pr_num}", f"comment repo_access_blocked on {repo}#{pr_num}",
                                      MappingProxyType({"repo": repo, "pr": pr_num, "action_id": f"repo_access:{repo}#{pr_num}:{fd.head}",
                                                        "body": f"Fixer blocked on {fd.head[:8]}: repository access error.", "events": (ev,)})))

    for (repo, pr_num), pv in sorted(jstate.merged_prs.items()):
        if pv.partial or pv.ticket is None or ((tv := jstate.tickets.get((repo, pv.ticket))) is not None and tv.stage in ("closed", "abandoned")):
            continue
        if cur is not None:
            tk_key = (repo, pv.ticket)
            if tk_key not in cur["open_issues"] or tk_key in open_pr_tks or tk_key in live_tks or tk_key in raw_closed_tks:
                continue
            if pv.merged_ts is not None and any(e.repo == repo and e.ticket == pv.ticket and e.event in ("ticket_started", "ticket_opened") and e.ts > pv.merged_ts for e in stream):
                continue
        sub, orig_idxs = slice_for_pr(repo, pr_num)
        ld = land.decide(sub, repo, pr_num, head=pv.head, base=pv.base)
        pr_unk.extend(_remap_unknowns(ld.unknown, orig_idxs, stream))
        if ld.action == "close" and ld.ticket is not None:
            actions.append(Action("gh_close", f"{repo}#{ld.ticket}", f"close {repo}#{ld.ticket} via merged PR #{pr_num} ({ld.reason})",
                                  MappingProxyType({"repo": repo, "ticket": ld.ticket, "pr": pr_num, "head": ld.head or pv.head,
                                                    "reason": ld.reason, "comment": f"Closed after PR #{pr_num} merged ({ld.reason})."})))

    # Tier 6: reap
    mark_tier("reap")
    reap_kw: dict[str, Any] = {"events": stream, **{k: extra[k] for k in _REAP_EXTRA_KEYS if k in extra}} if (extra or cur is not None) else {}
    if cur is not None:
        reap_kw["activity"] = {**{tid: {"title": str(t.get("title") or ""), **({"last_activity_ts": t["updatedAt"]} if _finite(t.get("updatedAt")) is not None else {})} for tid, t in cur["unsettled_threads"].items() if isinstance(t, Mapping)}, **(extra.get("activity") if isinstance(extra.get("activity"), Mapping) else {})}
        reap_kw["open_prs"] = set(reap_kw.get("open_prs") or ()) | open_pr_tks
    reap_plan = reap.dead(reap_kw if reap_kw else stream, eff_now)
    reap_evs = {ev["data"].get("run_id"): ev for ev in reap_plan.events if ev.get("event") == "run_reaped"}
    settled_thrs: set[str] = set()
    for dr in reap_plan.runs:
        if cur is not None and (not dr.thread or dr.thread not in cur["unsettled_threads"]): continue
        rev = reap_evs.get(dr.run_id)
        act_end_row = {"event": "activity_ended", "attempt": dr.run_id, "repo": dr.repo, "ticket": dr.ticket, "pr": dr.pr, "thread": dr.thread,
                       "data": {"outcome": "timed_out" if "timeout" in str(dr.reason or "") else "reaped", "reason": dr.reason}} if rev is not None and dr.run_id else None
        has_thr = bool(dr.thread and _valid_thread(dr.thread) and dr.action in ("settle", "release", "park"))
        if has_thr and dr.thread not in settled_thrs:
            settled_thrs.add(str(dr.thread))
            reap_bundle = tuple(x for x in (rev, act_end_row) if x is not None)
            actions.append(Action("t3_settle", str(dr.thread), f"settle dead run {dr.run_id} ({dr.category}:{dr.reason})",
                                  MappingProxyType({"thread": dr.thread, "run_id": dr.run_id, "runner": session_runners.get(str(dr.thread), runner_port.DEFAULT_RUNNER), "events": reap_bundle})))
        elif not has_thr and rev is not None:
            actions.append(Action("journal_event", dr.run_id, f"reap {dr.run_id} ({dr.category}:{dr.reason})",
                                  MappingProxyType({"event": rev, **({"extra_events": (act_end_row,)} if act_end_row is not None else {})})))
        if dr.action == "park" and dr.repo and dr.ticket is not None and _can_park(cur, dr.repo, dr.ticket, start.PARK_LABEL, live_tks, open_pr_tks):
            actions.append(Action("gh_label", f"{dr.repo}#{dr.ticket}", f"label {dr.repo}#{dr.ticket} {start.PARK_LABEL} ({dr.reason})",
                                  MappingProxyType({"repo": dr.repo, "ticket": dr.ticket, "label": start.PARK_LABEL, **({"require_key": dr.run_id} if has_thr else {})})))

    seen_cids: set[str] = set()
    active_cids = {c.claim_id for c in jstate.claims.values()} if cur is not None else None
    for cev in expired_claims:
        cid = str((cev.get("data") or {}).get("claim_id") or "")
        if cid and cid not in seen_cids:
            seen_cids.add(cid)
            actions.append(Action("claim_release", f"claim:{cid}", f"release claim {cid} ({cev['data'].get('reason')})", MappingProxyType({"claim_id": cid, "event": cev})))
    reap_c_evs = {ev["data"].get("claim_id"): ev for ev in reap_plan.events if ev.get("event") == "claim_released"}
    for cl in reap_plan.claims:
        if cl.claim_id not in seen_cids and (active_cids is None or cl.claim_id in active_cids):
            seen_cids.add(cl.claim_id)
            cev = reap_c_evs.get(cl.claim_id) or {"event": "claim_released", "repo": cl.repo, "ticket": cl.ticket, "pr": cl.pr, "thread": cl.thread,
                                                  "data": {"claim_id": cl.claim_id, "owner": cl.owner, "reason": cl.reason}}
            actions.append(Action("claim_release", f"claim:{cl.claim_id}", f"release claim {cl.claim_id} ({cl.reason})", MappingProxyType({"claim_id": cl.claim_id, "event": cev})))

    # Tier 7: start
    mark_tier("start")
    start_kw: dict[str, Any] = {"events": stream, "now": eff_now, "config": cfg, **{k: extra[k] for k in _START_EXTRA_KEYS if k in extra}}
    if cur is not None:
        tk_pulls: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for (r, n), p in cur["open_prs"].items():
            if not isinstance(p, Mapping): continue
            for t in (p.get("tickets") or ()) or ((p.get("ticket"),) if p.get("ticket") is not None else ()):
                if (ti := _valid_pos_int(t)) is not None: tk_pulls.setdefault((r, ti), []).append({"repo": r, "number": n, **dict(p), "ticket": ti})
        start_kw.setdefault("tickets", [{"repo": r, "number": n, **dict(i), **({"pulls": tk_pulls[(r, n)]} if (r, n) in tk_pulls else {})} for (r, n), i in sorted(cur["open_issues"].items()) if isinstance(i, Mapping) and "stage:todo" in (i.get("labels") or ()) and not ({"stage:started", "stage:backlog"} & set(i.get("labels") or ()))])
        start_kw.setdefault("open_prs", [{"repo": r, "number": n, **dict(p)} for (r, n), p in cur["open_prs"].items() if isinstance(p, Mapping)])
        if "ref_states" not in start_kw and (fetch_current or gh is not None):
            if ref_targets := _unresolved_text_blocker_refs(start_kw["tickets"], cur, stream, repos_cfg):
                if ref_states := _read_ref_states(ref_targets, gh=gh_fn):
                    start_kw["ref_states"] = ref_states
        if not ({"load", "load1", "load5"} & set(start_kw)):
            la = loadavg if loadavg is not None else (cur.get("loadavg") if isinstance(cur.get("loadavg"), (list, tuple)) else None)
            if la is None:
                start_kw["load1"], start_kw["load5"], _ = os.getloadavg()
            else:
                l1, l5 = (_finite(la[0]), _finite(la[1])) if len(la) >= 2 else (None, None)
                if l1 is None or l5 is None or l1 < 0 or l5 < 0:
                    raise ValueError(f"loadavg must contain finite non-negative (load1, load5), got {la!r}")
                start_kw["load1"], start_kw["load5"] = l1, l5
        start_kw.setdefault("live_builders", len(live_thrs))
        # Total live T3 threads on this laptop, all projects (design climbs included). T3 crashed 4 times on
        # 2026-12-07 with swap nearly full; `maxLiveThreads` in tickets.json caps new builds against that total.
        if (cap := _valid_pos_int(cfg.get("maxLiveThreads"))) is not None:
            start_kw.setdefault("used_slots", len(live_thrs)); start_kw.setdefault("slot_cap", cap)
    start_res = start.ready(start_kw)
    rel_scopes = {(c.repo, c.ticket): tuple(p for p in c.scope if not p.startswith("/") and ".." not in p.split("/")) for c in start_res.start}
    claim_reqs = [claims.Request(c.repo, c.ticket, rel_scopes[(c.repo, c.ticket)], f"ticket:{c.repo}#{c.ticket}:a{c.attempt}", eff_now, c.ticket_type) for c in start_res.start if rel_scopes[(c.repo, c.ticket)]]
    admitted = {(r.repo, r.ticket) for r in claims.admit(claims_state, claim_reqs, now=eff_now).admitted} if claim_reqs else set()
    for cand in start_res.start:
        cscope = rel_scopes[(cand.repo, cand.ticket)]
        if (cand.repo, cand.ticket) in live_tks or (cand.scope and not cscope) or (cscope and (cand.repo.lower(), cand.ticket) not in admitted):
            continue
        rd, att_id = route.pick(route_state, {"kind": "build", "task_type": cand.ticket_type or "standard", "now": eff_now}), f"ticket:{cand.repo}#{cand.ticket}:a{cand.attempt}"
        want: dict[str, Any] = {"kind": "build", "taskType": cand.ticket_type or "standard", "repo": cand.repo, "ticket": cand.ticket,
                                "attempt_num": cand.attempt, "clientRequestId": att_id, "title": f"{cand.key or f'#{cand.ticket}'} build",
                                "brief": f"Build {cand.repo}#{cand.ticket} (attempt {cand.attempt}).", "priority": 1,
                                **({"preferred": rd.entry_id} if not rd.fallback and rd.entry_id else {}),
                                **({"workspaceStrategy": {"type": "worktree", "baseRef": cand.stack_ref, "startFromOrigin": True}} if cand.stack_ref else {})}
        gen_wants.append(want)
        want_extras[att_id] = {"scope": cscope, "attempt_num": cand.attempt, "lease_seconds": claims.lease_seconds(claims_state, cand.ticket_type)}
        if cur is None or "stage:started" not in ((cur["open_issues"].get((cand.repo, cand.ticket)) or {}).get("labels") or ()):
            start_labels[att_id] = Action("gh_label", f"{cand.repo}#{cand.ticket}", f"label {cand.repo}#{cand.ticket} stage:started",
                                          MappingProxyType({"repo": cand.repo, "ticket": cand.ticket, "label": "stage:started", "remove_label": "stage:todo", "require_key": att_id}))
    for park in start_res.parked:
        if not _can_park(cur, park.repo, park.ticket, park.label, live_tks, open_pr_tks): continue
        pkey = f"park-label:{park.repo}#{park.ticket}"
        park_ev = {"event": "start_refused", "repo": park.repo, "ticket": park.ticket,
                   "data": {"reason": park.reason, "category": "parked", "consecutive": park.consecutive, "parked": True, "label": park.label}}
        actions.append(Action("gh_label", f"{park.repo}#{park.ticket}", f"park {park.repo}#{park.ticket} ({park.label})",
                              MappingProxyType({"repo": park.repo, "ticket": park.ticket, "label": park.label, "provides_key": pkey})))
        actions.append(Action("gh_comment", f"{park.repo}#{park.ticket}", f"comment parked on {park.repo}#{park.ticket}",
                              MappingProxyType({"repo": park.repo, "ticket": park.ticket, "body": park.comment, "action_id": f"park:{park.repo}#{park.ticket}",
                                                "require_key": pkey, "events": (park_ev,)})))
    parked_keys = {(p.repo, p.ticket) for p in start_res.parked}
    for sev in start_res.events:
        if sev.get("event") == "start_refused" and (sev.get("repo"), sev.get("ticket")) not in parked_keys:
            actions.append(Action("journal_event", f"{sev.get('repo')}#{sev.get('ticket')}", f"start_refused {sev.get('repo')}#{sev.get('ticket')} ({(sev.get('data') or {}).get('reason')})", MappingProxyType({"event": sev})))

    gen_unk: tuple[dict[str, Any], ...] = ()
    if gen_wants:
        gen_plan = launch.plan({**base_launch, "events": list(stream) + list(tier3_plan.attempts)}, gen_wants)
        gen_unk = gen_plan.unknown
        gen_atts = {ev.get("attempt"): ev for ev in gen_plan.attempts if ev.get("event") == "attempt_started" and ev.get("attempt")}
        for req in gen_plan.requests:
            _plan_with_placement(req, gen_atts.get(req.attempt), want_extras.get(req.attempt, {}), out_actions=actions, label_action=start_labels.get(req.attempt))

    dec_path, own_path = Path(decisions_path).expanduser(), (Path(owner_board_path).expanduser() if owner_board_path is not None else None)
    board_fn: BoardSyncFn = sync_board if sync_board is not None else (lambda b, cs, ws: _sync_board_file(_board_path_for(b, dec_path, own_path), cs, ws, now=eff_now))
    results: list[ActionResult] = []
    appended: list[dict[str, Any]] = []
    preview_events: list[Mapping[str, Any]] = list(stream)
    in_tick_prov: Counter[str] = Counter()
    failed_keys: set[str] = set()

    def record_batch(rows: Sequence[Mapping[str, Any]]) -> None:
        if not rows:
            return
        dicts = [dict(r) for r in rows]
        if append_event is not None:
            for d in dicts: append_event(d)
        else:
            _append_journal_rows(jbase, dicts)
        appended.extend(dicts)
        preview_events.extend(dicts)

    def run_batch(batch: Sequence[Action]) -> None:
        for act in batch:
            results.append(ActionResult(act, True, "dry-run", (), skipped=True) if dry_run else _execute_action(
                act, now=eff_now, jstate=jstate, route_state=route_state, in_tick_prov=in_tick_prov,
                failed_keys=failed_keys, gh=gh_fn, runners=eff_runners, session_runners=session_runners,
                sync_board=board_fn, append_batch=record_batch,
            ))

    if emit_props:
        recent_24h = [ev for ev in stream if ev.ts >= eff_now - 86400.0]
        props_res = props.check(recent_24h, now=eff_now)
        seen_prop_keys = {
            (ev.event, str((ev.data or {}).get("property") or ""), str((ev.data or {}).get("subject") or ""), str((ev.data or {}).get("signature") or ""))
            for ev in recent_24h
            if ev.event in ("property_violated", "property_healed")
        }
        prop_rows: list[Mapping[str, Any]] = []
        for pev in (*props_res.violations, *props_res.heals):
            d = pev.get("data") or {}
            pkey = (str(pev.get("event") or ""), str(d.get("property") or ""), str(d.get("subject") or ""), str(d.get("signature") or ""))
            if pkey not in seen_prop_keys:
                seen_prop_keys.add(pkey)
                prop_rows.append(_norm_row(pev, now=eff_now))
                if len(prop_rows) >= 10:
                    break
        pending_telemetry.extend(prop_rows)
    if pending_telemetry:
        record_batch([_norm_row(r, now=eff_now) for r in pending_telemetry])

    run_batch(actions)
    if not dry_run:
        seen_drain: set[int] = set()
        for adapter in eff_runners.values():
            if id(adapter) in seen_drain: continue
            seen_drain.add(id(adapter))
            drain = getattr(adapter, "drain_ended", None)
            if not callable(drain): continue
            try: ended_items = list(drain() or ())
            except Exception as exc:
                record_batch((_norm_row(runner_port.job_ended_event(None, "failed", reason=f"drain_ended: {exc}", runner=adapter.name, ts=eff_now, actor="tick"), now=eff_now),))
                continue
            ended_rows: list[dict[str, Any]] = []
            for item in ended_items:
                try:
                    norm_ev = _norm_row(runner_port.normalize_job_ended(item, default_runner=adapter.name, ts=eff_now, actor="tick"), now=eff_now)
                    ended_rows.append(norm_ev)
                    if norm_ev.get("attempt"):
                        ended_rows.append(_norm_row({"event": "activity_ended", "attempt": norm_ev["attempt"], "kind": norm_ev.get("kind"),
                                                     "repo": norm_ev.get("repo"), "ticket": norm_ev.get("ticket"), "pr": norm_ev.get("pr"),
                                                     "head": norm_ev.get("head"), "thread": norm_ev.get("thread"), "model": norm_ev.get("model"),
                                                     "data": {"outcome": (norm_ev.get("data") or {}).get("outcome") or "ended", "runner": (norm_ev.get("data") or {}).get("runner") or adapter.name}}, now=eff_now))
                except Exception as exc: ended_rows.append(_norm_row(runner_port.job_ended_event(None, "failed", reason=f"bad_job_ended: {exc}", runner=adapter.name, ts=eff_now, actor="tick"), now=eff_now))
            record_batch(ended_rows)

    # Tier 8: ask
    mark_tier("ask")
    ask_state = ask.evaluate(preview_events, now=eff_now)
    ask_actions: list[Action] = []
    existing_by_board = {b: (_read_board_items(_board_path_for(b, dec_path, own_path)) if sync_board is None else None) for b in ("decisions", "owner")}
    existing_ids = {it["id"] for items in existing_by_board.values() if items for it in items if isinstance(it.get("id"), str)}
    kept_cards = tuple(c for c in ask_state.cards if (c.repo and c.pr is not None and (c.repo, c.pr) in cur["open_prs"]) or (c.repo and c.pr is None and c.ticket is not None and (c.repo, c.ticket) in cur["open_issues"]) or (c.repo is None and (c.id in jstate.pending_decisions or c.id in existing_ids))) if cur is not None else ask_state.cards
    kept_ids = {c.id for c in kept_cards}
    ask_ev_by_board: dict[str, list[dict[str, Any]]] = {"decisions": [], "owner": []}
    card_board = {c.id: c.board for c in kept_cards}
    for aev in ask_state.events:
        subj = str((aev.get("data") or {}).get("subject") or aev.get("item") or "")
        if cur is not None and aev.get("event") == "decision_raised" and subj not in kept_ids: continue
        bname = (aev.get("data") or {}).get("board") or card_board.get(subj) or "decisions"
        ask_ev_by_board["owner" if bname == "owner" else "decisions"].append(aev)
    synced_boards: set[str] = set()
    for bname in ("decisions", "owner"):
        bcards, existing = tuple(c for c in kept_cards if c.board == bname), existing_by_board[bname]
        needs_sync = bool(bcards or ask_state.withdrawn) if (sync_board is not None or existing is None) else _reconcile_board(existing, bcards, ask_state.withdrawn)[1]
        if needs_sync:
            synced_boards.add(bname)
            ask_actions.append(Action("board_sync", f"board:{bname}", f"sync {bname} board ({len(bcards)} cards, {len(ask_state.withdrawn)} withdrawn)",
                                      MappingProxyType({"board": bname, "cards": bcards, "withdrawals": ask_state.withdrawn, "events": tuple(ask_ev_by_board[bname])})))
    for bname in ("decisions", "owner"):
        if bname not in synced_boards:
            ask_actions.extend(Action("journal_event", str(aev.get("item") or "decision"), f"record {aev.get('event')} {aev.get('item')}", MappingProxyType({"event": aev})) for aev in ask_ev_by_board[bname])
    actions.extend(ask_actions)
    run_batch(ask_actions)

    all_unk = _dedup_unknowns(stream.unknown, jstate.unknown, claims_state.unknown, route_state.unknown,
                              tier3_plan.unknown, gen_unk, pr_unk, reap_plan.unknown, start_res.unknown, ask_state.unknown)
    if not dry_run:
        tick_ms = round((time.monotonic() - t0) * 1000.0, 2)
        unk_kinds = sum(1 for u in all_unk if str(u.get("reason") or "").startswith("unknown_"))
        record_batch((_norm_row({"event": "tick_ended", "actor": "tick", "data": {"ms": tick_ms, "unknown_kinds": unk_kinds, "unknown_count": len(all_unk), "actions": len(actions)}}, now=eff_now),))
    return TickResult(eff_now, round(time.monotonic() - t0, 4), dry_run, tuple(tiers_ran), tuple(actions), tuple(results),
                      tuple(appended), all_unk, stream.unreadable, MappingProxyType(dict(Counter(a.kind for a in actions))))


def _format_summary(res: TickResult) -> str:
    failed = sum(1 for r in res.results if not r.ok)
    lines = [
        f"tick [{'DRY-RUN' if res.dry_run else 'LIVE'}] elapsed={res.elapsed_seconds:.3f}s tiers={' -> '.join(res.tiers)}",
        f"actions={len(res.actions)} failed={failed} appended={len(res.appended)} unknown={len(res.unknown)} unreadable={res.unreadable}",
    ]
    if res.error:
        lines.append(f"error: {res.error}")
    if res.counts:
        lines.append("by_kind: " + ", ".join(f"{k}={v}" for k, v in sorted(res.counts.items())))
    for r in res.results:
        status = "DRY" if r.skipped and res.dry_run else ("SKIP" if r.skipped else ("OK" if r.ok else "FAIL"))
        tail = f" ({r.output})" if not r.ok and r.output else ""
        lines.append(f"  [{status}] [{r.action.kind}] {r.action.target}: {r.action.detail}{tail}")
    if res.unknown:
        lines.append(f"unknown_shapes ({len(res.unknown)}):")
        lines.extend(f"  - {u}" for u in res.unknown[:20])
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run one Harness v2 tick over the event journal.")
    p.add_argument("--dry-run", action="store_true", help="Print planned actions without performing any I/O or writes.")
    p.add_argument("--journal", action="append", default=None, help="Journal file or directory (repeatable).")
    p.add_argument("--decisions", default=str(DEFAULT_DECISIONS_PATH), help="Path to decisions.json board file.")
    p.add_argument("--owner-board", default=None, help="Path to mac-ops-owner.json board file.")
    p.add_argument("--config", default=None, help="Path to tickets config JSON file.")
    p.add_argument("--models", default=None, help="Path to models JSON file.")
    p.add_argument("--since", type=float, default=None, help="Only read events at or after this Unix timestamp (--dry-run only).")
    p.add_argument("--until", type=float, default=None, help="Only read events at or before this Unix timestamp (--dry-run only).")
    p.add_argument("--now", type=float, default=None, help="Override current Unix timestamp.")
    p.add_argument("--offline-replay", action="store_true", help="Skip live current-state reads (--dry-run only).")
    p.add_argument("--workflow", default=None, help="Print durable workflow state for <owner>/<repo>#<ticket> from journal.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Print machine-readable JSON summary.")
    args = p.parse_args(list(argv) if argv is not None else None)
    if args.offline_replay and not args.dry_run:
        print("tick: --offline-replay requires --dry-run", file=sys.stderr); return 1
    cfg_arg = mod_arg = None
    for flag, raw_p in (("--config", args.config), ("--models", args.models)):
        if raw_p is None: continue
        try:
            loaded = json.loads(Path(raw_p).expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"tick: failed reading {flag} {raw_p}: {exc}", file=sys.stderr); return 1
        if not isinstance(loaded, Mapping):
            print(f"tick: {flag} {raw_p} must be a JSON object", file=sys.stderr); return 1
        if flag == "--config": cfg_arg = loaded
        else: mod_arg = loaded
    jpaths = [Path(x).expanduser() for x in (args.journal or [str(DEFAULT_JOURNAL_DIR)])]
    for jp in jpaths:
        if not jp.exists():
            print(f"tick: journal path not found: {jp}", file=sys.stderr); return 1
        if jp.is_dir() and not list(jp.glob("events-*.jsonl")):
            print(f"tick: no events-*.jsonl files found in {jp}", file=sys.stderr); return 1
        if jp.is_file() and not os.access(jp, os.R_OK):
            print(f"tick: journal file not readable: {jp}", file=sys.stderr); return 1
    if args.workflow is not None:
        m_wf = re.fullmatch(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)", args.workflow.strip())
        if not m_wf:
            print(f"tick: invalid --workflow target {args.workflow!r} (expected owner/repo#ticket)", file=sys.stderr); return 1
        wf_stream = journal.read(jpaths[0] if len(jpaths) == 1 else jpaths, since=args.since, until=args.until)
        wf = workflow_state(wf_stream, m_wf.group(1), int(m_wf.group(2)), now=args.now)
        if args.as_json:
            print(json.dumps(wf.to_dict(), sort_keys=True))
        else:
            tail = f" ({wf.reason})" if wf.reason else ""
            print(f"{wf.key}: {wf.state}{tail}")
        return 0
    fetch_cur = (not args.offline_replay) and args.since is None and args.until is None and (args.journal is None or any(jp.is_dir() or jp.resolve() == DEFAULT_JOURNAL_DIR.resolve() for jp in jpaths))
    try:
        res = run_tick(jpaths[0] if len(jpaths) == 1 else jpaths, dry_run=args.dry_run, now=args.now, since=args.since,
                       until=args.until, config=cfg_arg, models=mod_arg, decisions_path=args.decisions,
                       owner_board_path=args.owner_board, fetch_current=fetch_cur)
    except (OSError, ValueError) as exc:
        print(f"tick: {exc}", file=sys.stderr); return 1
    failed = sum(1 for r in res.results if not r.ok)
    if res.error: print(f"tick: {res.error}", file=sys.stderr)
    try:
        if args.as_json:
            print(json.dumps({"ts": res.ts, "elapsed_seconds": res.elapsed_seconds, "dry_run": res.dry_run, "tiers": list(res.tiers),
                              "counts": dict(res.counts), "failed": failed, "appended": len(res.appended),
                              "unknown_count": len(res.unknown), "unknown": list(res.unknown[:50]), "unreadable": res.unreadable,
                              **({"error": res.error} if res.error else {}),
                              "actions": [{"kind": r.action.kind, "target": r.action.target, "detail": r.action.detail,
                                           "ok": r.ok, "skipped": r.skipped, "output": r.output} for r in res.results]}, indent=2))
        elif not res.error:
            print(_format_summary(res))
    except BrokenPipeError:
        return 0 if (not res.error and (res.dry_run or failed == 0)) else 1
    return 0 if (not res.error and (res.dry_run or failed == 0)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
