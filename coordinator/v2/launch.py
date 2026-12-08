"""Pure launch planning and attempt tracking from journal events (Harness v2 FR2)."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Set as AbstractSet
import math, re
from typing import Any, Dict, NamedTuple, Optional, Tuple

DEFAULT_BASE_REF, DEFAULT_CAP, DEFAULT_REVIEW_MAX, DEFAULT_LOCAL_SLOTS, DEFAULT_CPUS, MAX_ATTEMPTS, EARLY_END_LOOP_CAP, MAX_WASTED_RUNS = "origin/main", 999, 999, 4, 14, 3, 2, 3
_WASTED_STATUSES = frozenset(("failed", "cut", "superseded"))
BUILD_TASK_TYPES = frozenset("standard risky design large ui research rca chore worker quick hard".split())
TASK_TYPES = BUILD_TASK_TYPES | frozenset(("fix", "review", "panel"))
REVIEW_KINDS, REVIEW_PREFIXES = frozenset(("gate", "review", "prereview", "vote")), ("gate:", "prereview:", "review:", "vote:")
DISPATCHABLE_TOOLS, RUNTIME_MODES = frozenset(("t3_thread_launch", "t3_thread_send")), frozenset(("approval-required", "auto-accept-edits", "auto", "full-access"))
LOCAL_REPOS, AMP_UNSUPPORTED = frozenset("cinejar catalouge openscan recoup tunerise mac-ops".split()), frozenset(("openai/gpt-6.1-terra", "openai/gpt-6.2-terra", "google-vertex/gemini-4-carbon"))
_AMP_PREFIXES, _DOMAIN_TOKENS = {"gpt": "openai", "claude": "anthropic", "gemini": "google-vertex", "grok": "xai"}, ("launch", "attempt", "enqueue", "dispatch", "placement", "provider_", "slots")
_VENDORS = tuple(p.split(":") for p in "claude:anthropic gpt:openai o3:openai o4:openai kimi:moonshot gemini:google grok:xai deepseek:deepseek glm:zai qwen:qwen minimax:minimax cursor:cursor".split())
_PROVIDER_EVENTS = frozenset("provider_blocked provider_exhausted provider_rate_limited provider_probe_failed provider_unblocked".split())
_STATE_EVENTS = _PROVIDER_EVENTS | frozenset("attempt_started launched attempt_ended job_ended thread_ended dropped launch_failed limit_learned route_observed run_early_end dead_run_reported run_reaped merged partial_merged ticket_unparked".split())
_KNOWN_LAUNCH_EVENTS = _STATE_EVENTS | frozenset("after_launch_failed conflict_sent enqueued fix_sent gate_queued launch_deferred placement prereview_queued refused resend route_result slots thread_archived ticket_started".split())
_SHA_RE, _BASE_REF_RE = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[A-Za-z0-9._/-]+$")
_REQ_TICKET, _REQ_HEADED = re.compile(r"^ticket:([^#:\s]+/[^#:\s]+)#(\d+):a(\d+)$"), re.compile(r"^(gate|fix|review|prereview|prereview-fix|vote|check):([^#:\s]+/[^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::(.+))?$")
_SOL_OPT, _LIGHT, _HARD = [{"id": "reasoningEffort", "value": "max"}], ("quick", "chore", "standard", "ui", "research"), ("rca", "risky", "design", "hard")

DEFAULT_MODELS: dict[str, tuple[dict[str, Any], ...]] = {
    grp: tuple({"id": r[0], "selection": {"instanceId": r[1], "model": r[2], **({"options": _SOL_OPT} if "M" in r[4:] else {})}, "vendor": r[3], **({"leads": _HARD} if "L" in r[4:] else {}), **({"only": _LIGHT if "l" in r[4:] else _HARD} if "l" in r[4:] or "H" in r[4:] else {})} for r in (s.split() for s in rows))
    for grp, rows in {
        "build": ("neon antigravity gemini-4-neon google L", "cursor cursor default cursor", "terra codex gpt-6.1-terra openai l", "sonnet claudeAgent claude-sonnet-5-5 anthropic l", "carbon antigravity gemini-4-carbon google l", "sol codex gpt-6.2-sol openai M L H", "opus claudeAgent claude-opus-5-5 anthropic L H"),
        "fix": ("neon antigravity gemini-4-neon google", "sol-max codex gpt-6.2-sol openai M", "cursor cursor default cursor", "sonnet claudeAgent claude-sonnet-5-5 anthropic", "carbon antigravity gemini-4-carbon google"),
        "review": ("astra-api openai-api openai/gpt-6.2-astra openai", "astra-sub codex gpt-6.2-astra openai", "opus-api anthropic-api anthropic/claude-opus-5-5 anthropic", "opus-sub claudeAgent claude-opus-5-5 anthropic", "neon antigravity gemini-4-neon google", "sol codex gpt-6.2-sol openai"),
        "panel": ("fable claudeAgent claude-fable-5-2 anthropic", "astra codex gpt-6.2-astra openai", "grok cursor grok-4.7 xai", "sonnet claudeAgent claude-sonnet-5-5 anthropic"),
    }.items()
}
DEFAULT_REPOS: dict[str, dict[str, Any]] = {
    (r[0] if "/" in r[0] else f"shyamsivakumar/{r[0]}"): {"key": r[1], "projectId": f"mcp:{r[2]}", **({"platform": "ios"} if len(r) > 3 else {})}
    for r in (s.split() for s in (
        "strategy-replay-workbench SRW a187512a-ba4d-430a-826c-e305adc8f72e", "mac-ops MO a55b7217-1c6b-462c-806f-81c1b9604f33", "scrapers SCR 6c792995-7da6-49cf-88ac-53188fb1cfbd", "sams-llm-wiki LMW 53d72301-944e-470c-aced-9ecbca84bd8e", "scripture-scroll STS a064ca62-3006-4afd-af51-1061d21ab29b ios", "CineJar JAR 44f6ef91-82c0-4022-8f8a-ccccdbde2b67 ios",
        "fantasy-football-toolkit FFBT 81c77e25-64b1-48ee-a4ef-1b9ca2b50407", "openscan OPN 443142ae-f2b3-4c2e-8d12-8774042fd47c ios", "recoup RCP 7a64fb00-f498-43c2-a560-e792deb71715 ios", "catalouge CTL 5aa90db1-b09a-4637-903f-7057b9a4fea1 ios", "tunerise TNR de991f1e-33dc-4570-86d9-5a0a8a47a8f5 ios", "digitized/Concerning NING fd6cecd8-8494-41bb-9d42-63dac0ae1a8d"))
}
LaunchRequest = NamedTuple("LaunchRequest", [("attempt", str), ("tool", str), ("kind", str), ("task_type", Optional[str]), ("model_selection", Optional[Dict[str, Any]]), ("workspace", str), ("workspace_reason", str), ("workspace_strategy", Optional[Dict[str, Any]]), ("brief", str), ("title", str), ("project_id", Optional[str]), ("repo", Optional[str]), ("ticket", Optional[int]), ("pr", Optional[int]), ("head", Optional[str]), ("thread_id", Optional[str]), ("runtime_mode", str)])
Plan = NamedTuple("Plan", [("requests", Tuple[LaunchRequest, ...]), ("attempts", Tuple[Dict[str, Any], ...]), ("skipped", Tuple[Dict[str, Any], ...]), ("unknown", Tuple[Dict[str, Any], ...])])

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _gs(m: Mapping[str, Any], *keys: str) -> str | None: return next((v for k in keys if (v := _s(m.get(k)))), None)
def _is_seq(v: Any) -> bool: return isinstance(v, Iterable) and not isinstance(v, (str, bytes))
def _int(v: Any, lo: int = 1) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v >= lo else None
def _finite(v: Any) -> float | None: return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) else None
def _copy_sel(sel: Mapping[str, Any]) -> dict[str, Any]: return {"instanceId": sel["instanceId"], "model": sel["model"], **({"options": [dict(o) if isinstance(o, Mapping) else o for o in sel["options"]]} if isinstance(sel.get("options"), list) else {})}
def identity(sel: Any) -> str: return f"{sel['instanceId']}:{sel['model'].split('/')[-1]}" if isinstance(sel, Mapping) and _s(sel.get("instanceId")) and _s(sel.get("model")) else ""
def _is_blk(sel: Mapping[str, Any], blocked: AbstractSet[str], models: Mapping[str, Any]) -> bool: return bool(({identity(sel), _s(sel.get("instanceId")), vendor_of(sel, models)} - {None, ""}) & blocked)

def model_shape_ok(sel: Any) -> bool:
    inst, m = (_s(sel.get("instanceId")), _s(sel.get("model"))) if isinstance(sel, Mapping) else (None, None)
    return bool(inst and m and inst == inst.strip() and m == m.strip() and all(p and p == p.strip() for p in m.split("/")) and (inst == "router" or not m.startswith("task/")))

def is_retired(sel: Any) -> bool:
    inst, m = (str(sel.get("instanceId") or "").lower(), str(sel.get("model") or "").lower()) if isinstance(sel, Mapping) else (sel.lower().partition(":")[0::2] if isinstance(sel, str) else ("", ""))
    return inst == "morph" or m.startswith(("morph/", "morph-")) or (isinstance(sel, Mapping) and ("/morph-" in m or (inst in ("router", "pi") and m.startswith("task/") and m[5:] in TASK_TYPES - {"review", "panel"})))

def vendor_of(model: Any, models: Mapping[str, Any] = DEFAULT_MODELS) -> str | None:
    want_id, low = (identity(model), (_s(model.get("model")) or "").strip().lower()) if isinstance(model, Mapping) else ("", (_s(model) or "").strip().lower())
    if low.startswith(("cursor:", "cursor/")): return "cursor"
    name = low.rsplit("/", 1)[-1].split(":")[0]
    if hit := next(((_s(e.get("vendor")),) for g in models.values() for e in (g if isinstance(g, Iterable) else ()) if isinstance(e, Mapping) and isinstance(sel := e.get("selection"), Mapping) and ((want_id and identity(sel) == want_id) or (name and str(sel.get("model") or "").rsplit("/", 1)[-1].lower() == name))), None): return hit[0]
    return next((v for p, v in _VENDORS if name.startswith(p)), None) if name else None

def supports_amp(sel: Any) -> bool:
    if not model_shape_ok(sel): return False
    m = str(sel["model"]).removeprefix("antigravity-acp/")
    m = m if "/" in m else (f"{_AMP_PREFIXES[p]}/{m}" if (p := m.split("-", 1)[0]) in _AMP_PREFIXES else "")
    return m.startswith(("openai/", "anthropic/", "google-vertex/", "xai/")) and m not in AMP_UNSUPPORTED

def _parse_req(cid: str) -> dict[str, Any]:
    if m := _REQ_TICKET.match(cid): return {"kind": "build", "repo": m[1], "ticket": int(m[2]), "attempt_num": int(m[3])}
    return {"kind": {"prereview-fix": "fix", "prereview": "review", "vote": "gate"}.get(m[1], m[1]), "repo": m[2], "pr": int(m[3]), "head": m[4], "suffix": m[5]} if (m := _REQ_HEADED.match(cid)) else {}

def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev, data, it = _s(raw.get("event")), raw.get("data"), raw.get("item")
    if ev is None: return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    if it is not None and (not isinstance(it, (int, str)) or isinstance(it, bool)): return ev, {}, "bad_item"
    d: Mapping[str, Any] = data or {}
    if ev not in _KNOWN_LAUNCH_EVENTS: return ev, d, ("unknown_launch_event" if any(t in ev for t in _DOMAIN_TOKENS) else None)
    return ev, d, (
        "bad_attempt_started" if ev == "attempt_started" and not _s(raw.get("attempt")) else
        "bad_attempt_ended" if ev == "attempt_ended" and not (_s(raw.get("attempt")) or _int(raw.get("attempt"))) else
        "bad_provider_event" if ev in _PROVIDER_EVENTS and not (_s(d.get("provider")) or _s(raw.get("provider"))) else
        "bad_route_observed" if ev == "route_observed" and (not _s(d.get("provider")) or not isinstance(d.get("success"), bool)) else
        "bad_placement_payload" if ev == "placement" and d.get("where") not in ("local", "amp", "remote", None) else
        "bad_slots_payload" if ev == "slots" and any(d.get(k) is not None and (not isinstance(d[k], int) or isinstance(d[k], bool)) for k in ("live", "cap")) else None)

def _fold_state(state: Any) -> dict[str, Any]:
    cfg: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
    raw_in = state.get("events", ()) if isinstance(state, Mapping) else (state.events if hasattr(state, "events") and _is_seq(state.events) else state)
    unk, raw_events = ([], raw_in) if _is_seq(raw_in) else ([{"index": -1, "event": None, "reason": "bad_events" if isinstance(state, Mapping) else "bad_state"}], ())
    overflow, max_ts, orb_reset_at = _s(cfg.get("overflow_provider")) or "amp", 0.0, 0.0
    open_att: dict[str, dict[str, Any]] = {}; term_sig: dict[str, dict[str, Any]] = {}; pr_builder_sel: dict[tuple[str, int], dict[str, Any]] = {}; item_att: dict[Any, str] = {}
    thr_att: dict[str, str] = {}; receipts: dict[str, str] = {}; blocked_exp: dict[str, float] = {}; capacity: dict[str, float] = {}; failed_tries: Counter[str] = Counter(); dropped_keys: set[str] = set()
    failed_models: defaultdict[str, set[str]] = defaultdict(set); pr_builders: defaultdict[tuple[str, int], set[str]] = defaultdict(set); head_authors: defaultdict[tuple[str, int, str], set[str]] = defaultdict(set)
    early_ends: defaultdict[str, set[str]] = defaultdict(set); dead_threads: set[str] = set(); wasted_runs: defaultdict[tuple[str, int], set[str]] = defaultdict(set); latest_build: dict[tuple[str, int], str] = {}; delivered_atts: set[str] = set()
    def note_author(er: Any, ep: Any, eh: Any, ek: Any, mod: Any, prov: Any = None) -> None:
        if er and ep and mod:
            if ek == "build": pr_builders[(er, ep)].add(mod)
            if ek == "build" and prov: pr_builder_sel[(er, ep)] = {"instanceId": prov, "model": mod}
            if eh and ek in ("build", "fix", "continue"): head_authors[(er, ep, eh)].add(mod)
    for idx, raw in enumerate(raw_events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); continue
        if (ts := _finite(raw.get("ts"))) is not None and ts > max_ts: max_ts = ts
        if ev not in _STATE_EVENTS: continue
        att_s, item, thr, kind, repo, pr, head, model, req = _s(raw.get("attempt")), raw.get("item"), _s(raw.get("thread")), _s(raw.get("kind")), _s(raw.get("repo")), _int(raw.get("pr")), _s(raw.get("head")), _s(raw.get("model")), _s(d.get("request"))
        ea_req = att_s or req or item_att.get(item)
        if ev == "attempt_started" and att_s:
            p = _parse_req(att_s)
            er, et, ep, eh, ek, prov = repo or p.get("repo"), _int(raw.get("ticket")) or p.get("ticket"), pr or p.get("pr"), head or p.get("head"), kind or p.get("kind") or "build", _s(d.get("provider"))
            open_att[att_s] = {"attempt": att_s, "item": item, "thread": thr, "kind": ek, "repo": er, "ticket": et, "pr": ep, "head": eh, "model": model, "provider": prov, "workspace": _s(d.get("workspace")) or "local", "started": _finite(d.get("started")) or ts or 0.0}
            if ek == "build" and er and et is not None: latest_build[(er.lower(), et)] = att_s.lower()
            if item is not None: item_att[item] = att_s
            if thr: thr_att[thr] = att_s
            note_author(er, ep, eh, ek, model, prov)
        elif ev == "launched":
            if ea_req and thr:
                receipts[ea_req] = thr; thr_att[thr] = ea_req
                if ea_req in open_att: open_att[ea_req].update(thread=thr, **({"workspace": "amp"} if thr.startswith(("runner:", "T-")) else {}))
            p = _parse_req(ea_req) if ea_req and not (repo and pr) else {}
            note_author(repo or p.get("repo"), pr or p.get("pr"), head or p.get("head"), kind, model)
        elif ev == "attempt_ended":
            if ea := (att_s or (f"ticket:{repo}#{t_num}:a{att_n}" if (att_n := _int(raw.get("attempt"))) and repo and (t_num := _int(raw.get("ticket"))) else None) or item_att.get(item) or thr_att.get(thr or "")):
                prev = open_att.pop(ea, None); term_sig.pop(ea, None)
                st_v, p = (_gs(d, "status", "outcome") or "").lower(), _parse_req(ea)
                wr, wt, wk = repo or (prev or {}).get("repo") or p.get("repo"), _int(raw.get("ticket")) or (prev or {}).get("ticket") or p.get("ticket"), kind or (prev or {}).get("kind") or p.get("kind")
                if st_v in _WASTED_STATUSES and wr and wt is not None and wk in (None, "build") and ea.lower() not in delivered_atts: wasted_runs[(wr.lower(), wt)].add(ea.lower())
        elif ev == "run_early_end" and thr: early_ends[thr].add(_s(d.get("run")) or _s(d.get("key")) or f"idx:{idx}")
        elif ev == "dead_run_reported":
            if thr: dead_threads.add(thr)
            if repo and (wt := _int(raw.get("ticket"))) is not None: wasted_runs[(repo.lower(), wt)].add((att_s or thr or f"dead:{idx}").lower())
        elif ev == "run_reaped":
            if thr: dead_threads.add(thr)
            ea = _s(d.get("run_id")) or att_s or thr_att.get(thr or "")
            prev = open_att.pop(ea, None) if ea else None
            if ea: term_sig.pop(ea, None)
            p = _parse_req(ea) if ea else {}
            wr, wt, wk = repo or (prev or {}).get("repo") or p.get("repo"), _int(raw.get("ticket")) or (prev or {}).get("ticket") or p.get("ticket"), kind or (prev or {}).get("kind") or p.get("kind")
            if wr and wt is not None and wk in (None, "build"): wasted_runs[(wr.lower(), wt)].add((ea or f"reaped:{idx}").lower())
        elif ev in ("merged", "partial_merged") and repo and (wt := _int(raw.get("ticket"))) is not None:
            if la := latest_build.get((repo.lower(), wt)): delivered_atts.add(la)
        elif ev == "ticket_unparked" and repo and (wt := _int(raw.get("ticket"))) is not None: wasted_runs.pop((repo.lower(), wt), None)
        elif ev in ("job_ended", "thread_ended", "dropped"):
            ea = att_s or _s(d.get("job_id")) or ea_req or thr_att.get(thr or "")
            if ev == "dropped" and ea: dropped_keys.add(ea)
            if ea in open_att: term_sig[ea] = {"outcome": {"finished": "completed", "done": "completed"}.get(o := (_gs(d, "outcome", "status") or ("dropped" if ev == "dropped" else "completed")), o), "thread": thr or open_att[ea].get("thread"), "ts": ts}
        elif ev == "launch_failed" and ea_req:
            failed_tries[ea_req] = max(failed_tries[ea_req] + 1, _int(d.get("tries")) or 1)
            if model: failed_models[":".join(ea_req.split(":")[:3]) if ea_req.startswith(REVIEW_PREFIXES) else ea_req].add(f"{rp}:{model.split('/')[-1]}" if (rp := (open_att.get(ea_req) or {}).get("provider")) else model)
            if ea_req in open_att and not open_att[ea_req].get("thread"): term_sig[ea_req] = {"outcome": "failed", "thread": None, "ts": ts}
        elif ev in _PROVIDER_EVENTS or ev == "limit_learned":
            if not (prov := _s(d.get("provider")) or _s(raw.get("provider"))) or is_retired(prov): continue
            if ev == "provider_unblocked": blocked_exp.pop(prov, None); continue
            exp = _finite(d.get("reset_at")) or _finite(d.get("expires_at"))
            if exp is None: exp = math.inf if ev == "provider_probe_failed" else (ts or 0.0) + 86400.0 if ev == "provider_exhausted" else (ts or 0.0) + secs if (secs := _finite(d.get("seconds"))) and secs > 0 else math.inf
            blocked_exp[prov] = max(blocked_exp.get(prov, 0.0), exp)
            if ev == "provider_exhausted" and prov == overflow: orb_reset_at = max(orb_reset_at, exp)
        elif ev == "route_observed" and (prov := _s(d.get("provider"))) and (dem := _finite(d.get("demand"))) and dem > 0:
            capacity[prov] = max(capacity.get(prov, dem), dem) if d.get("success") else max(1.0, min(capacity.get(prov, dem), dem - 1.0))
    now = nv if (nv := _finite(cfg.get("now"))) is not None else max_ts
    reconciled = []
    for ak, sig in list(term_sig.items()):
        if (rec := open_att.pop(ak, None)) is None: continue
        reconciled.append({"event": "attempt_ended", "actor": "launch", "attempt": ak, "item": rec.get("item"), "thread": sig.get("thread"), "repo": rec.get("repo"), "pr": rec.get("pr"), "head": rec.get("head"), "data": {"outcome": sig["outcome"], "seconds": round(max(0.0, sig["ts"] - rec["started"]) if isinstance(sig.get("ts"), float) and rec.get("started") else 0.0, 3)}})
        if str(sig["outcome"]).lower() in _WASTED_STATUSES and rec.get("kind") in (None, "build") and rec.get("repo") and rec.get("ticket") is not None and ak.lower() not in delivered_atts: wasted_runs[(rec["repo"].lower(), rec["ticket"])].add(ak.lower())
    ac = Counter({k: v for k, v in (cfg.get("active_counts") or {}).items() if isinstance(k, str) and _int(v)} if isinstance(cfg.get("active_counts"), Mapping) else {})
    ac.update(f"{r['provider']}:{r['model'].split('/')[-1]}" for r in open_att.values() if r.get("provider") and r.get("model"))
    return {"cfg": cfg, "models": cfg["models"] if isinstance(cfg.get("models"), Mapping) else DEFAULT_MODELS, "repos": cfg["repos"] if isinstance(cfg.get("repos"), Mapping) else DEFAULT_REPOS,
            "local_repos": frozenset(str(x).casefold().rstrip("/").rsplit("/", 1)[-1] for x in cfg["local_repos"]) if _is_seq(cfg.get("local_repos")) else LOCAL_REPOS,
            "live_local": cfg["live_local"] if "live_local" in cfg else sum(1 for r in open_att.values() if r.get("workspace") != "amp"),
            "open_attempts": open_att, "open_ticket_builds": {(r["repo"].lower(), r["ticket"]) for r in open_att.values() if r.get("kind") == "build" and r.get("repo") and r.get("ticket") is not None}, "early_ends": early_ends, "dead_threads": dead_threads, "wasted_runs": wasted_runs, "receipts": receipts, "failed_tries": failed_tries, "dropped_keys": dropped_keys, "failed_models": failed_models, "orb_cooled": orb_reset_at > now, "capacity": capacity, "active_counts": ac, "pr_builders": pr_builders, "pr_builder_sel": pr_builder_sel, "head_authors": head_authors, "reconciled": reconciled, "unknown": unk,
            "blocked": {p for p, exp in blocked_exp.items() if exp > now} | ({x for x in cfg["blocked"] if isinstance(x, str) and x and not is_retired(x)} if _is_seq(cfg.get("blocked")) else set())}

def _repo_meta(repo: str | None, pid: str | None, repos: Mapping[str, Any]) -> tuple[str | None, Mapping[str, Any]]:
    if repo and isinstance(repos.get(repo), Mapping): return repo, repos[repo]
    low = repo.casefold() if repo else ""
    return next(((n, r) for n, r in repos.items() if isinstance(r, Mapping) and ((low and low in (n.casefold(), n.casefold().rsplit("/", 1)[-1])) or (pid and r.get("projectId") == pid))), (repo, {}))

def _place(repo: str | None, repo_cfg: Mapping[str, Any], *, scratch: bool, st: Mapping[str, Any]) -> tuple[str | None, str]:
    cfg = st["cfg"]
    if scratch: return "local", "scratch"
    if repo_cfg.get("platform") == "ios": return ("amp", "iOS requires the M1 runner") if cfg.get("m1_available", True) is not False else (None, "ios_runner_unavailable")
    if (name := (repo or "").casefold().rstrip("/").rsplit("/", 1)[-1]) and name in st["local_repos"]: return "local", "local repository"
    slots, load, live = cfg.get("local_slots", DEFAULT_LOCAL_SLOTS), _finite(cfg.get("load")), st["live_local"]
    if type(slots) is not int or slots <= 0 or load is None or load < 0 or type(live) is not int or live < 0:
        return "local", ("slots unread" if type(slots) is not int or slots <= 0 else "load unread" if load is None or load < 0 else "live unread")
    limit = 0.75 * (_int(cfg.get("cpus")) or DEFAULT_CPUS)
    return ("local", f"{live}/{slots} slots, load {load:.1f}") if live < slots and load < limit else (("local", "learned provider pressure") if st["orb_cooled"] else ("amp", f"load {load:.1f}" if load >= limit else f"{live}/{slots} slots, load {load:.1f}"))

def _pick(entries: Iterable[Mapping[str, Any]], *, task_type: str, pref: str | None, blocked: AbstractSet[str], require_amp: bool, cap: Mapping[str, float], ac: Counter[str], ex_v: AbstractSet[str] = frozenset(), no_oapi: bool = False) -> dict[str, Any] | None:
    cand = []
    for idx, e in enumerate(entries):
        if not isinstance(e, Mapping) or not isinstance(sel := e.get("selection"), Mapping): continue
        eid, vendor, prov = _s(e.get("id")), _s(e.get("vendor")), _s(sel.get("instanceId"))
        if (no_oapi and prov == "openai-api") or (eid != pref and e.get("only") and task_type not in e["only"]) or vendor in ex_v or ({identity(sel), prov, vendor} - {None, ""}) & blocked or (require_amp and not supports_amp(sel)): continue
        pstr = str(sel["instanceId"])
        cand.append(((0 if eid == pref else (1 if task_type in (e.get("leads") or ()) else 2), (cap_v := cap.get(pstr)) is not None and sum(c for k, c in ac.items() if k.partition(":")[0] == pstr) >= cap_v, idx), sel))
    return _copy_sel(min(cand, key=lambda x: x[0])[1]) if cand else None

def _select_model(w: Mapping[str, Any], kind: str, task_type: str, repo: str | None, pr: int | None, head: str | None, attempt: str, *, require_amp: bool, st: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    models, list_name = st["models"], (task_type if task_type in ("review", "fix", "panel") else "build")
    entries, after_refusal = models.get(list_name) or (), bool(w.get("afterRefusal") or w.get("after_refusal"))
    blocked = set(st["blocked"]) | {x for x in (w.get("refused") or ()) if isinstance(x, str) and x} | (st["failed_models"].get(":".join(attempt.split(":")[:3]) if attempt.startswith(REVIEW_PREFIXES) else attempt, set()) if kind in REVIEW_KINDS else set())
    flat_bm: list[Any] = [m for k in ("builder_models", "builderModels") if _is_seq(w.get(k)) for m in w[k]] + ([w["builder_model"]] if _s(w.get("builder_model")) else []) + (list(st["pr_builders"].get((repo, pr), ())) + (list(st["head_authors"].get((repo, pr, head), ())) if head else []) if repo and pr else [])
    b_vendors, exp_sel = {v for m in flat_bm if (v := vendor_of(m, models))}, (w["modelSelection"] if "modelSelection" in w else w.get("model_selection"))
    if exp_sel is not None and not (task_type != "panel" and model_shape_ok(exp_sel) and is_retired(exp_sel)):
        if not model_shape_ok(exp_sel) or (task_type == "panel" and not any(isinstance(e, Mapping) and identity(e.get("selection")) == identity(exp_sel) for e in entries)): return None, "bad_model_selection"
        if list_name == "build" and exp_sel.get("instanceId") == "openai-api": return None, "openai_api_build_forbidden"
        if kind in REVIEW_KINDS and vendor_of(exp_sel, models) in b_vendors: return None, "same_vendor_reviewer"
        blk, unsup = _is_blk(exp_sel, blocked, models), require_amp and not supports_amp(exp_sel)
        if not (blk or unsup): return _copy_sel(exp_sel), None
        if not after_refusal: return None, ("model_blocked" if blk else "model_unsupported_on_amp")
    if task_type == "panel": return None, "panel_requires_model"
    pref = _gs(w, "preferred", "builder", "model")
    if pref and not any(isinstance(e, Mapping) and e.get("id") == pref for e in entries):
        pref = next((e["id"] for e in entries if isinstance(e, Mapping) and isinstance(e.get("selection"), Mapping) and e["selection"].get("model", "").rsplit("/", 1)[-1] == pref.rsplit("/", 1)[-1]), None)
    kw = dict(pref=pref, blocked=blocked, require_amp=require_amp, cap=st["capacity"], ac=st["active_counts"])
    if kind in REVIEW_KINDS: ex = {v for v in (w.get("exclude_vendors") or ()) if isinstance(v, str) and v}; picked = _pick(entries, task_type="review", ex_v=b_vendors | ex, **kw) or (ex and _pick(entries, task_type="review", ex_v=b_vendors, **kw)) or None
    elif task_type == "fix" and not pref and not after_refusal and repo and pr and (reused := st["pr_builder_sel"].get((repo, pr))) and model_shape_ok(reused) and not is_retired(reused) and not _is_blk(reused, blocked, models) and (not require_amp or supports_amp(reused)): picked = _copy_sel(reused)
    else: picked = _pick(entries, task_type=task_type, no_oapi=(list_name == "build"), **kw)
    return (picked, None) if picked else (None, "all_models_blocked")

def _ws_strategy(w: Mapping[str, Any], kind: str, head: str | None, base: str, base_sha: str | None, scratch: bool) -> tuple[dict[str, Any] | None, str | None]:
    raw_ws = w["workspaceStrategy"] if "workspaceStrategy" in w else w.get("workspace_strategy")
    ws: dict[str, Any] | None = {"type": raw_ws} if isinstance(raw_ws, str) else (dict(raw_ws) if isinstance(raw_ws, Mapping) else None)
    if raw_ws is not None and ws is None: return None, "bad_workspace_strategy"
    if kind in REVIEW_KINDS:
        if _gs(w, "threadId", "thread_id"): return None, "gate_requires_new_thread"
        t_sha = base_sha if base_sha and _SHA_RE.match(base_sha) else None
        if not _BASE_REF_RE.fullmatch(base) or base.startswith("refs/pull/") or (base_sha is not None and not t_sha): return None, "gate_requires_worktree"
        allowed = {f"origin/{base}"} | ({t_sha} if t_sha else set())
        if head and (head in allowed or base_sha == head): return None, "gate_workspace_on_head"
        ws = ws or {"type": "worktree", "baseRef": t_sha or f"origin/{base}", "startFromOrigin": True}
        if ws.get("type") != "worktree" or ws.get("startFromOrigin") is not True or not (ref := _s(ws.get("baseRef"))) or not set(ws) <= {"type", "baseRef", "startFromOrigin"}: return None, "gate_requires_worktree"
        if (head and ref == head) or ref.startswith("refs/pull/"): return None, "gate_workspace_on_head"
        return (ws, None) if ref in allowed and (not t_sha or ref == t_sha) else (None, "gate_requires_worktree")
    if scratch or ws is None: return (None if scratch else {"type": "worktree", "baseRef": f"origin/{base}" if base else DEFAULT_BASE_REF, "startFromOrigin": True}), None
    return ({**ws, "baseRef": DEFAULT_BASE_REF, "startFromOrigin": ws.get("startFromOrigin", True)} if ws.get("type") == "worktree" and not _s(ws.get("baseRef")) else ws), None

def plan(state: Any, want: Any) -> Plan:
    """Plan launch requests and attempt records purely from journal state and wanted work."""
    st = _fold_state(state)
    cfg, attempts, requests, skipped = st["cfg"], list(st["reconciled"]), [], []
    if want is None or isinstance(want, Mapping) or _is_seq(want): items: list[Any] = [] if want is None else ([want] if isinstance(want, Mapping) else list(want))
    else: return Plan((), tuple(attempts), ({"want_index": 0, "attempt": None, "reason": "bad_want"},), tuple(st["unknown"]))
    stopped, cap = bool(cfg.get("stopped") or cfg.get("kill_switch")), _int(cfg.get("cap")) or DEFAULT_CAP
    build_lim, rev_lim = max(0, cap - (0 if (rr := _int(cfg.get("review_reserve"), 0)) is None else rr)), min(DEFAULT_REVIEW_MAX if (rm := _int(cfg.get("review_max"), 0)) is None else rm, cap)
    raw_wc = cfg.get("wasted_runs_cap"); wasted_cap = MAX_WASTED_RUNS if raw_wc is None else _int(raw_wc)
    unk_out = list(st["unknown"]) + ([{"index": -1, "event": None, "reason": "bad_wasted_runs_cap"}] if wasted_cap is None else [])
    planned, planned_tickets, live_total, live_review = set(), set(), len(st["open_attempts"]), sum(1 for r in st["open_attempts"].values() if r["kind"] in REVIEW_KINDS or r["attempt"].startswith(REVIEW_PREFIXES))
    def skip(oi: int, reason: str, att: str | None = None, **extra: Any) -> None: skipped.append({"want_index": oi, "attempt": att, "reason": reason, **extra})
    for oi, w in sorted(enumerate(items), key=lambda p: (-(float(v) if isinstance(p[1], Mapping) and isinstance(v := p[1].get("priority", 0), (int, float)) and not isinstance(v, bool) else 0.0), p[0])):
        if stopped or not isinstance(w, Mapping): skip(oi, "dispatch_stopped" if stopped else "bad_want"); continue
        raw_kind, raw_req = _s(w.get("kind")), _gs(w, "clientRequestId", "request", "attempt") or ""
        tool = _s(w.get("tool")) or ("t3_thread_send" if raw_kind == "send" else "t3_thread_launch")
        if tool not in DISPATCHABLE_TOOLS: skip(oi, "undispatchable_tool"); continue
        p, pid_in = (_parse_req(raw_req) if raw_req else {}), _gs(w, "projectId", "project_id")
        kind = "review" if raw_kind == "prereview" and raw_req.startswith("prereview:") else (raw_kind or p.get("kind") or ("send" if tool == "t3_thread_send" else "build"))
        repo, repo_cfg = _repo_meta(_s(w.get("repo")) or p.get("repo"), pid_in, st["repos"])
        project_id, ticket, pr, head = pid_in or _s(repo_cfg.get("projectId")), _int(w.get("ticket")) or _int(w.get("issue")) or p.get("ticket"), _int(w.get("pr")) or p.get("pr"), _s(w.get("head")) or p.get("head")
        base, base_sha, retry, scratch = _s(w.get("base")) or "main", _gs(w, "base_sha", "baseSha"), bool(w.get("retry")), bool(w.get("scratch"))
        attempt = raw_req or (f"{kind if kind in ('prereview', 'vote', 'fix', 'check') else 'gate'}:{repo}#{pr}:{head}" if repo and pr and head and (kind in REVIEW_KINDS or kind in ("fix", "check")) else f"ticket:{repo}#{ticket}:a{_int(w.get('attempt_num')) or _int(w.get('attempt')) or 1}" if repo and ticket else f"launch:{kind}:{w['item'] if w.get('item') is not None else oi}")
        lclass = "review" if kind in REVIEW_KINDS or attempt.startswith(REVIEW_PREFIXES) else "build"
        dup_err = ("duplicate_in_batch" if attempt in planned else "already_active" if attempt in st["open_attempts"] else "max_attempts" if (attempt in st["dropped_keys"] and not retry) or st["failed_tries"][attempt] >= MAX_ATTEMPTS else "at_cap" if live_total >= cap else "review_at_cap" if lclass == "review" and live_review >= rev_lim else "build_at_cap" if lclass == "build" and (live_total - live_review) >= build_lim else None)
        if attempt in st["receipts"] and not retry and dup_err in (None, "max_attempts"): skip(oi, "already_launched", attempt, thread=st["receipts"][attempt]); continue
        if dup_err: skip(oi, dup_err, attempt); continue
        brief, title, rt_mode = (b if isinstance(b := next((w[k] for k in ("brief", "message", "prompt") if k in w), ""), str) else ""), _s(w.get("title")) or attempt, _gs(w, "runtimeMode", "runtime_mode") or "full-access"
        if rt_mode not in RUNTIME_MODES: skip(oi, "bad_runtime_mode", attempt); continue
        if tool == "t3_thread_send":
            if lclass == "review" or not (tid := _gs(w, "threadId", "thread_id")): skip(oi, "gate_requires_new_thread" if lclass == "review" else "missing_thread_id", attempt); continue
            if len(st["early_ends"].get(tid, ())) >= EARLY_END_LOOP_CAP: skip(oi, "early_end_loop", attempt, thread=tid); continue
            if tid in st["dead_threads"]: skip(oi, "dead_thread", attempt, thread=tid); continue
            task_type, sel, workspace, ws_reason, ws_strat = None, None, "local", "existing thread", None; att_data: dict[str, Any] = {"provider": None, "taskType": None, "workspace": "local", "tool": tool}
        else:
            if kind == "build" and repo and ticket is not None:
                if wasted_cap is None: skip(oi, "bad_wasted_runs_cap", attempt); continue
                tk_key = (repo.lower(), ticket)
                if tk_key in planned_tickets: skip(oi, "duplicate_ticket_in_batch", attempt); continue
                if tk_key in st["open_ticket_builds"]: skip(oi, "ticket_already_active", attempt); continue
                if (wc := len(st["wasted_runs"].get(tk_key, ()))) >= wasted_cap and not (retry or w.get("fresh")): skip(oi, "wasted_runs_cap", attempt, wasted=wc); continue
            tid, task_type = None, _gs(w, "taskType", "task_type") or ("review" if kind in REVIEW_KINDS else "fix" if kind in ("fix", "check") else "panel" if kind == "panel" else "standard")
            if task_type not in TASK_TYPES: skip(oi, "invalid_task_type", attempt); continue
            ws_strat, ws_err = _ws_strategy(w, kind, head, base, base_sha, scratch)
            ws_loc, ws_reason = (None, ws_err) if ws_err else _place(repo, repo_cfg, scratch=scratch, st=st)
            if ws_loc is None: skip(oi, ws_reason, attempt); continue
            workspace = ws_loc
            sel, mod_err = _select_model(w, kind, task_type, repo, pr, head, attempt, require_amp=(workspace == "amp"), st=st)
            if mod_err or sel is None: skip(oi, mod_err or "all_models_blocked", attempt); continue
            att_data = {"provider": sel["instanceId"], "taskType": task_type, "workspace": workspace, "workspaceStrategy": ws_strat}
        requests.append(LaunchRequest(attempt, tool, kind, task_type, sel, workspace, ws_reason, ws_strat, brief, title, project_id, repo, ticket, pr, head, tid, rt_mode))
        attempts.append({"event": "attempt_started", "actor": "launch", "attempt": attempt, "kind": kind, "repo": repo, "ticket": ticket, "pr": pr, "head": head, "model": sel["model"] if sel else None, "item": w.get("item"), "thread": tid, "data": att_data})
        planned.add(attempt); live_total += 1; live_review += int(lclass == "review")
        if tool == "t3_thread_launch" and kind == "build" and repo and ticket is not None: planned_tickets.add((repo.lower(), ticket))
        if workspace == "local" and isinstance(st["live_local"], int): st["live_local"] += 1
        if sel: st["active_counts"][identity(sel)] += 1
    return Plan(tuple(requests), tuple(attempts), tuple(skipped), tuple(unk_out))
