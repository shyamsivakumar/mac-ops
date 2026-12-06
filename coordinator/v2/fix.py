"""Pure fixer decision from journal events alone (Harness v2 FR5)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import re
from typing import Any, NamedTuple

from coordinator.v2 import gate

GATE_ROUND_CAP = 3
KEEP_FIXING_LABEL = "gate:keep-fixing"
BRIEF_LIMIT = 6000
OPEN_FINDINGS_NONE = "Open critical or major findings: none"

_PR_REF = re.compile(r"^([^/\s#]+/[^/\s#]+)#([1-9][0-9]*)(?:@([0-9a-fA-F]{7,40}))?$")
_JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
_FINDING_LINE = re.compile(r"\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)")
_CODE_LOC = re.compile(r"(?:^|[\s(`'\"])(?!https?://)(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+|[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|sh|bash|zsh|json|md|yml|yaml|toml|go|rs|swift|tla|cfg|ini|txt|c|cc|cpp|h|hpp|rb|java|kt|sql|html|css|plist)):\d+(?:[–—-]\d+)?")
_REPO_ACCESS = re.compile(r"(?:could not resolve to a repository|(?:remote|fatal|gh|graphql|error):\s*(?:repository\b[^\n]*\bnot found|[^\n]*\brepository not found)|could not read username|resource not accessible by integration|permission denied\s*\(publickey\)|permission denied to\s+\S+|(?:cannot|could not|unable to)\s+(?:read|access)\s+(?:the\s+)?(?:repo(?:sitory)?|origin\b|github\b))", re.I)
_TRANSIENT_NET = re.compile(r"\b(?:timed?\s+out|timeout|connection\s+(?:refused|reset|closed)|econnreset|etimedout|rate\s+limit|too\s+many\s+requests|abuse\s+detection|http\s*(?:429|50[0234]))\b", re.I)

_KNOWN_FIX = frozenset({"fix", "fix_sent", "fix_resent", "fix_idle", "fix_skipped_owned", "owner_grace_expired", "round_cap", "round_cap_extended", "gate_cap_waived", "repo_access_blocked", "repo_access_alert_failed", "recut", "conflict_sent", "resend", "background_wake_resend"})
_FIX_WORDS = ("fix", "round_cap", "repo_access", "recut", "owner_grace")
_FIX_TARGET_EVS = frozenset({"fix", "fix_sent", "fix_resent", "fix_idle", "fix_skipped_owned", "owner_grace_expired", "round_cap", "round_cap_extended", "gate_cap_waived", "repo_access_blocked", "recut"})
_VERDICT_EVS, _MERGED_EVS = frozenset({"gate", "gate_verdict", "review"}), frozenset({"merged", "merged_outside_lane", "partial_merged"})
_HEAD_EVS = _KNOWN_FIX | _VERDICT_EVS | _MERGED_EVS | frozenset({"gate_queued", "gate_finding", "gate_skipped", "enqueued", "attempt_started", "launched", "prereview_findings", "prereview_queued", "prereview_skipped", "scope_checked", "scope_to_builder", "proof_run", "merge_intent", "merge_held", "merge_hold"})
_KNOWN_JOURNAL_EVS = _HEAD_EVS | frozenset({
    "after_launch_failed", "alarm_raised", "alarm_withdrawn", "approval_wait_ended", "approval_wait_started",
    "assigned", "attempt_ended", "auto_release", "auto_release_blocked", "auto_release_config_error",
    "auto_release_preflight_failed", "auto_release_reconciled", "auto_release_reported", "auto_release_rollback_started",
    "auto_release_skipped", "auto_release_started", "auto_release_verified", "auto_revert", "backstop_catch",
    "board_cli", "board_refused", "canary_verdict", "card_stopped", "cell_rule_shadow", "claim",
    "claim_lease_learned", "claim_released", "close_failed", "dead_run_reported", "decision", "decision_answered",
    "decision_cleared", "decision_expired", "decision_queue_cleared", "decision_queue_fallback",
    "decision_queue_fallback_failed", "decision_queued", "decision_raised", "decision_shown", "dispatch_overrun",
    "dropped", "experiment_needs_click", "experiment_promoted", "experiment_promotion_refused", "experiment_undone",
    "floor_topup", "gate_score_dropped", "inbox_run_failed", "inbox_would_wake", "incident_poll_failed",
    "install_verified", "issue_already_closed", "job_ended", "launch_failed", "learner_tick", "limit_learned",
    "main_refresh_fetch_timeout", "merge_health_needs_review", "merge_health_probe", "merge_health_unreadable",
    "older_heads", "placement", "proof_fetch_failed", "proof_rescoped", "provider_blocked", "provider_exhausted",
    "provider_probe_failed", "provider_rate_limited", "provider_unblocked", "queue_fallback", "refused",
    "reviewer_token_missing", "route_observed", "run_early_end", "run_reaped", "scope_read_failed", "slots",
    "stack_base_unreadable", "stack_prepared", "start_deferred", "start_refused", "thread_archived", "thread_ended",
    "ticket_abandoned", "ticket_closed", "ticket_opened", "ticket_started", "verdict_block_missing",
    "verify_fix_result", "wait_cycle_broken", "wait_source_unreadable", "worker_timeout",
})
_SEVS = frozenset({"critical", "major", "minor"})


class Decision(NamedTuple):
    action: str
    reason: str
    brief: str | None
    head: str | None
    rounds: int
    findings: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]


def _s(v: Any) -> str | None:
    return v if isinstance(v, str) and v.strip() else None


def _pos_int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def _item_key(v: Any) -> int | str | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip():
        return v
    return None


def _is_iter(v: Any) -> bool:
    return isinstance(v, Iterable) and not isinstance(v, (str, bytes))


def _extract_events(state: Any) -> tuple[list[Any], Any, bool]:
    if isinstance(state, Mapping):
        for key in ("events", "rows"):
            if _is_iter(state.get(key)):
                return list(state[key]), state, True
        return [], state, False
    if not isinstance(state, (str, bytes)):
        raw = getattr(state, "events", None)
        if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)):
            return list(raw), state, True
        if isinstance(state, Iterable):
            return list(state), None, True
    return [], None, False


def _parse_pr(pr: Any) -> dict[str, Any] | None:
    if isinstance(pr, str):
        m = _PR_REF.fullmatch(pr.strip())
        return {"repo": m.group(1), "pr": int(m.group(2)), "head": m.group(3)} if m else None
    if isinstance(pr, tuple) and len(pr) in (2, 3):
        repo, num = _s(pr[0]), _pos_int(pr[1])
        head = _s(pr[2]) if len(pr) == 3 and pr[2] is not None else None
        if repo and "/" in repo and num is not None and (len(pr) == 2 or pr[2] is None or head is not None):
            return {"repo": repo, "pr": num, "head": head}
        return None
    is_map = isinstance(pr, Mapping)
    def get(k: str, d: Any = None) -> Any:
        return pr.get(k, d) if is_map else getattr(pr, k, d)
    repo = _s(get("repo"))
    raw_num = get("pr") if (is_map and "pr" in pr) or hasattr(pr, "pr") else get("number")
    num = _pos_int(raw_num)
    if not repo or "/" not in repo or num is None:
        return None
    bm = get("builder_models", ())
    return {
        "repo": repo, "pr": num,
        "head": _s(get("head") or get("headRefOid")),
        "base": _s(get("base") or get("baseRefName")),
        "labels": get("labels"), "build": _s(get("build")), "owned": bool(get("owned", False)),
        "state": (_s(get("state")) or "").upper() or None,
        "round_cap": _pos_int(get("round_cap") if get("round_cap") is not None else get("cap")),
        "builder_thread": _s(get("builder_thread")),
        "builder_models": bm if _is_iter(bm) else (),
    }


def _has_keep_fixing(labels: Any) -> bool:
    return _is_iter(labels) and any((x.get("name") if isinstance(x, Mapping) else x) == KEEP_FIXING_LABEL for x in labels)


def _parse_reply_findings(reply: str) -> tuple[list[dict[str, Any]], bool]:
    for raw in reversed(_JSON_BLOCK.findall(reply)):
        try:
            p = json.loads(raw)
        except ValueError:
            continue
        if (isinstance(p, Mapping) and p.get("verdict") in ("PASS", "FAIL") and isinstance(p.get("findings"), list)
                and all(isinstance(f, Mapping) and all(isinstance(f.get(k), str) for k in ("severity", "path", "text")) for f in p["findings"])):
            return [dict(f) for f in p["findings"]], True
    return [{"severity": s.lower(), "path": p, "line": int(ln), "text": t.strip()} for s, p, ln, t in _FINDING_LINE.findall(reply)], False


def _merge_findings(itemized: list[dict[str, Any]], from_reply: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any, Any, str]] = set()
    for f in (*itemized, *from_reply):
        sev = f.get("severity")
        path = _s(f.get("path")) or (str(f["paths"][0]) if isinstance(f.get("paths"), list) and f["paths"] else None)
        line = f.get("line") if isinstance(f.get("line"), int) and not isinstance(f.get("line"), bool) else None
        norm = " ".join(str(f.get("text") or "").strip().lower().split())
        key = (sev, path, line, norm)
        if key not in seen:
            seen.add(key)
            merged.append(f)
    return merged


def _no_open_in_reply(reply: str, head: str, findings: list[dict[str, Any]], structured: bool) -> bool:
    lines = [ln.rstrip() for ln in reply.splitlines() if ln.strip()]
    has_check = f"CHECK: PASS {head}" in lines and not any(ln.startswith("CHECK: FAIL") for ln in lines)
    return has_check and ((structured and not findings) or lines[-2:] == [OPEN_FINDINGS_NONE, "VERDICT: FAIL"])


def _repo_access_text_hit(findings: Iterable[Mapping[str, Any]], reply: str | None) -> bool:
    flist = list(findings)
    joined = "\n".join(t for t in ([str(f.get("text") or "") for f in flist] or ([reply] if reply else [])) if t.strip())
    if not joined or _CODE_LOC.search(joined) or _TRANSIENT_NET.search(joined):
        return False
    if flist and any(f.get("path") and f.get("line") for f in flist):
        return False
    return bool(_REPO_ACCESS.search(joined))


def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping):
        return None, {}, "not_a_mapping"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None:
        return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping):
        return ev, {}, "bad_data"
    d: Mapping[str, Any] = data or {}
    if raw.get("item") is not None and _item_key(raw.get("item")) is None:
        return ev, d, "bad_item"
    if any(w in ev for w in _FIX_WORDS) and ev not in _KNOWN_FIX:
        return ev, d, "unknown_fix_event"
    if ev not in _KNOWN_JOURNAL_EVS:
        return ev, d, "unknown_event"
    if ev == "gate_finding":
        sev = d.get("severity")
        if sev is not None and (not isinstance(sev, str) or sev not in _SEVS):
            return ev, d, "bad_finding_severity"
        if ("text" in d and d["text"] is not None and not isinstance(d["text"], str)) or ("paths" in d and d["paths"] is not None and not isinstance(d["paths"], list)):
            return ev, d, "bad_finding_payload"
    elif ev == "round_cap" and "reviews" in d and d["reviews"] is not None and _pos_int(d["reviews"]) is None:
        return ev, d, "bad_round_cap_payload"
    if ev in _FIX_TARGET_EVS and (not _s(raw.get("repo")) or _pos_int(raw.get("pr")) is None):
        return ev, d, "bad_fix_target"
    if ev in _KNOWN_FIX and raw.get("pr") is not None and _pos_int(raw.get("pr")) is None:
        return ev, d, "bad_fix_target"
    return ev, d, None


def _state_pr_head(meta: Any, repo: str, pr_num: int) -> str | None:
    prs = meta.get("prs") if isinstance(meta, Mapping) else getattr(meta, "prs", None)
    if not isinstance(prs, Mapping):
        return None
    row = prs.get((repo, pr_num)) or prs.get(f"{repo}#{pr_num}")
    return _s(row.get("head") or row.get("headRefOid")) if isinstance(row, Mapping) else _s(getattr(row, "head", None))


def _state_round_cap(meta: Any) -> int | None:
    if isinstance(meta, Mapping):
        return _pos_int(meta.get("round_cap") if "round_cap" in meta else meta.get("cap"))
    return _pos_int(getattr(meta, "round_cap", None))


def _format_brief(repo: str, pr_num: int, head: str, rounds: int, cap: int, reason: str,
                  blocking: tuple[dict[str, Any], ...], reply: str | None, fail_class: str | None) -> str:
    header = (f"Fixer brief for {repo}#{pr_num} at {head} (round {rounds}/{cap}, reason: {reason}).\n"
              "Fix every critical and major finding below (skip minors), run the repo check, push, "
              "and update `Builder check: PASS <new head>` in the PR body.")
    parts: list[str] = []
    for idx, f in enumerate(blocking, 1):
        path = _s(f.get("path")) or (str(f["paths"][0]) if isinstance(f.get("paths"), list) and f["paths"] else None)
        line = f.get("line") if isinstance(f.get("line"), int) and not isinstance(f.get("line"), bool) else None
        loc = f" {path}:{line}" if path and line is not None else (f" {path}" if path else "")
        suffix = f" (fixed when: {fw})" if (fw := _s(f.get("fixed_when"))) else ""
        parts.append(f"{idx}. [{f.get('severity') or 'finding'}]{loc} {str(f.get('text') or '').strip()}{suffix}".strip())
    body = "\n".join(parts) if parts else (reply.strip() if reply else f"Gate returned FAIL (class: {fail_class or 'unknown'}); no itemized gate_finding rows recorded.")
    return header + "\n\n" + (body[-BRIEF_LIMIT:] if len(body) > BRIEF_LIMIT else body)


def decide(state: Any, pr: Any) -> Decision:
    events, meta, state_ok = _extract_events(state)
    if not state_ok:
        return Decision("wait", "invalid_state", None, None, 0, (), ())
    target = _parse_pr(pr)
    if target is None:
        return Decision("wait", "invalid_pr", None, None, 0, (), ())

    repo, pr_num = target["repo"], target["pr"]
    cap = target.get("round_cap") or _state_round_cap(meta) or GATE_ROUND_CAP
    unk: list[dict[str, Any]] = []
    safe_events: list[Any] = []
    safe_idx_map: list[int] = []
    latest_head: str | None = None
    pr_merged, round_cap_floor = False, 0
    merged_heads: set[str] = set()
    failed_heads: set[str] = set()
    waived_heads: set[str] = set()
    extended_heads: set[str] = set()
    recut_heads: set[str] = set()
    access_blocked_heads: set[str] = set()
    owned_heads: set[str] = set()
    idle_exhausted: set[str] = set()
    head_findings: dict[str, list[dict[str, Any]]] = {}
    head_verdict_meta: dict[str, dict[str, Any]] = {}
    attempts: dict[str, list[dict[str, Any]]] = {}
    by_item: dict[int | str, dict[str, Any]] = {}
    by_thread: dict[str, dict[str, Any]] = {}
    by_att: dict[str, dict[str, Any]] = {}

    def register_attempt(h: str, item: int | str | None, thr: str | None, att: str | None, is_resend: bool) -> None:
        rec: dict[str, Any] | None = None
        if item is not None:
            rec = by_item.get(item)
            if rec is None and att is not None:
                cand = by_att.get(att)
                if cand is not None and cand.get("item") is None and cand["head"] == h:
                    rec = cand
        elif att is not None:
            rec = by_att.get(att)
        elif thr is not None:
            cand = by_thread.get(thr)
            if cand is not None and cand["status"] == "active" and cand["head"] == h:
                rec = cand
        if rec is None:
            rec = {"status": "active", "resend": is_resend, "head": h, "item": item, "att": att}
            attempts.setdefault(h, []).append(rec)
        else:
            rec["resend"] = rec["resend"] or is_resend
            if item is not None and rec.get("item") is None:
                rec["item"] = item
            if att is not None and rec.get("att") is None:
                rec["att"] = att
        if item is not None: by_item[item] = rec
        if att is not None: by_att[att] = rec
        if thr is not None: by_thread[thr] = rec

    def mark_attempt(status: str, item: int | str | None, thr: str | None, att: str | None, fb: str | None = None) -> None:
        rec: dict[str, Any] | None = None
        if item is not None:
            rec = by_item.get(item)
        elif att is not None:
            rec = by_att.get(att)
        elif thr is not None:
            rec = by_thread.get(thr)
        elif fb is not None:
            for cand in reversed(attempts.get(fb, ())):
                if cand["status"] == "active":
                    rec = cand
                    break
        if rec is not None and (status == "dropped" or rec["status"] == "active"):
            rec["status"] = status

    for idx, raw in enumerate(events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None:
            unk.append({"index": idx, "event": ev, "reason": err}); continue
        safe_events.append(raw)
        safe_idx_map.append(idx)
        r_repo, r_pr, r_head = raw.get("repo"), _pos_int(raw.get("pr")), _s(raw.get("head"))
        thr, item, att, kind = _s(raw.get("thread")), _item_key(raw.get("item")), _s(raw.get("attempt")), raw.get("kind")
        same_pr = r_repo == repo and r_pr == pr_num
        if same_pr and r_head and ev in _HEAD_EVS:
            latest_head = r_head

        if ev == "dropped":
            mark_attempt("dropped", item, thr, att, r_head if same_pr and kind in ("fix", "continue") else None); continue
        if ev in ("attempt_ended", "job_ended", "thread_ended"):
            mark_attempt("ended", item, thr, att, r_head if same_pr and kind in ("fix", "continue") else None); continue
        if not same_pr: continue

        if ev in _MERGED_EVS:
            pr_merged = True
            if r_head: merged_heads.add(r_head)
        elif ev == "gate_cap_waived" and r_head: waived_heads.add(r_head)
        elif ev == "round_cap_extended" and r_head: extended_heads.add(r_head)
        elif ev == "recut" and r_head: recut_heads.add(r_head)
        elif ev == "repo_access_blocked" and r_head: access_blocked_heads.add(r_head)
        elif ev == "fix_skipped_owned" and r_head: owned_heads.add(r_head)
        elif ev == "owner_grace_expired" and r_head: owned_heads.discard(r_head)
        elif ev == "fix_idle" and r_head: idle_exhausted.add(r_head)
        elif ev == "round_cap":
            if (rc := _pos_int(d.get("reviews"))) is not None and rc > round_cap_floor: round_cap_floor = rc
        elif ev == "gate_finding" and r_head:
            head_findings.setdefault(r_head, []).append({
                "severity": d.get("severity"), "path": _s(d.get("path")),
                "paths": list(d["paths"]) if isinstance(d.get("paths"), list) else [],
                "line": d.get("line") if isinstance(d.get("line"), int) and not isinstance(d.get("line"), bool) else None,
                "text": str(d.get("text") or ""), "fixed_when": _s(d.get("fixed_when")), "mode": _s(d.get("mode")),
            })
        elif ev in _VERDICT_EVS and kind != "prereview" and r_head:
            reply = next((d[f] for f in ("reply", "text", "lines") if f in d and isinstance(d[f], str)), None)
            decl, fail_cls = d.get("verdict"), _s(d.get("class"))
            parsed = gate.parse_reply(reply, r_head) if reply is not None else None
            if (parsed == "FAIL") or (decl == "FAIL" and parsed != "PASS" and fail_cls != "minor_only"):
                failed_heads.add(r_head)
            head_verdict_meta[r_head] = {"class": fail_cls, "reply": reply, "verdict": decl}
        elif ev in ("fix", "fix_sent", "fix_resent") and r_head:
            is_resend = ev == "fix_resent" or (ev == "fix" and (d.get("reason") == "idle_resend" or d.get("resend") is True or d.get("suffix") == "resend"))
            if not is_resend: failed_heads.add(r_head)
            register_attempt(r_head, item, thr, att, is_resend)
        elif ev in ("enqueued", "attempt_started", "launched") and r_head:
            if kind == "fix" or (kind == "continue" and d.get("suffix") == "resend"):
                register_attempt(r_head, item, thr, att, kind == "continue" and d.get("suffix") == "resend")

    head = target.get("head") or _state_pr_head(meta, repo, pr_num) or latest_head
    if head is None:
        return Decision("wait", "no_head", None, None, max(len(failed_heads), round_cap_floor), (), tuple(unk))

    gate_dec = gate.decide(safe_events, repo, pr_num, head, base=target.get("base"),
                           builder_thread=target.get("builder_thread"), builder_models=target.get("builder_models", ()))
    seen_idx = {u["index"] for u in unk}
    for u in gate_dec.unknown:
        orig_idx = safe_idx_map[u["index"]] if isinstance(u.get("index"), int) and 0 <= u["index"] < len(safe_idx_map) else u.get("index")
        if orig_idx not in seen_idx:
            seen_idx.add(orig_idx)
            unk.append({**u, "index": orig_idx})
    unk.sort(key=lambda u: u["index"] if isinstance(u.get("index"), int) else -1)
    unk_tuple = tuple(unk)

    if gate_dec.verdict == "FAIL":
        failed_heads.add(head)

    non_blocking: set[str] = set()
    for h in failed_heads:
        itemized = head_findings.get(h, [])
        rep = head_verdict_meta.get(h, {}).get("reply")
        rfs, rstruct = _parse_reply_findings(rep) if rep else ([], False)
        combined = _merge_findings(itemized, rfs)
        if combined:
            if all(f.get("severity") == "minor" for f in combined):
                non_blocking.add(h)
        elif rep and _no_open_in_reply(rep, h, rfs, rstruct):
            non_blocking.add(h)
    rounds = max(len(failed_heads - non_blocking), round_cap_floor)

    if target.get("state") == "CLOSED": return Decision("wait", "pr_closed", None, head, rounds, (), unk_tuple)
    if target.get("state") == "MERGED" or pr_merged or head in merged_heads: return Decision("wait", "pr_merged", None, head, rounds, (), unk_tuple)
    if gate_dec.verdict == "PASS": return Decision("wait", "gate_passed", None, head, rounds, (), unk_tuple)
    if gate_dec.verdict == "running": return Decision("wait", "gate_running", None, head, rounds, (), unk_tuple)
    if gate_dec.verdict == "SPLIT": return Decision("give-up", "gate_split", None, head, rounds, (), unk_tuple)

    vmeta = head_verdict_meta.get(head, {})
    reply, fail_class = vmeta.get("reply"), vmeta.get("class")
    itemized = list(head_findings.get(head, ()))
    reply_findings, structured = _parse_reply_findings(reply) if reply else ([], False)
    raw_findings = _merge_findings(itemized, reply_findings)
    if fail_class == "minor_only" or (raw_findings and all(f.get("severity") == "minor" for f in raw_findings)):
        return Decision("wait", "minor_only", None, head, rounds, (), unk_tuple)
    if reply and not raw_findings and _no_open_in_reply(reply, head, reply_findings, structured):
        return Decision("wait", "no_open_findings", None, head, rounds, (), unk_tuple)
    if gate_dec.verdict != "FAIL":
        return Decision("wait", "no_verdict", None, head, rounds, (), unk_tuple)

    blocking = tuple(f for f in raw_findings if f.get("severity") != "minor")
    if head in recut_heads: return Decision("give-up", "recut", None, head, rounds, blocking, unk_tuple)
    if head in access_blocked_heads or _repo_access_text_hit(blocking, reply):
        return Decision("give-up", "repo_access_blocked", None, head, rounds, blocking, unk_tuple)

    waived = (head in waived_heads) or _has_keep_fixing(target.get("labels"))
    extended = (rounds == cap) and (head in extended_heads)
    if rounds >= cap and not waived and not extended:
        return Decision("give-up", "round_cap", None, head, rounds, blocking, unk_tuple)
    if head in owned_heads or target.get("build") == "here" or target.get("owned"):
        return Decision("wait", "owned_by_live_builder", None, head, rounds, blocking, unk_tuple)

    head_atts = attempts.get(head, [])
    if any(a["status"] == "active" for a in head_atts):
        return Decision("wait", "fix_in_flight", None, head, rounds, blocking, unk_tuple)
    if head in idle_exhausted or any(a["resend"] and a["status"] in ("ended", "dropped") for a in head_atts):
        return Decision("give-up", "fix_idle_exhausted", None, head, rounds, blocking, unk_tuple)
    reason = ("idle_resend" if any(not a["resend"] and a["status"] == "ended" for a in head_atts)
              else "dropped_retry" if (head_atts and all(a["status"] == "dropped" for a in head_atts))
              else "round_cap_waived" if (rounds >= cap and waived)
              else "round_cap_extended" if (rounds >= cap and extended)
              else "failed_gate")
    brief = _format_brief(repo, pr_num, head, rounds, cap, reason, blocking, reply, fail_class)
    return Decision("send-fix", reason, brief, head, rounds, blocking, unk_tuple)
