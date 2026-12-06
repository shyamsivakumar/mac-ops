"""Pure PR-head gate verdict from journal events alone (Harness v2 FR4)."""
from __future__ import annotations
from collections.abc import Iterable, Mapping
import json, re
from typing import Any, NamedTuple

_FENCE, _JSON_BLOCK = re.compile(r"(?s)```.*?```"), re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
_EVIDENCE = re.compile(r"(?m)^[ \t]*(CHECK|PROVIDES):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?")
_VERDICT_LINE, _SHA_RE = re.compile(r"VERDICT:\s*(PASS|FAIL)\b"), re.compile(r"^[0-9a-f]{40}$")
_VENDORS = (("claude", "anthropic"), ("gpt", "openai"), ("o3", "openai"), ("o4", "openai"), ("kimi", "moonshot"), ("gemini", "google"), ("grok", "xai"), ("deepseek", "deepseek"), ("glm", "zai"), ("qwen", "qwen"), ("minimax", "minimax"), ("cursor", "cursor"))
_KNOWN_EVENTS = frozenset(
    "after_launch_failed alarm_raised alarm_withdrawn approval_wait_ended approval_wait_started assigned attempt_ended attempt_started background_wake_resend backstop_catch board_cli canary_verdict card_stopped cell_rule_shadow claim claim_lease_learned claim_released close_failed conflict_sent dead_run_reported decision decision_answered decision_cleared decision_expired decision_queued decision_raised decision_shown dropped enqueued fix fix_idle fix_resent fix_sent fix_skipped_owned floor_topup gate gate_cap_waived gate_finding gate_finding_label gate_queued gate_score_dropped gate_skipped gate_verdict inbox_would_wake incident_poll_failed install_verified issue_already_closed job_ended launch_failed launched learner_tick limit_learned merge_health_probe merge_held merge_intent merged merged_outside_lane older_heads partial_merged placement prereview_findings prereview_queued prereview_skipped proof_fetch_failed proof_rescoped proof_run provider_probe_failed provider_rate_limited provider_unblocked recut refused resend review reviewer_token_missing round_cap route_observed run_early_end run_reaped scope_checked scope_to_builder slots stack_base_unreadable stack_prepared start_deferred start_refused thread_archived thread_ended ticket_closed ticket_opened ticket_started verdict_block_missing worker_timeout".split()
)
_VERDICT_EVS, _VERDICTS, _SEVS = frozenset({"gate", "gate_verdict", "review"}), frozenset({"PASS", "FAIL", "SPLIT"}), frozenset({"critical", "major", "minor"})
class Decision(NamedTuple):
    verdict: str
    unknown: tuple[dict[str, Any], ...]
    threads: tuple[str, ...]
    rejected: tuple[str, ...]
def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _id(v: Any) -> str | int | None: return v if (isinstance(v, str) and v) or (isinstance(v, int) and not isinstance(v, bool)) else None
def _pr_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def vendor_of(model: Any) -> str | None:
    low = (_s(model) or "").strip().lower()
    if not low: return None
    return "cursor" if low.startswith(("cursor:", "cursor/")) else next((v for p, v in _VENDORS if low.split("/")[-1].split(":")[0].startswith(p)), None)
def _valid_finding(e: Any) -> bool:
    return (isinstance(e, Mapping) and all(isinstance(e.get(k), str) for k in ("severity", "path", "text"))
            and "line" in e and (e["line"] is None or (isinstance(e["line"], int) and not isinstance(e["line"], bool))))
def parse_reply(reply: str, head: str, *, provides: bool = True) -> str | None:
    if not isinstance(reply, str) or not head: return None
    nonempty = [ln for ln in reply.splitlines() if ln.strip()]
    m = _VERDICT_LINE.match(re.sub(r"[*`_]", "", nonempty[-1])) if nonempty else None
    terminal, block = (m.group(1) if m else None), None
    for raw in reversed(_JSON_BLOCK.findall(reply)):
        try: p = json.loads(raw)
        except ValueError: continue
        if isinstance(p, Mapping) and p.get("verdict") in ("PASS", "FAIL") and isinstance(p.get("findings"), list) and all(_valid_finding(f) for f in p["findings"]):
            block = p; break
    lines = [ln.rstrip() for ln in _FENCE.sub("\n", reply).splitlines()]
    plain = [re.sub(r"[*`_]", "", ln) for ln in lines]
    statuses = {(t, s) for t, s, sha in _EVIDENCE.findall("\n".join(plain)) if not sha or sha == head}
    findings = list(block["findings"]) if block is not None else []
    outcome = (str(block["verdict"]) if terminal in (None, str(block["verdict"])) else "CONFLICT") if block is not None else terminal
    if outcome == "CONFLICT" or (outcome in ("PASS", "FAIL") and any(s == "FAIL" and (outcome == "PASS" or (t, "PASS") in statuses) for t, s in statuses)): return "CONFLICT"
    chk, prv = f"CHECK: PASS {head}", f"PROVIDES: PASS {head}"
    only_minor = (terminal == "FAIL" and block is not None and bool(findings) and all(f["severity"] == "minor" for f in findings)
                  and chk in plain and (not provides or prv in plain) and not any(s == "FAIL" for _, s in statuses))
    return "PASS" if (only_minor or (terminal == "PASS" and chk in lines and (not provides or prv in lines))) else ("FAIL" if terminal == "FAIL" else None)

def _life_base_ok(want: str | None, d: Mapping[str, Any]) -> bool:
    if not want: return True
    ev_b, ev_sha = _s(d.get("base")), _s(d.get("base_sha"))
    b = (ev_sha or (ev_b if ev_b and _SHA_RE.match(ev_b) else None)) if _SHA_RE.match(want) else ev_b
    return b is None or b == want

def _base_ok(want: str | None, out: str, ev_b: str | None, ev_sha: str | None, pr_b: str | None, head_sha: str | None) -> str | None:
    if want:
        if _SHA_RE.match(want): return None if (ev_sha or ev_b) == want else "base_mismatch"
        return None if (ev_b == want if out == "PASS" else (ev_b is None or ev_b == want)) else "base_mismatch"
    if out != "PASS": return None
    if not ev_b and not ev_sha: return "base_unpinned"
    return "base_mismatch" if (pr_b and ev_b and ev_b != pr_b) or (head_sha and ev_sha and ev_sha != head_sha) else None

def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None: return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    if raw.get("item") is not None and _id(raw.get("item")) is None: return ev, {}, "bad_item"
    d: Mapping[str, Any] = data or {}
    sev = d.get("severity")
    err = ("unknown_event" if ev not in _KNOWN_EVENTS else
           "bad_finding_severity" if ev == "gate_finding" and sev is not None and (not isinstance(sev, str) or sev not in _SEVS) else
           "bad_prereview_findings" if ev == "prereview_findings" and "findings" in d and not isinstance(d["findings"], (str, list)) else None)
    return ev, d, err

def decide(events: Iterable[Any], repo: str, pr: int, head: str, *, base: str | None = None,
           builder_thread: str | None = None, builder_models: Iterable[str] = ()) -> Decision:
    if not _s(repo) or _pr_int(pr) is None or not _s(head): return Decision("none", (), (), ())
    att_pre, unk, rej, accepted, thrs = f"gate:{repo}#{pr}:{head}", [], [], [], []
    bt, bm = ({builder_thread} if _s(builder_thread) else set()), {m for m in builder_models if _s(m)}
    tm, tb, item_att = {}, {}, {}  # type: ignore[var-annotated]
    active: dict[tuple[str, Any], tuple[str | int | None, str | None, str | None]] = {}
    pr_base, head_base_sha = None, None
    def clear(ci: str | int | None, ca: str | None, ct: str | None, *, unlaunched_only: bool = False) -> None:
        for k, (ai, aa, at) in list(active.items()):
            if (unlaunched_only and at is not None) or any(c is not None and a is not None and c != a for c, a in ((ci, ai), (ca, aa), (ct, at))): continue
            if any(c is not None and c == a for c, a in ((ci, ai), (ca, aa), (ct, at))): active.pop(k, None)
    def record(out: str, raw: Mapping[str, Any], d: Mapping[str, Any], thr: str | None, item: str | int | None, eff_att: str | None) -> None:
        ev_b, ev_sha = _s(d.get("base")) or (tb.get(thr, (None, None))[0] if thr else None), _s(d.get("base_sha")) or (tb.get(thr, (None, None))[1] if thr else None)
        rm = _s(d.get("reviewer_model")) or _s(raw.get("model")) or (tm.get(thr) if thr else None)
        if base and _base_ok(base, out, ev_b, ev_sha, None, None): rej.append("base_mismatch"); return
        if out == "PASS" and (not thr or not rm): rej.append("missing_reviewer_identity"); return
        ev_bt = bt | ({d["builder_thread"]} if _s(d.get("builder_thread")) else set())
        ev_bm = bm | ({d["builder_model"]} if _s(d.get("builder_model")) else set()) | ({m for m in d["builder_models"] if _s(m)} if isinstance(d.get("builder_models"), list) else set())
        rv = vendor_of(rm)
        if thr and thr in ev_bt: rej.append("same_thread")
        elif rv is not None and rv in ({vendor_of(m) for m in ev_bm} - {None}): rej.append("same_vendor")
        else: clear(item, eff_att, thr); accepted.append((out, thr, ev_b, ev_sha))
    for idx, raw in enumerate(events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); continue
        r_repo, r_pr, r_head = raw.get("repo"), raw.get("pr"), raw.get("head")
        thr, item, att, kind = _s(raw.get("thread")), _id(raw.get("item")), _s(raw.get("attempt")), raw.get("kind")
        same_pr = r_repo == repo and _pr_int(r_pr) == pr
        same, eff_att = same_pr and r_head == head, att or (item_att.get(item) if item is not None else None)
        if item is not None and att: item_att[item] = att
        if same_pr and _s(d.get("base")): pr_base = _s(d.get("base"))
        if same and _s(d.get("base_sha")): head_base_sha = _s(d.get("base_sha"))
        if ev in ("launched", "attempt_started"):
            if thr and _s(raw.get("model")): tm[thr] = raw["model"]
            if thr and (_s(d.get("base")) or _s(d.get("base_sha"))): tb[thr] = (_s(d.get("base")), _s(d.get("base_sha")))
            if same_pr and kind in ("build", "fix", "continue"):
                if thr: bt.add(thr)
                if same and _s(raw.get("model")): bm.add(raw["model"])
        life_ok, att_ok = _life_base_ok(base, d), att is not None and (att == att_pre or att.startswith(att_pre + ":"))
        if (ev == "gate_queued" and same or ev == "attempt_started" and ((same and kind == "gate") or att_ok)) and life_ok:
            active[("i", item) if item is not None else (("a", att) if att else ("u", idx))] = (item, eff_att, thr)
        elif ev == "launched" and same and kind == "gate":
            clear(item, eff_att, None, unlaunched_only=True)
            if life_ok: active[("t", thr) if thr else (("i", item) if item is not None else ("u", idx))] = (item, eff_att, thr)
        elif ev in ("attempt_ended", "job_ended"):
            if (r_repo is None or r_repo == repo) and (r_pr is None or _pr_int(r_pr) == pr) and (r_head is None or r_head == head): clear(item, att, thr)
        elif ev == "gate_finding" and same and d.get("severity") != "minor":
            record("FAIL", raw, d, thr, item, eff_att)
        elif ev in _VERDICT_EVS and kind != "prereview":
            if not _s(r_repo) or _pr_int(r_pr) is None or not _s(r_head): unk.append({"index": idx, "event": ev, "reason": "bad_verdict_target"}); continue
            if not same: continue
            reply, decl = next((d[f] for f in ("reply", "text", "lines") if f in d and d[f] is not None), None), d.get("verdict")
            if (reply is not None and not isinstance(reply, str)) or (decl is not None and (not isinstance(decl, str) or decl not in _VERDICTS)) or (reply is None and decl is None):
                unk.append({"index": idx, "event": ev, "reason": "bad_verdict_payload"}); continue
            parsed = parse_reply(reply, head) if reply is not None else None
            out = ("SPLIT" if parsed == "CONFLICT" or decl == "SPLIT" else ("PASS" if parsed == "PASS" else None) if decl == "PASS"
                   else ("PASS" if parsed == "PASS" else "FAIL") if decl == "FAIL" else parsed)
            if out is not None: record(out, raw, d, thr, item, eff_att)
    outs = []
    for out, thr, ev_b, ev_sha in accepted:
        brej = _base_ok(base, out, ev_b, ev_sha, pr_base, head_base_sha)
        if brej: rej.append(brej); continue
        outs.append(out)
        if thr and thr not in thrs: thrs.append(thr)
    final = ("SPLIT" if "SPLIT" in outs or ("PASS" in outs and "FAIL" in outs) else "FAIL" if "FAIL" in outs
             else ("running" if active else "PASS") if "PASS" in outs else "running" if active else "none")
    return Decision(final, tuple(unk), tuple(thrs), tuple(rej))
def verdict(events: Iterable[Any], repo: str, pr: int, head: str, *, base: str | None = None,
            builder_thread: str | None = None, builder_models: Iterable[str] = (), unknown: list[dict[str, Any]] | None = None) -> str:
    res = decide(events, repo, pr, head, base=base, builder_thread=builder_thread, builder_models=builder_models)
    if unknown is not None: unknown.extend(res.unknown)
    return res.verdict
