"""Pure PR land and ticket-close decision from journal events alone (Harness v2 FR6)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import re
from typing import Any, NamedTuple

from coordinator.v2 import gate

_FENCE, _JSON_BLOCK = re.compile(r"(?s)(?:```.*?```|~~~.*?~~~)"), re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
_PARTIAL_LINE = re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial:\**[ \t]*yes[ \t]*\**[ \t]*\.?[ \t]*$")
_TITLE_TICKET = re.compile(r"\b[A-Z]{2,6}-(\d+)\s+review\s+#(\d+)\b")
_ZW_RE = re.compile(r"\b(?:zero[- ]witness(?:es)?|0\s+matched\s+cases?|0\s+replayed\s+records?|0\s+tests?\s+(?:executed|ran)|empty\s+sample)\b", re.I)
_NON_FINDING_LINE = re.compile(r"(?i)^[ \t]*(?:#+[ \t]*|[-*][ \t]+)?\**[ \t]*(?:failure\s+paths?\s+(?:checked|tested)|acceptance\s+\d+\s*:\s*met\b|check\s+record:|prior\s+gate\s+findings:|deleted\s+test|(?:provides|check|verdict):)")
_FINDING_LINE = re.compile(r"(?i)^[ \t]*(?:[-*][ \t]+)?\**[ \t]*(?:f\d+\b|(?:\d+\.[ \t]+)?\**(?:critical|major|minor|findings?|zero[- ]witness\s+proof)\b|acceptance\s+\d+\s*:\s*unmet\b)")
_CANT_START_RE = re.compile(r"(?i)template\s+sections|missing\s+type\s+label|needs\s+exactly\s+one|more\s+than\s+one|unknown\s+(?:type|stage|priority)|already\s+merged|cannot\s+start|keyProblems|not\s+templated")
_LAND_TARGET = frozenset({"merged", "merge_intent", "merge_held", "merge_hold", "merged_outside_lane", "partial_merged", "ticket_closed", "close_failed", "round_cap", "round_cap_extended"})
_KNOWN_LAND = _LAND_TARGET | frozenset({"merge_health_probe", "issue_already_closed"})
_HEAD_EVS = _LAND_TARGET | frozenset({"scope_checked", "proof_run", "gate_queued", "prereview_queued", "prereview_findings", "launched", "attempt_started", "enqueued", "gate", "gate_verdict", "review", "gate_cap_waived", "pr_head"})
_LOOSE_REPOS, _LOOSE_CAP = frozenset({"shyamsivakumar/mac-ops"}), 3

class Decision(NamedTuple):
    action: str
    reason: str
    head: str | None
    ticket: int | None
    unknown: tuple[dict[str, Any], ...]

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _pos_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _is_partial_body(body: Any) -> bool: return isinstance(body, str) and bool(_PARTIAL_LINE.search(_FENCE.sub("\n", body)))
def _unstartable_open(d: Mapping[str, Any]) -> bool:
    labels = d.get("labels")
    return d.get("can_start") is False or d.get("templated") is False or (isinstance(labels, list) and not any(isinstance(x, str) and x.startswith("type:") for x in labels))

def _has_zero_witness(text: str, *, is_finding: bool = False) -> bool:
    for raw in _JSON_BLOCK.findall(text):
        try: p = json.loads(raw)
        except ValueError: continue
        if isinstance(p, Mapping) and isinstance(p.get("findings"), list) and any(isinstance(f, Mapping) and _ZW_RE.search(f"{f.get('bar_clause') or ''} {f.get('text') or ''}") for f in p["findings"]):
            return True
    in_find, in_skip = is_finding, False
    for ln in _FENCE.sub("\n", text).splitlines():
        s = ln.strip()
        if not s: in_find = is_finding and not in_skip; continue
        if _NON_FINDING_LINE.match(ln): in_find, in_skip = False, True; continue
        if _FINDING_LINE.match(ln): in_find, in_skip = True, False
        elif s.startswith("#"): in_find, in_skip = False, False
        if in_find and not in_skip and _ZW_RE.search(ln): return True
    return False

def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None: return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    d: Mapping[str, Any] = data or {}
    if any(w in ev for w in ("merge", "close", "round_cap", "land")) and ev not in _KNOWN_LAND: return ev, d, "unknown_land_event"
    if ev in _LAND_TARGET and (not _s(raw.get("repo")) or _pos_int(raw.get("pr")) is None or not _s(raw.get("head"))): return ev, d, "bad_land_target"
    if ev in ("ticket_opened", "start_refused") and (not _s(raw.get("repo")) or _pos_int(raw.get("ticket")) is None): return ev, d, "bad_ticket_target"
    return ev, d, None

def decide(events: Iterable[Any], repo: str, pr: int, *, head: str | None = None,
           base: str | None = None, pr_body: str | None = None, loose: bool | None = None) -> Decision:
    if not _s(repo) or _pos_int(pr) is None or (head is not None and not _s(head)):
        return Decision("wait", "invalid_args", None, None, ())
    rows = list(events)
    unk: list[dict[str, Any]] = []
    unk_idx: set[int] = set()
    cur_head: str | None = None
    ticket: int | None = None
    held: dict[str, str] = {}
    rcap, intents, partial, zw, close_failed = set(), set(), set(), set(), set()
    merged: dict[str, dict[str, Any]] = {}
    closed_pr = False
    closed_tickets, cant_start = set(), set()
    fail_heads: set[tuple[int, str]] = set()
    pr_tickets: dict[int, int] = {}
    loose_merges: dict[int, set[tuple[int, str]]] = {}

    for idx, raw in enumerate(rows):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); unk_idx.add(idx); continue
        r_repo, r_pr, r_head, r_tk = raw.get("repo"), _pos_int(raw.get("pr")), _s(raw.get("head")), _pos_int(raw.get("ticket"))
        if r_repo == repo:
            if r_pr is not None and r_tk is not None: pr_tickets[r_pr] = r_tk
            elif r_pr is not None and r_pr not in pr_tickets and ev in ("launched", "enqueued") and _s(d.get("title")):
                m = _TITLE_TICKET.search(d["title"])
                if m and int(m.group(2)) == r_pr: pr_tickets[r_pr] = int(m.group(1))
            if r_pr is not None and r_head and ev in ("gate", "gate_verdict", "review") and raw.get("kind") != "prereview":
                rtxt = next((d[k] for k in ("reply", "text", "lines") if isinstance(d.get(k), str)), None)
                if d.get("verdict") == "FAIL" or (rtxt is not None and gate.parse_reply(rtxt, r_head) == "FAIL"): fail_heads.add((r_pr, r_head))
            eff_tk = r_tk if r_tk is not None else (pr_tickets.get(r_pr) if r_pr is not None else None)
            if eff_tk is not None:
                if ev in ("ticket_closed", "issue_already_closed"): closed_tickets.add(eff_tk)
                elif ev == "ticket_started": cant_start.discard(eff_tk)
                elif ev == "start_refused" or (ev == "refused" and _CANT_START_RE.search(f"{d.get('reason') or ''} {d.get('error') or ''} {d.get('why') or ''}")): cant_start.add(eff_tk)
                elif ev == "ticket_opened" and _unstartable_open(d): cant_start.add(eff_tk)
                elif ev == "merged" and r_pr is not None and r_head and (d.get("verdict") == "FAIL" or (r_pr, r_head) in fail_heads):
                    loose_merges.setdefault(eff_tk, set()).add((r_pr, r_head))
        if r_repo != repo or r_pr != pr: continue
        if r_tk is not None: ticket = r_tk
        elif ticket is None and pr in pr_tickets: ticket = pr_tickets[pr]
        if r_head and ev in _HEAD_EVS: cur_head = r_head
        if not r_head: continue
        if ev in ("merge_held", "merge_hold"): held[r_head] = _s(d.get("reason")) or "merge_held"
        elif ev == "round_cap": rcap.add(r_head)
        elif ev in ("gate_cap_waived", "round_cap_extended"): rcap.discard(r_head)
        elif ev == "merge_intent": intents.add(r_head)
        elif ev in ("merged", "merged_outside_lane", "partial_merged"):
            info = merged.setdefault(r_head, {})
            if _s(d.get("verdict")): info["verdict"] = d["verdict"]
            if ev == "partial_merged" or d.get("partial") is True or _is_partial_body(d.get("body")): partial.add(r_head)
        elif ev in ("ticket_closed", "issue_already_closed"): closed_pr = True
        elif ev == "close_failed": close_failed.add(r_head)
        elif ev == "gate_finding" and _s(d.get("text")) and _has_zero_witness(d["text"], is_finding=True): zw.add(r_head)
        elif ev in ("gate", "gate_verdict", "review") and raw.get("kind") != "prereview":
            txt = next((d[k] for k in ("reply", "text", "lines") if isinstance(d.get(k), str)), None)
            if txt and _has_zero_witness(txt, is_finding=False): zw.add(r_head)

    target = head if head is not None else cur_head
    if target is None: return Decision("wait", "no_head", None, ticket, tuple(unk))
    if _is_partial_body(pr_body): partial.add(target)
    g_unk: list[dict[str, Any]] = []
    v = gate.verdict(rows, repo, pr, target, base=base, unknown=g_unk)
    unk.extend(u for u in g_unk if u.get("index") not in unk_idx)
    ut = tuple(sorted(unk, key=lambda u: int(u.get("index", 0))))
    if target in merged:
        if closed_pr or (ticket is not None and ticket in closed_tickets): return Decision("wait", "already_closed", target, ticket, ut)
        if ticket is None: return Decision("wait", "merged_no_ticket", target, None, ut)
        if target in close_failed: return Decision("hold", "close_failed", target, ticket, ut)
        if target in zw: return Decision("hold", "zero_witness_proof", target, ticket, ut)
        if target in partial: return Decision("wait", "partial_kept_open", target, ticket, ut)
        if v == "PASS": return Decision("close", "merged_pass", target, ticket, ut)
        if v == "FAIL" or (v == "none" and merged[target].get("verdict") == "FAIL"):
            if ticket in cant_start: return Decision("close", "loose_merge_cannot_start_redo", target, ticket, ut)
            if len(loose_merges.get(ticket, set()) | {(pr, target)}) > _LOOSE_CAP: return Decision("close", "loose_merge_cap_redo", target, ticket, ut)
            return Decision("wait", "loose_merge_requeue", target, ticket, ut)
        return Decision("wait", "gate_running", target, ticket, ut) if v == "running" else Decision("hold", "merged_without_gate_pass", target, ticket, ut)
    if target in zw: return Decision("hold", "zero_witness_proof", target, ticket, ut)
    if target in held: return Decision("hold", held[target], target, ticket, ut)
    if target in intents: return Decision("wait", "merge_in_flight", target, ticket, ut)
    if v == "PASS": return Decision("merge", "gate_pass", target, ticket, ut)
    if v == "SPLIT": return Decision("hold", "gate_split", target, ticket, ut)
    if v == "running": return Decision("wait", "gate_running", target, ticket, ut)
    if v == "FAIL" and ((repo in _LOOSE_REPOS and ticket is not None) if loose is None else (bool(loose) and ticket is not None)):
        return Decision("merge", "loose_merge_fail", target, ticket, ut)
    return Decision("hold", "round_cap", target, ticket, ut) if target in rcap else Decision("wait", "gate_fail" if v == "FAIL" else "no_gate_verdict", target, ticket, ut)
