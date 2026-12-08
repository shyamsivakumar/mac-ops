"""Pure PR-head gate verdict from journal events alone (Harness v2 FR4)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import re
from typing import Any, NamedTuple
from coordinator.v2 import journal

_FENCE, _JSON_BLOCK = re.compile(r"(?s)```.*?```"), re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
_EVIDENCE = re.compile(r"(?m)^[ \t]*(CHECK|PROVIDES|UI_VISUAL):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?")
_VERDICT_LINE, _SHA_RE = re.compile(r"VERDICT:\s*(PASS|FAIL)\b"), re.compile(r"^[0-9a-f]{40}$")
_VENDORS = (("claude", "anthropic"), ("gpt", "openai"), ("o3", "openai"), ("o4", "openai"), ("kimi", "moonshot"), ("gemini", "google"), ("grok", "xai"), ("deepseek", "deepseek"), ("glm", "zai"), ("qwen", "qwen"), ("minimax", "minimax"), ("cursor", "cursor"))
_VERDICT_EVS, _VERDICTS = frozenset({"gate", "gate_verdict", "review"}), frozenset({"PASS", "FAIL", "SPLIT"})
_SEVS = frozenset({"critical", "major", "minor", None})

Decision = NamedTuple("Decision", [("verdict", str), ("unknown", tuple[dict[str, Any], ...]), ("threads", tuple[str, ...]), ("rejected", tuple[str, ...])])

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _pr_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _num(v: Any) -> float | None: return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and (f := float(v)) == f and abs(f) < 1e308 else None
def vendor_of(model: Any) -> str | None:
    low = (_s(model) or "").strip().lower()
    if not low: return None
    return "cursor" if low.startswith(("cursor:", "cursor/")) else next((v for p, v in _VENDORS if low.split("/")[-1].split(":")[0].startswith(p)), None)
def _valid_finding(e: Any) -> bool: return isinstance(e, Mapping) and all(isinstance(e.get(k), str) for k in ("severity", "path", "text")) and "line" in e and (e["line"] is None or (isinstance(e["line"], int) and not isinstance(e["line"], bool)))

def parse_reply(reply: str, head: str, *, provides: bool = True, ui_visual: bool = False) -> str | None:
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
    plain = [re.sub(r"[*`]|(?<!\w)_|_(?!\w)", "", ln) for ln in lines]
    statuses = {(t, s) for t, s, sha in _EVIDENCE.findall("\n".join(plain)) if not sha or sha == head}
    findings = list(block["findings"]) if block is not None else []
    outcome = (str(block["verdict"]) if terminal in (None, str(block["verdict"])) else "CONFLICT") if block is not None else terminal
    if outcome == "CONFLICT" or (outcome in ("PASS", "FAIL") and any(s == "FAIL" and (outcome == "PASS" or (t, "PASS") in statuses) for t, s in statuses)):
        return "CONFLICT"
    chk, prv, uiv = f"CHECK: PASS {head}", f"PROVIDES: PASS {head}", f"UI_VISUAL: PASS {head}"
    only_minor = (terminal == "FAIL" and block is not None and bool(findings) and all(f["severity"] == "minor" for f in findings)
                  and chk in plain and (not provides or prv in plain) and (not ui_visual or uiv in plain) and not any(s == "FAIL" for _, s in statuses))
    return "PASS" if (only_minor or (terminal == "PASS" and chk in lines and (not provides or prv in lines) and (not ui_visual or uiv in lines))) else ("FAIL" if terminal == "FAIL" else None)

def _base_ok(want: str | None, out: str, d: Mapping[str, Any], tb: tuple[str | None, str | None]) -> bool:
    if not want: return True
    if _SHA_RE.match(want): return (d.get("base_sha") or tb[1] or d.get("base") or tb[0]) == want
    ev_b = d.get("base") or tb[0]
    return ev_b == want if out == "PASS" else (ev_b is None or ev_b == want)
def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None: return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    d: Mapping[str, Any] = data or {}
    return ev, d, ("unknown_gate_event" if any(w in ev for w in ("gate", "review", "verdict")) and ev not in journal.KNOWN_EVENTS else
                   "bad_finding_severity" if ev == "gate_finding" and d.get("severity") not in _SEVS else
                   "bad_prereview_findings" if ev == "prereview_findings" and "findings" in d and not isinstance(d["findings"], (str, list)) else None)
def _track_health(raw: Mapping[str, Any], d: Mapping[str, Any], overloaded: dict[str, bool]) -> None:
    rn = _s(d.get("runner")) or _s(raw.get("runner")) or _s(raw.get("actor")) or ""
    ov = d.get("overloaded") is True or d.get("over_admission") is True
    ld = _num(d["load"]) if "load" in d else _num(d.get("load1"))
    adm = next((v for k in ("admission_load", "admission_line", "admission_threshold", "max_load") if (v := _num(d.get(k))) is not None), None)
    if adm is None and (cpus := _num(d.get("cpus"))) and cpus > 0: adm = 2.0 * cpus
    if ld is not None and adm is not None and ld > adm: ov = True
    overloaded[rn] = ov
def _is_load_timeout(raw: Mapping[str, Any], d: Mapping[str, Any], overloaded: Mapping[str, bool]) -> bool:
    vals = tuple(v.strip().lower() for v in (raw.get("outcome"), d.get("outcome"), d.get("status"), d.get("verdict"), d.get("reason")) if isinstance(v, str))
    if "load_timeout" in vals: return True
    if not any(v in ("timed_out", "timeout") for v in vals): return False
    rn = _s(d.get("runner")) or _s(raw.get("runner"))
    return bool(d.get("overload") is True or d.get("overloaded") is True or raw.get("overload") is True or raw.get("overloaded") is True or (overloaded.get(rn, False) if rn else any(overloaded.values())))

def decide(events: Iterable[Any], repo: str, pr: int, head: str, *, base: str | None = None,
           builder_thread: str | None = None, builder_models: Iterable[str] = (), ui_visual: bool = False) -> Decision:
    if not _s(repo) or _pr_int(pr) is None or not _s(head): return Decision("none", (), (), ())
    att_pre, unk, rej, outs, thrs = f"gate:{repo}#{pr}:{head}", [], [], [], []
    bt, bm = ({builder_thread} if _s(builder_thread) else set()), {m for m in builder_models if _s(m)}
    tm: dict[str, str] = {}; tb: dict[str, tuple[str | None, str | None]] = {}; item_att: dict[Any, str] = {}
    active: set[tuple[str, Any]] = set(); idx_map: dict[tuple[str, Any], set[tuple[str, Any]]] = {}; overloaded: dict[str, bool] = {}

    def track(key: tuple[str, Any] | None, item: Any, att: Any, thr: Any) -> None:
        for tag, val in (("i", item), ("a", att), ("t", thr)):
            if val is not None and val != "":
                active.difference_update(idx_map.get((tag, val), ())) if key is None else idx_map.setdefault((tag, val), set()).add(key)
        if key is not None: active.add(key)

    for idx, raw in enumerate(events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); continue
        r_repo, r_pr, r_head = raw.get("repo"), raw.get("pr"), raw.get("head")
        thr, item, att, kind = _s(raw.get("thread")), raw.get("item"), _s(raw.get("attempt")), raw.get("kind")
        same_pr = r_repo == repo and _pr_int(r_pr) == pr
        same, eff_att = same_pr and r_head == head, att or (item_att.get(item) if item is not None else None)
        if item is not None and att: item_att[item] = att
        if ev == "runner_health": _track_health(raw, d, overloaded); continue
        if _is_load_timeout(raw, d, overloaded): track(None, item, eff_att, thr); continue
        if ev in ("launched", "attempt_started"):
            if thr and _s(raw.get("model")): tm[thr] = raw["model"]
            if thr and (d.get("base") or d.get("base_sha")): tb[thr] = (_s(d.get("base")), _s(d.get("base_sha")))
            if same_pr and kind in ("build", "fix", "continue"):
                if thr: bt.add(thr)
                if same and _s(raw.get("model")): bm.add(raw["model"])
        base_ok = not base or not d.get("base") or d.get("base") == base
        att_ok = att is not None and (att == att_pre or att.startswith(att_pre + ":"))
        if (ev == "gate_queued" and same or ev in ("attempt_started", "activity_started") and ((same and kind == "gate") or att_ok)) and base_ok:
            track(("i", item) if item is not None else (("a", att) if att else ("u", idx)), item, eff_att, thr)
        elif ev == "launched" and same and kind == "gate":
            track(None, item, eff_att, None)
            if base_ok: track(("t", thr) if thr else (("i", item) if item is not None else ("u", idx)), item, eff_att, thr)
        elif ev in ("attempt_ended", "job_ended", "activity_ended"): track(None, item, eff_att, thr)
        elif (ev in _VERDICT_EVS or ev == "gate_finding") and kind != "prereview":
            if not _s(r_repo) or _pr_int(r_pr) is None or not _s(r_head): unk.append({"index": idx, "event": ev, "reason": "bad_verdict_target"}); continue
            if not same: continue
            if ev == "gate_finding":
                sev, txt = d.get("severity"), d.get("text")
                parsed = parse_reply(txt, head, ui_visual=ui_visual) if sev is None and isinstance(txt, str) else None
                out = "FAIL" if sev in ("critical", "major") else ("SPLIT" if parsed == "CONFLICT" else ("FAIL" if parsed == "FAIL" else None))
            else:
                reply, decl = next((d[f] for f in ("reply", "text", "lines") if f in d and d[f] is not None), None), d.get("verdict")
                if (reply is not None and not isinstance(reply, str)) or (decl is not None and decl not in _VERDICTS) or (reply is None and decl is None):
                    unk.append({"index": idx, "event": ev, "reason": "bad_verdict_payload"}); continue
                parsed = parse_reply(reply, head, ui_visual=ui_visual) if reply is not None else None
                out = "SPLIT" if parsed == "CONFLICT" else parsed
            if out is None: continue
            if not _base_ok(base, out, d, tb.get(thr, (None, None)) if thr else (None, None)): rej.append("base_mismatch"); continue
            ev_bt = bt | ({d["builder_thread"]} if _s(d.get("builder_thread")) else set())
            ev_bm = bm | ({d["builder_model"]} if _s(d.get("builder_model")) else set()) | ({m for m in d["builder_models"] if _s(m)} if isinstance(d.get("builder_models"), list) else set())
            rvs = {vendor_of(m) for m in (d.get("reviewer_model"), raw.get("model"), tm.get(thr) if thr else None) if _s(m)} - {None}
            bvs = {vendor_of(m) for m in ev_bm} - {None}
            if thr and thr in ev_bt: rej.append("same_thread")
            elif rvs & bvs: rej.append("same_vendor")
            elif out == "PASS" and bvs and not rvs: rej.append("unknown_reviewer_vendor")
            else: track(None, item, eff_att, thr); outs.append(out); (thrs.append(thr) if thr and thr not in thrs else None)
    final = ("SPLIT" if "SPLIT" in outs or ("PASS" in outs and "FAIL" in outs) else "FAIL" if "FAIL" in outs else ("running" if active else "PASS") if "PASS" in outs else "running" if active else "none")
    return Decision(final, tuple(unk), tuple(thrs), tuple(rej))
def verdict(events: Iterable[Any], repo: str, pr: int, head: str, *, base: str | None = None, builder_thread: str | None = None, builder_models: Iterable[str] = (), unknown: list[dict[str, Any]] | None = None, ui_visual: bool = False) -> str:
    res = decide(events, repo, pr, head, base=base, builder_thread=builder_thread, builder_models=builder_models, ui_visual=ui_visual)
    if unknown is not None: unknown.extend(res.unknown)
    return res.verdict
