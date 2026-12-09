"""Pure invariant properties and deterministic self-healing (Harness v2 A++ S5)."""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

from coordinator.v2 import claims, gate, journal, land, reap

FIRST_HEARTBEAT_TIMEOUT_S: float = 120.0
HEARTBEAT_SILENCE_S: float = reap.MODEL_SILENCE_SECONDS  # 600.0s
TOOL_HEARTBEAT_SILENCE_S: float = reap.TOOL_SILENCE_SECONDS  # 3000.0s
START_TO_CLOSE_TIMEOUT_S: float = reap.BACKSTOP_SECONDS  # 8100.0s
WAIT_CYCLE_MAX_AGE_S: float = 300.0

IRREVERSIBLE_CATEGORIES: frozenset[str] = frozenset(
    {
        "secrets",
        "secret",
        "money",
        "spend",
        "deploy",
        "deploys",
        "key_rotation",
        "deletions",
        "delete_data",
        "ascend",
        "ascend_merge",
        "production",
        "merge_hold",
        "round_cap",
        "partial_ticket",
        "close_failed",
        "promote_click",
        "permissions",
        "merge_authority",
        "deny_rules",
        "force_push",
        "approval",
    }
)
_CAT_ALIASES: dict[str, str] = {
    "merge_holds": "merge_hold",
    "deleting_data": "delete_data",
    "deletion": "deletions",
    "permission": "permissions",
    "deny_rule": "deny_rules",
    "key-rotation": "key_rotation",
    "ascend-merge": "ascend_merge",
}
_ATTEMPT_BASE_RE = re.compile(r"^(.+):a(\d+)$")
_TICKET_STR_RE = re.compile(r"^(?:ticket:)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)(?::.*)?$")
_ZERO_WITNESS_WORDS_RE = re.compile(
    r"\b(?:unverified|0\s+matched\s+cases?|0\s+replayed\s+records?|0\s+tests?\s+(?:executed|ran)|"
    r"0\s+witness(?:es)?|zero[- ]witness(?:es)?|empty\s+sample)\b",
    re.I,
)

_RUN_START_EVS = frozenset({"activity_scheduled", "activity_started", "enqueued", "attempt_started", "launched"})
_RUN_ACTIVE_EVS = frozenset({"activity_started", "attempt_started", "launched"})
_RUN_END_EVS = frozenset(
    {
        "activity_ended",
        "attempt_ended",
        "job_ended",
        "thread_ended",
        "thread_archived",
        "dropped",
        "launch_failed",
        "run_reaped",
    }
)
_CLOSED_TICKET_EVS = frozenset({"ticket_closed", "issue_already_closed", "ticket_abandoned"})
_BOARD_RAISE_EVS = frozenset({"alarm_raised", "decision_raised", "decision_shown", "board_cli"})
_BOARD_CLOSE_EVS = frozenset(
    {"decision", "decision_answered", "decision_cleared", "decision_expired", "decision_queue_cleared", "alarm_withdrawn", "approval_wait_ended"}
)


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _nonempty(val: Any) -> str | None:
    return val.strip() if isinstance(val, str) and val.strip() else None


def _pos_int(val: Any) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool) and val > 0:
        return val
    return None


def _norm_cat(raw: Any) -> str | None:
    s = _nonempty(raw)
    if s is None:
        return None
    norm = re.sub(r"[\s-]+", "_", s.lower())
    return _CAT_ALIASES.get(norm, norm)


def _ticket_key(repo: str | None, ticket: int | None) -> str | None:
    if repo and ticket is not None:
        return f"{repo}#{ticket}"
    return None


def _parse_ticket_node(raw: Any, default_repo: str | None = None) -> tuple[str, str, int] | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 and default_repo:
        return (f"{default_repo}#{raw}", default_repo, raw)
    s = _nonempty(raw)
    if s is None:
        return None
    m = _TICKET_STR_RE.match(s)
    if m:
        return (f"{m.group(1)}#{int(m.group(2))}", m.group(1), int(m.group(2)))
    if s.startswith("#") and s[1:].isdigit() and default_repo:
        num = int(s[1:])
        if num > 0:
            return (f"{default_repo}#{num}", default_repo, num)
    return None


def _witness_row(ev: journal.Event) -> dict[str, Any]:
    out: dict[str, Any] = {"ts": ev.ts, "event": ev.event}
    if ev.repo is not None:
        out["repo"] = ev.repo
    if ev.ticket is not None:
        out["ticket"] = ev.ticket
    if ev.pr is not None:
        out["pr"] = ev.pr
    if ev.head is not None:
        out["head"] = ev.head
    if ev.thread is not None:
        out["thread"] = ev.thread
    if ev.attempt is not None:
        out["attempt"] = ev.attempt
    if ev.data:
        out["data"] = dict(ev.data)
    return out


def _make_violation(
    ts: float,
    prop: str,
    subject: str,
    signature: str,
    witness: list[dict[str, Any]],
    *,
    repo: str | None = None,
    ticket: int | None = None,
    pr: int | None = None,
    head: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "property": prop,
        "subject": subject,
        "signature": signature,
        "witness": list(witness),
    }
    if extra:
        data.update(extra)
    return {
        "v": journal.JOURNAL_VERSION,
        "ts": ts,
        "event": "property_violated",
        "actor": "props",
        "repo": repo,
        "ticket": ticket,
        "pr": pr,
        "head": head,
        "data": data,
    }


def _make_heal(
    ts: float,
    prop: str,
    subject: str,
    action: str,
    signature: str,
    *,
    repo: str | None = None,
    ticket: int | None = None,
    pr: int | None = None,
    head: str | None = None,
    thread: str | None = None,
    attempt: Any = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "property": prop,
        "subject": subject,
        "action": action,
        "signature": signature,
    }
    if extra:
        data.update(extra)
    return {
        "v": journal.JOURNAL_VERSION,
        "ts": ts,
        "event": "property_healed",
        "actor": "props",
        "repo": repo,
        "ticket": ticket,
        "pr": pr,
        "head": head,
        "thread": thread,
        "attempt": attempt,
        "data": data,
    }


def _make_fix_ticket(
    ts: float,
    prop: str,
    subject: str,
    signature: str,
    witness: list[dict[str, Any]],
    *,
    repo: str | None = None,
    ticket: int | None = None,
    pr: int | None = None,
    head: str | None = None,
) -> dict[str, Any]:
    eff_repo = repo or "shyamsivakumar/mac-ops"
    eff_ticket = ticket if (isinstance(ticket, int) and ticket > 0) else (pr if (isinstance(pr, int) and pr > 0) else 1)
    return {
        "v": journal.JOURNAL_VERSION,
        "ts": ts,
        "event": "fix_ticket_opened",
        "actor": "props",
        "repo": eff_repo,
        "ticket": eff_ticket,
        "pr": pr,
        "head": head,
        "data": {
            "property": prop,
            "subject": subject,
            "signature": signature,
            "title": f"[{prop}] {signature}: {subject}",
            "scenario": list(witness),
        },
    }


@dataclass(frozen=True)
class PropsResult:
    """Structured property check output with violations, heals, and fix tickets."""

    violations: tuple[dict[str, Any], ...]
    heals: tuple[dict[str, Any], ...]
    fix_tickets: tuple[dict[str, Any], ...]
    now: float
    unknown: tuple[dict[str, Any], ...] = ()

    @property
    def ok(self) -> bool:
        return len(self.violations) == 0

    @property
    def events(self) -> tuple[dict[str, Any], ...]:
        return self.violations + self.heals + self.fix_tickets

    @property
    def counts(self) -> dict[str, int]:
        out = {p: 0 for p in ("L1", "L2", "L3", "S1", "S2", "S3", "S4", "S5", "S6")}
        for v in self.violations:
            prop = str((v.get("data") or {}).get("property") or "")
            if prop in out:
                out[prop] += 1
        return out

    def by_property(self, prop: str) -> tuple[dict[str, Any], ...]:
        return tuple(v for v in self.violations if (v.get("data") or {}).get("property") == prop)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "now": self.now,
            "counts": self.counts,
            "violations": list(self.violations),
            "heals": list(self.heals),
            "fix_tickets": list(self.fix_tickets),
            "unknown_count": len(self.unknown),
        }


def _normalize_stream(stream: Iterable[Any]) -> tuple[list[journal.Event], list[dict[str, Any]], float]:
    unk: list[dict[str, Any]] = list(getattr(stream, "unknown", ()))
    items = list(stream)
    events: list[journal.Event] = []
    if items and all(isinstance(r, (str, bytes)) for r in items):
        parsed = journal.parse(items)
        unk.extend(parsed.unknown)
        events = list(parsed)
    else:
        for idx, raw in enumerate(items):
            if isinstance(raw, (str, bytes)):
                parsed = journal.parse([raw], source=f"item:{idx}")
                unk.extend(parsed.unknown)
                events.extend(parsed)
            else:
                ev, issue = journal._coerce_event(raw, source=None, line=idx)
                if issue is not None or ev is None:
                    if issue is not None:
                        unk.append(issue)
                else:
                    events.append(ev)
    latest_ts = max((ev.ts for ev in events), default=0.0)
    return events, unk, latest_ts


def _logical_activity_key(ev: journal.Event) -> str | None:
    act = _nonempty(ev.data.get("activity")) or _nonempty(ev.data.get("activity_id"))
    if act:
        return act
    if isinstance(ev.attempt, str) and ev.attempt.strip():
        m = _ATTEMPT_BASE_RE.match(ev.attempt.strip())
        if m:
            return m.group(1)
        return ev.attempt.strip()
    if ev.repo and ev.pr is not None and ev.head:
        return f"{ev.kind or 'run'}:{ev.repo}#{ev.pr}:{ev.head[:7]}"
    if ev.repo and ev.ticket is not None:
        return f"{ev.kind or 'build'}:{ev.repo}#{ev.ticket}"
    return None


def _attempt_id(ev: journal.Event, seq: int) -> str | None:
    if isinstance(ev.attempt, str) and ev.attempt.strip():
        return ev.attempt.strip()
    if isinstance(ev.attempt, int) and not isinstance(ev.attempt, bool) and ev.repo and ev.ticket is not None:
        return f"ticket:{ev.repo}#{ev.ticket}:a{ev.attempt}"
    if ev.thread:
        return f"thread:{ev.thread}"
    if ev.item not in (None, ""):
        return f"item:{ev.item}"
    if ev.repo and ev.ticket is not None:
        return f"{ev.kind or 'run'}:{ev.repo}#{ev.ticket}:seq{seq}"
    return None


def _external_req_id(ev: journal.Event) -> str | None:
    for fld in ("clientRequestId", "request_id", "external_id", "request"):
        val = _nonempty(ev.data.get(fld))
        if val is not None:
            return val
    if isinstance(ev.attempt, str) and ev.attempt.strip():
        return ev.attempt.strip()
    return None


def _attempt_identity(ev: journal.Event) -> str | None:
    att_num = ev.data.get("attempt_num")
    if isinstance(att_num, int) and not isinstance(att_num, bool):
        return f"num:{att_num}"
    if isinstance(ev.attempt, str) and ev.attempt.strip():
        return f"att:{ev.attempt.strip()}"
    if isinstance(ev.attempt, int) and not isinstance(ev.attempt, bool):
        return f"num:{ev.attempt}"
    if ev.item not in (None, ""):
        return f"item:{ev.item}"
    return None


def _extract_wait_targets(ev: journal.Event, claim_owners: Mapping[str, str]) -> list[str]:
    d = ev.data
    raw_targets: list[Any] = []
    for fld in ("waiting_on", "blocked_by", "depends_on", "wait_on", "holder", "holders", "claim_holders"):
        val = d.get(fld)
        if val is None:
            continue
        if isinstance(val, (list, tuple)):
            raw_targets.extend(val)
        else:
            raw_targets.append(val)
    out: list[str] = []
    for item in raw_targets:
        if isinstance(item, str) and item in claim_owners:
            out.append(claim_owners[item])
            continue
        parsed = _parse_ticket_node(item, default_repo=ev.repo)
        if parsed is not None:
            out.append(parsed[0])
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def _find_elementary_cycles(edges: Mapping[tuple[str, str], dict[str, Any]]) -> list[list[tuple[str, str]]]:
    adj: dict[str, list[str]] = {}
    nodes: set[str] = set()
    for src, dst in sorted(edges):
        if src == dst:
            continue
        adj.setdefault(src, []).append(dst)
        nodes.add(src)
        nodes.add(dst)

    seen_canon: set[tuple[str, ...]] = set()
    cycles: list[list[tuple[str, str]]] = []
    sorted_nodes = sorted(nodes)

    def _dfs(curr: str, start: str, path: list[str], on_path: set[str]) -> None:
        for nxt in adj.get(curr, ()):
            if nxt < start:
                continue
            if nxt == start and len(path) >= 2:
                canon = tuple(path)
                if canon not in seen_canon:
                    seen_canon.add(canon)
                    cyc_edges = [(path[i], path[(i + 1) % len(path)]) for i in range(len(path))]
                    cycles.append(cyc_edges)
            elif nxt not in on_path and len(path) < 16:
                on_path.add(nxt)
                path.append(nxt)
                _dfs(nxt, start, path, on_path)
                path.pop()
                on_path.remove(nxt)

    for start in sorted_nodes:
        _dfs(start, start, [start], {start})
    return cycles


def _node_to_request(node: str, earliest_ts: float) -> tuple[int, claims.Request | None, tuple[int, int, float, str]]:
    parsed = _parse_ticket_node(node)
    if parsed is not None:
        _, repo, tk = parsed
        req = claims.Request(repo.lower(), tk, (), node, earliest_ts)
        tk_key = claims.tie_key(req)
        return (0, req, (0, tk_key[0], tk_key[1], tk_key[2]))
    return (1, None, (1, 0, earliest_ts, node))


def _is_zero_witness_pass(ev: journal.Event, reply: str | None, pr_proof_zero: bool) -> tuple[bool, str]:
    d = ev.data
    for cnt_key in ("witness_count", "matched_cases", "cases", "tests_ran", "test_count", "replayed_records"):
        if cnt_key in d and d[cnt_key] is not None:
            val = _finite(d[cnt_key])
            if val is not None and val <= 0:
                return True, "zero_witness_count"
    if "witnesses" in d and isinstance(d["witnesses"], (list, tuple)) and len(d["witnesses"]) == 0:
        return True, "empty_witnesses"
    if d.get("unverified") is True or str(d.get("status") or "").upper() == "UNVERIFIED":
        return True, "unverified_pass"
    if pr_proof_zero:
        return True, "zero_witness_proof_run"
    if reply is not None:
        if _ZERO_WITNESS_WORDS_RE.search(reply) or land._has_zero_witness(reply, is_finding=False):
            return True, "zero_witness_reply"
        return False, ""
    has_explicit_witness = any(
        (k in d and ((isinstance(d[k], (list, tuple)) and len(d[k]) > 0) or ((v := _finite(d[k])) is not None and v > 0)))
        for k in ("witnesses", "witness_count", "matched_cases", "cases", "tests_ran", "test_count")
    ) or bool(_nonempty(d.get("witness")))
    if not has_explicit_witness:
        return True, "missing_witness"
    return False, ""


def check(stream: Iterable[Any], *, now: float | None = None) -> PropsResult:
    """Check all 9 A++ properties (L1-L3, S1-S6) over a journal stream."""
    if now is not None:
        now_f = _finite(now)
        if now_f is None or now_f < 0:
            raise ValueError(f"now must be a non-negative finite number, got {now!r}")
    else:
        now_f = None

    events, unk, latest_ts = _normalize_stream(stream)
    eff_now = now_f if now_f is not None else latest_ts
    filtered = [ev for ev in events if ev.ts <= eff_now]

    # Single-pass state accumulation
    tickets: dict[tuple[str, int], dict[str, Any]] = {}
    pr_to_ticket: dict[tuple[str, int], int] = {}

    # Activity tracking (L3, S3, L1)
    activities: dict[str, dict[str, Any]] = {}
    alias_to_act: dict[tuple[str, Any], str] = {}
    logical_live: dict[str, dict[str, journal.Event]] = {}
    s3_recorded: set[tuple[str, str, str]] = set()

    # Wait / cycle tracking (L1, L2)
    wait_edges: dict[tuple[str, str], dict[str, Any]] = {}
    node_req_ts: dict[str, float] = {}
    claim_owners: dict[str, str] = {}
    live_claim_files: dict[str, tuple[str, int, str, tuple[str, ...], float, journal.Event]] = {}

    # S1 tracking (gate/review + merges)
    pr_builder_threads: dict[tuple[str, int], set[str]] = {}
    pr_head_builder_models: dict[tuple[str, int, str], set[str]] = {}
    thread_models: dict[str, str] = {}
    thread_bases: dict[str, tuple[str | None, str | None]] = {}
    pr_head_verdicts: dict[tuple[str, int, str], dict[str, Any]] = {}
    pr_current_head: dict[tuple[str, int], str] = {}
    pr_proof_zero: dict[tuple[str, int, str], bool] = {}

    # S4 request ID reuse tracking
    req_id_records: dict[str, dict[str, Any]] = {}
    s4_recorded: set[str] = set()

    # S6 human board / irreversible decision tracking
    board_raises: dict[str, list[journal.Event]] = {}
    board_resolved: dict[str, bool] = {}

    # Already-opened fix tickets in journal: (prop, signature) -> (repo, ticket)
    open_fix_tickets: dict[tuple[str, str], tuple[str, int]] = {}
    fix_ticket_by_rt: dict[tuple[str, int], set[tuple[str, str]]] = {}

    violations: list[dict[str, Any]] = []
    heals: list[dict[str, Any]] = []
    fix_tickets: list[dict[str, Any]] = []
    emitted_fix_keys: set[tuple[str, str]] = set()

    def add_fix_ticket(
        ts: float,
        prop: str,
        subject: str,
        signature: str,
        witness: list[dict[str, Any]],
        *,
        repo: str | None = None,
        ticket: int | None = None,
        pr: int | None = None,
        head: str | None = None,
    ) -> None:
        key = (prop, signature)
        if key in emitted_fix_keys:
            return
        emitted_fix_keys.add(key)
        fix_tickets.append(
            _make_fix_ticket(ts, prop, subject, signature, witness, repo=repo, ticket=ticket, pr=pr, head=head)
        )

    def ensure_ticket(repo: str, tk: int, ts: float) -> dict[str, Any]:
        return tickets.setdefault(
            (repo, tk),
            {
                "repo": repo,
                "ticket": tk,
                "stage": "todo",
                "opened_ts": ts,
                "last_ts": ts,
                "wait": None,
                "wait_ev": None,
                "events": [],
                "prs": set(),
            },
        )

    def resolve_act_key(ev: journal.Event, seq: int) -> str | None:
        for tag, val in (("a", ev.attempt), ("t", ev.thread), ("i", ev.item)):
            if val not in (None, "") and not isinstance(val, bool) and (tag, val) in alias_to_act:
                return alias_to_act[(tag, val)]
        return _attempt_id(ev, seq)

    for seq, ev in enumerate(filtered):
        name, d = ev.event, ev.data

        if name == "fix_ticket_opened":
            f_prop = _nonempty(d.get("property"))
            f_sig = _nonempty(d.get("signature"))
            if f_prop and f_sig:
                fkey = (f_prop, f_sig)
                if ev.repo and ev.ticket is not None:
                    open_fix_tickets[fkey] = (ev.repo, ev.ticket)
                    fix_ticket_by_rt.setdefault((ev.repo, ev.ticket), set()).add(fkey)
                else:
                    open_fix_tickets[fkey] = ("", 0)
        elif name in _CLOSED_TICKET_EVS and ev.repo and ev.ticket is not None:
            for fkey in fix_ticket_by_rt.pop((ev.repo, ev.ticket), set()):
                open_fix_tickets.pop(fkey, None)

        if ev.repo and ev.pr is not None:
            if ev.ticket is not None:
                pr_to_ticket[(ev.repo, ev.pr)] = ev.ticket
            if ev.head and name in ("pr_opened", "pr_updated", "pr_new_head", "gate_queued", "scope_checked", "merged"):
                pr_current_head[(ev.repo, ev.pr)] = ev.head

        # Ticket lifecycle tracking (L1, L2)
        eff_tk = ev.ticket if ev.ticket is not None else (pr_to_ticket.get((ev.repo, ev.pr)) if ev.repo and ev.pr is not None else None)
        if ev.repo and eff_tk is not None:
            tk_node = f"{ev.repo}#{eff_tk}"
            if name in journal._TICKET_EVENTS or name in (
                "place_wait",
                "ticket_parked",
                "ticket_unparked",
                "approval_wait_started",
                "approval_wait_ended",
                "decision_queued",
                "decision_raised",
                "decision_answered",
                "decision_cleared",
                "decision_expired",
                "activity_scheduled",
                "activity_started",
                "activity_ended",
                "claim",
                "claim_released",
            ):
                trec = ensure_ticket(ev.repo, eff_tk, ev.ts)
                trec["last_ts"] = max(trec["last_ts"], ev.ts)
                trec["events"].append(_witness_row(ev))
                if len(trec["events"]) > 16:
                    trec["events"] = trec["events"][-16:]
                if ev.pr is not None:
                    trec["prs"].add(ev.pr)

                if name == "ticket_opened":
                    trec["stage"] = journal._stage_from_labels(d.get("labels"))
                elif name == "ticket_stage" and _nonempty(d.get("stage")):
                    trec["stage"] = str(d["stage"])
                elif name == "ticket_started":
                    trec["stage"] = "started"
                    trec["wait"] = None
                    for src, dst in list(wait_edges):
                        if src == tk_node:
                            wait_edges.pop((src, dst), None)
                elif name in _CLOSED_TICKET_EVS:
                    trec["stage"] = "abandoned" if name == "ticket_abandoned" else "closed"
                    trec["wait"] = None
                    for src, dst in list(wait_edges):
                        if src == tk_node or dst == tk_node:
                            wait_edges.pop((src, dst), None)
                elif name in ("place_wait", "ticket_parked", "start_deferred", "approval_wait_started", "decision_queued", "decision_raised"):
                    reason = _nonempty(d.get("reason")) or _nonempty(d.get("wait")) or name
                    owner = _nonempty(d.get("owner"))
                    dl = _finite(d.get("deadline"))
                    trec["wait"] = {"reason": reason, "owner": owner, "deadline": dl, "ts": ev.ts, "event": name}
                    trec["wait_ev"] = _witness_row(ev)
                elif name in ("ticket_unparked", "approval_wait_ended", "decision_answered", "decision_cleared", "decision_expired"):
                    trec["wait"] = None
                    for src, dst in list(wait_edges):
                        if src == tk_node:
                            wait_edges.pop((src, dst), None)
                elif name == "start_refused":
                    trec["wait"] = None
                    trec["refused"] = True
                elif name == "merged" and name != "partial_merged":
                    # A merged PR clears blocking wait edges targeting this ticket
                    for src, dst in list(wait_edges):
                        if dst == tk_node:
                            wait_edges.pop((src, dst), None)

        # Wait graph explicit & implicit edges (L2)
        src_node = _ticket_key(ev.repo, ev.ticket)
        if src_node is None and ev.repo and ev.pr is not None and (ev.repo, ev.pr) in pr_to_ticket:
            src_node = f"{ev.repo}#{pr_to_ticket[(ev.repo, ev.pr)]}"

        if name == "claim" and journal._valid_claim_data(ev):
            cid = str(d["claim_id"])
            act = str(d["action"])
            repo_l = (ev.repo or "").lower()
            node_name = f"{ev.repo}#{ev.ticket}"
            node_req_ts.setdefault(node_name, ev.ts)
            if act in ("acquire", "handover"):
                claim_owners[cid] = node_name
                cfiles = claims.scope_paths(d["files"], allow_root=True)
                live_claim_files[cid] = (repo_l, ev.ticket or 0, node_name, cfiles, ev.ts, ev)
                if act == "acquire":
                    for target in _extract_wait_targets(ev, claim_owners):
                        if target != node_name:
                            wait_edges.setdefault((node_name, target), {"ts": ev.ts, "witness": _witness_row(ev), "kind": "explicit"})
            elif act == "stuck":
                for target in _extract_wait_targets(ev, claim_owners):
                    if target != node_name:
                        wait_edges.setdefault((node_name, target), {"ts": ev.ts, "witness": _witness_row(ev), "kind": "explicit"})
            elif act == "release":
                live_claim_files.pop(cid, None)
                for src, dst in list(wait_edges):
                    if dst == node_name:
                        wait_edges.pop((src, dst), None)

        if name == "claim_released":
            cid_rel = _nonempty(d.get("claim_id"))
            rel_node = claim_owners.get(cid_rel) if cid_rel else _ticket_key(ev.repo, ev.ticket)
            if cid_rel:
                live_claim_files.pop(cid_rel, None)
            if rel_node:
                for src, dst in list(wait_edges):
                    if dst == rel_node:
                        wait_edges.pop((src, dst), None)

        if src_node and name in ("place_wait", "start_deferred", "start_refused", "ticket_parked", "approval_wait_started", "observed"):
            node_req_ts.setdefault(src_node, ev.ts)
            explicit_targets = _extract_wait_targets(ev, claim_owners)
            for target in explicit_targets:
                if target != src_node:
                    wait_edges.setdefault((src_node, target), {"ts": ev.ts, "witness": _witness_row(ev), "kind": "explicit"})
            # Implicit file-overlap wait edge from claim_overlap / requested files
            req_files = d.get("files") or d.get("scope")
            if not explicit_targets and ev.repo and isinstance(req_files, list) and all(isinstance(x, str) for x in req_files):
                try:
                    norm_req = claims.scope_paths(req_files, allow_root=True)
                except ValueError:
                    norm_req = ()
                repo_l = ev.repo.lower()
                for _, (c_repo_l, _c_tk, c_node, c_files, _, _) in live_claim_files.items():
                    if c_repo_l == repo_l and c_node != src_node and any(claims.overlap(f1, f2) for f1 in norm_req for f2 in c_files):
                        wait_edges.setdefault((src_node, c_node), {"ts": ev.ts, "witness": _witness_row(ev), "kind": "claim_overlap"})

        if name == "observed" and isinstance(d.get("wait_edges"), list):
            for edge_raw in d["wait_edges"]:
                if isinstance(edge_raw, Mapping):
                    ef = _parse_ticket_node(edge_raw.get("from"), default_repo=ev.repo)
                    et = _parse_ticket_node(edge_raw.get("to"), default_repo=ev.repo)
                    ets = _finite(edge_raw.get("ts")) or ev.ts
                    if ef and et and ef[0] != et[0]:
                        node_req_ts.setdefault(ef[0], ets)
                        node_req_ts.setdefault(et[0], ets)
                        wait_edges.setdefault((ef[0], et[0]), {"ts": ets, "witness": _witness_row(ev), "kind": "observed"})

        if name in ("wait_cycle_broken", "property_healed") and (name == "wait_cycle_broken" or d.get("property") == "L2"):
            y_node = _nonempty(d.get("yield_node")) or _nonempty(d.get("broken_node")) or _nonempty(d.get("from"))
            k_node = _nonempty(d.get("keep_node")) or _nonempty(d.get("to"))
            if y_node and k_node:
                wait_edges.pop((y_node, k_node), None)
                wait_edges.pop((k_node, y_node), None)
            elif y_node:
                for src, dst in list(wait_edges):
                    if src == y_node:
                        wait_edges.pop((src, dst), None)

        # Activity / Run lifecycle (L1, L3, S3, S4)
        if name in _RUN_START_EVS or name in _RUN_END_EVS or name == "activity_heartbeat" or name == "gate_queued":
            act_key = resolve_act_key(ev, seq)
            if act_key is not None:
                for tag, val in (("a", ev.attempt), ("t", ev.thread), ("i", ev.item)):
                    if val not in (None, "") and not isinstance(val, bool):
                        alias_to_act[(tag, val)] = act_key
                rec = activities.setdefault(
                    act_key,
                    {
                        "act_key": act_key,
                        "status": "scheduled",
                        "repo": ev.repo,
                        "ticket": ev.ticket if ev.ticket is not None else (pr_to_ticket.get((ev.repo, ev.pr)) if ev.repo and ev.pr is not None else None),
                        "pr": ev.pr,
                        "head": ev.head,
                        "thread": ev.thread,
                        "attempt": ev.attempt,
                        "kind": ev.kind,
                        "started_ts": None,
                        "last_hb_ts": None,
                        "hb_count": 0,
                        "tool_in_progress": False,
                        "first_hb_timeout_s": None,
                        "hb_timeout_s": None,
                        "max_duration_s": None,
                        "witness": [],
                    },
                )
                for attr in ("repo", "pr", "head", "thread", "attempt", "kind"):
                    val = getattr(ev, attr)
                    if val is not None:
                        rec[attr] = val
                if ev.ticket is not None:
                    rec["ticket"] = ev.ticket
                elif rec["ticket"] is None and rec["repo"] and rec["pr"] is not None:
                    rec["ticket"] = pr_to_ticket.get((rec["repo"], rec["pr"]))
                rec["witness"].append(_witness_row(ev))
                if len(rec["witness"]) > 8:
                    rec["witness"] = rec["witness"][-8:]

                if name == "activity_scheduled" or name == "enqueued" or name == "gate_queued":
                    if rec["status"] not in ("running", "ended"):
                        rec["status"] = "scheduled"
                elif name in _RUN_ACTIVE_EVS:
                    rec["status"] = "running"
                    if rec["started_ts"] is None:
                        rec["started_ts"] = ev.ts
                    if (fh_t := _finite(d.get("first_heartbeat_timeout_s"))) is not None and fh_t > 0:
                        rec["first_hb_timeout_s"] = fh_t
                    if (hb_t := _finite(d.get("heartbeat_timeout_s") or d.get("timeout_s"))) is not None and hb_t > 0:
                        rec["hb_timeout_s"] = hb_t
                    if (mx_t := _finite(d.get("max_duration_s"))) is not None and mx_t > 0:
                        rec["max_duration_s"] = mx_t
                    if "tool_in_progress" in d:
                        rec["tool_in_progress"] = bool(d["tool_in_progress"])
                elif name == "activity_heartbeat":
                    rec["last_hb_ts"] = ev.ts
                    rec["hb_count"] += 1
                    if "tool_in_progress" in d:
                        rec["tool_in_progress"] = bool(d["tool_in_progress"])
                    if (hb_t := _finite(d.get("heartbeat_timeout_s") or d.get("timeout_s"))) is not None and hb_t > 0:
                        rec["hb_timeout_s"] = hb_t
                elif name in _RUN_END_EVS:
                    rec["status"] = "ended"

            # S3: At most one live attempt per logical activity
            lkey = _logical_activity_key(ev)
            aid = _attempt_id(ev, seq)
            if lkey is not None and aid is not None:
                live_map = logical_live.setdefault(lkey, {})
                if name in _RUN_START_EVS or name == "gate_queued":
                    if aid not in live_map and len(live_map) >= 1:
                        other_aid, other_ev = next(iter(live_map.items()))
                        s3_key = (lkey, min(aid, other_aid), max(aid, other_aid))
                        if s3_key not in s3_recorded:
                            s3_recorded.add(s3_key)
                            w_rows = [_witness_row(other_ev), _witness_row(ev)]
                            sig = f"concurrent_attempts:{ev.kind or 'activity'}"
                            violations.append(
                                _make_violation(
                                    ev.ts,
                                    "S3",
                                    lkey,
                                    sig,
                                    w_rows,
                                    repo=ev.repo,
                                    ticket=ev.ticket,
                                    pr=ev.pr,
                                    head=ev.head,
                                    extra={"attempts": sorted([other_aid, aid])},
                                )
                            )
                            add_fix_ticket(
                                ev.ts,
                                "S3",
                                lkey,
                                sig,
                                w_rows,
                                repo=ev.repo,
                                ticket=ev.ticket,
                                pr=ev.pr,
                                head=ev.head,
                            )
                    live_map[aid] = ev
                elif name in _RUN_END_EVS:
                    live_map.pop(aid, None)

        if name == "property_healed" and d.get("property") == "L3":
            subj = _nonempty(d.get("subject"))
            if subj and subj in activities:
                activities[subj]["status"] = "ended"

        # S4: No external request ID is shared by two attempts
        if name in _RUN_START_EVS or name == "resend":
            req_id = _external_req_id(ev)
            if req_id is not None:
                att_ident = _attempt_identity(ev)
                rec_r = req_id_records.get(req_id)
                if rec_r is None:
                    req_id_records[req_id] = {
                        "att_ident": att_ident,
                        "thread": ev.thread,
                        "ended": False,
                        "events": [ev],
                    }
                else:
                    rec_r["events"].append(ev)
                    diff_attempt = att_ident is not None and rec_r["att_ident"] is not None and att_ident != rec_r["att_ident"]
                    diff_thread = ev.thread is not None and rec_r["thread"] is not None and ev.thread != rec_r["thread"]
                    reused_after_end = rec_r["ended"] and name in _RUN_START_EVS
                    if (diff_attempt or diff_thread or reused_after_end) and req_id not in s4_recorded:
                        s4_recorded.add(req_id)
                        w_rows = [_witness_row(e) for e in rec_r["events"][-4:]]
                        sig = "request_id_reuse"
                        violations.append(
                            _make_violation(
                                ev.ts,
                                "S4",
                                req_id,
                                sig,
                                w_rows,
                                repo=ev.repo,
                                ticket=ev.ticket,
                                pr=ev.pr,
                                head=ev.head,
                            )
                        )
                        add_fix_ticket(
                            ev.ts,
                            "S4",
                            req_id,
                            sig,
                            w_rows,
                            repo=ev.repo,
                            ticket=ev.ticket,
                            pr=ev.pr,
                            head=ev.head,
                        )
        elif name in _RUN_END_EVS or name == "worker_timeout":
            req_id = _external_req_id(ev)
            if req_id is not None and req_id in req_id_records:
                req_id_records[req_id]["ended"] = True
                req_id_records[req_id]["events"].append(ev)

        # S1 & S5 tracking
        if name in ("launched", "attempt_started", "activity_started"):
            if ev.thread and _nonempty(ev.model):
                thread_models[ev.thread] = str(ev.model)
            if ev.thread and (d.get("base") or d.get("base_sha")):
                thread_bases[ev.thread] = (_nonempty(d.get("base")), _nonempty(d.get("base_sha")))
            if ev.repo and ev.pr is not None and ev.kind in ("build", "fix", "continue"):
                if ev.thread:
                    pr_builder_threads.setdefault((ev.repo, ev.pr), set()).add(ev.thread)
                if ev.head and _nonempty(ev.model):
                    pr_head_builder_models.setdefault((ev.repo, ev.pr, ev.head), set()).add(str(ev.model))

        if name == "proof_run" and ev.repo and ev.pr is not None and ev.head:
            zero_pr = (
                (_finite(d.get("matched_cases")) == 0.0)
                or (_finite(d.get("witness_count")) == 0.0)
                or (_finite(d.get("cases")) == 0.0)
                or (isinstance(d.get("witnesses"), (list, tuple)) and len(d["witnesses"]) == 0)
                or str(d.get("status") or d.get("verdict") or "").upper() == "UNVERIFIED"
            )
            if zero_pr:
                pr_proof_zero[(ev.repo, ev.pr, ev.head)] = True
            if str(d.get("verdict") or d.get("outcome") or "").upper() == "PASS" and zero_pr:
                subj = f"{ev.repo}#{ev.pr}@{ev.head}"
                w_rows = [_witness_row(ev)]
                violations.append(
                    _make_violation(ev.ts, "S5", subj, "zero_witness_proof_run", w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)
                )
                add_fix_ticket(ev.ts, "S5", subj, "zero_witness_proof_run", w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)

        if name in ("gate", "gate_verdict", "review") and ev.kind != "prereview" and ev.repo and ev.pr is not None and ev.head:
            reply = next((d[f] for f in ("reply", "text", "lines") if isinstance(d.get(f), str)), None)
            decl = d.get("verdict")
            decl_u = str(decl).upper() if isinstance(decl, str) else None
            parsed = gate.parse_reply(reply, ev.head) if reply is not None else None
            out = "SPLIT" if parsed == "CONFLICT" else (parsed if parsed is not None else decl_u)
            if out in ("PASS", "FAIL", "SPLIT"):
                if out == "PASS":
                    is_zw, zw_sig = _is_zero_witness_pass(ev, reply, pr_proof_zero.get((ev.repo, ev.pr, ev.head), False))
                    if is_zw:
                        subj = f"{ev.repo}#{ev.pr}@{ev.head}"
                        w_rows = [_witness_row(ev)]
                        violations.append(
                            _make_violation(ev.ts, "S5", subj, zw_sig, w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)
                        )
                        add_fix_ticket(ev.ts, "S5", subj, zw_sig, w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)

                # Independence check for S1
                ev_bt = set(pr_builder_threads.get((ev.repo, ev.pr), set()))
                if _nonempty(d.get("builder_thread")):
                    ev_bt.add(str(d["builder_thread"]))
                ev_bm = set(pr_head_builder_models.get((ev.repo, ev.pr, ev.head), set()))
                if _nonempty(d.get("builder_model")):
                    ev_bm.add(str(d["builder_model"]))
                if isinstance(d.get("builder_models"), list):
                    ev_bm.update(str(m) for m in d["builder_models"] if _nonempty(m))

                rvs = {
                    gate.vendor_of(m)
                    for m in (d.get("reviewer_model"), ev.model, thread_models.get(ev.thread) if ev.thread else None)
                    if _nonempty(m)
                } - {None}
                bvs = {gate.vendor_of(m) for m in ev_bm} - {None}
                rej_reason: str | None = None
                if ev.thread and ev.thread in ev_bt:
                    rej_reason = "same_thread"
                elif rvs & bvs:
                    rej_reason = "same_vendor"
                elif out == "PASS" and bvs and not rvs:
                    rej_reason = "unknown_reviewer_vendor"

                key_v = (ev.repo, ev.pr, ev.head)
                rec_v = pr_head_verdicts.setdefault(key_v, {"outs": [], "rejected": [], "events": []})
                rec_v["events"].append(ev)
                if rej_reason is not None:
                    rec_v["rejected"].append(rej_reason)
                elif reply is None and out == "PASS":
                    # gate.decide requires reply text for PASS unless witness-verified; keep note
                    rec_v["outs"].append("PASS_NO_REPLY")
                else:
                    rec_v["outs"].append(out)
                # Terminal gate verdict concludes the corresponding gate attempt
                if out in ("PASS", "FAIL", "SPLIT"):
                    g_lkey = _logical_activity_key(ev)
                    g_aid = _attempt_id(ev, seq)
                    if g_lkey and g_aid and g_lkey in logical_live:
                        logical_live[g_lkey].pop(g_aid, None)
                    g_act = resolve_act_key(ev, seq)
                    if g_act and g_act in activities and activities[g_act].get("kind") in (None, "gate", "review"):
                        activities[g_act]["status"] = "ended"

        if name in journal.MERGED_EVENTS and ev.repo and ev.pr is not None:
            m_tk = ev.ticket if ev.ticket is not None else pr_to_ticket.get((ev.repo, ev.pr))
            if not ev.head:
                subj = f"{ev.repo}#{ev.pr}"
                w_rows = [_witness_row(ev)]
                violations.append(_make_violation(ev.ts, "S1", subj, "merged_missing_head", w_rows, repo=ev.repo, ticket=m_tk, pr=ev.pr))
                add_fix_ticket(ev.ts, "S1", subj, "merged_missing_head", w_rows, repo=ev.repo, ticket=m_tk, pr=ev.pr)
            else:
                subj = f"{ev.repo}#{ev.pr}@{ev.head}"
                rec_v = pr_head_verdicts.get((ev.repo, ev.pr, ev.head))
                outs = rec_v["outs"] if rec_v else []
                rejs = rec_v["rejected"] if rec_v else []
                w_rows = ([_witness_row(e) for e in rec_v["events"][-3:]] if rec_v else []) + [_witness_row(ev)]
                s1_sig: str | None = None
                if str(d.get("verdict") or "").upper() == "FAIL" or "FAIL" in outs or "SPLIT" in outs:
                    s1_sig = "merged_with_fail_or_split"
                elif "PASS" not in outs:
                    if rejs:
                        s1_sig = "non_independent_reviewer"
                    elif "PASS_NO_REPLY" in outs:
                        s1_sig = "unverified_gate_reply"
                    elif any(k[0] == ev.repo and k[1] == ev.pr and k[2] != ev.head and "PASS" in v["outs"] for k, v in pr_head_verdicts.items()):
                        s1_sig = "merged_unreviewed_head"
                    else:
                        s1_sig = "merged_without_gate_pass"
                if s1_sig is not None:
                    violations.append(
                        _make_violation(ev.ts, "S1", subj, s1_sig, w_rows, repo=ev.repo, ticket=m_tk, pr=ev.pr, head=ev.head)
                    )
                    add_fix_ticket(ev.ts, "S1", subj, s1_sig, w_rows, repo=ev.repo, ticket=m_tk, pr=ev.pr, head=ev.head)

        # S6: Human board / irreversible decision rows follow irreversible policy & raised once
        if name in _BOARD_RAISE_EVS:
            if name == "board_cli":
                if d.get("verb") != "raise":
                    continue
                cd = d.get("card") if isinstance(d.get("card"), Mapping) else {}
                if str(cd.get("kind") or "").lower() == "info":
                    continue
                subj = _nonempty(d.get("id")) or _nonempty(ev.item) or f"board_cli:{seq}"
                raw_cat = cd.get("category") or ev.kind
                title_val = _nonempty(cd.get("title"))
                reopen = bool(cd.get("reopen"))
            elif name == "alarm_raised":
                subj = _nonempty(d.get("alarm")) or _nonempty(ev.item) or f"alarm:{seq}"
                raw_cat = d.get("category") or ev.kind
                title_val = _nonempty(d.get("title")) or _nonempty(d.get("why")) or subj
                reopen = bool(d.get("reopen"))
            else:
                subj = _nonempty(d.get("subject")) or _nonempty(ev.item) or f"decision:{seq}"
                raw_cat = d.get("category") or ev.kind
                title_val = _nonempty(d.get("title")) or _nonempty(d.get("summary"))
                reopen = bool(d.get("reopen"))

            norm_cat = _norm_cat(raw_cat)
            w_rows = [_witness_row(ev)]
            if norm_cat is None or norm_cat not in IRREVERSIBLE_CATEGORIES:
                sig = "non_irreversible_alarm" if name == "alarm_raised" else "non_irreversible_board_row"
                violations.append(
                    _make_violation(ev.ts, "S6", subj, sig, w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)
                )
                add_fix_ticket(ev.ts, "S6", subj, sig, w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)
            elif name == "decision_raised" and title_val is None:
                sig = "missing_card_summary"
                violations.append(
                    _make_violation(ev.ts, "S6", subj, sig, w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)
                )
                add_fix_ticket(ev.ts, "S6", subj, sig, w_rows, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)

            prev_raises = board_raises.setdefault(subj, [])
            if prev_raises and not (reopen and board_resolved.get(subj, False)):
                dup_w = [_witness_row(prev_raises[-1]), _witness_row(ev)]
                sig = "raised_multiple_times"
                violations.append(
                    _make_violation(ev.ts, "S6", subj, sig, dup_w, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)
                )
                add_fix_ticket(ev.ts, "S6", subj, sig, dup_w, repo=ev.repo, ticket=ev.ticket, pr=ev.pr, head=ev.head)
            prev_raises.append(ev)
            board_resolved[subj] = False
        elif name in _BOARD_CLOSE_EVS:
            subj = _nonempty(d.get("subject")) or _nonempty(d.get("alarm")) or _nonempty(d.get("wait_id")) or _nonempty(ev.item)
            if subj:
                board_resolved[subj] = True

    # Post-pass checks at eff_now: L1, L2, L3, S2

    # L3: Every running activity has a heartbeat inside its timeout
    live_tickets_from_acts: set[tuple[str, int]] = set()
    for act_key in sorted(activities):
        rec = activities[act_key]
        if rec["status"] in ("scheduled", "queued", "placed", "running") and rec["repo"] and rec["ticket"] is not None:
            live_tickets_from_acts.add((rec["repo"], rec["ticket"]))
        if rec["status"] != "running" or rec["started_ts"] is None:
            continue
        started_ts = float(rec["started_ts"])
        if rec["hb_count"] == 0:
            lim = float(rec["first_hb_timeout_s"] or FIRST_HEARTBEAT_TIMEOUT_S)
            silence = eff_now - started_ts
            l3_sig = "missing_first_heartbeat"
        else:
            last_hb = float(rec["last_hb_ts"])
            default_sil = TOOL_HEARTBEAT_SILENCE_S if rec["tool_in_progress"] else HEARTBEAT_SILENCE_S
            lim = float(rec["hb_timeout_s"] or default_sil)
            silence = eff_now - last_hb
            l3_sig = "tool_heartbeat_timeout" if rec["tool_in_progress"] else "heartbeat_timeout"
        max_dur = float(rec["max_duration_s"] or START_TO_CLOSE_TIMEOUT_S)
        age = eff_now - started_ts
        if silence > lim or age > max_dur:
            if silence <= lim and age > max_dur:
                l3_sig = "start_to_close_timeout"
                lim = max_dur
                silence = age
            violations.append(
                _make_violation(
                    eff_now,
                    "L3",
                    act_key,
                    l3_sig,
                    rec["witness"],
                    repo=rec["repo"],
                    ticket=rec["ticket"],
                    pr=rec["pr"],
                    head=rec["head"],
                    extra={"silence_s": round(silence, 3), "timeout_s": lim, "age_s": round(age, 3)},
                )
            )
            heals.append(
                _make_heal(
                    eff_now,
                    "L3",
                    act_key,
                    "reap_activity",
                    l3_sig,
                    repo=rec["repo"],
                    ticket=rec["ticket"],
                    pr=rec["pr"],
                    head=rec["head"],
                    thread=rec["thread"],
                    attempt=rec["attempt"],
                    extra={"silence_s": round(silence, 3), "timeout_s": lim},
                )
            )

    # L1: Every open ticket has a live activity or a named wait with owner and deadline
    for (repo, tk), trec in sorted(tickets.items()):
        if trec["stage"] in ("closed", "abandoned"):
            continue
        if (repo, tk) in live_tickets_from_acts:
            continue
        wait = trec.get("wait")
        l1_sig: str | None = None
        if wait is None:
            l1_sig = "refused_without_wait" if trec.get("refused") else "no_activity_or_wait"
        else:
            has_owner = bool(_nonempty(wait.get("owner")))
            dl = _finite(wait.get("deadline"))
            if not has_owner or dl is None:
                l1_sig = "wait_missing_owner_or_deadline"
            elif dl <= eff_now:
                l1_sig = "wait_deadline_expired"
        if l1_sig is not None:
            subj = f"{repo}#{tk}"
            violations.append(
                _make_violation(
                    eff_now,
                    "L1",
                    subj,
                    l1_sig,
                    trec["events"][-6:],
                    repo=repo,
                    ticket=tk,
                    extra={"age_s": round(max(0.0, eff_now - trec["last_ts"]), 3)},
                )
            )
            heals.append(
                _make_heal(
                    eff_now,
                    "L1",
                    subj,
                    "reschedule",
                    l1_sig,
                    repo=repo,
                    ticket=tk,
                )
            )

    # L2: Wait graph has no cycle older than 5 min (300s)
    for cyc_edges in _find_elementary_cycles(wait_edges):
        formed_ts = max(float(wait_edges[e]["ts"]) for e in cyc_edges)
        age = eff_now - formed_ts
        if age <= WAIT_CYCLE_MAX_AGE_S:
            continue
        cyc_nodes = [e[0] for e in cyc_edges]
        scored = [
            (_node_to_request(n, node_req_ts.get(n, formed_ts)), n)
            for n in cyc_nodes
        ]
        # Winner has smallest claims.tie_key; yielder has largest claims.tie_key
        scored_sorted = sorted(scored, key=lambda item: item[0][2])
        win_info, win_node = scored_sorted[0]
        lose_info, lose_node = scored_sorted[-1]
        subj = "->".join(cyc_nodes + [cyc_nodes[0]])
        witness = [wait_edges[e]["witness"] for e in cyc_edges]
        win_tk = list(claims.tie_key(win_info[1])) if win_info[1] is not None else [win_node]
        lose_tk = list(claims.tie_key(lose_info[1])) if lose_info[1] is not None else [lose_node]
        parsed_lose = _parse_ticket_node(lose_node)
        violations.append(
            _make_violation(
                eff_now,
                "L2",
                subj,
                "wait_cycle",
                witness,
                repo=parsed_lose[1] if parsed_lose else None,
                ticket=parsed_lose[2] if parsed_lose else None,
                extra={"nodes": cyc_nodes, "age_s": round(age, 3)},
            )
        )
        heals.append(
            _make_heal(
                eff_now,
                "L2",
                subj,
                "break_cycle",
                "wait_cycle",
                repo=parsed_lose[1] if parsed_lose else None,
                ticket=parsed_lose[2] if parsed_lose else None,
                extra={
                    "keep_node": win_node,
                    "yield_node": lose_node,
                    "keep_tie_key": win_tk,
                    "yield_tie_key": lose_tk,
                    "age_s": round(age, 3),
                },
            )
        )

    # S2: No two live claims overlap
    cstate = claims.reduce(filtered, now=eff_now)
    # Include both claims.reduce live claims and any live_claim_files overwritten on same ticket
    live_list = list(cstate.live)
    seen_cids = {c.claim_id for c in live_list}
    for cid, (repo_l, tk, _, cfiles, acq_ts, cev) in sorted(live_claim_files.items()):
        if cid in seen_cids:
            continue
        exp = _finite(cev.data.get("expires_at")) or 0.0
        if exp > eff_now:
            live_list.append(
                claims.Claim(
                    claim_id=cid,
                    repo=repo_l,
                    ticket=tk,
                    owner=str(cev.data.get("owner") or ""),
                    files=cfiles,
                    expires_at=exp,
                    acquired_at=acq_ts,
                    thread=cev.data.get("thread") if isinstance(cev.data.get("thread"), str) else None,
                    pr=_pos_int(cev.data.get("pr")),
                )
            )
    live_list.sort(key=lambda c: (c.repo, c.ticket, c.claim_id))
    for idx_a in range(len(live_list)):
        ca = live_list[idx_a]
        for idx_b in range(idx_a + 1, len(live_list)):
            cb = live_list[idx_b]
            if ca.repo != cb.repo:
                continue
            ov_files = [fa for fa in ca.files for fb in cb.files if claims.overlap(fa, fb)]
            if ov_files:
                subj = f"{ca.repo}:{ca.claim_id}<>{cb.claim_id}"
                w_rows = [
                    {"claim_id": ca.claim_id, "repo": ca.repo, "ticket": ca.ticket, "owner": ca.owner, "files": list(ca.files)},
                    {"claim_id": cb.claim_id, "repo": cb.repo, "ticket": cb.ticket, "owner": cb.owner, "files": list(cb.files)},
                ]
                sig = f"overlapping_live_claims:{ca.repo}"
                violations.append(
                    _make_violation(
                        eff_now,
                        "S2",
                        subj,
                        sig,
                        w_rows,
                        repo=ca.repo,
                        ticket=ca.ticket,
                        extra={"overlap_files": sorted(set(ov_files))},
                    )
                )
                add_fix_ticket(eff_now, "S2", subj, sig, w_rows, repo=ca.repo, ticket=ca.ticket)

    dedup_fix_tickets = tuple(
        ft
        for ft in fix_tickets
        if (str((ft.get("data") or {}).get("property") or ""), str((ft.get("data") or {}).get("signature") or ""))
        not in open_fix_tickets
    )
    return PropsResult(
        violations=tuple(violations),
        heals=tuple(heals),
        fix_tickets=dedup_fix_tickets,
        now=eff_now,
        unknown=tuple(unk),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check A++ invariant properties over a v2 journal.")
    parser.add_argument("journal", help="Path to JSONL journal file or directory.")
    parser.add_argument("--now", type=float, default=None, help="Evaluation timestamp (epoch seconds).")
    parser.add_argument("--json", action="store_true", dest="json_out", help="Output JSON report.")
    args = parser.parse_args(argv)

    jpath = Path(args.journal)
    if not jpath.exists():
        print(f"props: journal path not found: {args.journal}", file=sys.stderr)
        return 1
    if args.now is not None and (not math.isfinite(args.now) or args.now < 0):
        print(f"props: invalid --now timestamp: {args.now}", file=sys.stderr)
        return 1

    stream = journal.read(jpath)
    if stream.unreadable and len(stream) == 0:
        print(f"props: unreadable journal: {args.journal}", file=sys.stderr)
        return 1

    res = check(stream, now=args.now)
    if args.json_out:
        print(json.dumps(res.to_dict(), sort_keys=True))
    else:
        print(
            f"props: ok={res.ok} violations={len(res.violations)} heals={len(res.heals)} "
            f"fix_tickets={len(res.fix_tickets)} counts={json.dumps(res.counts, sort_keys=True)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
