"""Pure PR land and ticket-close decision from journal events alone (Harness v2 FR6)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json, re
from typing import Any, NamedTuple

from coordinator.v2 import gate, journal

_FENCE, _JSON_BLOCK = re.compile(r"(?s)(?:```.*?```|~~~.*?~~~)"), re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
_PARTIAL_LINE = re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial:\**[ \t]*yes[ \t]*\**[ \t]*\.?[ \t]*$")
_TITLE_TICKET = re.compile(r"\b[A-Z]{2,6}-(\d+)\s+review\s+#(\d+)\b")
_ZW_RE = re.compile(r"\b(?:zero[- ](?:(?!(?:missing|unmatched|failed|failing|skipped|broken|invalid|unexpected|extra|duplicate|spurious|bad|false)\b)\w+[- ]){0,2}witness(?:es)?|0\s+matched\s+cases?|0\s+replayed\s+records?|0\s+tests?\s+(?:executed|ran)|empty\s+sample)\b", re.I)
_NON_FINDING_LINE = re.compile(r"(?i)^[ \t]*(?:#+[ \t]*|[-*][ \t]+)?\**[ \t]*(?:failure\s+paths?\s+(?:checked|tested)|acceptance\s+\d+\s*:\s*met\b|check\s+record:|prior\s+gate\s+findings:|deleted\s+test|(?:provides|check|verdict):)")
_FINDING_HEAD, _FINDING_LINE = re.compile(r"(?i)^[ \t]*#+[ \t]*findings?\b"), re.compile(r"(?i)^[ \t]*(?:[-*][ \t]+)?\**[ \t]*(?:f\d+\b|(?:\d+\.[ \t]+)?\**(?:critical|major|minor|findings?|zero[- ]witness\s+proof)\b|acceptance\s+\d+\s*:\s*unmet\b)")
_CANT_START_RE = re.compile(r"(?i)template\s+sections|missing\s+type\s+label|needs\s+exactly\s+one|more\s+than\s+one|unknown\s+(?:type|stage|priority)|already\s+merged|cannot\s+start|keyProblems|not\s+templated")
_LAND_TARGET = frozenset({"merged", "merge_intent", "merge_held", "merge_hold", "merged_outside_lane", "partial_merged", "ticket_closed", "close_failed", "round_cap", "round_cap_extended"})
_OBS_HEAD_EVS = _LAND_TARGET | frozenset({"scope_checked", "proof_run", "gate_queued", "prereview_queued", "launched", "attempt_started", "enqueued", "gate_cap_waived", "pr_head"})
_TICKET_EVS = frozenset({"merged", "merged_outside_lane", "partial_merged", "ticket_closed", "close_failed", "gate_finding", "launched", "enqueued", "attempt_started", "attempt_ended", "ticket_started", "claim", "pr_head"})
_TK_STATE_EVS = _TICKET_EVS | frozenset({"ticket_opened", "start_refused", "refused", "issue_already_closed"})
_LOOSE_REPOS, _LOOSE_CAP, _ROUND_CAP = frozenset({"shyamsivakumar/mac-ops"}), 3, 3

Decision = NamedTuple("Decision", [("action", str), ("reason", str), ("head", "str | None"), ("ticket", "int | None"), ("unknown", "tuple[dict[str, Any], ...]")])

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _pos_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _reply_text(d: Mapping[str, Any]) -> str | None: return next((d[k] for k in ("reply", "text", "lines") if isinstance(d.get(k), str)), None)
def _is_partial_body(body: Any) -> bool: return isinstance(body, str) and bool(_PARTIAL_LINE.search(_FENCE.sub("\n", body)))
def _unstartable_open(d: Mapping[str, Any]) -> bool:
    return d.get("can_start") is False or d.get("templated") is False or (isinstance(d.get("labels"), list) and not any(isinstance(x, str) and x.startswith("type:") for x in d["labels"]))

def _has_zero_witness(text: str, *, is_finding: bool = False) -> bool:
    for raw in _JSON_BLOCK.findall(text):
        try: p = json.loads(raw)
        except ValueError: continue
        if isinstance(p, Mapping) and isinstance(p.get("findings"), list) and any(isinstance(f, Mapping) and _ZW_RE.search(f"{f.get('bar_clause') or ''} {f.get('text') or ''}") for f in p["findings"]): return True
    in_sec, in_para, in_skip = is_finding, False, False
    for ln in _FENCE.sub("\n", text).splitlines():
        s = ln.strip()
        if not s: in_para = False; continue
        if _NON_FINDING_LINE.match(ln): in_sec, in_para, in_skip = False, False, True; continue
        if _FINDING_HEAD.match(ln): in_sec, in_para, in_skip = True, False, False; continue
        if _FINDING_LINE.match(ln): in_para, in_skip = True, False
        elif s.startswith("#"): in_sec, in_para, in_skip = False, False, False
        if (in_sec or in_para) and not in_skip and _ZW_RE.search(ln): return True
    return False

def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None: return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    d: Mapping[str, Any] = data or {}
    if any(w in ev for w in ("merge", "close", "round_cap", "land")) and ev not in journal.KNOWN_EVENTS: return ev, d, "unknown_land_event"
    if ev in _LAND_TARGET and (not _s(raw.get("repo")) or _pos_int(raw.get("pr")) is None or not _s(raw.get("head"))): return ev, d, "bad_land_target"
    if ev in ("ticket_opened", "start_refused") and (not _s(raw.get("repo")) or _pos_int(raw.get("ticket")) is None): return ev, d, "bad_ticket_target"
    g_ev, _, g_err = gate._shape_error(raw)
    return (g_ev, d, g_err) if g_err is not None else (ev, d, None)

def decide(events: Iterable[Any], repo: str, pr: int, *, head: str | None = None,
           base: str | None = None, pr_body: str | None = None, loose: bool | None = None, ui_visual: bool = False, merge_candidate: bool = False) -> Decision:
    if not _s(repo) or _pos_int(pr) is None or (head is not None and not _s(head)): return Decision("wait", "invalid_args", None, None, ())
    rows = list(events)
    unk: list[dict[str, Any]] = []; unk_idx: set[int] = set()
    obs_head: str | None = None; rev_head: str | None = None; pr_head_pin: str | None = None
    held, head_body = dict[str, str](), dict[str, str]()
    rcap, waived, intents, partial, zw, close_failed, mc_red = set[str](), set[str](), set[str](), set[str](), set[str](), set[str](), set[str]()
    merged, head_v, pr_tickets, loose_merges = dict[str, dict[str, Any]](), dict[tuple[int, str], str](), dict[int, int](), dict[int, set[tuple[int, str]]]()
    closed_pr, repo_red, saw_mc, fail_rounds, closed_tickets, cant_start, tickets_seen, lane_busy = False, False, False, set[tuple[str, str]](), set[int](), set[int](), set[int](), set[tuple[int, str]]()
    for idx, raw in enumerate(rows):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); unk_idx.add(idx); continue
        r_repo, r_pr, r_head, r_tk, is_rev = raw.get("repo"), _pos_int(raw.get("pr")), _s(raw.get("head")), _pos_int(raw.get("ticket")), (ev in ("gate", "gate_verdict", "review") and raw.get("kind") != "prereview")
        if r_repo == repo:
            if ev == "main_checked":
                saw_mc = True
                is_red, is_ok = (d.get("state") == "red" or d.get("ok") is False), (d.get("state") == "green" or d.get("ok") is True)
                if r_head and (r_pr is None or r_pr == pr): mc_red.add(r_head) if is_red else (mc_red.discard(r_head) if is_ok else None)
                elif not r_head and (r_pr is None or r_pr == pr): repo_red = is_red
            if r_pr is not None and r_pr != pr and r_head and ev in ("merge_intent", "merged", "merged_outside_lane", "partial_merged", "merge_held", "merge_hold", "ticket_closed", "pr_closed"):
                lane_busy.add((r_pr, r_head)) if ev == "merge_intent" else lane_busy.discard((r_pr, r_head))
            if r_pr is not None and r_tk is not None and ev in _TICKET_EVS: pr_tickets[r_pr] = r_tk
            elif r_pr is not None and r_pr not in pr_tickets and ev in ("launched", "enqueued") and _s(d.get("title")):
                m = _TITLE_TICKET.search(d["title"])
                if m and int(m.group(2)) == r_pr: pr_tickets[r_pr] = int(m.group(1))
            if r_pr is not None and r_head and is_rev:
                rtxt = _reply_text(d)
                pv = gate.parse_reply(rtxt, r_head, ui_visual=ui_visual) if rtxt is not None else None
                eff_v = pv if pv in ("PASS", "FAIL") else (d["verdict"] if d.get("verdict") in ("PASS", "FAIL") else None)
                if eff_v: head_v[(r_pr, r_head)] = eff_v
            eff_tk = r_tk if (r_tk is not None and ev in _TK_STATE_EVS) else (pr_tickets.get(r_pr) if r_pr is not None else None)
            if eff_tk is not None:
                if ev in ("ticket_closed", "issue_already_closed"): closed_tickets.add(eff_tk)
                elif ev == "ticket_started": cant_start.discard(eff_tk)
                elif ev == "start_refused" or (ev == "refused" and _CANT_START_RE.search(f"{d.get('reason') or ''} {d.get('error') or ''} {d.get('why') or ''}")): cant_start.add(eff_tk)
                elif ev == "ticket_opened" and _unstartable_open(d): cant_start.add(eff_tk)
                elif ev == "merged" and r_pr is not None and r_head and ((_s(d.get("verdict")) == "FAIL") if _s(d.get("verdict")) is not None else (head_v.get((r_pr, r_head)) == "FAIL")):
                    loose_merges.setdefault(eff_tk, set()).add((r_pr, r_head))
        if r_repo != repo or r_pr != pr: continue
        if r_tk is not None and ev in _TICKET_EVS: tickets_seen.add(r_tk)
        elif not tickets_seen and pr in pr_tickets: tickets_seen.add(pr_tickets[pr])
        if r_head and ev in _OBS_HEAD_EVS: obs_head = r_head
        if r_head and ev == "pr_head": pr_head_pin = r_head
        if r_head and is_rev: rev_head = r_head
        if not r_head: continue
        if isinstance(d.get("body"), str): head_body[r_head] = d["body"]
        if d.get("partial") is True or ev == "partial_merged": partial.add(r_head)
        if ev in ("merge_held", "merge_hold"): held[r_head] = _s(d.get("reason")) or "merge_held"
        elif ev == "round_cap": rcap.add(r_head)
        elif ev in ("gate_cap_waived", "round_cap_extended"): rcap.discard(r_head); waived.add(r_head)
        elif ev == "merge_intent": intents.add(r_head)
        elif ev in ("merged", "merged_outside_lane", "partial_merged"): merged.setdefault(r_head, {}).update({"verdict": d["verdict"]} if _s(d.get("verdict")) else {})
        elif ev in ("ticket_closed", "issue_already_closed"): closed_pr = True
        elif ev == "close_failed": close_failed.add(r_head)
        elif ev == "gate_finding" and _s(d.get("text")) and _has_zero_witness(d["text"], is_finding=True): zw.add(r_head)
        elif is_rev:
            if head_v.get((pr, r_head)) == "FAIL": fail_rounds.add((r_head, _s(raw.get("thread")) or ""))
            txt = _reply_text(d)
            if txt and _has_zero_witness(txt, is_finding=False): zw.add(r_head)

    target, ticket = (head if head is not None else (obs_head or rev_head)), (next(iter(tickets_seen)) if len(tickets_seen) == 1 else None)
    if target is None: return Decision("wait", "no_head", None, ticket, tuple(unk))
    if _is_partial_body(pr_body if pr_body is not None else head_body.get(target)): partial.add(target)
    g_unk: list[dict[str, Any]] = []
    v = gate.verdict(rows, repo, pr, target, base=base, unknown=g_unk, ui_visual=ui_visual)
    unk.extend(u for u in g_unk if u.get("index") not in unk_idx)
    ut = tuple(sorted(unk, key=lambda u: int(u.get("index", 0))))
    if len(tickets_seen) > 1: return Decision("hold", "ticket_conflict", target, None, ut)
    if target in merged:
        if closed_pr or (ticket is not None and ticket in closed_tickets): return Decision("wait", "already_closed", target, ticket, ut)
        if ticket is None: return Decision("wait", "merged_no_ticket", target, None, ut)
        if target in close_failed: return Decision("hold", "close_failed", target, ticket, ut)
        if target in zw: return Decision("hold", "zero_witness_proof", target, ticket, ut)
        if target in partial: return Decision("wait", "partial_kept_open", target, ticket, ut)
        if v == "PASS": return Decision("close", "merged_pass", target, ticket, ut)
        if v == "FAIL" or (v == "none" and merged[target].get("verdict") == "FAIL"):
            if ticket in cant_start: return Decision("close", "loose_merge_cannot_start_redo", target, ticket, ut)
            return Decision("close", "loose_merge_cap_redo", target, ticket, ut) if len(loose_merges.get(ticket, set()) | {(pr, target)}) > _LOOSE_CAP else Decision("wait", "loose_merge_requeue", target, ticket, ut)
        return Decision("wait", "gate_running", target, ticket, ut) if v == "running" else Decision("hold", "merged_without_gate_pass", target, ticket, ut)
    if pr_head_pin is not None and target != pr_head_pin: return Decision("wait", "stale_head", target, ticket, ut)
    if target in zw: return Decision("hold", "zero_witness_proof", target, ticket, ut)
    if target in held: return Decision("hold", held[target], target, ticket, ut)
    if target in intents: return Decision("wait", "merge_in_flight", target, ticket, ut)
    if target in mc_red or repo_red: return Decision("hold", "merge_candidate_red", target, ticket, ut)
    is_loose = ((repo in _LOOSE_REPOS and ticket is not None) if loose is None else (bool(loose) and ticket is not None))
    if (merge_candidate or saw_mc) and lane_busy and (v == "PASS" or (v == "FAIL" and is_loose)): return Decision("wait", "single_lane_in_flight", target, ticket, ut)
    if v in ("PASS", "SPLIT", "running"): return Decision("merge" if v == "PASS" else ("hold" if v == "SPLIT" else "wait"), {"PASS": "gate_pass", "SPLIT": "gate_split", "running": "gate_running"}[v], target, ticket, ut)
    if v == "FAIL" and is_loose: return Decision("merge", "loose_merge_fail", target, ticket, ut)
    return Decision("hold", "round_cap", target, ticket, ut) if (target in rcap or (v == "FAIL" and len(fail_rounds) >= _ROUND_CAP and target not in waived)) else Decision("wait", "gate_fail" if v == "FAIL" else "no_gate_verdict", target, ticket, ut)
