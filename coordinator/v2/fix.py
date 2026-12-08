"""Pure fixer decision from journal events alone (Harness v2 FR5)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import re
from typing import Any, NamedTuple

from coordinator.v2 import gate

GATE_ROUND_CAP, KEEP_FIXING_LABEL, BRIEF_LIMIT, OPEN_FINDINGS_NONE = 3, "gate:keep-fixing", 6000, "Open critical or major findings: none"

_PR_REF = re.compile(r"^([^/\s#]+/[^/\s#]+)#([1-9][0-9]*)(?:@([0-9a-fA-F]{7,40}))?$")
_JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
_FINDING_LINE = re.compile(r"\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)")
_CODE_LOC = re.compile(r"(?:^|[\s(`'\"])(?!https?://)(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+|[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|sh|bash|zsh|json|md|yml|yaml|toml|go|rs|swift|tla|cfg|ini|txt|c|cc|cpp|h|hpp|rb|java|kt|sql|html|css|plist)):\d+(?:[–—-]\d+)?")
_REPO_ACCESS = re.compile(r"(?:could not resolve to a repository|(?:remote|fatal|gh|graphql|error):\s*(?:repository\b[^\n]*\bnot found|[^\n]*\brepository not found)|could not read username|resource not accessible by integration|permission denied\s*\(publickey\)|permission denied to\s+\S+|(?:cannot|could not|unable to)\s+(?:read|access)\s+(?:the\s+)?(?:repo(?:sitory)?|origin\b|github\b))", re.I)
_TRANSIENT_NET = re.compile(r"\b(?:timed?\s+out|timeout|connection\s+(?:refused|reset|closed)|econnreset|etimedout|rate\s+limit|too\s+many\s+requests|abuse\s+detection|http\s*(?:429|50[0234]))\b", re.I)

_FIX_TARGET_EVS = frozenset("fix fix_sent fix_resent fix_idle fix_skipped_owned owner_grace_expired round_cap round_cap_extended gate_cap_waived repo_access_blocked recut".split())
_KNOWN_FIX = _FIX_TARGET_EVS | frozenset(("repo_access_alert_failed", "conflict_sent", "resend", "background_wake_resend"))
_FIX_WORDS, _VERDICT_EVS, _MERGED_EVS, _SEVS = ("fix", "round_cap", "repo_access", "recut", "owner_grace"), frozenset(("gate", "gate_verdict", "review")), frozenset(("merged", "merged_outside_lane", "partial_merged")), frozenset(("critical", "major", "minor"))
_FLAG_EVS = frozenset(("gate_cap_waived", "round_cap_extended", "recut", "repo_access_blocked", "fix_skipped_owned", "fix_idle"))
_HEAD_EVS = _KNOWN_FIX | _VERDICT_EVS | _MERGED_EVS | frozenset("gate_queued gate_finding gate_skipped enqueued attempt_started launched prereview_findings prereview_queued prereview_skipped scope_checked scope_to_builder proof_run merge_intent merge_held merge_hold".split())
_KNOWN_JOURNAL_EVS = _HEAD_EVS | frozenset((
    "after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned attempt_ended "
    "auto_release auto_release_blocked auto_release_config_error auto_release_preflight_failed auto_release_reconciled "
    "auto_release_reported auto_release_rollback_started auto_release_skipped auto_release_started auto_release_verified "
    "auto_revert backstop_catch board_cli board_refused canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned "
    "claim_released close_failed dead_run_reported decision decision_answered decision_cleared decision_expired "
    "decision_queue_cleared decision_queue_fallback decision_queue_fallback_failed decision_queued decision_raised "
    "decision_shown dispatch_overrun dropped experiment_needs_click experiment_promoted experiment_promotion_refused "
    "experiment_undone floor_topup gate_score_dropped inbox_run_failed inbox_would_wake incident_poll_failed install_verified "
    "issue_already_closed job_ended launch_failed learner_tick limit_learned main_refresh_fetch_timeout "
    "merge_health_needs_review merge_health_probe merge_health_unreadable older_heads placement proof_fetch_failed "
    "proof_rescoped provider_blocked provider_exhausted provider_probe_failed provider_rate_limited provider_unblocked "
    "queue_fallback refused reviewer_token_missing route_observed run_early_end run_reaped scope_read_failed slots "
    "stack_base_unreadable stack_prepared start_deferred start_refused thread_archived thread_ended ticket_abandoned "
    "ticket_closed ticket_opened ticket_started verdict_block_missing verify_fix_result wait_cycle_broken "
    "wait_source_unreadable worker_timeout"
).split())


class Decision(NamedTuple):
    action: str
    reason: str
    brief: str | None
    head: str | None
    rounds: int
    findings: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]


def _s(v: Any) -> str | None: return v if isinstance(v, str) and v.strip() else None
def _int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) else None
def _pos(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _item(v: Any) -> int | str | None: return _int(v) if isinstance(v, int) else _s(v)
def _is_iter(v: Any) -> bool: return isinstance(v, Iterable) and not isinstance(v, (str, bytes))
def _fpath(f: Mapping[str, Any]) -> str | None: return _s(f.get("path")) or (str(f["paths"][0]) if isinstance(f.get("paths"), list) and f["paths"] else None)


def _extract_events(state: Any) -> tuple[list[Any], Any, bool]:
    if isinstance(state, Mapping):
        for k in ("events", "rows"):
            if _is_iter(state.get(k)): return list(state[k]), state, True
        return [], state, False
    if not isinstance(state, (str, bytes)):
        if _is_iter(raw := getattr(state, "events", None)): return list(raw), state, True
        if isinstance(state, Iterable): return list(state), None, True
    return [], None, False


def _parse_pr(pr: Any) -> dict[str, Any] | None:
    if isinstance(pr, str):
        m = _PR_REF.fullmatch(pr.strip())
        return {"repo": m[1], "pr": int(m[2]), "head": m[3]} if m else None
    if isinstance(pr, tuple) and len(pr) in (2, 3):
        repo, num, h = _s(pr[0]), _pos(pr[1]), (_s(pr[2]) if len(pr) == 3 and pr[2] is not None else None)
        return {"repo": repo, "pr": num, "head": h} if repo and "/" in repo and num and (len(pr) == 2 or pr[2] is None or h) else None
    g = pr.get if isinstance(pr, Mapping) else lambda k, d=None: getattr(pr, k, d)
    repo = _s(g("repo"))
    num = _pos(g("pr") if (isinstance(pr, Mapping) and "pr" in pr) or hasattr(pr, "pr") else g("number"))
    if not repo or "/" not in repo or not num: return None
    bm = g("builder_models", ())
    return {
        "repo": repo, "pr": num, "head": _s(g("head") or g("headRefOid")),
        "base": _s(g("base") or g("baseRefName")), "labels": g("labels"), "build": _s(g("build")),
        "owned": bool(g("owned", False)), "state": (_s(g("state")) or "").upper() or None,
        "round_cap": _pos(g("round_cap") if g("round_cap") is not None else g("cap")),
        "builder_thread": _s(g("builder_thread")), "builder_models": bm if _is_iter(bm) else (),
    }


def _parse_reply_findings(reply: str) -> tuple[list[dict[str, Any]], bool]:
    for raw in reversed(_JSON_BLOCK.findall(reply)):
        try: p = json.loads(raw)
        except ValueError: continue
        if (isinstance(p, Mapping) and p.get("verdict") in ("PASS", "FAIL") and isinstance(p.get("findings"), list)
                and all(isinstance(f, Mapping) and all(isinstance(f.get(k), str) for k in ("severity", "path", "text")) for f in p["findings"])):
            return [dict(f) for f in p["findings"]], True
    return [{"severity": s.lower(), "path": p, "line": int(ln), "text": t.strip()} for s, p, ln, t in _FINDING_LINE.findall(reply)], False


def _merge_findings(itemized: Iterable[dict[str, Any]], from_reply: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged, seen = [], set()
    for f in (*itemized, *from_reply):
        key = (f.get("severity"), _fpath(f), _int(f.get("line")), " ".join(str(f.get("text") or "").strip().lower().split()))
        if key not in seen: seen.add(key); merged.append(f)
    return merged


def _no_open_in_reply(reply: str, head: str, findings: list[dict[str, Any]], structured: bool) -> bool:
    lines = [ln.rstrip() for ln in reply.splitlines() if ln.strip()]
    return (f"CHECK: PASS {head}" in lines and not any(ln.startswith("CHECK: FAIL") for ln in lines)
            and ((structured and not findings) or lines[-2:] == [OPEN_FINDINGS_NONE, "VERDICT: FAIL"]))


def _repo_access_text_hit(findings: Iterable[Mapping[str, Any]], reply: str | None) -> bool:
    flist = list(findings)
    joined = "\n".join(t for t in ([str(f.get("text") or "") for f in flist] or ([reply] if reply else [])) if t.strip())
    return (bool(joined) and not _CODE_LOC.search(joined) and not _TRANSIENT_NET.search(joined)
            and not any(f.get("path") and f.get("line") for f in flist) and bool(_REPO_ACCESS.search(joined)))


def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None: return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    d: Mapping[str, Any] = data or {}
    sev = d.get("severity")
    err = (
        "bad_item" if raw.get("item") is not None and _item(raw.get("item")) is None else
        "unknown_fix_event" if any(w in ev for w in _FIX_WORDS) and ev not in _KNOWN_FIX else
        "unknown_event" if ev not in _KNOWN_JOURNAL_EVS else
        "bad_finding_severity" if ev == "gate_finding" and sev is not None and (not isinstance(sev, str) or sev not in _SEVS) else
        "bad_finding_payload" if ev == "gate_finding" and ((d.get("text") is not None and not isinstance(d["text"], str)) or (d.get("paths") is not None and not isinstance(d["paths"], list))) else
        "bad_round_cap_payload" if ev == "round_cap" and d.get("reviews") is not None and _pos(d["reviews"]) is None else
        "bad_fix_target" if (ev in _FIX_TARGET_EVS and (not _s(raw.get("repo")) or _pos(raw.get("pr")) is None)) or (ev in _KNOWN_FIX and raw.get("pr") is not None and _pos(raw.get("pr")) is None) else
        None
    )
    return ev, d, err


def _state_pr_head(meta: Any, repo: str, pr_num: int) -> str | None:
    prs = meta.get("prs") if isinstance(meta, Mapping) else getattr(meta, "prs", None)
    row = (prs.get((repo, pr_num)) or prs.get(f"{repo}#{pr_num}")) if isinstance(prs, Mapping) else None
    return _s(row.get("head") or row.get("headRefOid")) if isinstance(row, Mapping) else _s(getattr(row, "head", None))


def _format_brief(repo: str, pr_num: int, head: str, rounds: int, cap: int, reason: str,
                  blocking: tuple[dict[str, Any], ...], reply: str | None, fail_class: str | None) -> str:
    header = (f"Fixer brief for {repo}#{pr_num} at {head} (round {rounds}/{cap}, reason: {reason}).\n"
              "Fix every critical and major finding below (skip minors), run the repo check, push, "
              "and update `Builder check: PASS <new head>` in the PR body.")
    parts = []
    for i, f in enumerate(blocking, 1):
        p, ln = _fpath(f), _int(f.get("line"))
        loc = f" {p}:{ln}" if p and ln is not None else (f" {p}" if p else "")
        fw = f" (fixed when: {v})" if (v := _s(f.get("fixed_when"))) else ""
        parts.append(f"{i}. [{f.get('severity') or 'finding'}]{loc} {str(f.get('text') or '').strip()}{fw}".strip())
    body = "\n".join(parts) if parts else (reply.strip() if reply else f"Gate returned FAIL (class: {fail_class or 'unknown'}); no itemized gate_finding rows recorded.")
    return header + "\n\n" + body[-BRIEF_LIMIT:]


def decide(state: Any, pr: Any, *, ui_visual: bool = False) -> Decision:
    events, meta, state_ok = _extract_events(state)
    if not state_ok: return Decision("wait", "invalid_state", None, None, 0, (), ())
    target = _parse_pr(pr)
    if target is None: return Decision("wait", "invalid_pr", None, None, 0, (), ())

    repo, pr_num = target["repo"], target["pr"]
    meta_cap = (_pos(meta.get("round_cap") if "round_cap" in meta else meta.get("cap"))
                if isinstance(meta, Mapping) else _pos(getattr(meta, "round_cap", None)))
    cap = target.get("round_cap") or meta_cap or GATE_ROUND_CAP
    unk: list[dict[str, Any]] = []
    safe_events, safe_idx_map = [], []
    latest_head: str | None = None
    pr_merged, round_cap_floor, failed_heads = False, 0, set()
    flags, head_findings, head_verdict = {}, {}, {}
    attempts, by_item, by_thread, by_att = {}, {}, {}, {}

    def register_attempt(h: str, item: int | str | None, thr: str | None, att: str | None, is_resend: bool) -> None:
        cand, t_cand = (by_att.get(att) if att is not None else None), (by_thread.get(thr) if thr is not None else None)
        rec = (by_item.get(item) or (cand if cand and cand["item"] is None and cand["head"] == h else None) if item is not None
               else cand if att is not None else (t_cand if t_cand and t_cand["status"] == "active" and t_cand["head"] == h else None))
        if rec is None:
            rec = {"status": "active", "resend": is_resend, "head": h, "item": item, "att": att}
            attempts.setdefault(h, []).append(rec)
        else:
            rec["resend"] = rec["resend"] or is_resend
            rec["item"] = rec["item"] if rec["item"] is not None else item
            rec["att"] = rec["att"] if rec["att"] is not None else att
        if item is not None: by_item[item] = rec
        if att is not None: by_att[att] = rec
        if thr is not None: by_thread[thr] = rec

    def mark_attempt(status: str, item: int | str | None, thr: str | None, att: str | None, fb: str | None) -> None:
        rec = (by_item.get(item) if item is not None else by_att.get(att) if att is not None else by_thread.get(thr) if thr is not None
               else next((c for c in reversed(attempts.get(fb, ())) if c["status"] == "active"), None) if fb else None)
        if rec is not None and (status == "dropped" or rec["status"] == "active"): rec["status"] = status

    for idx, raw in enumerate(events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); continue
        safe_events.append(raw); safe_idx_map.append(idx)
        r_repo, r_pr, r_head = raw.get("repo"), _pos(raw.get("pr")), _s(raw.get("head"))
        thr, item, att, kind = _s(raw.get("thread")), _item(raw.get("item")), _s(raw.get("attempt")), raw.get("kind")
        same_pr = r_repo == repo and r_pr == pr_num
        if same_pr and r_head and ev in _HEAD_EVS: latest_head = r_head
        if ev in ("dropped", "attempt_ended", "job_ended", "thread_ended"):
            mark_attempt("dropped" if ev == "dropped" else "ended", item, thr, att, r_head if same_pr and kind in ("fix", "continue") else None); continue
        if not same_pr: continue

        if ev in _MERGED_EVS: pr_merged = True
        elif ev in _FLAG_EVS and r_head: flags.setdefault(ev, set()).add(r_head)
        elif ev == "owner_grace_expired" and r_head: flags.get("fix_skipped_owned", set()).discard(r_head)
        elif ev == "round_cap":
            if (rc := _pos(d.get("reviews"))) is not None and rc > round_cap_floor: round_cap_floor = rc
        elif ev == "gate_finding" and r_head:
            head_findings.setdefault(r_head, []).append({
                "severity": d.get("severity"), "path": _s(d.get("path")), "paths": list(d["paths"]) if isinstance(d.get("paths"), list) else [],
                "line": _int(d.get("line")), "text": str(d.get("text") or ""), "fixed_when": _s(d.get("fixed_when")), "mode": _s(d.get("mode")),
            })
        elif ev in _VERDICT_EVS and kind != "prereview" and r_head:
            reply = next((d[f] for f in ("reply", "text", "lines") if f in d and isinstance(d[f], str)), None)
            decl, fail_cls = d.get("verdict"), _s(d.get("class"))
            parsed = gate.parse_reply(reply, r_head, ui_visual=ui_visual) if reply is not None else None
            if parsed == "FAIL" or (decl == "FAIL" and parsed != "PASS" and fail_cls != "minor_only"): failed_heads.add(r_head)
            head_verdict[r_head] = (reply, fail_cls)
        elif ev in ("fix", "fix_sent", "fix_resent") and r_head:
            is_resend = ev == "fix_resent" or (ev == "fix" and (d.get("reason") == "idle_resend" or d.get("resend") is True or d.get("suffix") == "resend"))
            if not is_resend: failed_heads.add(r_head)
            register_attempt(r_head, item, thr, att, is_resend)
        elif ev in ("enqueued", "attempt_started", "launched") and r_head and (kind == "fix" or (kind == "continue" and d.get("suffix") == "resend")):
            register_attempt(r_head, item, thr, att, kind == "continue" and d.get("suffix") == "resend")

    head = target.get("head") or _state_pr_head(meta, repo, pr_num) or latest_head
    if head is None: return Decision("wait", "no_head", None, None, max(len(failed_heads), round_cap_floor), (), tuple(unk))

    gate_dec = gate.decide(safe_events, repo, pr_num, head, base=target.get("base"),
                           builder_thread=target.get("builder_thread"), builder_models=target.get("builder_models", ()), ui_visual=ui_visual)
    seen_idx = {u["index"] for u in unk}
    for u in gate_dec.unknown:
        oi = safe_idx_map[u["index"]] if isinstance(u.get("index"), int) and 0 <= u["index"] < len(safe_idx_map) else u.get("index")
        if oi not in seen_idx: seen_idx.add(oi); unk.append({**u, "index": oi})
    unk_tuple = tuple(sorted(unk, key=lambda u: u["index"] if isinstance(u.get("index"), int) else -1))
    if gate_dec.verdict == "FAIL": failed_heads.add(head)

    def eval_head(h: str) -> tuple[list[dict[str, Any]], str | None, str | None, bool, bool]:
        rep, fcls = head_verdict.get(h, (None, None))
        rfs, rstruct = _parse_reply_findings(rep) if rep else ([], False)
        comb = _merge_findings(head_findings.get(h, ()), rfs)
        return comb, rep, fcls, bool(comb) and all(f.get("severity") == "minor" for f in comb), bool(rep and not comb and _no_open_in_reply(rep, h, rfs, rstruct))

    rounds = max(len(failed_heads - {h for h in failed_heads if any(eval_head(h)[3:])}), round_cap_floor)
    def ret(act: str, rsn: str, fl: tuple[dict[str, Any], ...] = (), brief: str | None = None) -> Decision:
        return Decision(act, rsn, brief, head, rounds, fl, unk_tuple)

    if target.get("state") == "CLOSED": return ret("wait", "pr_closed")
    if target.get("state") == "MERGED" or pr_merged: return ret("wait", "pr_merged")
    if gate_dec.verdict in ("PASS", "running", "SPLIT"):
        return ret("give-up" if gate_dec.verdict == "SPLIT" else "wait", {"PASS": "gate_passed", "running": "gate_running", "SPLIT": "gate_split"}[gate_dec.verdict])

    raw_findings, reply, fail_class, is_minor, no_open = eval_head(head)
    if fail_class == "minor_only" or is_minor: return ret("wait", "minor_only")
    if no_open: return ret("wait", "no_open_findings")
    if gate_dec.verdict != "FAIL": return ret("wait", "no_verdict")

    blocking = tuple(f for f in raw_findings if f.get("severity") != "minor")
    if head in flags.get("recut", ()): return ret("give-up", "recut", blocking)
    if head in flags.get("repo_access_blocked", ()) or _repo_access_text_hit(blocking, reply): return ret("give-up", "repo_access_blocked", blocking)

    labels = target.get("labels")
    waived = (head in flags.get("gate_cap_waived", ())) or (_is_iter(labels) and any((x.get("name") if isinstance(x, Mapping) else x) == KEEP_FIXING_LABEL for x in labels))
    extended = (rounds == cap) and (head in flags.get("round_cap_extended", ()))
    if rounds >= cap and not waived and not extended: return ret("give-up", "round_cap", blocking)
    if head in flags.get("fix_skipped_owned", ()) or target.get("build") == "here" or target.get("owned"): return ret("wait", "owned_by_live_builder", blocking)

    head_atts = attempts.get(head, [])
    if any(a["status"] == "active" for a in head_atts): return ret("wait", "fix_in_flight", blocking)
    if head in flags.get("fix_idle", ()) or any(a["resend"] and a["status"] in ("ended", "dropped") for a in head_atts): return ret("give-up", "fix_idle_exhausted", blocking)
    reason = ("idle_resend" if any(not a["resend"] and a["status"] == "ended" for a in head_atts)
              else "dropped_retry" if (head_atts and all(a["status"] == "dropped" for a in head_atts))
              else "round_cap_waived" if (rounds >= cap and waived)
              else "round_cap_extended" if (rounds >= cap and extended)
              else "failed_gate")
    return ret("send-fix", reason, blocking, _format_brief(repo, pr_num, head, rounds, cap, reason, blocking, reply, fail_class))
