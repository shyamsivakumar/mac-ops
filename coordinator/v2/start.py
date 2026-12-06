"""Pure ticket start readiness, refusal deduplication, and liveness parking from journal state (Harness v2 FR10)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import math
import posixpath
import re
from typing import Any, NamedTuple

DEFAULT_LEASE = 720.0
SIDE_EFFECT_WINDOW = 600.0
DEFAULT_PARK_AFTER = 3
MAX_LOOSE_REQUEUES = 3
MAX_ATTEMPTS_WITHOUT_PR = 3
HOLD_LABEL = "stage:hold"
PARK_LABEL = "stage:parked"
DEFAULT_TEMPLATE: tuple[str, ...] = (
    "Goal and why", "Context", "Scope and non-goals", "Design fit",
    "Blocked by", "Acceptance and proof", "Empirical proof", "CI",
    "Must not cause", "Data/secrets and stop conditions", "Failure behavior",
    "Rollback", "Gate", "Finish",
)
DEFAULT_OPEN_ONLY = frozenset({"Failure behavior", "Empirical proof", "Standing instruction"})
VALID_STAGES = frozenset({"backlog", "todo"})
VALID_TYPES = frozenset({"standard", "risky", "design", "large", "ui", "research", "rca", "chore"})
VALID_PRIORITIES = frozenset({"1", "2", "3", "4"})
LEGACY_BUILDERS: dict[str, str] = {"deepseek": "neon", "kimi": "neon", "router": "neon"}
DEFAULT_REPOS: dict[str, dict[str, Any]] = {
    "shyamsivakumar/mac-ops": {"key": "MO", "hotFiles": ("coordinator/bin/coordq", "tests/overnight_selftest_proof.py")},
    "shyamsivakumar/strategy-replay-workbench": {"key": "SRW"},
    "shyamsivakumar/alpha-agent": {"key": "AT"},
    "shyamsivakumar/scrapers": {"key": "SCR"},
    "shyamsivakumar/sams-llm-wiki": {"key": "LMW"},
    "shyamsivakumar/scripture-scroll": {"key": "STS", "maxBuilders": 0},
    "shyamsivakumar/CineJar": {"key": "JAR", "maxBuilders": 0},
    "shyamsivakumar/fantasy-football-toolkit": {"key": "FFBT"},
    "shyamsivakumar/openscan": {"key": "OPN", "maxBuilders": 0},
    "shyamsivakumar/recoup": {"key": "RCP", "maxBuilders": 0},
    "shyamsivakumar/catalouge": {"key": "CTL", "maxBuilders": 0},
    "shyamsivakumar/tunerise": {"key": "TNR", "maxBuilders": 0},
    "digitized/Concerning": {"key": "NING"},
}
_DOC_PREFIXES, _DOC_SUFFIXES = ("evidence/", "docs/"), (".md",)
_RULE_PREFIXES, _RULE_FILES = (".agents/", "coordinator/config/", "runtime/"), frozenset({"agents.md", "claude.md", "skill.md"})
_TEXT_TRIGGERS, _TEXT_KEYWORDS = ("only after", "build only after", "before building"), ("review", "approval", "verdict")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_LABEL_LINE_RE = re.compile(r"^\s*(?:\*\*)?\s*(?P<label>[0-9A-Za-z][^:]*?)\s*(?:\*\*)?\s*:\s*(?:\*\*)?(?P<rest>.*)$")
_TITLE_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)\b")
_FENCED_RE, _DETAILS_RE, _COMMENT_RE = re.compile(r"```.*?```", re.S), re.compile(r"(?is)<details\b.*?</details>"), re.compile(r"<!--.*?-->", re.S)
_REPO_REF_RE, _BARE_REF_RE = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)\b"), re.compile(r"(?<![\w/#])#(\d+)\b")
_RESTART_RE = re.compile(r"(?i)\b(restart|redo|again|reopen|rework|retry|fix|start over|another pass|not done|incomplete)\b")
_CLOSE_PASS_RE, _PARTIAL_YES_RE = re.compile(r"VERDICT: PASS\.\s*Merged via #(\d+)\b"), re.compile(r"(?im)^[ \t]*Partial:[ \t]*yes\b")
_SHA_RE, _BRANCH_RE = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]*$")
_REQ_TICKET_RE = re.compile(r"^ticket:([^/\s#]+/[^/\s#]+)#(\d+):a(\d+)$")
_PARKABLE = frozenset({"type_label", "stage_label", "label", "key", "template", "already_merged", "approval_required", "attempts_cap", "repo_unconfigured"})
_KNOWN_EVENTS = frozenset({
    "after_launch_failed", "alarm_raised", "alarm_withdrawn", "approval_wait_ended", "approval_wait_started",
    "assigned", "attempt_ended", "attempt_started", "auto_release_preflight_failed", "background_wake_resend",
    "backstop_catch", "board_cli", "canary_verdict", "card_stopped", "cell_rule_shadow", "claim",
    "claim_lease_learned", "claim_released", "close_failed", "conflict_sent", "dead_run_reported", "decision",
    "decision_answered", "decision_cleared", "decision_expired", "decision_queued", "decision_raised",
    "decision_shown", "dropped", "enqueued", "fix", "fix_idle", "fix_resent", "fix_sent", "fix_skipped_owned",
    "floor_topup", "gate", "gate_cap_waived", "gate_finding", "gate_queued", "gate_score_dropped",
    "gate_skipped", "gate_verdict", "inbox_would_wake", "incident_poll_failed", "install_verified",
    "issue_already_closed", "job_ended", "job_started", "launch_failed", "launched", "learner_tick",
    "limit_learned", "merge_health_probe", "merge_held", "merge_intent", "merged", "merged_outside_lane",
    "older_heads", "partial_merged", "placement", "pr_closed", "pr_head", "pr_opened", "prereview_findings",
    "prereview_queued", "prereview_skipped", "proof_fetch_failed", "proof_rescoped", "proof_run",
    "provider_blocked", "provider_exhausted", "provider_probe_failed", "provider_rate_limited",
    "provider_unblocked", "recut", "refused", "resend", "review", "reviewer_token_missing", "round_cap",
    "round_cap_extended", "route_observed", "run_early_end", "run_reaped", "scope_checked",
    "scope_to_builder", "slots", "stack_base_unreadable", "stack_prepared", "start_deferred", "start_pass",
    "start_refused", "thread_archived", "thread_ended", "tick", "ticket_closed", "ticket_opened",
    "ticket_parked", "ticket_started", "ticket_unparked", "ticket_updated", "verdict_block_missing",
    "worker_timeout",
})


class StartCandidate(NamedTuple):
    repo: str
    ticket: int
    key: str | None
    attempt: int
    priority: int | None
    ticket_type: str | None
    scope: tuple[str, ...]
    stacked_on: str | None = None
    stack_ref: str | None = None


class Refusal(NamedTuple):
    repo: str
    ticket: int
    reason: str
    category: str
    log: bool
    consecutive: int
    park: bool


class ParkAction(NamedTuple):
    repo: str
    ticket: int
    reason: str
    label: str
    comment: str
    consecutive: int


class Ready(NamedTuple):
    start: tuple[StartCandidate, ...]
    refused: tuple[Refusal, ...]
    parked: tuple[ParkAction, ...]
    events: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]


def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _pos_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _ticket_int(v: Any) -> int | None:
    if isinstance(v, bool): return None
    if isinstance(v, int) and v > 0: return v
    return int(v) if isinstance(v, str) and v.isdigit() and int(v) > 0 else None
def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)): return None
    try: out = float(v)
    except (OverflowError, ValueError): return None
    return out if math.isfinite(out) else None
def _parse_iso(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool): return _num(v)
    if not isinstance(v, str) or not v.strip(): return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try: return datetime.strptime(v.strip(), fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError: continue
    return None
def _canon(text: str) -> str: return " ".join(w for w in re.split(r"[\s/,]+", text.lower()) if w and w != "and")


def _section_markers(lines: list[str], names: Mapping[str, str]) -> list[tuple[int, str, int, str]]:
    markers: list[tuple[int, str, int, str]] = []
    for i, line in enumerate(lines):
        if mh := _HEADING_RE.match(line):
            key = _canon(mh.group(2).strip().strip("*").strip().rstrip(":").strip())
            if key in names: markers.append((i, names[key], len(mh.group(1)), ""))
        elif ml := _LABEL_LINE_RE.match(line):
            key = _canon(ml.group("label"))
            if key in names: markers.append((i, names[key], 0, ml.group("rest")))
    return markers


def template_status(body: str, template: Iterable[str] = DEFAULT_TEMPLATE,
                    open_only: Iterable[str] = DEFAULT_OPEN_ONLY) -> dict[str, str]:
    """Check required ticket template sections using canonical heading and label matching."""
    open_set = set(open_only)
    names: dict[str, str] = {}
    for sec in template: names.setdefault(_canon(sec), sec)
    lines = body.splitlines()
    markers = _section_markers(lines, names)
    status: dict[str, str] = {}
    for sec in template:
        if sec in open_set: continue
        found = next((m for m in markers if m[1] == sec), None)
        if found is None: status[sec] = "missing"; continue
        start_i, _, level, rest = found
        stops = [m[0] for m in markers if m[0] > start_i]
        if level:
            stops += [j for j in range(start_i + 1, len(lines)) if (h := _HEADING_RE.match(lines[j])) and len(h.group(1)) <= level]
        content = _COMMENT_RE.sub("", "\n".join([rest] + lines[start_i + 1:min(stops, default=len(lines))])).strip()
        status[sec] = "ok" if content else "empty"
    return status


def _split_labels(raw_labels: Iterable[Any]) -> tuple[dict[str, list[str]], bool]:
    groups: dict[str, list[str]] = {k: [] for k in ("stage", "hold", "priority", "type", "builder", "reviewer")}
    parked = False
    for item in raw_labels:
        name = item.get("name") if isinstance(item, Mapping) else item
        if not isinstance(name, str) or not name.strip(): continue
        s = name.strip()
        if s.lower() == HOLD_LABEL: groups["hold"].append("hold")
        elif s.lower() == PARK_LABEL: parked = True
        else:
            fam, sep, val = s.partition(":")
            if sep and fam in groups and val: groups[fam].append(val)
    return groups, parked


def _extract_scope(body: str) -> tuple[str, ...]:
    lines = body.splitlines()
    start_i = next((i for i, ln in enumerate(lines) if ln.strip() == "In:" or ln.strip().startswith("In: ")), None)
    if start_i is None: return ()
    in_lines = [lines[start_i].strip()[3:].strip()] if lines[start_i].strip()[3:].strip() else []
    for ln in lines[start_i + 1:]:
        if ln.startswith(("Out:", "Size:", "#")): break
        in_lines.append(ln)
    out: list[str] = []
    for ln in in_lines:
        for tok in re.findall(r"`([^`\s]+)`", ln.split(": ", 1)[0] if ln.startswith("- `") else ln):
            tok = tok.removeprefix("./")
            if tok.startswith("-") or not ("/" in tok or re.search(r"\.\w+$", tok)): continue
            if tok.startswith(("evidence/", "docs/", "evals/harbor/tasks/")) or tok.endswith(".md"): continue
            if "fixtures" in tok.split("/") or "proof" in tok.rsplit("/", 1)[-1]: continue
            if tok not in out: out.append(tok)
    return tuple(out)


def _parse_claim(raw: str) -> tuple[str, frozenset[str]] | None:
    if not isinstance(raw, str) or not raw.strip(): return None
    path_part, sep, fn_part = raw.strip().partition("::")
    is_dir = path_part.endswith("/")
    if path_part.startswith("/") or ".." in path_part.split("/"): return None
    norm = posixpath.normpath(path_part)
    if norm in (".", "..") or norm.startswith("../"): return None
    if is_dir and not norm.endswith("/"): norm += "/"
    return norm, (frozenset(f.strip() for f in fn_part.split(",") if f.strip()) if sep else frozenset())


def _narrowed(entries: Iterable[str]) -> tuple[str, ...]:
    parsed = [(e, _parse_claim(e)) for e in entries]
    narrowed_paths = {p[0] for _, p in parsed if p is not None and p[1]}
    out: list[str] = []
    for raw, p in parsed:
        if p is not None and not p[1] and p[0] in narrowed_paths: continue
        if raw not in out: out.append(raw)
    return tuple(out)


def _overlaps(a: str, b: str) -> bool:
    pa, pb = _parse_claim(a), _parse_claim(b)
    if pa is None or pb is None: return False
    (xa, fa), (xb, fb) = pa, pb
    if xa == xb: return True if (not fa or not fb) else bool(fa & fb)
    return (xa.endswith("/") and xb.startswith(xa)) or (xb.endswith("/") and xa.startswith(xb))


def _delivers(path: str) -> bool:
    low = path.lower()
    return True if (low.startswith(_RULE_PREFIXES) or low.rsplit("/", 1)[-1] in _RULE_FILES) else not (low.startswith(_DOC_PREFIXES) or low.endswith(_DOC_SUFFIXES))


def _blocker_sections(body: str) -> list[str]:
    lines = _FENCED_RE.sub(" ", _DETAILS_RE.sub(" ", body)).splitlines()
    markers = _section_markers(lines, {_canon(s): s for s in (*DEFAULT_TEMPLATE, "Requires")})
    found: list[str] = []
    for want in ("Blocked by", "Requires"):
        m = next((x for x in markers if x[1] == want), None)
        if m is None: continue
        start_i, _, level, rest = m
        next_m = min((x[0] for x in markers if x[0] > start_i), default=len(lines))
        if level:
            stops = [next_m] + [j for j in range(start_i + 1, len(lines)) if (h := _HEADING_RE.match(lines[j])) and len(h.group(1)) <= level]
            found.append(_COMMENT_RE.sub("", "\n".join([rest] + lines[start_i + 1:min(stops)])).strip())
        else:
            content, pending = [rest], []
            for follow in lines[start_i + 1:next_m]:
                t = follow.strip()
                if not t: pending.append(follow); continue
                if not (follow[:1].isspace() or t[0] in "-*+"): break
                content.extend(pending); pending.clear(); content.append(follow)
            found.append("\n".join(content).strip())
    return found


def _approval_reason(body: str, comments: Iterable[Mapping[str, Any]]) -> str | None:
    plain = re.sub(r"(?m)^\s*#{1,6}\s+.*$", " ", _FENCED_RE.sub(" ", body))
    parts = [" ".join(p.split()) for p in re.split(r"(?<=[.!?])\s+|\n\s*\n", plain) if p.strip()]
    hits = [s for s in parts if any(t in s.lower() for t in _TEXT_TRIGGERS) and any(k in s.lower() for k in _TEXT_KEYWORDS)]
    if not hits or any("VERDICT: PASS" in str(c.get("body") or "") for c in comments if isinstance(c, Mapping)): return None
    return f'the body requires an approval before building: "{hits[0]}"'


def _restart_ts(comments: Iterable[Mapping[str, Any]]) -> float | None:
    newest: float | None = None
    for c in comments:
        if not isinstance(c, Mapping): continue
        txt = str(c.get("body") or "").strip()
        if txt.lower().startswith("coordinator") and _RESTART_RE.search(txt):
            ts = _parse_iso(c.get("createdAt") or c.get("created_at") or c.get("ts"))
            if ts is not None and (newest is None or ts > newest): newest = ts
    return newest


def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev = _s(raw.get("event"))
    if ev is None: return None, {}, "missing_event"
    data = raw.get("data")
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    if ev not in _KNOWN_EVENTS: return ev, {}, "unknown_event"
    for f in ("ticket", "pr"):
        val = raw.get(f)
        if val is not None and (isinstance(val, bool) or not isinstance(val, (int, str))): return ev, {}, f"bad_{f}"
    item = raw.get("item")
    if item is not None and (isinstance(item, bool) or not isinstance(item, (int, str))): return ev, {}, "bad_item"
    d: Mapping[str, Any] = data or {}
    if ev == "claim" and d.get("action") not in ("acquire", "handover", "stuck", "release"): return ev, d, "bad_claim_action"
    if ev == "start_refused" and not _s(d.get("reason")): return ev, d, "bad_start_refused"
    if ev == "ticket_parked" and not _s(d.get("reason")): return ev, d, "bad_ticket_parked"
    return ev, d, None


def _extract_inputs(state: Any) -> tuple[Iterable[Any], Mapping[str, Any], list[dict[str, Any]]]:
    unknown: list[dict[str, Any]] = []
    if isinstance(state, Mapping):
        raw_evs = state.get("events") if "events" in state else state.get("rows", ())
        if raw_evs is None: raw_evs = ()
        if isinstance(raw_evs, (str, bytes)) or not isinstance(raw_evs, Iterable):
            unknown.append({"index": -1, "event": None, "reason": "bad_events"}); return (), state, unknown
        return raw_evs, state, unknown
    if hasattr(state, "events") and not isinstance(state, (str, bytes)):
        evs = state.events
        meta = {a: getattr(state, a) for a in ("tickets", "candidates", "open_prs", "merged_prs", "claims", "runs", "now", "pass_no") if hasattr(state, a)}
        if isinstance(evs, Iterable) and not isinstance(evs, (str, bytes)): return evs, meta, unknown
    if isinstance(state, Iterable) and not isinstance(state, (str, bytes)): return state, {}, unknown
    unknown.append({"index": -1, "event": None, "reason": "bad_state"})
    return (), {}, unknown


def _merge_candidate(store: dict[tuple[str, int], dict[str, Any]], raw: Any, idx: int, unknown: list[dict[str, Any]]) -> tuple[str, int] | None:
    if not isinstance(raw, Mapping): unknown.append({"index": idx, "event": "candidate", "reason": "bad_candidate"}); return None
    repo = _s(raw.get("repo")) or (_s(raw["repository"].get("nameWithOwner")) if isinstance(raw.get("repository"), Mapping) else None)
    num = _ticket_int(raw.get("ticket") if "ticket" in raw else raw.get("number"))
    if not repo or num is None: unknown.append({"index": idx, "event": "candidate", "reason": "bad_candidate_target"}); return None
    rec = store.setdefault((repo, num), {"repo": repo, "ticket": num, "state": "OPEN", "labels": [], "loose_requeues": 0, "attempts": 0})
    if isinstance(raw.get("state"), str): rec["state"] = raw["state"].upper()
    for k in ("title", "key", "body"):
        if isinstance(raw.get(k), str): rec[k] = raw[k]
    for k in ("template_ok", "fresh"):
        if isinstance(raw.get(k), bool): rec[k] = raw[k]
    if isinstance(raw.get("labels"), (list, tuple)): rec["labels"], rec["labels_known"] = list(raw["labels"]), True
    for k in ("scope", "files"):
        if isinstance(raw.get(k), (list, tuple)): rec["scope"] = tuple(s for s in raw[k] if isinstance(s, str) and s); break
    for k in ("blockedBy", "blockers"):
        if k in raw: rec[k] = raw[k]
    for k in ("comments", "pulls"):
        if isinstance(raw.get(k), (list, tuple)): rec[k] = list(raw[k])
    if isinstance(raw.get("attempts"), int) and not isinstance(raw["attempts"], bool): rec["attempts"] = max(rec["attempts"], raw["attempts"])
    if isinstance(raw.get("priority"), int) and not isinstance(raw["priority"], bool): rec["priority_override"] = raw["priority"]
    rec["explicit"] = True
    return (repo, num)


def _check_blockers(repo: str, num: int, rec: Mapping[str, Any], rcfg: Mapping[str, Any],
                    closed_tickets: set[tuple[str, int]], closed_prs: set[tuple[str, int]],
                    known_refs: Mapping[tuple[str, int], str], key_map: Mapping[tuple[str, str], int],
                    pulls_by_ticket: Mapping[tuple[str, int], list[dict[str, Any]]]) -> tuple[str | None, str | None, tuple[str, str] | None]:
    open_blockers: list[tuple[str, int]] = []
    if isinstance(raw_bb := rec.get("blockedBy"), Mapping) and isinstance(nodes := raw_bb.get("nodes"), list):
        if isinstance(total := raw_bb.get("totalCount"), int) and total > len(nodes):
            return f"blocker list truncated ({len(nodes)} of {total})", "blocked", None
        for node in nodes:
            if not isinstance(node, Mapping): continue
            b_num = _ticket_int(node.get("number"))
            b_repo = _s((node.get("repository") or {}).get("nameWithOwner")) if isinstance(node.get("repository"), Mapping) else None
            if not b_repo and isinstance(node.get("url"), str):
                m = re.match(r"^https?://[^/]+/([^/\s#]+/[^/\s#]+)/issues/\d+", node["url"])
                b_repo = m.group(1) if m else repo
            if b_num and b_repo and str(node.get("state") or "OPEN").upper() == "OPEN" and (b_repo, b_num) not in closed_tickets:
                open_blockers.append((b_repo, b_num))
    elif isinstance(rec.get("blockers"), (list, tuple)):
        for b in rec["blockers"]:
            if isinstance(b, Mapping):
                bn, br = _ticket_int(b.get("number") or b.get("ticket")), _s(b.get("repo")) or repo
                if bn and str(b.get("state") or "OPEN").upper() == "OPEN" and (br, bn) not in closed_tickets: open_blockers.append((br, bn))
            elif isinstance(b, int) and not isinstance(b, bool) and (repo, b) not in closed_tickets:
                open_blockers.append((repo, b))

    text_reasons: list[str] = []
    text_open: list[tuple[str, int]] = []
    body = rec.get("body") if isinstance(rec.get("body"), str) else ""
    if body:
        joined = "\n".join(t for sec in _blocker_sections(body) if (t := _COMMENT_RE.sub("", sec).strip())
                           and t.splitlines()[0].strip().lower().rstrip(".:") not in ("none", "n/a", "nil", "-"))
        if joined:
            seen_refs: set[tuple[str, int]] = set()
            def _chk(tr: str, tn: int, lbl: str) -> None:
                if (tr, tn) in seen_refs: return
                seen_refs.add((tr, tn))
                if (tr, tn) in closed_tickets or (tr, tn) in closed_prs or known_refs.get((tr, tn)) in ("closed", "merged"): return
                text_reasons.append(f"{lbl} is still open"); text_open.append((tr, tn))
            masked = _REPO_REF_RE.sub(" ", joined)
            for m in _REPO_REF_RE.finditer(joined): _chk(m.group(1), int(m.group(2)), f"{m.group(1)}#{m.group(2)}")
            if rkey := _s(rcfg.get("key")):
                for m in re.finditer(rf"\b{re.escape(rkey)}-(\d+)\b", masked):
                    kn = f"{rkey}-{m.group(1)}"
                    if (res := key_map.get((repo, kn))) is None: text_reasons.append(f"{kn} is still open")
                    else: _chk(repo, res, f"{kn} (#{res})")
            for m in _BARE_REF_RE.finditer(masked): _chk(repo, int(m.group(1)), f"{repo}#{m.group(1)}")
        if approval := _approval_reason(body, rec.get("comments") or ()): return approval, "approval_required", None

    stack: tuple[str, str] | None = None
    all_open = list(dict.fromkeys(open_blockers + text_open))
    if len(all_open) == 1 and all_open[0][0].lower() == repo.lower() and all_open[0][1] != num:
        b_pulls = [p for p in pulls_by_ticket.get(all_open[0], ()) if p.get("state") == "open"]
        if len(b_pulls) == 1:
            bp = b_pulls[0]
            head, branch = _s(bp.get("head")), _s(bp.get("branch"))
            blines = {ln.strip() for ln in _FENCED_RE.sub(" ", _DETAILS_RE.sub(" ", str(bp.get("body") or ""))).splitlines()}
            if (bp.get("draft") is not True and (bp.get("base") or "main") == "main" and head and _SHA_RE.match(head)
                    and branch and _BRANCH_RE.match(branch) and f"Builder check: PASS {head}" in blines and f"Builder check: FAIL {head}" not in blines):
                stack = (f"origin/{branch}", f"{bp['number']}:{head}")
    if open_blockers and not stack:
        return "blocked by open " + ", ".join(f"{r}#{n}" for r, n in open_blockers) + (f"; text blockers: {'; '.join(text_reasons)}" if text_reasons else ""), "blocked", None
    if text_reasons and not stack: return "text blockers: " + "; ".join(text_reasons), "blocked", None
    return None, None, stack


def ready(state: Any) -> Ready:
    """Compute tickets to start now, deduplicated refusals, and once-only park actions from state alone."""
    raw_events, meta, unknown = _extract_inputs(state)
    if unknown and not meta: return Ready((), (), (), (), tuple(unknown))
    now: float | None = None
    if (now_val := meta.get("now")) is not None:
        now = _num(now_val)
        if now is None: unknown.append({"index": -1, "event": None, "reason": "bad_now"}); return Ready((), (), (), (), tuple(unknown))
    park_after, park_label = _pos_int(meta.get("park_after")) or DEFAULT_PARK_AFTER, _s(meta.get("park_label")) or PARK_LABEL
    explicit_pass = _pos_int(meta.get("pass_no"))
    if meta.get("pass_no") is not None and explicit_pass is None:
        unknown.append({"index": -1, "event": None, "reason": "bad_pass_no"}); return Ready((), (), (), (), tuple(unknown))

    cfg_map: Mapping[str, Any] = cfg if isinstance(cfg := (meta.get("config") or meta.get("cfg")), Mapping) else {}
    repos_cfg: dict[str, dict[str, Any]] = {k: dict(v) for k, v in DEFAULT_REPOS.items()}
    if isinstance(cfg_map.get("repos"), Mapping):
        for rname, rval in cfg_map["repos"].items():
            if isinstance(rname, str) and isinstance(rval, Mapping): repos_cfg[rname] = {**repos_cfg.get(rname, {}), **dict(rval)}
    template_secs = tuple(cfg_map.get("template") or DEFAULT_TEMPLATE)
    open_only_secs = frozenset(cfg_map.get("openOnlySections") or DEFAULT_OPEN_ONLY)
    raw_lbl = cfg_map.get("labels")
    lbl_cfg: Mapping[str, Any] = raw_lbl if isinstance(raw_lbl, Mapping) else {}
    valid_types, valid_stages, valid_prios = frozenset(lbl_cfg.get("type", VALID_TYPES)), frozenset(lbl_cfg.get("stage", VALID_STAGES)), frozenset(lbl_cfg.get("priority", VALID_PRIORITIES))
    valid_builders = frozenset(lbl_cfg["builder"]) | frozenset(LEGACY_BUILDERS) if isinstance(lbl_cfg.get("builder"), (list, tuple, set, frozenset)) else None
    valid_reviewers = frozenset(lbl_cfg["reviewer"]) if isinstance(lbl_cfg.get("reviewer"), (list, tuple, set, frozenset)) else None

    tickets: dict[tuple[str, int], dict[str, Any]] = {}
    key_map: dict[tuple[str, str], int] = {}
    closed_tickets, closed_prs = set(), set()
    known_refs: dict[tuple[str, int], str] = {}
    pr_state: dict[tuple[str, int], dict[str, Any]] = {}
    pr_verdict: dict[tuple[str, int], str] = {}
    claims_active: dict[str, dict[str, Any]] = {}
    lease_limits: dict[str, float] = {}
    active_runs: dict[tuple[str, int], dict[str, Any]] = {}
    active_by_att: dict[str, tuple[str, int]] = {}
    active_by_item: dict[Any, tuple[str, int]] = {}
    active_by_thr: dict[str, tuple[str, int]] = {}
    refusal_hist: dict[tuple[str, int], dict[str, Any]] = {}
    tick_count, last_ts, latest_slots = 0, 0.0, {}

    for idx, raw in enumerate(raw_events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unknown.append({"index": idx, "event": ev, "reason": err}); continue
        ts = _num(raw.get("ts"))
        if ts is not None and ts > last_ts: last_ts = ts
        repo, tnum, pnum, att, thr, item = _s(raw.get("repo")), _ticket_int(raw.get("ticket")), _ticket_int(raw.get("pr")), raw.get("attempt"), _s(raw.get("thread")), raw.get("item")

        if ev in ("start_pass", "tick"): tick_count += 1
        elif ev == "slots":
            ls, cs = d.get("live"), d.get("cap")
            if isinstance(ls, int) and not isinstance(ls, bool) and isinstance(cs, int) and not isinstance(cs, bool): latest_slots = {"live": ls, "cap": cs}
        elif ev == "claim_lease_learned" and isinstance(lims := d.get("limits"), Mapping):
            for k, v in lims.items():
                if isinstance(k, str) and (fv := _num(v)) is not None and fv > 0: lease_limits[k] = fv
        elif ev == "claim" and (cid := _s(d.get("claim_id"))):
            if d.get("action") == "release": claims_active.pop(cid, None)
            elif repo and tnum is not None:
                prev = claims_active.get(cid)
                raw_files = d.get("files")
                files = [f for f in raw_files if isinstance(f, str)] if isinstance(raw_files, (list, tuple)) else []
                exp = _num(d.get("expires_at"))
                if exp is None and prev and ts is None: exp = prev.get("expires_at")
                claims_active[cid] = {
                    "claim_id": cid, "repo": repo, "ticket": tnum, "files": _narrowed(files) if files else (prev["files"] if prev else ()),
                    "owner": _s(d.get("owner")) or (prev["owner"] if prev else ""), "thread": thr or _s(d.get("thread")) or (prev["thread"] if prev else None),
                    "ts": ts if ts is not None else (prev["ts"] if prev else 0.0), "lease": _num(d.get("lease")) or (prev["lease"] if prev else DEFAULT_LEASE), "expires_at": exp,
                }
        elif ev == "claim_released":
            if cid := _s(d.get("claim_id")): claims_active.pop(cid, None)
            elif repo and tnum is not None:
                for k in [k for k, c in claims_active.items() if c["repo"] == repo and c["ticket"] == tnum]: claims_active.pop(k, None)
        elif ev == "ticket_opened" and repo and tnum is not None:
            tkey = _s(d.get("key"))
            if tkey: key_map[(repo, tkey)] = tnum
            rec = tickets.setdefault((repo, tnum), {"repo": repo, "ticket": tnum, "state": "OPEN", "labels": [], "loose_requeues": 0, "attempts": 0})
            raw_ol = d.get("labels")
            rec.update({"state": "OPEN", "labels": [x for x in raw_ol if isinstance(x, str)] if isinstance(raw_ol, (list, tuple)) else [], "labels_known": True,
                        "key": tkey or rec.get("key"), "template_ok": d["template_ok"] if isinstance(d.get("template_ok"), bool) else True})
            if isinstance(d.get("scope"), list): rec["scope"] = tuple(x for x in d["scope"] if isinstance(x, str))
            closed_tickets.discard((repo, tnum)); known_refs[(repo, tnum)] = "open"; refusal_hist.pop((repo, tnum), None)
        elif ev == "ticket_updated" and repo and tnum is not None:
            rec = tickets.setdefault((repo, tnum), {"repo": repo, "ticket": tnum, "state": "OPEN", "labels": [], "loose_requeues": 0, "attempts": 0})
            if isinstance(d.get("labels"), list): rec["labels"], rec["labels_known"] = [x for x in d["labels"] if isinstance(x, str)], True
            if isinstance(d.get("body"), str): rec["body"] = d["body"]
            if isinstance(d.get("state"), str):
                rec["state"] = d["state"].upper()
                if rec["state"] == "OPEN": closed_tickets.discard((repo, tnum))
            refusal_hist.pop((repo, tnum), None)
        elif ev == "ticket_unparked" and repo and tnum is not None: refusal_hist.pop((repo, tnum), None)
        elif ev == "ticket_closed" and repo and tnum is not None:
            closed_tickets.add((repo, tnum)); known_refs[(repo, tnum)] = "closed"
            if (repo, tnum) in tickets: tickets[(repo, tnum)]["state"] = "CLOSED"
            active_runs.pop((repo, tnum), None); refusal_hist.pop((repo, tnum), None)
            for k in [k for k, c in claims_active.items() if c["repo"] == repo and c["ticket"] == tnum]: claims_active.pop(k, None)
        elif ev == "ticket_started" and repo and tnum is not None:
            rec = tickets.setdefault((repo, tnum), {"repo": repo, "ticket": tnum, "state": "OPEN", "labels": [], "loose_requeues": 0, "attempts": 0})
            rec["attempts"] = max(rec["attempts"] + 1, _pos_int(att) or 1)
            if isinstance(d.get("scope"), list): rec["scope"] = tuple(x for x in d["scope"] if isinstance(x, str))
            if _s(d.get("taskType")) and not rec.get("labels_known"): rec["labels"], rec["labels_known"] = ["stage:todo", f"type:{d['taskType']}"], True
            att_str = f"ticket:{repo}#{tnum}:a{rec['attempts']}"
            active_runs[(repo, tnum)] = {"ts": ts or 0.0, "attempt": att_str}; active_by_att[att_str] = (repo, tnum); refusal_hist.pop((repo, tnum), None)
        elif ev in ("enqueued", "attempt_started", "launched"):
            tk = (repo, tnum) if (repo and tnum is not None) else ((m.group(1), int(m.group(2))) if isinstance(att, str) and (m := _REQ_TICKET_RE.match(att)) else None)
            if tk is not None and raw.get("kind") not in ("gate", "review", "fix", "prereview") and (ev != "enqueued" or raw.get("kind") in (None, "build")):
                active_runs[tk] = {"ts": ts or active_runs.get(tk, {}).get("ts", 0.0), "attempt": att if isinstance(att, str) else None}
                if isinstance(att, str): active_by_att[att] = tk
                if item is not None: active_by_item[item] = tk
                if thr: active_by_thr[thr] = tk
        elif ev in ("attempt_ended", "job_ended", "thread_ended", "dropped", "launch_failed", "run_reaped"):
            target = (active_by_att.pop(att) if isinstance(att, str) and att in active_by_att else
                      active_by_item.pop(item) if item is not None and item in active_by_item else
                      active_by_thr.pop(thr) if thr and thr in active_by_thr else
                      (repo, tnum) if (repo and tnum is not None and (repo, tnum) in active_runs and
                                       (not isinstance(att, int) or active_runs[(repo, tnum)].get("attempt") is None or str(active_runs[(repo, tnum)].get("attempt")).endswith(f":a{att}"))) else None)
            if target is not None: active_runs.pop(target, None)
            if ev == "thread_ended" and thr:
                for k in [k for k, c in claims_active.items() if c.get("thread") == thr]: claims_active.pop(k, None)
        elif ev == "gate_verdict" and repo and pnum is not None and (v := _s(d.get("verdict"))): pr_verdict[(repo, pnum)] = v
        elif ev in ("pr_opened", "pr_head") and repo and pnum is not None:
            pr_rec = pr_state.setdefault((repo, pnum), {"repo": repo, "number": pnum, "state": "open", "merged": False, "partial": False})
            pr_rec["state"] = "open"
            if tnum is not None: pr_rec["ticket"] = tnum
            if _s(raw.get("head")): pr_rec["head"] = raw["head"]
            if isinstance(d.get("body"), str):
                pr_rec["body"] = d["body"]
                if _PARTIAL_YES_RE.search(d["body"]): pr_rec["partial"] = True
            for k in ("branch", "base"):
                if _s(d.get(k)): pr_rec[k] = d[k]
            if isinstance(d.get("draft"), bool): pr_rec["draft"] = d["draft"]
            known_refs[(repo, pnum)] = "open"
        elif ev == "pr_closed" and repo and pnum is not None:
            pr_state.setdefault((repo, pnum), {"repo": repo, "number": pnum, "state": "closed", "merged": False, "partial": False})["state"] = "closed"
            closed_prs.add((repo, pnum)); known_refs[(repo, pnum)] = "closed"
        elif ev in ("merged", "merged_outside_lane") and repo and pnum is not None:
            pr_rec = pr_state.setdefault((repo, pnum), {"repo": repo, "number": pnum, "state": "merged", "merged": True, "partial": False})
            pr_rec.update({"state": "merged", "merged": True, "mergedAt": _parse_iso(d.get("merged_at")) or ts})
            if tnum is not None: pr_rec["ticket"] = tnum
            if isinstance(d.get("files"), list): pr_rec["files"] = [x for x in d["files"] if isinstance(x, str)]
            if (_s(d.get("verdict")) or pr_verdict.get((repo, pnum))) == "FAIL" and repo == "shyamsivakumar/mac-ops" and tnum is not None:
                pr_rec["loose_fail"] = True
                rec = tickets.setdefault((repo, tnum), {"repo": repo, "ticket": tnum, "state": "OPEN", "labels": ["stage:todo"], "labels_known": True, "loose_requeues": 0, "attempts": 0})
                rec["loose_requeues"] = rec.get("loose_requeues", 0) + 1
                if not any((l.get("name") if isinstance(l, Mapping) else l) == "stage:todo" for l in rec.get("labels") or ()):
                    rec["labels"] = [l for l in (rec.get("labels") or ()) if not str(l).startswith("stage:")] + ["stage:todo"]
                active_runs.pop((repo, tnum), None)
            closed_prs.add((repo, pnum)); known_refs[(repo, pnum)] = "merged"
            if tnum is not None:
                for k in [k for k, c in claims_active.items() if c["repo"] == repo and c["ticket"] == tnum]: claims_active.pop(k, None)
        elif ev == "partial_merged" and repo and pnum is not None:
            pr_rec = pr_state.setdefault((repo, pnum), {"repo": repo, "number": pnum, "state": "merged", "merged": True, "partial": True})
            pr_rec.update({"partial": True, "merged": True, "state": "merged"})
            if tnum is not None: pr_rec["ticket"] = tnum; active_runs.pop((repo, tnum), None)
        elif ev == "start_refused" and repo and tnum is not None:
            reason = str(d["reason"])
            hist = refusal_hist.get((repo, tnum))
            if hist and hist.get("reason") == reason: hist["count"] = hist.get("count", 1) + 1
            else: hist = {"reason": reason, "count": 1, "first_pass": _pos_int(d.get("first_pass")), "first_tick": tick_count, "parked": False}; refusal_hist[(repo, tnum)] = hist
            if d.get("parked") is True: hist["parked"], hist["parked_reason"] = True, reason
        elif ev == "ticket_parked" and repo and tnum is not None:
            reason = str(d["reason"])
            hist = refusal_hist.setdefault((repo, tnum), {"reason": reason, "count": park_after, "first_pass": _pos_int(d.get("first_pass")), "first_tick": tick_count, "parked": True})
            hist.update({"parked": True, "parked_reason": reason, "reason": reason})
            if c_val := _pos_int(d.get("consecutive")): hist["count"] = max(hist.get("count", 0), c_val)

    explicit_keys: set[tuple[str, int]] | None = None
    cand_src = meta.get("tickets") if "tickets" in meta else (meta.get("candidates") if "candidates" in meta else meta.get("issues"))
    if cand_src is not None:
        explicit_keys = set()
        if isinstance(cand_src, Mapping):
            for i, v in enumerate(cand_src.values()):
                if k := _merge_candidate(tickets, v, i, unknown): explicit_keys.add(k)
        elif isinstance(cand_src, Iterable) and not isinstance(cand_src, (str, bytes)):
            for i, v in enumerate(cand_src):
                if k := _merge_candidate(tickets, v, i, unknown): explicit_keys.add(k)
        else: unknown.append({"index": -1, "event": "candidates", "reason": "bad_candidates"})

    for pr_key in ("prs", "pulls", "open_prs", "merged_prs"):
        src = meta.get(pr_key)
        for raw_p in (src.values() if isinstance(src, Mapping) else (src if isinstance(src, Iterable) and not isinstance(src, (str, bytes)) else ())):
            if not isinstance(raw_p, Mapping) or not (r := _s(raw_p.get("repo"))) or (pn := _ticket_int(raw_p.get("number") or raw_p.get("pr"))) is None: continue
            pr_rec = pr_state.setdefault((r, pn), {"repo": r, "number": pn, "state": "open", "merged": False, "partial": False})
            for k in ("state", "head", "branch", "base", "body", "draft", "partial", "merged", "loose_fail", "files"):
                if k in raw_p: pr_rec[k] = raw_p[k]
            if pr_key == "merged_prs": pr_rec.update({"merged": True, "state": "merged"})
            if "mergedAt" in raw_p or "merged_at" in raw_p: pr_rec["mergedAt"] = _parse_iso(raw_p.get("mergedAt") or raw_p.get("merged_at"))
            if "createdAt" in raw_p or "created_at" in raw_p: pr_rec["createdAt"] = _parse_iso(raw_p.get("createdAt") or raw_p.get("created_at"))
            if (tn := _ticket_int(raw_p.get("ticket"))) is not None: pr_rec["ticket"] = tn
            if isinstance(raw_p.get("body"), str) and _PARTIAL_YES_RE.search(raw_p["body"]): pr_rec["partial"] = True

    if isinstance(extra_claims := meta.get("claims"), Iterable) and not isinstance(extra_claims, (str, bytes)):
        for i, c in enumerate(extra_claims.values() if isinstance(extra_claims, Mapping) else extra_claims):
            if isinstance(c, Mapping) and (r := _s(c.get("repo"))) and (tn := _ticket_int(c.get("ticket"))) is not None:
                raw_cf = c.get("files")
                if isinstance(raw_cf, (list, tuple)) and (c_files := _narrowed(f for f in raw_cf if isinstance(f, str))):
                    cid = _s(c.get("claim_id")) or f"ext-{i}"
                    claims_active[cid] = {"claim_id": cid, "repo": r, "ticket": tn, "files": c_files, "owner": _s(c.get("owner")) or "",
                                          "thread": _s(c.get("thread")), "ts": _num(c.get("ts")) or 0.0, "lease": _num(c.get("lease")) or DEFAULT_LEASE, "expires_at": _num(c.get("expires_at"))}
    if isinstance(meta.get("ref_states"), Mapping):
        for rk, rv in meta["ref_states"].items():
            if isinstance(rk, tuple) and len(rk) == 2 and isinstance(rk[0], str) and _ticket_int(rk[1]) is not None and isinstance(rv, str):
                known_refs[(rk[0], int(rk[1]))] = rv.lower()

    eff_now = now if now is not None else (last_ts if last_ts > 0 else None)
    live_claims = [c for c in claims_active.values() if (c["repo"], c["ticket"]) not in closed_tickets and not (
        eff_now is not None and ((isinstance(c.get("expires_at"), float) and c["expires_at"] <= eff_now) or
                                 (c.get("expires_at") is None and c["ts"] > 0 and c["ts"] + (c["lease"] or lease_limits.get("", DEFAULT_LEASE)) <= eff_now)))]
    pulls_by_ticket: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for p in pr_state.values():
        if (tn := _ticket_int(p.get("ticket"))) is not None: pulls_by_ticket.setdefault((p["repo"], tn), []).append(p)

    load1, load5 = _num(meta.get("load1") if "load1" in meta else meta.get("load")), _num(meta.get("load5"))
    if ("load" in meta or "load1" in meta) and load1 is None and meta.get("load1", meta.get("load")) is not None:
        unknown.append({"index": -1, "event": None, "reason": "bad_load"}); return Ready((), (), (), (), tuple(unknown))
    if "load5" in meta and load5 is None and meta.get("load5") is not None:
        unknown.append({"index": -1, "event": None, "reason": "bad_load5"}); return Ready((), (), (), (), tuple(unknown))

    kill_switch, hold_starts, frozen = bool(meta.get("kill_switch") or meta.get("dispatch_stopped")), bool(meta.get("hold_starts")), bool(meta.get("frozen"))
    raw_plan = meta.get("plan_tickets")
    plan_tickets = {x for x in raw_plan if isinstance(x, int) and not isinstance(x, bool)} if isinstance(raw_plan, Iterable) and not isinstance(raw_plan, (str, bytes)) else set()
    live_builders = (meta["live_builders"] if isinstance(meta.get("live_builders"), int) and not isinstance(meta.get("live_builders"), bool)
                     else len(meta["watch"]) if isinstance(meta.get("watch"), (list, tuple, set)) else len(active_runs))
    used_slots = meta.get("used_slots") if isinstance(meta.get("used_slots"), int) and not isinstance(meta.get("used_slots"), bool) else latest_slots.get("live")
    slot_cap = next((v for v in (meta.get("slot_cap"), meta.get("cap"), latest_slots.get("cap")) if isinstance(v, int) and not isinstance(v, bool)), None)
    build_slots = meta.get("build_slots") if isinstance(meta.get("build_slots"), int) and not isinstance(meta.get("build_slots"), bool) else None
    build_cap = next((v for v in (meta.get("build_cap"), meta.get("build_limit")) if isinstance(v, int) and not isinstance(v, bool)), None)
    max_per_pass = _pos_int(meta.get("max_starts_per_pass")) or ((1 if (load1 is not None and load1 > 20) or (load5 is not None and load5 >= 28) else 3) if (load1 is not None or load5 is not None) else None)
    max_builders_map: dict[str, int] = {r: v["maxBuilders"] for r, v in repos_cfg.items() if isinstance(v.get("maxBuilders"), int)}
    if isinstance(meta.get("max_builders"), Mapping):
        for r, mb in meta["max_builders"].items():
            if isinstance(r, str) and isinstance(mb, int) and not isinstance(mb, bool) and mb >= 0: max_builders_map[r] = mb

    def _sort_key(item: tuple[tuple[str, int], dict[str, Any]]) -> tuple[int, int, str]:
        (r, n), rec = item
        groups, _ = _split_labels(rec.get("labels") or ())
        po = rec.get("priority_override")
        prio = po if isinstance(po, int) and not isinstance(po, bool) else min((int(p) for p in groups["priority"] if p.isdigit()), default=999)
        return (prio, n, r)

    starts: list[StartCandidate] = []
    refusals: list[Refusal] = []
    parked_actions: list[ParkAction] = []
    out_events: list[dict[str, Any]] = []
    repo_started: dict[str, int] = {}
    batch_claims: list[dict[str, Any]] = list(live_claims)

    def _refuse(repo: str, num: int, reason: str, category: str, *, labeled_parked: bool = False) -> None:
        hist = refusal_hist.get((repo, num))
        if labeled_parked or (hist and hist.get("parked") and hist.get("parked_reason") == reason):
            p_reason = (hist.get("parked_reason") if hist else None) or reason
            refusals.append(Refusal(repo, num, f"parked: {p_reason}", "parked", log=False, consecutive=max(park_after, hist.get("count", park_after) if hist else park_after), park=False))
            return
        if hist and hist.get("reason") == reason:
            if explicit_pass is not None and hist.get("first_pass") is not None:
                cons = max(1, hist.get("count", 1)) if explicit_pass == hist["first_pass"] else max(hist.get("count", 1) + 1, explicit_pass - hist["first_pass"] + 1)
            elif tick_count > hist.get("first_tick", tick_count):
                cons = max(hist.get("count", 1) + 1, (tick_count - hist["first_tick"]) + 1)
            else: cons = hist.get("count", 1) + 1
            log_now = False
        else: cons, log_now = 1, True
        should_park = (category in _PARKABLE) and (cons >= park_after)
        refusals.append(Refusal(repo, num, reason, category, log=log_now, consecutive=cons, park=should_park))
        if log_now:
            ev_data: dict[str, Any] = {"reason": reason, "category": category, "consecutive": cons, "parked": should_park}
            if explicit_pass is not None: ev_data["first_pass"] = explicit_pass
            out_events.append({"event": "start_refused", "repo": repo, "ticket": num, "data": ev_data})
        if should_park:
            comment = f"Parked by Harness: start refused {cons} passes in a row ({reason}). Fix the ticket and remove `{park_label}` to retry."
            parked_actions.append(ParkAction(repo, num, reason, park_label, comment, cons))
            if not log_now:
                out_events.append({"event": "ticket_parked", "repo": repo, "ticket": num,
                                   "data": {"reason": reason, "category": category, "label": park_label, "comment": comment, "consecutive": cons}})

    eval_items = [(k, tickets[k]) for k in tickets if (explicit_keys is None or k in explicit_keys)]
    for (repo, num), rec in sorted(eval_items, key=_sort_key):
        if rec.get("state") != "OPEN" and not rec.get("explicit"): continue
        groups, has_park_label = _split_labels(rec.get("labels") or ())
        if has_park_label:
            hist = refusal_hist.get((repo, num))
            _refuse(repo, num, (hist.get("parked_reason") if hist else None) or "labeled stage:parked", "parked", labeled_parked=True); continue

        t_pulls = list(pulls_by_ticket.get((repo, num), ())) + [p for p in (rec.get("pulls") or ()) if isinstance(p, Mapping)]
        if open_prs_t := [p for p in t_pulls if p.get("state") == "open"]:
            newest = max(open_prs_t, key=lambda p: (_parse_iso(p.get("createdAt")) or 0.0, _ticket_int(p.get("number") or p.get("pr")) or 0))
            pr_n = _ticket_int(newest.get("number") or newest.get("pr")) or 0
            _refuse(repo, num, f"open pull request #{pr_n} already references this issue", "open_pr"); continue
        restart_ts = _restart_ts(rec.get("comments") or ())
        blocking_merged = [p for p in t_pulls if p.get("merged") and not p.get("partial")
                           and not (restart_ts is not None and (m_at := _parse_iso(p.get("mergedAt"))) is not None and m_at <= restart_ts)
                           and not (p.get("loose_fail") and rec.get("loose_requeues", 0) <= MAX_LOOSE_REQUEUES)
                           and not (isinstance(p.get("files"), list) and p["files"] and not any(_delivers(f) for f in p["files"] if isinstance(f, str))
                                    and not any(any(int(m.group(1)) == (_ticket_int(p.get("number") or p.get("pr")) or -1) for m in _CLOSE_PASS_RE.finditer(str(c.get("body") or "")))
                                                for c in (rec.get("comments") or ()) if isinstance(c, Mapping)))]
        if blocking_merged:
            newest = max(blocking_merged, key=lambda p: (_parse_iso(p.get("mergedAt")) or 0.0, _ticket_int(p.get("number") or p.get("pr")) or 0))
            pr_n = _ticket_int(newest.get("number") or newest.get("pr")) or 0
            _refuse(repo, num, f"already merged via #{pr_n}; close the issue", "already_merged"); continue
        if groups["hold"]: _refuse(repo, num, f"on hold ({HOLD_LABEL}); only Shyam clears it", "hold"); continue
        if rec.get("state") != "OPEN": _refuse(repo, num, f"issue is {str(rec.get('state', 'closed')).lower()}", "closed"); continue

        rcfg = repos_cfg.get(repo)
        if rcfg is None and meta.get("strict_repos"): _refuse(repo, num, f"repo {repo} is not configured", "repo_unconfigured"); continue
        rcfg = rcfg or {}
        if "key" in rcfg and rcfg["key"] is None: _refuse(repo, num, f"repo {repo} has no key configured", "key"); continue
        if (title := _s(rec.get("title"))) and (rkey := _s(rcfg.get("key"))):
            km = _TITLE_KEY_RE.match(title)
            if not km: _refuse(repo, num, "missing key in title", "key"); continue
            if km.group(1) != rkey: _refuse(repo, num, f"key prefix {km.group(1)} does not match repo key {rkey}", "key"); continue
            rec["key"] = km.group(0)

        if not groups["type"]: _refuse(repo, num, "missing type label", "type_label"); continue
        if len(groups["type"]) != 1: _refuse(repo, num, f"needs exactly one type label, found {len(groups['type'])}", "type_label"); continue
        if groups["type"][0] not in valid_types: _refuse(repo, num, f"unknown type label {groups['type'][0]}", "type_label"); continue
        if len(groups["stage"]) != 1: _refuse(repo, num, f"needs exactly one stage label, found {len(groups['stage'])}", "stage_label"); continue
        if groups["stage"][0] not in valid_stages: _refuse(repo, num, f"unknown stage label {groups['stage'][0]}", "stage_label"); continue
        if bad_fam := next(((f, groups[f]) for f in ("priority", "builder", "reviewer") if len(groups[f]) > 1), None):
            _refuse(repo, num, f"more than one {bad_fam[0]} label: {', '.join(bad_fam[1])}", "label"); continue
        if groups["priority"] and groups["priority"][0] not in valid_prios:
            _refuse(repo, num, f"unknown priority label {groups['priority'][0]}", "label"); continue
        if valid_builders is not None and groups["builder"] and groups["builder"][0] not in valid_builders:
            _refuse(repo, num, f"unknown builder alias {groups['builder'][0]}", "label"); continue
        if valid_reviewers is not None and groups["reviewer"] and groups["reviewer"][0] not in valid_reviewers:
            _refuse(repo, num, f"unknown reviewer alias {groups['reviewer'][0]}", "label"); continue

        if isinstance(rec.get("body"), str):
            if bad_secs := {s: v for s, v in template_status(rec["body"], template_secs, open_only_secs).items() if v != "ok"}:
                _refuse(repo, num, "template sections " + ", ".join(f"{s} ({v})" for s, v in bad_secs.items()), "template"); continue
        elif rec.get("template_ok") is False: _refuse(repo, num, "template incomplete", "template"); continue

        b_reason, b_cat, stack = _check_blockers(repo, num, rec, rcfg, closed_tickets, closed_prs, known_refs, key_map, pulls_by_ticket)
        if b_reason and b_cat: _refuse(repo, num, b_reason, b_cat); continue
        if (active := active_runs.get((repo, num))) is not None and (eff_now is None or active["ts"] <= 0 or (eff_now - active["ts"]) < SIDE_EFFECT_WINDOW or active.get("attempt")):
            _refuse(repo, num, f"already active ({active.get('attempt') or 'in flight'})", "active"); continue
        if meta.get("enforce_attempt_cap") and rec.get("attempts", 0) >= MAX_ATTEMPTS_WITHOUT_PR and not rec.get("fresh") and not t_pulls:
            _refuse(repo, num, f"{rec['attempts']} attempts ended without a pull request", "attempts_cap"); continue

        scope = _narrowed(rec.get("scope") or (_extract_scope(rec["body"]) if isinstance(rec.get("body"), str) else ()))
        if ov := next(((c["ticket"], sf) for c in batch_claims if c["repo"] == repo and c["ticket"] != num for sf in scope for cf in c["files"] if _overlaps(sf, cf)), None):
            _refuse(repo, num, f"overlaps #{ov[0]} on {ov[1]}", "claim_overlap"); continue
        own_hot = {h for h in (p.removeprefix("./") for p in (rcfg.get("hotFiles") or ())) if any(h == sf.removeprefix("./") or (sf.endswith("/") and h.startswith(sf)) for sf in scope)}
        if own_hot and (hh := next(((pf.removeprefix("./"), p["number"]) for p in pr_state.values() if p["repo"] == repo and p.get("state") == "open" and p.get("ticket") != num
                                    for pf in (p.get("files") or ()) if isinstance(pf, str) and pf.removeprefix("./") in own_hot), None)):
            _refuse(repo, num, f"hot file {hh[0]} is changed by open PR #{hh[1]}", "hot_file"); continue

        if frozen and num not in plan_tickets: _refuse(repo, num, "frozen (non-plan ticket)", "frozen"); continue
        if max_builders_map.get(repo) == 0: _refuse(repo, num, f"{repo} builders are paused (maxBuilders=0)", "paused"); continue
        if kill_switch: _refuse(repo, num, "dispatch stopped or kill switch on", "load"); continue
        if hold_starts: _refuse(repo, num, "starts held", "load"); continue
        if load5 is not None and load5 >= 40: _refuse(repo, num, f"load5 {load5:.1f} >= 40", "load"); continue
        if load1 is not None and load1 > 20 and (live_builders + len(starts)) >= 6:
            _refuse(repo, num, f"load {load1:.1f} > 20 with {live_builders + len(starts)} live builders", "load"); continue
        if max_per_pass is not None and len(starts) >= max_per_pass: _refuse(repo, num, f"per-pass start cap reached ({max_per_pass})", "load"); continue
        if slot_cap is not None and used_slots is not None and (used_slots + len(starts)) >= slot_cap:
            _refuse(repo, num, f"slots full ({used_slots + len(starts)}/{slot_cap})", "load"); continue
        if build_cap is not None and build_slots is not None and (build_slots + len(starts)) >= build_cap:
            _refuse(repo, num, f"build slots full ({build_slots + len(starts)}/{build_cap})", "load"); continue
        if (mb := max_builders_map.get(repo)) is not None and mb > 0 and (ra := sum(1 for r, _ in active_runs if r == repo) + repo_started.get(repo, 0)) >= mb:
            _refuse(repo, num, f"{repo} maxBuilders={mb} reached ({ra})", "load"); continue

        prio_val = rec.get("priority_override") if isinstance(rec.get("priority_override"), int) else (int(groups["priority"][0]) if groups["priority"] and groups["priority"][0].isdigit() else None)
        starts.append(StartCandidate(repo, num, _s(rec.get("key")), rec.get("attempts", 0) + 1, prio_val, groups["type"][0], scope, stack[1] if stack else None, stack[0] if stack else None))
        repo_started[repo] = repo_started.get(repo, 0) + 1
        if scope: batch_claims.append({"claim_id": f"batch-{repo}#{num}", "repo": repo, "ticket": num, "files": scope, "owner": "", "thread": None, "ts": eff_now or 0.0, "lease": DEFAULT_LEASE})

    return Ready(tuple(starts), tuple(refusals), tuple(parked_actions), tuple(out_events), tuple(unknown))
