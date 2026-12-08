"""Pure attempt-numbered activity ID formatting, parsing, and retry tracking (A++ S3)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
import re
from typing import Any

RETRYABLE_OUTCOMES = frozenset({"lost", "timed_out", "failed", "load_timeout"})
_FAILED_OUTCOMES = RETRYABLE_OUTCOMES | frozenset({"interrupted", "stopped", "cut", "dropped", "refused"})
_ACTIVE_EVENTS = frozenset({"activity_scheduled", "activity_started", "activity_heartbeat", "attempt_started", "launched", "enqueued", "gate_queued"})
_ENDED_EVENTS = frozenset({"activity_ended", "attempt_ended", "job_ended", "thread_ended", "thread_archived", "launch_failed", "dropped", "run_reaped"})

_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HEX_RE = re.compile(r"^[0-9a-f]{7,40}$", re.I)
_ACT_RE = re.compile(r"^([a-z][a-z0-9_-]*):([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*):(-|[0-9a-fA-F]{7,40}):a([1-9][0-9]*)$")
_LEGACY_TICKET_RE = re.compile(r"^ticket:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*):a([1-9][0-9]*)$")
_LEGACY_HEADED_RE = re.compile(r"^(gate|fix|review|prereview|prereview-fix|vote|check|continue):([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*):([0-9a-fA-F]{7,40})(?::(.+))?$")
_KIND_ALIASES = {"ticket": "build", "prereview-fix": "fix", "prereview": "review", "vote": "gate"}


def _norm_kind(kind: str) -> str:
    return _KIND_ALIASES.get(kind, kind)


def _norm_head7(head: str | None) -> str:
    if head is None:
        return "-"
    s = head.strip()
    if not s or s == "-":
        return "-"
    if not _HEX_RE.fullmatch(s):
        raise ValueError(f"invalid head SHA: {head!r}")
    return s.lower()[:7]


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, Mapping) else getattr(obj, key, default)


def _pos_int(val: Any) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) and val > 0 else None


def _finite_ts(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def format_activity_id(kind: str, repo: str, number: int, head: str | None = None, attempt: int = 1) -> str:
    """Format canonical S3 activity ID: <kind>:<owner>/<repo>#<n>:<head7 or ->:a<attempt>."""
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind.strip().lower()):
        raise ValueError(f"invalid activity kind: {kind!r}")
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo.strip()):
        raise ValueError(f"invalid repo: {repo!r}")
    if _pos_int(number) is None:
        raise ValueError(f"invalid number: {number!r}")
    if _pos_int(attempt) is None:
        raise ValueError(f"invalid attempt: {attempt!r}")
    head7 = _norm_head7(head)
    return f"{kind.strip().lower()}:{repo.strip()}#{number}:{head7}:a{attempt}"


def parse_activity_id(value: Any) -> dict[str, Any] | None:
    """Parse canonical or legacy activity ID into structured fields, or None if invalid."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    if m := _ACT_RE.fullmatch(s):
        raw_head = m.group(4)
        return {
            "kind": m.group(1),
            "raw_kind": m.group(1),
            "repo": m.group(2),
            "number": int(m.group(3)),
            "head": None if raw_head == "-" else raw_head.lower()[:7],
            "raw_head": None if raw_head == "-" else raw_head,
            "attempt": int(m.group(5)),
            "canonical": raw_head == "-" or len(raw_head) == 7,
        }
    if m := _LEGACY_TICKET_RE.fullmatch(s):
        return {
            "kind": "build",
            "raw_kind": "ticket",
            "repo": m.group(1),
            "number": int(m.group(2)),
            "head": None,
            "attempt": int(m.group(3)),
            "canonical": False,
        }
    if m := _LEGACY_HEADED_RE.fullmatch(s):
        raw_kind, suffix = m.group(1), m.group(5)
        att_n = int(suffix[1:]) if suffix and suffix.startswith("a") and suffix[1:].isascii() and suffix[1:].isdigit() and int(suffix[1:]) > 0 else 1
        return {
            "kind": _KIND_ALIASES.get(raw_kind, raw_kind),
            "raw_kind": raw_kind,
            "repo": m.group(2),
            "number": int(m.group(3)),
            "head": m.group(4).lower()[:7],
            "raw_head": m.group(4),
            "suffix": suffix,
            "attempt": att_n,
            "canonical": False,
        }
    return None


def _extract_events(stream_or_events: Any) -> list[Any]:
    if isinstance(stream_or_events, Mapping):
        raw = stream_or_events.get("events")
        return list(raw) if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes, Mapping)) else []
    if hasattr(stream_or_events, "events") and isinstance(stream_or_events.events, Iterable) and not isinstance(stream_or_events.events, (str, bytes)):
        return list(stream_or_events.events)
    if isinstance(stream_or_events, Iterable) and not isinstance(stream_or_events, (str, bytes)):
        return list(stream_or_events)
    return []


def inspect_attempts(stream_or_events: Any, kind: str, repo: str, number: int, head: str | None = None) -> dict[str, Any]:
    """Fold events for (kind, repo, number, head7) and return current/next attempt state."""
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind.strip().lower()):
        raise ValueError(f"invalid activity kind: {kind!r}")
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo.strip()):
        raise ValueError(f"invalid repo: {repo!r}")
    if _pos_int(number) is None:
        raise ValueError(f"invalid number: {number!r}")

    target_kind = _norm_kind(kind.strip().lower())
    target_repo_l = repo.strip().lower()
    target_head7 = _norm_head7(head)
    target_head = None if target_head7 == "-" else target_head7

    raw_events = _extract_events(stream_or_events)
    filtered = [(idx, raw, _finite_ts(_get(raw, "ts"))) for idx, raw in enumerate(raw_events) if isinstance(raw, Mapping) or hasattr(raw, "event")]
    if filtered and all(ts is not None for _, _, ts in filtered):
        filtered.sort(key=lambda row: (float(row[2]), row[0]))  # type: ignore[arg-type]
    ordered = [raw for _, raw, _ in filtered]

    attempts: dict[int, dict[str, Any]] = {}
    thr_to_att: dict[str, int] = {}
    item_to_att: dict[Any, int] = {}

    def _matches_target(p: Mapping[str, Any]) -> bool:
        return (
            _norm_kind(str(p["kind"])) == target_kind
            and str(p["repo"]).lower() == target_repo_l
            and int(p["number"]) == number
            and p["head"] == target_head
        )

    for raw in ordered:
        ev = _get(raw, "event")
        if not isinstance(ev, str) or not ev:
            continue
        if ev not in _ACTIVE_EVENTS and ev not in _ENDED_EVENTS:
            continue
        d_raw = _get(raw, "data")
        d: Mapping[str, Any] = d_raw if isinstance(d_raw, Mapping) else {}
        att_val = _get(raw, "attempt")
        thr = _get(raw, "thread")
        item = _get(raw, "item")
        att_str = next((v for v in (att_val, d.get("request"), d.get("run_id"), d.get("job_id")) if isinstance(v, str) and v), None)

        matched_n: int | None = None
        parsed = parse_activity_id(att_str) if att_str else None
        if parsed is not None:
            if _matches_target(parsed):
                matched_n = int(parsed["attempt"])
            else:
                continue
        else:
            ev_repo = _get(raw, "repo")
            ev_kind = _get(raw, "kind")
            ev_pr = _pos_int(_get(raw, "pr"))
            ev_tk = _pos_int(_get(raw, "ticket"))
            ev_head = _get(raw, "head")
            ev_head7 = ev_head.strip().lower()[:7] if isinstance(ev_head, str) and _HEX_RE.fullmatch(ev_head.strip()) else None
            ev_num = ev_pr if ev_pr is not None else ev_tk
            ev_norm_kind = _norm_kind(ev_kind.strip().lower()) if isinstance(ev_kind, str) and ev_kind.strip() else None

            if ev_repo is not None or ev_num is not None or ev_head7 is not None or ev_norm_kind is not None:
                repo_ok = isinstance(ev_repo, str) and ev_repo.strip().lower() == target_repo_l
                num_ok = ev_num == number
                head_ok = (ev_head7 == target_head) if target_head is not None else (ev_head7 is None)
                kind_ok = ev_norm_kind is None or ev_norm_kind == target_kind or (target_kind == "build" and ev_kind == "ticket")
                if repo_ok and num_ok and head_ok and kind_ok:
                    if _pos_int(att_val) is not None:
                        matched_n = int(att_val)
                    elif isinstance(thr, str) and thr in thr_to_att:
                        matched_n = thr_to_att[thr]
                    elif item is not None and not isinstance(item, bool) and isinstance(item, (int, str)) and item in item_to_att:
                        matched_n = item_to_att[item]
                    elif attempts:
                        last_n = max(attempts)
                        matched_n = last_n + 1 if ev == "gate_queued" and attempts[last_n]["status"] == "ended" else last_n
                    else:
                        matched_n = 1
            elif isinstance(thr, str) and thr in thr_to_att:
                matched_n = thr_to_att[thr]
            elif item is not None and not isinstance(item, bool) and isinstance(item, (int, str)) and item in item_to_att:
                matched_n = item_to_att[item]

        if matched_n is None:
            continue

        rec = attempts.setdefault(matched_n, {"attempt": matched_n, "status": "active", "outcome": None, "id": att_str})
        if att_str and not rec.get("id"):
            rec["id"] = att_str
        if isinstance(thr, str) and thr:
            thr_to_att[thr] = matched_n
        if item is not None and not isinstance(item, bool) and isinstance(item, (int, str)):
            item_to_att[item] = matched_n

        if ev in _ACTIVE_EVENTS:
            if rec["status"] != "ended":
                rec["status"] = "active"
        elif ev in _ENDED_EVENTS:
            raw_out = d.get("outcome") or d.get("status") or d.get("reason")
            out_s = str(raw_out).strip().lower() if isinstance(raw_out, str) and raw_out.strip() else ("failed" if ev == "launch_failed" else "dropped" if ev == "dropped" else "reaped" if ev == "run_reaped" else "ended")
            rec["status"] = "ended"
            rec["outcome"] = out_s

    if not attempts:
        return {"next_attempt": 1, "active": False, "latest_attempt": None, "latest_outcome": None, "latest_id": None}

    latest_n = max(attempts)
    latest = attempts[latest_n]
    is_active = latest["status"] == "active"
    next_n = latest_n if is_active else latest_n + 1
    return {
        "next_attempt": next_n,
        "active": is_active,
        "latest_attempt": latest_n,
        "latest_outcome": latest["outcome"],
        "latest_id": latest["id"],
    }


def next_attempt_id(stream_or_events: Any, kind: str, repo: str, number: int, head: str | None = None) -> str:
    """Return the external activity ID for the next attempt (reusing active, incrementing after end/retryable failure)."""
    info = inspect_attempts(stream_or_events, kind, repo, number, head=head)
    return format_activity_id(kind, repo, number, head=head, attempt=info["next_attempt"])
