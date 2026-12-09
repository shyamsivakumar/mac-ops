"""Pure ticket start readiness, refusal deduplication, and liveness parking from journal state (Harness v2 FR10)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import math, posixpath, re
from typing import Any, NamedTuple
from coordinator.v2 import journal

DEFAULT_LEASE, SIDE_EFFECT_WINDOW, DEFAULT_PARK_AFTER, MAX_LOOSE_REQUEUES, MAX_ATTEMPTS_WITHOUT_PR = 720.0, 600.0, 3, 3, 3
HOLD_LABEL, PARK_LABEL = "stage:hold", "stage:parked"
DEFAULT_TEMPLATE: tuple[str, ...] = ("Goal and why", "Context", "Scope and non-goals", "Design fit", "Blocked by", "Acceptance and proof", "Empirical proof", "CI", "Must not cause", "Data/secrets and stop conditions", "Failure behavior", "Rollback", "Gate", "Finish")
DEFAULT_OPEN_ONLY, VALID_STAGES, VALID_PRIORITIES = frozenset({"Failure behavior", "Empirical proof", "Standing instruction"}), frozenset({"backlog", "todo"}), frozenset({"1", "2", "3", "4"})
VALID_TYPES, LEGACY_BUILDERS = frozenset("standard risky design large ui research rca chore".split()), {"deepseek": "neon", "kimi": "neon", "router": "neon"}
DEFAULT_REPOS: dict[str, dict[str, Any]] = {
    "shyamsivakumar/mac-ops": {"key": "MO", "hotFiles": ("coordinator/v2/tick.py", "coordinator/tools/ticket")}, "digitized/Concerning": {"key": "NING"},
    **{f"shyamsivakumar/{r}": {"key": k} for r, k in (("strategy-replay-workbench", "SRW"), ("scrapers", "SCR"), ("sams-llm-wiki", "LMW"), ("fantasy-football-toolkit", "FFBT"))},
    **{f"shyamsivakumar/{r}": {"key": k, "maxBuilders": 0} for r, k in (("scripture-scroll", "STS"), ("CineJar", "JAR"), ("openscan", "OPN"), ("recoup", "RCP"), ("catalouge", "CTL"), ("tunerise", "TNR"))},
}
_HEADING_RE, _TITLE_KEY_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$"), re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)\b")
_LABEL_LINE_RE = re.compile(r"^\s*(?:\*\*)?\s*(?P<label>[0-9A-Za-z][^:]*?)\s*(?:\*\*)?\s*:\s*(?:\*\*)?(?P<rest>.*)$")
_FENCED_RE, _DETAILS_RE, _COMMENT_RE = re.compile(r"```.*?```", re.S), re.compile(r"(?is)<details\b.*?</details>"), re.compile(r"<!--.*?-->", re.S)
_REPO_REF_RE, _BARE_REF_RE = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)\b"), re.compile(r"(?<![\w/#])#(\d+)\b")
_RESTART_RE = re.compile(r"(?i)\b(restart|redo|again|reopen|rework|retry|fix|start over|another pass|not done|incomplete)\b")
_CLOSE_PASS_RE, _PARTIAL_YES_RE = re.compile(r"VERDICT: PASS\.\s*Merged via #(\d+)\b"), re.compile(r"(?im)^[ \t]*Partial:[ \t]*yes\b")
_SHA_RE, _BRANCH_RE, _REQ_TICKET_RE = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]*$"), re.compile(r"^ticket:([^/\s#]+/[^/\s#]+)#(\d+):a(\d+)$")
_PARKABLE = frozenset("type_label stage_label label key template scope_missing already_merged approval_required attempts_cap repo_unconfigured".split())
_CRITICAL_STATE_EVS = frozenset("claim claim_released ticket_started attempt_started launched".split())


class StartCandidate(NamedTuple):
    repo: str; ticket: int; key: str | None; attempt: int; priority: int | None
    ticket_type: str | None; scope: tuple[str, ...]; stacked_on: str | None = None; stack_ref: str | None = None


Refusal = NamedTuple("Refusal", [("repo", str), ("ticket", int), ("reason", str), ("category", str), ("log", bool), ("consecutive", int), ("park", bool)])
ParkAction = NamedTuple("ParkAction", [("repo", str), ("ticket", int), ("reason", str), ("label", str), ("comment", str), ("consecutive", int)])
Ready = NamedTuple("Ready", [("start", tuple[StartCandidate, ...]), ("refused", tuple[Refusal, ...]), ("parked", tuple[ParkAction, ...]), ("events", tuple[dict[str, Any], ...]), ("unknown", tuple[dict[str, Any], ...])])

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _int(v: Any, lo: float = 1) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v >= lo else None
def _ascii_pos_int(s: str) -> int | None: return int(s) if s.isascii() and s.isdigit() and int(s) > 0 else None
def _ticket_int(v: Any) -> int | None: return _int(v) if isinstance(v, int) else (_ascii_pos_int(v) if isinstance(v, str) else None)
def _canon(text: str) -> str: return " ".join(w for w in re.split(r"[\s/,]+", text.lower()) if w and w != "and")
def _iter_vals(raw: Any) -> Any: return raw.values() if isinstance(raw, Mapping) else (raw if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)) else None)
def _ensure_ticket(tickets: dict[tuple[str, int], dict[str, Any]], repo: str, num: int, labels: list[str] | None = None) -> dict[str, Any]: return tickets.setdefault((repo, num), {"state": "OPEN", "labels": list(labels or ()), "loose_requeues": 0, "attempts": 0})
def _delivers(path: str) -> bool: low = path.lower(); return True if (low.startswith((".agents/", "coordinator/config/", "runtime/")) or low.rsplit("/", 1)[-1] in ("agents.md", "claude.md", "skill.md")) else not (low.startswith(("evidence/", "docs/")) or low.endswith(".md"))
def _restart_ts(comments: Iterable[Mapping[str, Any]]) -> float | None: return max((ts for c in comments if isinstance(c, Mapping) and (txt := str(c.get("body") or "").strip()).lower().startswith("coordinator") and _RESTART_RE.search(txt) and (ts := _parse_iso(c.get("createdAt") or c.get("created_at") or c.get("ts"))) is not None), default=None)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)): return None
    try: return out if math.isfinite(out := float(v)) else None
    except (OverflowError, ValueError): return None


def _parse_iso(v: Any) -> float | None:
    if isinstance(v, (int, float)): return _num(v)
    if not isinstance(v, str) or not (s := v.strip()).endswith("Z"): return None
    try: return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ" if "." in s else "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError: return None


def _str_set(raw: Any, default: frozenset[str] | None, name: str, unknown: list[dict[str, Any]]) -> frozenset[str] | None:
    if raw is None: return default
    vals = list(raw) if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)) else None
    if vals is not None and all(isinstance(x, str) and x for x in vals): return frozenset(vals)
    unknown.append({"index": -1, "event": "config", "reason": f"bad_{name}"}); return default


def _normalize_pr(raw: Mapping[str, Any], *, repo: str | None = None, pr_num: int | None = None, forced_merged: bool = False) -> dict[str, Any] | None:
    r, pn = repo or _s(raw.get("repo")), pr_num if pr_num is not None else _ticket_int(raw["number"] if "number" in raw else raw.get("pr"))
    if not r or pn is None: return None
    st = str(raw.get("state") or "open").strip().lower()
    merged, body = forced_merged or bool(raw.get("merged")) or st == "merged", raw.get("body") if isinstance(raw.get("body"), str) else None
    return {"repo": r, "number": pn, "state": "merged" if merged else ("open" if st == "open" else "closed"), "merged": merged, "partial": bool(raw.get("partial")) or bool(body and _PARTIAL_YES_RE.search(body)), **{k: raw[k] for k in ("head", "branch", "base", "draft", "loose_fail") if k in raw}, **({"body": body} if body is not None else {}), **({"ticket": tn} if (tn := _ticket_int(raw.get("ticket"))) is not None else {}), **({"files": [x for x in raw["files"] if isinstance(x, str)]} if isinstance(raw.get("files"), (list, tuple)) else {}), **{ak: _parse_iso(raw.get(ak) or raw.get(sk)) for ak, sk in (("mergedAt", "merged_at"), ("createdAt", "created_at")) if ak in raw or sk in raw}}


def _put_pr(pr_state: dict[tuple[str, int], dict[str, Any]], norm: dict[str, Any]) -> dict[str, Any]:
    key = (norm["repo"], norm["number"]); prev = pr_state.get(key, {})
    pr_state[key] = {**prev, **norm, "partial": bool(prev.get("partial") or norm["partial"])}; return pr_state[key]


def _section_markers(lines: list[str], names: Mapping[str, str]) -> list[tuple[int, str, int, str]]:
    out: list[tuple[int, str, int, str]] = []
    for i, line in enumerate(lines):
        if (mh := _HEADING_RE.match(line)) and (k := _canon(mh.group(2).strip().strip("*").strip().rstrip(":").strip())) in names: out.append((i, names[k], len(mh.group(1)), ""))
        elif not mh and (ml := _LABEL_LINE_RE.match(line)) and (k := _canon(ml.group("label"))) in names: out.append((i, names[k], 0, ml.group("rest")))
    return out


def _section_text(lines: list[str], markers: list[tuple[int, str, int, str]], found: tuple[int, str, int, str], *, stop_unindented: bool = False) -> str:
    si, _, lvl, rest = found
    nxt = min((m[0] for m in markers if m[0] > si), default=len(lines))
    if lvl or not stop_unindented:
        end = min([nxt] + [j for j in range(si + 1, nxt) if (h := _HEADING_RE.match(lines[j])) and len(h.group(1)) <= lvl]) if lvl else nxt
        return _COMMENT_RE.sub("", "\n".join([rest] + lines[si + 1:end])).strip()
    body, pend = [rest], []
    for ln in lines[si + 1:nxt]:
        if not (t := ln.strip()): pend.append(ln)
        elif ln[:1].isspace() or t[0] in "-*+": body.extend(pend); pend.clear(); body.append(ln)
        else: break
    return _COMMENT_RE.sub("", "\n".join(body)).strip()


def template_status(body: str, template: Iterable[str] = DEFAULT_TEMPLATE, open_only: Iterable[str] = DEFAULT_OPEN_ONLY) -> dict[str, str]:
    """Check required ticket template sections using canonical heading and label matching."""
    open_set, lines, tmpl = set(open_only), body.splitlines(), list(template)
    markers = _section_markers(lines, dict(reversed([(_canon(s), s) for s in tmpl])))
    return {s: ("missing" if (f := next((m for m in markers if m[1] == s), None)) is None else ("ok" if _section_text(lines, markers, f) else "empty")) for s in tmpl if s not in open_set}


def _split_labels(raw_labels: Iterable[Any]) -> tuple[dict[str, list[str]], bool]:
    groups: dict[str, list[str]] = {k: [] for k in ("stage", "hold", "priority", "type", "builder", "reviewer")}
    parked = False
    for item in raw_labels:
        name = item.get("name") if isinstance(item, Mapping) else item
        if not isinstance(name, str) or not (s := name.strip()): continue
        if s.lower() == HOLD_LABEL: groups["hold"].append("hold")
        elif s.lower() == PARK_LABEL: parked = True
        elif (p := s.partition(":"))[1] and p[0] in groups and p[2]: groups[p[0]].append(p[2])
    return groups, parked


_PROSE_SLASH_WORDS = frozenset({"and/or", "or/and", "yes/no", "true/false", "pass/fail", "read/write", "input/output", "on/off", "in/out"})
_SCOPE_EXT_RE = re.compile(r"[^/\\]\.[A-Za-z][A-Za-z0-9]{0,9}$")
_SCOPE_BAD_CHARS_RE = re.compile(r"[\s()\[\]{}'\"?!;<>]")
_SCOPE_BARE_SPLIT_RE = re.compile(r"\s*(?::\s+|—\s+|-\s+)")


def _clean_scope_token(raw: str) -> str | None:
    t = raw.strip().removeprefix("./")
    if not t or t.startswith(("-", "/")) or "://" in t or _SCOPE_BAD_CHARS_RE.search(t): return None
    base, _, _ = t.partition("::")
    if not base or ".." in base.split("/") or base.lower() in _PROSE_SLASH_WORDS: return None
    if "/" in base:
        segs = [s for s in base.split("/") if s]
        return t if segs and not any(s in (".", "..") for s in segs) else None
    return t if _SCOPE_EXT_RE.search(base) else None


def _extract_scope_entries(body: str) -> tuple[str, ...]:
    clean_body = _COMMENT_RE.sub("", _DETAILS_RE.sub("", body))
    lines = clean_body.splitlines()
    markers = _section_markers(lines, {_canon("Scope and non-goals"): "Scope", _canon("Scope"): "Scope"})
    m = next((x for x in markers if x[1] == "Scope"), None)
    sec_lines = _section_text(lines, markers, m).splitlines() if m else lines
    in_idx = next((i for i, ln in enumerate(sec_lines) if re.match(r"^(?:\*\*)?In(?:\*\*)?\s*(?::|$)", ln.strip())), None)
    if in_idx is not None:
        first = re.sub(r"^(?:\*\*)?In(?:\*\*)?\s*:?\s*", "", sec_lines[in_idx].strip())
        in_lines = [first] if first else []
        for ln in sec_lines[in_idx + 1:]:
            if re.match(r"^(?:\*\*)?(?:Out|Size|Non-goals)(?:\*\*)?\s*:|^#", ln.strip()): break
            in_lines.append(ln)
    elif m is not None:
        in_lines = []
        for ln in sec_lines:
            if re.match(r"^(?:\*\*)?(?:Out|Size|Non-goals)(?:\*\*)?\s*:|^#", ln.strip()): break
            in_lines.append(ln)
    else:
        return ()
    found: list[str] = []
    for raw_ln in in_lines:
        s = raw_ln.strip()
        if not s or s.lower().rstrip(".:") in ("none", "n/a", "nil", "-"): continue
        m_bul = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)$", s)
        entry = m_bul.group(1).strip() if m_bul else s
        if "`" in entry:
            head = entry.split(": ", 1)[0] if entry.startswith("`") else entry
            for tok in re.findall(r"`([^`\s]+)`", head):
                if clean := _clean_scope_token(tok): found.append(clean)
        else:
            head = _SCOPE_BARE_SPLIT_RE.split(entry, maxsplit=1)[0].strip()
            parts = [p.strip() for p in head.split(",") if p.strip()]
            if parts and all(_clean_scope_token(p) is not None for p in parts):
                for p in parts:
                    if clean := _clean_scope_token(p): found.append(clean)
    return tuple(dict.fromkeys(found))


def _extract_scope(body: str) -> tuple[str, ...]:
    return tuple(t for t in _extract_scope_entries(body) if not t.startswith(("evidence/", "docs/", "evals/harbor/tasks/")) and not t.endswith(".md") and "fixtures" not in t.split("/") and "proof" not in t.rsplit("/", 1)[-1])


def _parse_claim(raw: str) -> tuple[str, frozenset[str]] | None:
    if not isinstance(raw, str) or not raw.strip(): return None
    path_part, sep, fn_part = raw.strip().partition("::")
    if path_part.startswith("/") or ".." in path_part.split("/") or (norm := posixpath.normpath(path_part)) in (".", "..") or norm.startswith("../"): return None
    return norm + ("/" if path_part.endswith("/") and not norm.endswith("/") else ""), (frozenset(f.strip() for f in fn_part.split(",") if f.strip()) if sep else frozenset())


def _narrowed(entries: Iterable[str]) -> tuple[str, ...]:
    parsed = [(e, _parse_claim(e)) for e in entries]; narrow = {p[0] for _, p in parsed if p is not None and p[1]}
    return tuple(dict.fromkeys(raw for raw, p in parsed if not (p is not None and not p[1] and p[0] in narrow)))


def _overlaps(a: str, b: str) -> bool:
    if (pa := _parse_claim(a)) is None or (pb := _parse_claim(b)) is None: return False
    (xa, fa), (xb, fb) = pa, pb
    return (not fa or not fb or bool(fa & fb)) if xa == xb else ((xa.endswith("/") and xb.startswith(xa)) or (xb.endswith("/") and xa.startswith(xb)))


def _approval_reason(body: str, comments: Iterable[Mapping[str, Any]]) -> str | None:
    parts = [" ".join(p.split()) for p in re.split(r"(?<=[.!?])\s+|\n\s*\n", re.sub(r"(?m)^\s*#{1,6}\s+.*$", " ", _FENCED_RE.sub(" ", body))) if p.strip()]
    hits = [s for s in parts if any(t in s.lower() for t in ("only after", "build only after", "before building")) and any(k in s.lower() for k in ("review", "approval", "verdict"))]
    return None if not hits or any("VERDICT: PASS" in str(c.get("body") or "") for c in comments if isinstance(c, Mapping)) else f'the body requires an approval before building: "{hits[0]}"'


def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    if (ev := _s(raw.get("event"))) is None: return None, {}, "missing_event"
    if (data := raw.get("data")) is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    if ev not in journal.KNOWN_EVENTS: return ev, {}, "unknown_event"
    for f in ("ticket", "pr"):
        if (v := raw.get(f)) is not None and (isinstance(v, bool) or not isinstance(v, (int, str)) or (isinstance(v, str) and _ascii_pos_int(v) is None)): return ev, {}, f"bad_{f}"
    if (item := raw.get("item")) is not None and (isinstance(item, bool) or not isinstance(item, (int, str))): return ev, {}, "bad_item"
    d, repo, tnum, pnum = data or {}, _s(raw.get("repo")), _ticket_int(raw.get("ticket")), _ticket_int(raw.get("pr"))
    if ev == "claim":
        if (act := d.get("action")) not in ("acquire", "handover", "stuck", "release"): return ev, d, "bad_claim_action"
        if not _s(d.get("claim_id")): return ev, d, "bad_claim_id"
        if act != "release":
            if not repo or tnum is None: return ev, d, "bad_claim_target"
            if ("files" in d and (not isinstance(d["files"], list) or not all(isinstance(f, str) for f in d["files"]))) or (act == "acquire" and "files" not in d): return ev, d, "bad_claim_files"
    elif ev == "claim_released" and not _s(d.get("claim_id")) and not (repo and tnum is not None): return ev, d, "bad_claim_released"
    elif (ev in ("ticket_opened", "ticket_started", "ticket_closed") and (not repo or tnum is None)) or (ev in ("merged", "partial_merged", "merged_outside_lane") and (not repo or pnum is None)): return ev, d, f"bad_{ev}_target"
    elif ev in ("start_refused", "ticket_parked") and (not repo or tnum is None or not _s(d.get("reason"))): return ev, d, f"bad_{ev}"
    return ev, d, None


def _extract_inputs(state: Any) -> tuple[Iterable[Any], Mapping[str, Any], list[dict[str, Any]]]:
    if isinstance(state, Mapping):
        evs = state["events"] if "events" in state else state.get("rows", ())
        return ((), state, []) if evs is None else ((evs, state, []) if isinstance(evs, Iterable) and not isinstance(evs, (str, bytes)) else ((), state, [{"index": -1, "event": None, "reason": "bad_events"}]))
    if hasattr(state, "events") and not isinstance(state, (str, bytes)) and isinstance(state.events, Iterable) and not isinstance(state.events, (str, bytes)):
        return state.events, {a: getattr(state, a) for a in ("tickets", "candidates", "open_prs", "merged_prs", "claims", "runs", "now", "pass_no") if hasattr(state, a)}, []
    return (state, {}, []) if isinstance(state, Iterable) and not isinstance(state, (str, bytes)) else ((), {}, [{"index": -1, "event": None, "reason": "bad_state"}])


def _merge_candidate(store: dict[tuple[str, int], dict[str, Any]], raw: Any, idx: int, unknown: list[dict[str, Any]]) -> tuple[str, int] | None:
    if not isinstance(raw, Mapping): unknown.append({"index": idx, "event": "candidate", "reason": "bad_candidate"}); return None
    repo = _s(raw.get("repo")) or (_s(raw["repository"].get("nameWithOwner")) if isinstance(raw.get("repository"), Mapping) else None)
    if not repo or (num := _ticket_int(raw["ticket"] if "ticket" in raw else raw.get("number"))) is None: unknown.append({"index": idx, "event": "candidate", "reason": "bad_candidate_target"}); return None
    rec = _ensure_ticket(store, repo, num)
    rec.update({"explicit": True, **({"state": raw["state"].upper()} if isinstance(raw.get("state"), str) else {}),
                **{k: raw[k] for k in ("title", "key", "body") if isinstance(raw.get(k), str)}, **{k: raw[k] for k in ("template_ok", "fresh") if isinstance(raw.get(k), bool)}, **{k: raw[k] for k in ("blockedBy", "blockers") if k in raw},
                **({"labels": list(raw["labels"]), "labels_known": True} if isinstance(raw.get("labels"), (list, tuple)) else {}),
                **({"comments": list(raw["comments"])} if isinstance(raw.get("comments"), (list, tuple)) else {}),
                **({"pulls": [np for p in raw["pulls"] if isinstance(p, Mapping) and (np := _normalize_pr(p, repo=repo))]} if isinstance(raw.get("pulls"), (list, tuple)) else {}),
                **({"attempts": max(rec["attempts"], att)} if (att := _int(raw.get("attempts"), 0)) is not None else {}),
                **({"priority_override": raw["priority"]} if isinstance(raw.get("priority"), int) and not isinstance(raw["priority"], bool) else {})})
    if (sc := next((raw[k] for k in ("scope", "files") if isinstance(raw.get(k), (list, tuple))), None)) is not None: rec["scope"] = tuple(s for s in sc if isinstance(s, str) and s)
    return (repo, num)


def text_blocker_refs(repo: str, body: str, *, repo_key: str | None = None, key_map: Mapping[tuple[str, str], int] | None = None) -> list[tuple[str | None, int | None, str]]:
    """Extract referenced blocker issues/PRs and unresolved key tokens from Blocked by / Requires sections."""
    if not isinstance(body, str) or not body: return []
    lines = _FENCED_RE.sub(" ", _DETAILS_RE.sub(" ", body)).splitlines()
    markers = _section_markers(lines, {_canon(s): s for s in (*DEFAULT_TEMPLATE, "Requires")})
    joined = "\n".join(t for w in ("Blocked by", "Requires") if (m := next((x for x in markers if x[1] == w), None)) and (t := _COMMENT_RE.sub("", _section_text(lines, markers, m, stop_unindented=True)).strip()) and t.splitlines()[0].strip().lower().rstrip(".:") not in ("none", "n/a", "nil", "-"))
    if not joined: return []
    out: list[tuple[str | None, int | None, str]] = []
    seen: set[tuple[str, int]] = set()
    kmap, masked = key_map or {}, _REPO_REF_RE.sub(" ", joined)
    def _add(tr: str, tn: int, lbl: str) -> None:
        if tn > 0 and (tr, tn) not in seen: seen.add((tr, tn)); out.append((tr, tn, lbl))
    for m in _REPO_REF_RE.finditer(joined): _add(m.group(1), int(m.group(2)), f"{m.group(1)}#{m.group(2)}")
    if repo_key:
        for m in re.finditer(rf"\b{re.escape(repo_key)}-(\d+)\b", masked):
            kn = f"{repo_key}-{m.group(1)}"
            if (res := kmap.get((repo, kn))) is None: out.append((None, None, kn))
            else: _add(repo, res, f"{kn} (#{res})")
    for m in _BARE_REF_RE.finditer(masked): _add(repo, int(m.group(1)), f"{repo}#{m.group(1)}")
    return out


def _check_blockers(repo: str, num: int, rec: Mapping[str, Any], rcfg: Mapping[str, Any], closed_tickets: set[tuple[str, int]], closed_prs: set[tuple[str, int]],
                    known_refs: Mapping[tuple[str, int], str], key_map: Mapping[tuple[str, str], int], pulls_by_ticket: Mapping[tuple[str, int], list[dict[str, Any]]]) -> tuple[str | None, str | None, tuple[str, str] | None]:
    open_blockers: list[tuple[str, int]] = []
    if isinstance(raw_bb := rec.get("blockedBy"), Mapping) and isinstance(nodes := raw_bb.get("nodes"), list):
        if (tot := _int(raw_bb.get("totalCount"), 0)) is not None and tot > len(nodes): return f"blocker list truncated ({len(nodes)} of {tot})", "blocked", None
        for node in nodes:
            if not isinstance(node, Mapping): return "unreadable blocker entry", "blocked", None
            if str(node.get("state") or "OPEN").upper() != "OPEN": continue
            if (b_num := _ticket_int(node.get("number"))) is None: return "unreadable blocker entry", "blocked", None
            b_repo = (_s((node.get("repository") or {}).get("nameWithOwner")) if isinstance(node.get("repository"), Mapping) else None) or (um.group(1) if isinstance(node.get("url"), str) and (um := re.match(r"^https?://[^/]+/([^/\s#]+/[^/\s#]+)/issues/\d+", node["url"])) else repo)
            if (b_repo, b_num) not in closed_tickets: open_blockers.append((b_repo, b_num))
    elif isinstance(rec.get("blockers"), (list, tuple)):
        for b in rec["blockers"]:
            if isinstance(b, Mapping) and str(b.get("state") or "OPEN").upper() == "OPEN":
                if (bn := _ticket_int(b.get("number") or b.get("ticket"))) is None: return "unreadable blocker entry", "blocked", None
                if (br := _s(b.get("repo")) or repo, bn) not in closed_tickets: open_blockers.append((br, bn))
            elif isinstance(b, int) and not isinstance(b, bool) and (repo, b) not in closed_tickets: open_blockers.append((repo, b))

    text_reasons, text_open, unresolved = [], [], []
    if isinstance(body := rec.get("body"), str) and body:
        for tr, tn, lbl in text_blocker_refs(repo, body, repo_key=_s(rcfg.get("key")), key_map=key_map):
            if tr is None or tn is None: text_reasons.append(f"{lbl} is still open"); unresolved.append(lbl)
            elif (tr, tn) not in closed_tickets and (tr, tn) not in closed_prs and known_refs.get((tr, tn)) not in ("closed", "merged"):
                text_reasons.append(f"{lbl} is still open"); text_open.append((tr, tn))
        if approval := _approval_reason(body, rec.get("comments") or ()): return approval, "approval_required", None

    stack, all_open = None, list(dict.fromkeys(open_blockers + text_open))
    if not unresolved and len(all_open) == 1 and all_open[0][0].lower() == repo.lower() and all_open[0][1] != num and len(b_pulls := [p for p in pulls_by_ticket.get(all_open[0], ()) if p.get("state") == "open"]) == 1:
        bp, head, branch = b_pulls[0], _s(b_pulls[0].get("head")), _s(b_pulls[0].get("branch"))
        blines = {ln.strip() for ln in _FENCED_RE.sub(" ", _DETAILS_RE.sub(" ", str(bp.get("body") or ""))).splitlines()}
        if bp.get("draft") is not True and (bp.get("base") or "main") == "main" and head and _SHA_RE.match(head) and branch and _BRANCH_RE.match(branch) and f"Builder check: PASS {head}" in blines and f"Builder check: FAIL {head}" not in blines:
            stack = (f"origin/{branch}", f"{bp['number']}:{head}")
    if open_blockers and not stack: return "blocked by open " + ", ".join(f"{r}#{n}" for r, n in open_blockers) + (f"; text blockers: {'; '.join(text_reasons)}" if text_reasons else ""), "blocked", None
    return ("text blockers: " + "; ".join(text_reasons), "blocked", None) if text_reasons and not stack else (None, None, stack)


def ready(state: Any) -> Ready:
    """Compute tickets to start now, deduplicated refusals, and once-only park actions from state alone."""
    raw_events, meta, unknown = _extract_inputs(state)
    if unknown: return Ready((), (), (), (), tuple(unknown))
    now, explicit_pass = _num(meta.get("now")), _int(meta.get("pass_no"))
    for k, val in (("now", now), ("pass_no", explicit_pass)):
        if meta.get(k) is not None and val is None: return Ready((), (), (), (), (*unknown, {"index": -1, "event": None, "reason": f"bad_{k}"}))
    park_after, park_label = _int(meta.get("park_after")) or DEFAULT_PARK_AFTER, _s(meta.get("park_label")) or PARK_LABEL

    cfg_map: Mapping[str, Any] = cfg if isinstance(cfg := (meta.get("config") or meta.get("cfg")), Mapping) else {}
    repos_cfg: dict[str, dict[str, Any]] = {k: dict(v) for k, v in DEFAULT_REPOS.items()}
    if isinstance(cfg_map.get("repos"), Mapping): repos_cfg.update({rn: {**repos_cfg.get(rn, {}), **dict(rv)} for rn, rv in cfg_map["repos"].items() if isinstance(rn, str) and isinstance(rv, Mapping)})
    template_secs = tuple(raw_tmpl) if (tmpl_ok := isinstance(raw_tmpl := cfg_map.get("template"), (list, tuple)) and all(isinstance(x, str) for x in raw_tmpl)) else DEFAULT_TEMPLATE
    if raw_tmpl is not None and not tmpl_ok: unknown.append({"index": -1, "event": "config", "reason": "bad_template"})
    open_only_secs = _str_set(cfg_map.get("openOnlySections"), DEFAULT_OPEN_ONLY, "openOnlySections", unknown) or DEFAULT_OPEN_ONLY
    lbl_cfg: Mapping[str, Any] = raw_lbl if isinstance(raw_lbl := cfg_map.get("labels"), Mapping) else {}
    valid_types, valid_stages, valid_prios = (_str_set(lbl_cfg.get(k), d, f"label_{k}", unknown) or d for k, d in (("type", VALID_TYPES), ("stage", VALID_STAGES), ("priority", VALID_PRIORITIES)))
    vb_raw, valid_reviewers = (_str_set(lbl_cfg.get(k), None, f"label_{k}", unknown) for k in ("builder", "reviewer"))
    valid_builders = (vb_raw | frozenset(LEGACY_BUILDERS)) if vb_raw is not None else None

    tickets, key_map, known_refs, pr_state, pr_verdict = {}, {}, {}, {}, {}
    claims_active, lease_limits, active_runs, run_idx, refusal_hist, wasted_runs = {}, {}, {}, {}, {}, {}
    closed_tickets, closed_prs, corrupt_repos, tick_count, last_ts, latest_slots = set(), set(), set(), 0, 0.0, {}

    def _register_run(tk: tuple[str, int], rid: str, ts_val: float, att_s: str | None, item_v: Any, thr_v: str | None) -> None:
        run = active_runs.setdefault(tk, {}).setdefault(rid, {"ts": ts_val, "att": att_s, "keys": set()})
        if ts_val > 0 and run["ts"] <= 0: run["ts"] = ts_val
        if att_s: run["att"] = att_s
        for tag, val in (("a", att_s), ("i", item_v), ("t", thr_v)):
            if (val is not None) if tag == "i" else bool(val): run["keys"].add((tag, val)); run_idx[(tag, val)] = (tk, rid)

    def _retire_run(tk: tuple[str, int], rid: str) -> None:
        if not (bucket := active_runs.get(tk)) or rid not in bucket: return
        for rk in bucket.pop(rid)["keys"]:
            if run_idx.get(rk) == (tk, rid): run_idx.pop(rk, None)
        if not bucket: active_runs.pop(tk, None)

    def _clear_runs(tk: tuple[str, int]) -> None:
        for rid in list(active_runs.get(tk, ())): _retire_run(tk, rid)

    def _drop_claims(repo: str, num: int) -> None:
        for k in [k for k, c in claims_active.items() if c["repo"] == repo and c["ticket"] == num]: claims_active.pop(k, None)

    for idx, raw in enumerate(raw_events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None:
            unknown.append({"index": idx, "event": ev, "reason": err})
            if ev in _CRITICAL_STATE_EVS: corrupt_repos.add((_s(raw.get("repo")) if isinstance(raw, Mapping) else None) or "*")
            continue
        if (ts := _num(raw.get("ts"))) is not None and ts > last_ts: last_ts = ts
        repo, tnum, pnum, att, thr, item = _s(raw.get("repo")), _ticket_int(raw.get("ticket")), _ticket_int(raw.get("pr")), raw.get("attempt"), _s(raw.get("thread")), raw.get("item")

        if ev in ("start_pass", "tick"):
            if d.get("checkpoint") is True and isinstance(seen := d.get("seen"), list):
                cp_pass, cp_tick = _int(d.get("pass")), _int(d.get("tick"), 0)
                for e in seen:
                    if isinstance(e, (list, tuple)) and len(e) == 3 and (er := _s(e[0])) and (en := _ticket_int(e[1])) and (ersn := _s(e[2])) and (h := refusal_hist.get((er, en))) and h.get("reason") == ersn:
                        h["count"] = h.get("count", 1) + 1
                        if cp_pass is not None: h["last_pass"] = cp_pass
                        if cp_tick is not None: h["last_tick"] = cp_tick
            else: tick_count += 1
        elif ev == "slots" and (ls := _int(d.get("live"), -math.inf)) is not None and (cs := _int(d.get("cap"), -math.inf)) is not None: latest_slots = {"live": ls, "cap": cs}
        elif ev == "claim_lease_learned" and isinstance(lims := d.get("limits"), Mapping): lease_limits.update({k: fv for k, v in lims.items() if isinstance(k, str) and (fv := _num(v)) is not None and fv > 0})
        elif ev == "claim":
            cid = d["claim_id"]
            if d.get("action") == "release": claims_active.pop(cid, None)
            else:
                prev, files, exp, lv = claims_active.get(cid), d.get("files") or (), _num(d.get("expires_at")), _num(d.get("lease"))
                claims_active[cid] = {"repo": repo, "ticket": tnum, "files": _narrowed(files) if files else (prev["files"] if prev else ()), "thread": thr or _s(d.get("thread")) or (prev["thread"] if prev else None), "ts": ts if ts is not None else (prev["ts"] if prev else 0.0), "lease": lv if lv is not None else (prev.get("lease") if prev else None), "expires_at": prev.get("expires_at") if exp is None and prev and ts is None else exp}
        elif ev == "claim_released": claims_active.pop(cid, None) if (cid := _s(d.get("claim_id"))) else _drop_claims(repo, tnum)
        elif ev == "ticket_opened":
            if tkey := _s(d.get("key")): key_map[(repo, tkey)] = tnum
            rec, raw_ol = _ensure_ticket(tickets, repo, tnum), d.get("labels")
            rec.update({"state": "OPEN", "labels": [x for x in raw_ol if isinstance(x, str)] if isinstance(raw_ol, (list, tuple)) else [], "labels_known": True, "key": tkey or rec.get("key"),
                        **({"body": d["body"]} if isinstance(d.get("body"), str) else {"template_ok": d["template_ok"] if isinstance(d.get("template_ok"), bool) else True}),
                        **({"scope": tuple(x for x in d["scope"] if isinstance(x, str))} if isinstance(d.get("scope"), list) else {})})
            closed_tickets.discard((repo, tnum)); known_refs[(repo, tnum)] = "open"; refusal_hist.pop((repo, tnum), None)
        elif ev == "ticket_updated" and repo and tnum is not None:
            rec, changed = _ensure_ticket(tickets, repo, tnum), False
            if isinstance(d.get("labels"), list) and (new_l := [x for x in d["labels"] if isinstance(x, str)]) != rec.get("labels"): rec["labels"], rec["labels_known"], changed = new_l, True, True
            if isinstance(d.get("body"), str) and d["body"] != rec.get("body"): rec["body"], changed = d["body"], True
            if isinstance(d.get("state"), str) and (ns := d["state"].upper()) != rec.get("state"):
                rec["state"], changed = ns, True
                if ns == "OPEN": closed_tickets.discard((repo, tnum))
            if changed: refusal_hist.pop((repo, tnum), None)
        elif ev == "ticket_unparked" and repo and tnum is not None: refusal_hist.pop((repo, tnum), None); wasted_runs.pop((repo.lower(), tnum), None)
        elif ev == "ticket_closed":
            closed_tickets.add((repo, tnum)); known_refs[(repo, tnum)] = "closed"; _clear_runs((repo, tnum)); refusal_hist.pop((repo, tnum), None); _drop_claims(repo, tnum)
            if (repo, tnum) in tickets: tickets[(repo, tnum)]["state"] = "CLOSED"
        elif ev == "ticket_started":
            rec = _ensure_ticket(tickets, repo, tnum); att_n = _int(att) or (rec["attempts"] + 1); rec["attempts"] = max(rec["attempts"] + 1, att_n)
            if isinstance(d.get("scope"), list): rec["scope"] = tuple(x for x in d["scope"] if isinstance(x, str))
            if _s(d.get("taskType")) and not rec.get("labels_known"): rec["labels"], rec["labels_known"] = ["stage:todo", f"type:{d['taskType']}"], True
            att_s = f"ticket:{repo}#{tnum}:a{att_n}"; _register_run((repo, tnum), att_s, ts or 0.0, att_s, item, thr); refusal_hist.pop((repo, tnum), None)
        elif ev in ("enqueued", "attempt_started", "launched"):
            tk = (repo, tnum) if (repo and tnum is not None) else ((m.group(1), int(m.group(2))) if isinstance(att, str) and (m := _REQ_TICKET_RE.match(att)) else None)
            if tk is not None and raw.get("kind") not in ("gate", "review", "fix", "prereview") and (ev != "enqueued" or raw.get("kind") in (None, "build")):
                att_s = att if isinstance(att, str) else (f"ticket:{tk[0]}#{tk[1]}:a{att}" if _int(att) else None)
                hit = next((run_idx[k] for k in (("a", att_s), ("i", item), ("t", thr)) if k in run_idx), None)
                _register_run(tk, hit[1] if hit and hit[0] == tk else (att_s or (f"item:{item}" if item is not None else (f"thr:{thr}" if thr else f"seq:{idx}"))), ts or 0.0, att_s, item, thr)
        elif ev in ("attempt_ended", "job_ended", "thread_ended", "dropped", "launch_failed", "run_reaped", "dead_run_reported"):
            att_k = att if isinstance(att, str) else (f"ticket:{repo}#{tnum}:a{att}" if repo and tnum is not None and _int(att) else (_s(d.get("run_id")) if ev in ("run_reaped", "dead_run_reported") else None))
            hit = next((run_idx[k] for k in (("a", att_k), ("i", item), ("t", thr)) if k in run_idx), None)
            if hit is None and ev != "dead_run_reported" and repo and tnum is not None and att is None and item is None and thr is None and len(active_runs.get((repo, tnum), ())) == 1: hit = ((repo, tnum), next(iter(active_runs[(repo, tnum)])))
            if hit is not None and ev != "dead_run_reported": _retire_run(hit[0], hit[1])
            wtk = (hit[0][0].lower(), hit[0][1]) if hit else ((repo.lower(), tnum) if repo and tnum is not None else ((m.group(1).lower(), int(m.group(2))) if isinstance(att_k, str) and (m := _REQ_TICKET_RE.match(att_k)) else None))
            if wtk and raw.get("kind") in (None, "build") and not (isinstance(att_k, str) and att_k.startswith(("gate:", "fix:", "review:", "prereview:", "prereview-fix:", "vote:", "check:"))) and ((ev == "attempt_ended" and (_s(d.get("status")) or _s(d.get("outcome")) or "").lower() in ("failed", "cut")) or (ev == "run_reaped" and d.get("category") != "superseded" and d.get("reason") not in ("pr_merged", "ticket_closed", "newer_attempt", "head_moved")) or ev == "dead_run_reported"):
                wasted_runs.setdefault(wtk, set()).add((hit[1] if hit else (att_k or thr or f"{ev}:{idx}")).lower())
            if ev == "thread_ended" and thr:
                for k in [k for k, c in claims_active.items() if c.get("thread") == thr]: claims_active.pop(k, None)
        elif ev == "gate_verdict" and repo and pnum is not None and (v := _s(d.get("verdict"))): pr_verdict[(repo, pnum)] = v
        elif ev in ("pr_opened", "pr_head") and repo and pnum is not None: _put_pr(pr_state, _normalize_pr({**dict(d), "head": raw.get("head"), "ticket": tnum, "state": "open"}, repo=repo, pr_num=pnum)); known_refs[(repo, pnum)] = "open"
        elif ev == "pr_closed" and repo and pnum is not None: pr_state[(repo, pnum)] = {**pr_state.get((repo, pnum), {"repo": repo, "number": pnum, "merged": False, "partial": False}), "state": "closed"}; closed_prs.add((repo, pnum)); known_refs[(repo, pnum)] = "closed"
        elif ev in ("merged", "merged_outside_lane"):
            pr_rec = _put_pr(pr_state, _normalize_pr({**dict(d), "ticket": tnum, "state": "merged", "merged": True, "merged_at": d.get("merged_at") or ts}, repo=repo, pr_num=pnum, forced_merged=True))
            if (_s(d.get("verdict")) or pr_verdict.get((repo, pnum))) == "FAIL" and repo == "shyamsivakumar/mac-ops" and tnum is not None:
                pr_rec["loose_fail"] = True; rec = _ensure_ticket(tickets, repo, tnum, ["stage:todo"]); rec["labels_known"], rec["loose_requeues"] = True, rec.get("loose_requeues", 0) + 1
                if not any((l.get("name") if isinstance(l, Mapping) else l) == "stage:todo" for l in rec.get("labels") or ()): rec["labels"] = [l for l in (rec.get("labels") or ()) if not str(l).startswith("stage:")] + ["stage:todo"]
                _clear_runs((repo, tnum))
            closed_prs.add((repo, pnum)); known_refs[(repo, pnum)] = "merged"
            if tnum is not None: _drop_claims(repo, tnum)
        elif ev == "partial_merged":
            pr_state[(repo, pnum)] = {**pr_state.get((repo, pnum), {"repo": repo, "number": pnum}), "repo": repo, "number": pnum, "partial": True, "merged": True, "state": "merged", **({"ticket": tnum} if tnum is not None else {})}
            if tnum is not None: _clear_runs((repo, tnum))
        elif ev == "start_refused":
            reason, ev_pass, hist = str(d["reason"]), _int(d.get("pass")) or _int(d.get("first_pass")), refusal_hist.get((repo, tnum))
            if hist and hist.get("reason") == reason: hist.update({"count": hist.get("count", 1) + 1, "last_tick": tick_count, **({"last_pass": ev_pass} if ev_pass is not None else {})})
            else: hist = refusal_hist[(repo, tnum)] = {"reason": reason, "count": 1, "last_pass": ev_pass, "last_tick": tick_count, "parked": False}
            if d.get("parked") is True: hist["parked"], hist["parked_reason"] = True, reason
        elif ev == "ticket_parked":
            reason = str(d["reason"])
            hist = refusal_hist.setdefault((repo, tnum), {"reason": reason, "count": park_after, "last_pass": _int(d.get("pass")), "last_tick": tick_count, "parked": True})
            hist.update({"parked": True, "parked_reason": reason, "reason": reason, **({"count": max(hist.get("count", 0), cv)} if (cv := _int(d.get("consecutive"))) else {})})

    for i, rv in enumerate(_iter_vals(meta.get("runs")) or ()):
        if isinstance(rv, Mapping) and str(rv.get("status") or "running").lower() in ("running", "queued", "active", "starting", "preparing", "waiting") and rv.get("kind") not in ("gate", "review", "fix", "prereview") and (rr := _s(rv.get("repo"))) and (rt := _ticket_int(rv.get("ticket"))) is not None:
            _register_run((rr, rt), _s(rv.get("attempt")) or f"ext-run-{i}", _num(rv.get("ts")) or 0.0, _s(rv.get("attempt")), rv.get("item"), _s(rv.get("thread")))
    explicit_keys: set[tuple[str, int]] | None = None
    if (cand_src := meta["tickets"] if "tickets" in meta else (meta["candidates"] if "candidates" in meta else meta.get("issues"))) is not None:
        explicit_keys = set()
        if (cand_it := _iter_vals(cand_src)) is not None: explicit_keys.update(k for i, v in enumerate(cand_it) if (k := _merge_candidate(tickets, v, i, unknown)))
        else: unknown.append({"index": -1, "event": "candidates", "reason": "bad_candidates"})
    for pr_key in ("prs", "pulls", "open_prs", "merged_prs"):
        for raw_p in (_iter_vals(meta.get(pr_key)) or ()):
            if isinstance(raw_p, Mapping) and (norm := _normalize_pr(raw_p, forced_merged=(pr_key == "merged_prs"))): _put_pr(pr_state, norm)
    for i, c in enumerate(_iter_vals(meta.get("claims")) or ()):
        if isinstance(c, Mapping) and (r := _s(c.get("repo"))) and (tn := _ticket_int(c.get("ticket"))) is not None and isinstance(c.get("files"), (list, tuple)) and (cf := _narrowed(f for f in c["files"] if isinstance(f, str))):
            claims_active[_s(c.get("claim_id")) or f"ext-{i}"] = {"repo": r, "ticket": tn, "files": cf, "thread": _s(c.get("thread")), "ts": _num(c.get("ts")) or 0.0, "lease": _num(c.get("lease")), "expires_at": _num(c.get("expires_at"))}
    if isinstance(meta.get("ref_states"), Mapping): known_refs.update({(rk[0], rn): rv.lower() for rk, rv in meta["ref_states"].items() if isinstance(rk, tuple) and len(rk) == 2 and isinstance(rk[0], str) and (rn := _ticket_int(rk[1])) is not None and isinstance(rv, str)})

    eff_now, live_claims, pulls_by_ticket = now if now is not None else (last_ts if last_ts > 0 else None), [], {}
    for c in claims_active.values():
        if (c["repo"], c["ticket"]) in closed_tickets: continue
        if eff_now is not None:
            if isinstance(exp := c.get("expires_at"), float) and exp <= eff_now: continue
            if exp is None and c["ts"] > 0:
                tt = _split_labels(tr.get("labels") or ())[0]["type"] if (tr := tickets.get((c["repo"], c["ticket"]))) else []
                if c["ts"] + (c["lease"] if c["lease"] is not None else lease_limits.get(tt[0] if len(tt) == 1 else "", lease_limits.get("", DEFAULT_LEASE))) <= eff_now: continue
        live_claims.append(c)
    for p in pr_state.values():
        if (tn := _ticket_int(p.get("ticket"))) is not None: pulls_by_ticket.setdefault((p["repo"], tn), []).append(p)

    raw_l1 = meta["load1"] if "load1" in meta else meta.get("load")
    load1, load5, max_per_pass = _num(raw_l1), _num(meta.get("load5")), _int(meta.get("max_starts_per_pass"), 0)
    for raw_v, val, rsn in ((raw_l1, load1, "bad_load"), (meta.get("load5"), load5, "bad_load5"), (meta.get("max_starts_per_pass"), max_per_pass, "bad_max_starts_per_pass")):
        if raw_v is not None and val is None: return Ready((), (), (), (), (*unknown, {"index": -1, "event": None, "reason": rsn}))
    if max_per_pass is None and (load1 is not None or load5 is not None): max_per_pass = 1 if ((load1 is not None and load1 > 20) or (load5 is not None and load5 >= 28)) else 3
    max_builders_map, bad_cap_repos = {}, set()
    for src_mb in ({r: v["maxBuilders"] for r, v in repos_cfg.items() if "maxBuilders" in v}, meta["max_builders"] if isinstance(meta.get("max_builders"), Mapping) else {}):
        for r, mb in src_mb.items():
            if not isinstance(r, str): continue
            if (mv := _int(mb, 0)) is None: unknown.append({"index": -1, "event": "config", "reason": "bad_max_builders"}); bad_cap_repos.add(r)
            else: max_builders_map[r] = mv; bad_cap_repos.discard(r)

    kill_switch, hold_starts, frozen = bool(meta.get("kill_switch") or meta.get("dispatch_stopped")), bool(meta.get("hold_starts")), bool(meta.get("frozen"))
    raw_pt = meta.get("plan_tickets")
    plan_tickets = {x for x in (raw_pt if isinstance(raw_pt, Iterable) and not isinstance(raw_pt, (str, bytes)) else ()) if isinstance(x, int) and not isinstance(x, bool)}
    live_builders = lb if (lb := _int(meta.get("live_builders"), -math.inf)) is not None else (len(meta["watch"]) if isinstance(meta.get("watch"), (list, tuple, set)) else len(active_runs))
    used_slots, slot_cap = _int(meta.get("used_slots"), 0) if "used_slots" in meta else latest_slots.get("live"), next((v for cv in (meta.get("slot_cap"), meta.get("cap"), latest_slots.get("cap")) if (v := _int(cv, 0)) is not None), None)
    build_slots, build_cap = _int(meta.get("build_slots"), 0), next((v for cv in (meta.get("build_cap"), meta.get("build_limit")) if (v := _int(cv, 0)) is not None), None)
    starts, refusals, parked_actions, out_events, pass_seen, repo_started, batch_claims = [], [], [], [], [], {}, list(live_claims)

    def _refuse(repo: str, num: int, reason: str, category: str, *, labeled_parked: bool = False) -> None:
        hist = refusal_hist.get((repo, num))
        if labeled_parked or (hist and hist.get("parked") and hist.get("parked_reason") == reason):
            refusals.append(Refusal(repo, num, f"parked: {(hist.get('parked_reason') if hist else None) or reason}", "parked", log=False, consecutive=max(park_after, hist.get("count", park_after) if hist else park_after), park=False)); return
        cur = explicit_pass if explicit_pass is not None else (tick_count if tick_count > 0 else None)
        if hist and hist.get("reason") == reason:
            prev_p = hist.get("last_pass") if explicit_pass is not None else hist.get("last_tick", tick_count)
            cons, log_now = (hist.get("count", 1) + 1, False) if cur is None else ((max(1, hist.get("count", 1)), False) if prev_p == cur else ((hist.get("count", 1) + 1, False) if prev_p == cur - 1 else (1, True)))
        else: cons, log_now = 1, True
        should_park = (category in _PARKABLE) and (cons >= park_after)
        refusals.append(Refusal(repo, num, reason, category, log=log_now, consecutive=cons, park=should_park))
        comment = f"Parked by Harness: start refused {cons} passes in a row ({reason}). Fix the ticket and remove `{park_label}` to retry."
        if should_park: parked_actions.append(ParkAction(repo, num, reason, park_label, comment, cons))
        if log_now: out_events.append({"event": "start_refused", "repo": repo, "ticket": num, "data": {"reason": reason, "category": category, "consecutive": cons, "parked": should_park, **({"pass": explicit_pass} if explicit_pass is not None else {})}})
        elif should_park: out_events.append({"event": "ticket_parked", "repo": repo, "ticket": num, "data": {"reason": reason, "category": category, "label": park_label, "comment": comment, "consecutive": cons}})
        elif category in _PARKABLE and cur is not None and not (hist and hist.get("last_pass" if explicit_pass is not None else "last_tick") == cur): pass_seen.append([repo, num, reason])

    for (repo, num), rec in sorted(((k, tickets[k]) for k in tickets if explicit_keys is None or k in explicit_keys), key=lambda it: (it[1]["priority_override"] if isinstance(it[1].get("priority_override"), int) and not isinstance(it[1]["priority_override"], bool) else min((p for rp in _split_labels(it[1].get("labels") or ())[0]["priority"] if (p := _ascii_pos_int(rp)) is not None), default=999), it[0][1], it[0][0])):
        if rec.get("state") != "OPEN" and not rec.get("explicit"): continue
        groups, has_park_label = _split_labels(rec.get("labels") or ())
        if has_park_label: _refuse(repo, num, refusal_hist.get((repo, num), {}).get("parked_reason") or "labeled stage:parked", "parked", labeled_parked=True); continue

        comments, t_pulls = rec.get("comments") or (), list(pulls_by_ticket.get((repo, num), ())) + [p for p in (rec.get("pulls") or ()) if isinstance(p, Mapping)]
        if open_prs_t := [p for p in t_pulls if p.get("state") == "open"]: _refuse(repo, num, f"open pull request #{max(open_prs_t, key=lambda p: (_parse_iso(p.get('createdAt')) or 0.0, _ticket_int(p.get('number')) or 0))['number']} already references this issue", "open_pr"); continue
        restart_ts, closed_via = _restart_ts(comments), {int(m.group(1)) for c in comments if isinstance(c, Mapping) for m in _CLOSE_PASS_RE.finditer(str(c.get("body") or ""))}
        if blocking_merged := [p for p in t_pulls if p.get("merged") and not p.get("partial") and not (restart_ts is not None and (m_at := _parse_iso(p.get("mergedAt"))) is not None and m_at <= restart_ts) and not (p.get("loose_fail") and rec.get("loose_requeues", 0) <= MAX_LOOSE_REQUEUES) and not (isinstance(p.get("files"), list) and p["files"] and not any(_delivers(f) for f in p["files"] if isinstance(f, str)) and (_ticket_int(p.get("number")) or -1) not in closed_via)]:
            _refuse(repo, num, f"already merged via #{max(blocking_merged, key=lambda p: (_parse_iso(p.get('mergedAt')) or 0.0, _ticket_int(p.get('number')) or 0))['number']}; close the issue", "already_merged"); continue
        if groups["hold"]: _refuse(repo, num, f"on hold ({HOLD_LABEL}); only Shyam clears it", "hold"); continue
        if rec.get("state") != "OPEN": _refuse(repo, num, f"issue is {str(rec.get('state', 'closed')).lower()}", "closed"); continue

        if (rcfg := repos_cfg.get(repo)) is None and meta.get("strict_repos"): _refuse(repo, num, f"repo {repo} is not configured", "repo_unconfigured"); continue
        rcfg = rcfg or {}
        if "key" in rcfg and rcfg["key"] is None: _refuse(repo, num, f"repo {repo} has no key configured", "key"); continue
        if (title := _s(rec.get("title"))) and (rkey := _s(rcfg.get("key"))):
            if not (km := _TITLE_KEY_RE.match(title)): _refuse(repo, num, "missing key in title", "key"); continue
            if km.group(1) != rkey: _refuse(repo, num, f"key prefix {km.group(1)} does not match repo key {rkey}", "key"); continue
            rec["key"] = km.group(0)

        gt, gs, gp, gb, gr = groups["type"], groups["stage"], groups["priority"], groups["builder"], groups["reviewer"]
        if lbl_err := (
            ("missing type label", "type_label") if not gt else (f"needs exactly one type label, found {len(gt)}", "type_label") if len(gt) != 1 else (f"unknown type label {gt[0]}", "type_label") if gt[0] not in valid_types
            else (f"needs exactly one stage label, found {len(gs)}", "stage_label") if len(gs) != 1 else (f"unknown stage label {gs[0]}", "stage_label") if gs[0] not in valid_stages
            else (f"more than one {bf[0]} label: {', '.join(bf[1])}", "label") if (bf := next(((f, groups[f]) for f in ("priority", "builder", "reviewer") if len(groups[f]) > 1), None))
            else (f"unknown priority label {gp[0]}", "label") if gp and gp[0] not in valid_prios else (f"unknown builder alias {gb[0]}", "label") if valid_builders is not None and gb and gb[0] not in valid_builders
            else (f"unknown reviewer alias {gr[0]}", "label") if valid_reviewers is not None and gr and gr[0] not in valid_reviewers else None
        ): _refuse(repo, num, lbl_err[0], lbl_err[1]); continue

        if isinstance(rec.get("body"), str):
            if bad_secs := {s: v for s, v in template_status(rec["body"], template_secs, open_only_secs).items() if v != "ok"}: _refuse(repo, num, "template sections " + ", ".join(f"{s} ({v})" for s, v in bad_secs.items()), "template"); continue
        elif rec.get("template_ok") is not True: _refuse(repo, num, "template incomplete", "template"); continue

        b_reason, b_cat, stack = _check_blockers(repo, num, rec, rcfg, closed_tickets, closed_prs, known_refs, key_map, pulls_by_ticket)
        if b_reason and b_cat: _refuse(repo, num, b_reason, b_cat); continue
        if "*" in corrupt_repos or repo in corrupt_repos: _refuse(repo, num, "claim or run state unreadable", "unreadable_state"); continue
        if (runs_t := active_runs.get((repo, num))) and any(eff_now is None or r["ts"] <= 0 or (eff_now - r["ts"]) < SIDE_EFFECT_WINDOW or r.get("att") for r in runs_t.values()): _refuse(repo, num, f"already active ({next((r.get('att') for r in runs_t.values() if r.get('att')), 'in flight')})", "active"); continue
        wc = len(wasted_runs.get((repo.lower(), num), ()))
        if not rec.get("fresh") and not t_pulls and ((meta.get("enforce_attempt_cap") and rec.get("attempts", 0) >= MAX_ATTEMPTS_WITHOUT_PR) or wc >= MAX_ATTEMPTS_WITHOUT_PR): _refuse(repo, num, f"{wc} wasted runs ended without a pull request" if wc >= MAX_ATTEMPTS_WITHOUT_PR else f"{rec['attempts']} attempts ended without a pull request", "attempts_cap"); continue

        if raw_scope := rec.get("scope"): scope = _narrowed(raw_scope)
        elif isinstance(rec.get("body"), str):
            if not _extract_scope_entries(rec["body"]): _refuse(repo, num, "scope_missing", "scope_missing"); continue
            scope = _narrowed(_extract_scope(rec["body"]))
        else: scope = ()
        if ov := next(((c["ticket"], sf) for c in batch_claims if c["repo"] == repo and c["ticket"] != num for sf in scope for cf in c["files"] if _overlaps(sf, cf)), None): _refuse(repo, num, f"overlaps #{ov[0]} on {ov[1]}", "claim_overlap"); continue
        own_hot = {h for h in (p.removeprefix("./") for p in (rcfg.get("hotFiles") or ())) if any(h == sf.removeprefix("./") or (sf.endswith("/") and h.startswith(sf)) for sf in scope)}
        if own_hot and (hh := next(((pf.removeprefix("./"), p["number"]) for p in pr_state.values() if p["repo"] == repo and p.get("state") == "open" and p.get("ticket") != num for pf in (p.get("files") or ()) if isinstance(pf, str) and pf.removeprefix("./") in own_hot), None)): _refuse(repo, num, f"hot file {hh[0]} is changed by open PR #{hh[1]}", "hot_file"); continue

        mb, ra, ns = max_builders_map.get(repo), sum(1 for r, _ in active_runs if r == repo) + repo_started.get(repo, 0), len(starts)
        if cap_err := (
            ("frozen (non-plan ticket)", "frozen") if frozen and num not in plan_tickets else (f"{repo} maxBuilders config invalid", "unreadable_state") if repo in bad_cap_repos
            else (f"{repo} builders are paused (maxBuilders=0)", "paused") if mb == 0 else ("dispatch stopped or kill switch on", "load") if kill_switch else ("starts held", "load") if hold_starts
            else (f"load5 {load5:.1f} >= 40", "load") if load5 is not None and load5 >= 40 else (f"load {load1:.1f} > 20 with {live_builders + ns} live builders", "load") if load1 is not None and load1 > 20 and (live_builders + ns) >= 6
            else (f"per-pass start cap reached ({max_per_pass})", "load") if max_per_pass is not None and ns >= max_per_pass
            else (f"slots full ({used_slots + ns}/{slot_cap})", "load") if slot_cap is not None and used_slots is not None and (used_slots + ns) >= slot_cap
            else (f"build slots full ({build_slots + ns}/{build_cap})", "load") if build_cap is not None and build_slots is not None and (build_slots + ns) >= build_cap
            else (f"{repo} maxBuilders={mb} reached ({ra})", "load") if mb is not None and mb > 0 and ra >= mb else None
        ): _refuse(repo, num, cap_err[0], cap_err[1]); continue

        starts.append(StartCandidate(repo, num, _s(rec.get("key")), rec.get("attempts", 0) + 1, po if isinstance(po := rec.get("priority_override"), int) and not isinstance(po, bool) else (_ascii_pos_int(gp[0]) if gp else None), gt[0], scope, stack[1] if stack else None, stack[0] if stack else None))
        repo_started[repo] = repo_started.get(repo, 0) + 1
        if scope: batch_claims.append({"repo": repo, "ticket": num, "files": scope})

    if pass_seen: out_events.append({"event": "start_pass", "data": {"checkpoint": True, "seen": pass_seen, **({"pass": explicit_pass} if explicit_pass is not None else {"tick": tick_count})}})
    return Ready(tuple(starts), tuple(refusals), tuple(parked_actions), tuple(out_events), tuple(unknown))
