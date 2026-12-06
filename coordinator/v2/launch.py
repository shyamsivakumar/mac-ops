"""Pure launch planning and attempt tracking from journal events (Harness v2 FR2)."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Set as AbstractSet
import math
import re
from typing import Any, NamedTuple

DEFAULT_BASE_REF, DEFAULT_CAP, DEFAULT_REVIEW_MAX, DEFAULT_LOCAL_SLOTS, DEFAULT_CPUS, MAX_ATTEMPTS = "origin/main", 999, 999, 4, 14, 3
BUILD_TASK_TYPES = frozenset({"standard", "risky", "design", "large", "ui", "research", "rca", "chore", "worker", "quick", "hard"})
TASK_TYPES = BUILD_TASK_TYPES | frozenset({"fix", "review", "panel"})
REVIEW_KINDS, REVIEW_PREFIXES = frozenset({"gate", "review", "prereview", "vote"}), ("gate:", "prereview:", "review:", "vote:")
DISPATCHABLE_TOOLS = frozenset({"t3_thread_launch", "t3_thread_send"})
RUNTIME_MODES = frozenset({"approval-required", "auto-accept-edits", "auto", "full-access"})
LOCAL_REPOS = frozenset({"cinejar", "catalouge", "openscan", "recoup", "tunerise", "mac-ops"})
AMP_UNSUPPORTED = frozenset({"openai/gpt-6.1-terra", "openai/gpt-6.2-terra", "google-vertex/gemini-4-carbon"})
_AMP_PREFIXES = {"gpt": "openai", "claude": "anthropic", "gemini": "google-vertex", "grok": "xai"}
_VENDORS = (("claude", "anthropic"), ("gpt", "openai"), ("o3", "openai"), ("o4", "openai"), ("kimi", "moonshot"),
            ("gemini", "google"), ("grok", "xai"), ("deepseek", "deepseek"), ("glm", "zai"), ("qwen", "qwen"), ("minimax", "minimax"), ("cursor", "cursor"))
_PROVIDER_EVENTS = frozenset({"provider_blocked", "provider_exhausted", "provider_rate_limited", "provider_probe_failed", "provider_unblocked"})
_STATE_EVENTS = _PROVIDER_EVENTS | frozenset({"attempt_started", "launched", "attempt_ended", "job_ended", "thread_ended", "dropped", "launch_failed", "limit_learned", "route_observed"})
_KNOWN_LAUNCH_EVENTS = _STATE_EVENTS | frozenset({"after_launch_failed", "conflict_sent", "enqueued", "fix_sent", "gate_queued", "launch_deferred",
                                                  "placement", "prereview_queued", "refused", "resend", "route_result", "slots", "thread_archived", "ticket_started"})
_DOMAIN_TOKENS = ("launch", "attempt", "enqueue", "dispatch", "placement", "provider_", "slots")
_SHA_RE, _REQ_TICKET = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^ticket:([^#:\s]+/[^#:\s]+)#(\d+):a(\d+)$")
_BASE_REF_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_REQ_HEADED = re.compile(r"^(gate|fix|review|prereview|prereview-fix|vote|check):([^#:\s]+/[^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::(.+))?$")
_VALID_ROUTER_ROUTES = frozenset({"quick", "chore", "standard", "ui", "research", "large", "worker", "fix", "rca", "risky", "design", "hard"})
_SOL_OPT, _LIGHT, _HARD = [{"id": "reasoningEffort", "value": "max"}], ("quick", "chore", "standard", "ui", "research"), ("rca", "risky", "design", "hard")

def _m(eid: str, inst: str, model: str, vendor: str, *, opt: list[dict[str, Any]] | None = None,
       leads: tuple[str, ...] = (), only: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"id": eid, "selection": {"instanceId": inst, "model": model, **({"options": opt} if opt else {})},
            "vendor": vendor, **({"leads": leads} if leads else {}), **({"only": only} if only else {})}

DEFAULT_MODELS: dict[str, tuple[dict[str, Any], ...]] = {
    "build": (_m("neon", "antigravity", "gemini-4-neon", "google", leads=_HARD), _m("cursor", "cursor", "default", "cursor"),
              _m("terra", "codex", "gpt-6.1-terra", "openai", only=_LIGHT), _m("sonnet", "claudeAgent", "claude-sonnet-5-5", "anthropic", only=_LIGHT),
              _m("carbon", "antigravity", "gemini-4-carbon", "google", only=_LIGHT),
              _m("sol", "codex", "gpt-6.2-sol", "openai", opt=_SOL_OPT, leads=_HARD, only=_HARD),
              _m("opus", "claudeAgent", "claude-opus-5-5", "anthropic", leads=_HARD, only=_HARD)),
    "fix": (_m("neon", "antigravity", "gemini-4-neon", "google"), _m("sol-max", "codex", "gpt-6.2-sol", "openai", opt=_SOL_OPT),
            _m("cursor", "cursor", "default", "cursor"), _m("sonnet", "claudeAgent", "claude-sonnet-5-5", "anthropic"), _m("carbon", "antigravity", "gemini-4-carbon", "google")),
    "review": (_m("astra-api", "openai-api", "openai/gpt-6.2-astra", "openai"), _m("astra-sub", "codex", "gpt-6.2-astra", "openai"),
               _m("opus-api", "anthropic-api", "anthropic/claude-opus-5-5", "anthropic"), _m("opus-sub", "claudeAgent", "claude-opus-5-5", "anthropic"),
               _m("neon", "antigravity", "gemini-4-neon", "google"), _m("sol", "codex", "gpt-6.2-sol", "openai")),
    "panel": (_m("fable", "claudeAgent", "claude-fable-5-2", "anthropic"), _m("astra", "codex", "gpt-6.2-astra", "openai"),
              _m("grok", "cursor", "grok-4.7", "xai"), _m("sonnet", "claudeAgent", "claude-sonnet-5-5", "anthropic")),
}
DEFAULT_REPOS: dict[str, dict[str, Any]] = {
    name: {"key": key, "projectId": pid, **({"platform": "ios"} if ios else {})}
    for name, key, pid, ios in (
        ("shyamsivakumar/strategy-replay-workbench", "SRW", "mcp:a187512a-ba4d-430a-826c-e305adc8f72e", False), ("shyamsivakumar/mac-ops", "MO", "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33", False), ("shyamsivakumar/scrapers", "SCR", "mcp:6c792995-7da6-49cf-88ac-53188fb1cfbd", False),
        ("shyamsivakumar/sams-llm-wiki", "LMW", "mcp:53d72301-944e-470c-aced-9ecbca84bd8e", False), ("shyamsivakumar/scripture-scroll", "STS", "mcp:a064ca62-3006-4afd-af51-1061d21ab29b", True), ("shyamsivakumar/CineJar", "JAR", "mcp:44f6ef91-82c0-4022-8f8a-ccccdbde2b67", True),
        ("shyamsivakumar/fantasy-football-toolkit", "FFBT", "mcp:81c77e25-64b1-48ee-a4ef-1b9ca2b50407", False), ("shyamsivakumar/openscan", "OPN", "mcp:443142ae-f2b3-4c2e-8d12-8774042fd47c", True), ("shyamsivakumar/recoup", "RCP", "mcp:7a64fb00-f498-43c2-a560-e792deb71715", True),
        ("shyamsivakumar/catalouge", "CTL", "mcp:5aa90db1-b09a-4637-903f-7057b9a4fea1", True), ("shyamsivakumar/tunerise", "TNR", "mcp:de991f1e-33dc-4570-86d9-5a0a8a47a8f5", True), ("digitized/Concerning", "NING", "mcp:fd6cecd8-8494-41bb-9d42-63dac0ae1a8d", False),
    )
}

class LaunchRequest(NamedTuple):
    attempt: str; tool: str; kind: str; task_type: str | None
    model_selection: dict[str, Any] | None; workspace: str; workspace_reason: str
    workspace_strategy: dict[str, Any] | None; brief: str; title: str
    project_id: str | None; repo: str | None; ticket: int | None; pr: int | None
    head: str | None; thread_id: str | None; runtime_mode: str

class Plan(NamedTuple):
    requests: tuple[LaunchRequest, ...]; attempts: tuple[dict[str, Any], ...]
    skipped: tuple[dict[str, Any], ...]; unknown: tuple[dict[str, Any], ...]

def _s(v: Any) -> str | None: return v if isinstance(v, str) and v else None
def _item_key(v: Any) -> int | str | None: return v if isinstance(v, (int, str)) and not isinstance(v, bool) else None
def _pos_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _nonneg_int(v: Any, d: int) -> int: return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else d
def _finite(v: Any) -> float | None: return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) else None
def identity(sel: Any) -> str:
    inst, model = (_s(sel.get("instanceId")), _s(sel.get("model"))) if isinstance(sel, Mapping) else (None, None)
    return f"{inst}:{model.split('/')[-1]}" if inst and model else ""
def model_shape_ok(sel: Any) -> bool:
    inst, model = (_s(sel.get("instanceId")), _s(sel.get("model"))) if isinstance(sel, Mapping) else (None, None)
    return bool(inst and model and inst == inst.strip() and model == model.strip()
                and all(p and p == p.strip() for p in model.split("/")) and (inst == "router" or not model.startswith("task/")))
def is_retired(sel: Any) -> bool:
    if isinstance(sel, Mapping):
        inst, model = str(sel.get("instanceId") or "").lower(), str(sel.get("model") or "").lower()
        return inst == "morph" or model.startswith(("morph/", "morph-")) or "/morph-" in model or (inst in ("router", "pi") and model.startswith("task/") and model[5:] in _VALID_ROUTER_ROUTES)
    if isinstance(sel, str):
        inst, _, model = sel.partition(":")
        return inst.lower() == "morph" or model.lower().startswith(("morph/", "morph-"))
    return False
def vendor_of(model: Any, models: Mapping[str, Any] = DEFAULT_MODELS) -> str | None:
    want_id, raw = (identity(model), model.get("model")) if isinstance(model, Mapping) else ("", model)
    low = (_s(raw) or "").strip().lower()
    if low.startswith(("cursor:", "cursor/")): return "cursor"
    name = low.rsplit("/", 1)[-1].split(":")[0]
    for g in models.values():
        for e in (g if isinstance(g, Iterable) else ()):
            sel = e.get("selection") if isinstance(e, Mapping) else None
            if isinstance(sel, Mapping) and ((want_id and identity(sel) == want_id) or (name and str(sel.get("model") or "").rsplit("/", 1)[-1].lower() == name)): return _s(e.get("vendor"))
    return next((v for p, v in _VENDORS if name.startswith(p)), None) if name else None
def supports_amp(sel: Any) -> bool:
    if not model_shape_ok(sel): return False
    model = str(sel["model"]).split("/", 1)[1] if str(sel["model"]).startswith("antigravity-acp/") else str(sel["model"])
    if "/" not in model: model = f"{_AMP_PREFIXES.get(model.split('-', 1)[0], '')}/{model}" if model.split("-", 1)[0] in _AMP_PREFIXES else ""
    return model.startswith(("openai/", "anthropic/", "google-vertex/", "xai/")) and model not in AMP_UNSUPPORTED
def _copy_sel(sel: Mapping[str, Any]) -> dict[str, Any]:
    return {"instanceId": sel["instanceId"], "model": sel["model"], **({"options": [dict(o) if isinstance(o, Mapping) else o for o in sel["options"]]} if isinstance(sel.get("options"), list) else {})}
def _parse_req(cid: str) -> dict[str, Any]:
    if m := _REQ_TICKET.match(cid): return {"kind": "build", "repo": m.group(1), "ticket": int(m.group(2)), "attempt_num": int(m.group(3))}
    if m := _REQ_HEADED.match(cid): return {"kind": {"prereview-fix": "fix", "prereview": "review", "vote": "gate"}.get(m.group(1), m.group(1)), "repo": m.group(2), "pr": int(m.group(3)), "head": m.group(4), "suffix": m.group(5)}
    return {}

def _shape_error(raw: Any) -> tuple[str | None, Mapping[str, Any], str | None]:
    if not isinstance(raw, Mapping): return None, {}, "not_a_mapping"
    ev, data = _s(raw.get("event")), raw.get("data")
    if ev is None: return None, {}, "missing_event"
    if data is not None and not isinstance(data, Mapping): return ev, {}, "bad_data"
    if "item" in raw and raw["item"] is not None and _item_key(raw["item"]) is None: return ev, {}, "bad_item"
    d: Mapping[str, Any] = data or {}
    if ev not in _KNOWN_LAUNCH_EVENTS: return ev, d, ("unknown_launch_event" if any(tok in ev for tok in _DOMAIN_TOKENS) else None)
    if ev == "attempt_started" and _s(raw.get("attempt")) is None: return ev, d, "bad_attempt_started"
    if ev == "attempt_ended" and _s(raw.get("attempt")) is None and _pos_int(raw.get("attempt")) is None: return ev, d, "bad_attempt_ended"
    if ev in _PROVIDER_EVENTS and _s(d.get("provider")) is None and _s(raw.get("provider")) is None: return ev, d, "bad_provider_event"
    if ev == "route_observed" and (_s(d.get("provider")) is None or not isinstance(d.get("success"), bool)): return ev, d, "bad_route_observed"
    if ev == "placement" and d.get("where") not in ("local", "amp", "remote", None): return ev, d, "bad_placement_payload"
    if ev == "slots" and any(k in d and d[k] is not None and (not isinstance(d[k], int) or isinstance(d[k], bool)) for k in ("live", "cap")): return ev, d, "bad_slots_payload"
    return ev, d, None

def _fold_state(state: Any) -> dict[str, Any]:
    cfg: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
    unk: list[dict[str, Any]] = []
    if isinstance(state, Mapping):
        raw_events: Any = state.get("events", ())
        if isinstance(raw_events, (str, bytes)) or not isinstance(raw_events, Iterable): unk.append({"index": -1, "event": None, "reason": "bad_events"}); raw_events = ()
    elif hasattr(state, "events") and isinstance(state.events, Iterable) and not isinstance(state.events, (str, bytes)): raw_events = state.events
    elif isinstance(state, Iterable) and not isinstance(state, (str, bytes)): raw_events = state
    else: unk.append({"index": -1, "event": None, "reason": "bad_state"}); raw_events = ()
    models = cfg.get("models") if isinstance(cfg.get("models"), Mapping) else DEFAULT_MODELS
    repos = cfg.get("repos") if isinstance(cfg.get("repos"), Mapping) else DEFAULT_REPOS
    rl = cfg.get("local_repos")
    local_repos = frozenset(str(x).casefold().rstrip("/").rsplit("/", 1)[-1] for x in rl) if isinstance(rl, Iterable) and not isinstance(rl, (str, bytes)) else LOCAL_REPOS
    overflow, max_ts, orb_reset_at = _s(cfg.get("overflow_provider")) or "amp", 0.0, 0.0
    open_att: dict[str, dict[str, Any]] = {}; term_sig: dict[str, dict[str, Any]] = {}; pr_builder_sel: dict[tuple[str, int], dict[str, Any]] = {}
    item_att: dict[Any, str] = {}; thr_att: dict[str, str] = {}; receipts: dict[str, str] = {}
    failed_tries: Counter[str] = Counter(); dropped_keys: set[str] = set()
    failed_models: dict[str, set[str]] = {}; blocked_exp: dict[str, float] = {}; capacity: dict[str, float] = {}
    pr_builders: dict[tuple[str, int], set[str]] = {}; head_authors: dict[tuple[str, int, str], set[str]] = {}

    def note_author(er: str | None, ep: int | None, eh: str | None, ek: str | None, mod: str | None, prov: str | None = None) -> None:
        if not (er and ep and mod): return
        if ek == "build":
            pr_builders.setdefault((er, ep), set()).add(mod)
            if prov: pr_builder_sel[(er, ep)] = {"instanceId": prov, "model": mod}
        if eh and ek in ("build", "fix", "continue"): head_authors.setdefault((er, ep, eh), set()).add(mod)

    for idx, raw in enumerate(raw_events):
        ev, d, err = _shape_error(raw)
        if err is not None or ev is None: unk.append({"index": idx, "event": ev, "reason": err}); continue
        if (ts := _finite(raw.get("ts"))) is not None and ts > max_ts: max_ts = ts
        if ev not in _STATE_EVENTS: continue
        att_s, item, thr, kind = _s(raw.get("attempt")), _item_key(raw.get("item")), _s(raw.get("thread")), _s(raw.get("kind"))
        repo, pr, head, model, req = _s(raw.get("repo")), _pos_int(raw.get("pr")), _s(raw.get("head")), _s(raw.get("model")), _s(d.get("request"))

        if ev == "attempt_started" and att_s:
            p = _parse_req(att_s)
            er, ep, eh, ek, prov = repo or p.get("repo"), pr or p.get("pr"), head or p.get("head"), kind or p.get("kind") or "build", _s(d.get("provider"))
            open_att[att_s] = {"attempt": att_s, "item": item, "thread": thr, "kind": ek, "repo": er, "pr": ep, "head": eh, "model": model, "provider": prov, "workspace": _s(d.get("workspace")) or "local", "started": _finite(d.get("started")) or ts or 0.0}
            if item is not None: item_att[item] = att_s
            if thr: thr_att[thr] = att_s
            note_author(er, ep, eh, ek, model, prov)
        elif ev == "launched":
            ea = att_s or req or (item_att.get(item) if item is not None else None)
            if ea and thr:
                receipts[ea] = thr; thr_att[thr] = ea
                if ea in open_att: open_att[ea].update(thread=thr, **({"workspace": "amp"} if thr.startswith(("runner:", "T-")) else {}))
            p = _parse_req(ea) if ea and (not repo or not pr) else {}
            note_author(repo or p.get("repo"), pr or p.get("pr"), head or p.get("head"), kind, model)
        elif ev == "attempt_ended":
            att_n, t_num = _pos_int(raw.get("attempt")), _pos_int(raw.get("ticket"))
            t_att = f"ticket:{repo}#{t_num}:a{att_n}" if not att_s and att_n and repo and t_num else None
            if ea := (att_s or t_att or (item_att.get(item) if item is not None else None) or (thr_att.get(thr) if thr else None)): open_att.pop(ea, None); term_sig.pop(ea, None)
        elif ev in ("job_ended", "thread_ended", "dropped"):
            ea = att_s or _s(d.get("job_id")) or req or (item_att.get(item) if item is not None else None) or (thr_att.get(thr) if thr else None)
            if ev == "dropped" and ea: dropped_keys.add(ea)
            if ea and ea in open_att:
                out_raw = _s(d.get("outcome")) or _s(d.get("status")) or ("dropped" if ev == "dropped" else "completed")
                term_sig[ea] = {"outcome": {"finished": "completed", "done": "completed"}.get(out_raw, out_raw), "thread": thr or open_att[ea].get("thread"), "ts": ts}
        elif ev == "launch_failed":
            if ea := (att_s or req or (item_att.get(item) if item is not None else None)):
                failed_tries[ea] = max(failed_tries[ea] + 1, _pos_int(d.get("tries")) or 1)
                if model:
                    bk, rp = (":".join(ea.split(":")[:3]) if ea.startswith(REVIEW_PREFIXES) else ea), (open_att.get(ea) or {}).get("provider")
                    failed_models.setdefault(bk, set()).add(f"{rp}:{model.split('/')[-1]}" if rp else model)
                if ea in open_att and not open_att[ea].get("thread"):
                    term_sig[ea] = {"outcome": "failed", "thread": None, "ts": ts}
        elif ev in _PROVIDER_EVENTS or ev == "limit_learned":
            prov = _s(d.get("provider")) or _s(raw.get("provider"))
            if not prov or is_retired(prov): continue
            if ev == "provider_unblocked": blocked_exp.pop(prov, None); continue
            exp = _finite(d.get("reset_at")) or _finite(d.get("expires_at"))
            if exp is None:
                secs = _finite(d.get("seconds"))
                exp = math.inf if ev == "provider_probe_failed" else ((ts or 0.0) + 86400.0 if ev == "provider_exhausted" else ((ts or 0.0) + secs if secs and secs > 0 else math.inf))
            blocked_exp[prov] = max(blocked_exp.get(prov, 0.0), exp)
            if ev == "provider_exhausted" and prov == overflow: orb_reset_at = max(orb_reset_at, exp)
        elif ev == "route_observed":
            if (prov := _s(d.get("provider"))) and (dem := _finite(d.get("demand"))) and dem > 0:
                prev = capacity.get(prov, dem)
                capacity[prov] = max(prev, dem) if d.get("success") else max(1.0, min(prev, dem - 1.0))

    now = nv if (nv := _finite(cfg.get("now"))) is not None else max_ts
    reconciled = [
        {"event": "attempt_ended", "actor": "launch", "attempt": ak, "item": rec.get("item"), "thread": sig.get("thread"),
         "repo": rec.get("repo"), "pr": rec.get("pr"), "head": rec.get("head"),
         "data": {"outcome": sig["outcome"], "seconds": round(max(0.0, sig["ts"] - rec["started"]) if isinstance(sig.get("ts"), float) and rec.get("started") else 0.0, 3)}}
        for ak, sig in list(term_sig.items()) if (rec := open_att.pop(ak, None)) is not None
    ]
    blocked = {p for p, exp in blocked_exp.items() if exp > now} | (
        {x for x in cfg["blocked"] if isinstance(x, str) and x and not is_retired(x)} if isinstance(cfg.get("blocked"), Iterable) and not isinstance(cfg.get("blocked"), (str, bytes)) else set()
    )
    ac = Counter({k: v for k, v in (cfg.get("active_counts") or {}).items() if isinstance(k, str) and _pos_int(v)} if isinstance(cfg.get("active_counts"), Mapping) else {})
    ac.update(f"{r['provider']}:{r['model'].split('/')[-1]}" for r in open_att.values() if r.get("provider") and r.get("model"))
    return {"models": models, "repos": repos, "local_repos": local_repos, "now": now, "stopped": bool(cfg.get("stopped") or cfg.get("kill_switch")),
            "m1_available": cfg.get("m1_available", True) is not False, "cap": _pos_int(cfg.get("cap")) or DEFAULT_CAP,
            "review_max": _nonneg_int(cfg.get("review_max"), DEFAULT_REVIEW_MAX), "review_reserve": _nonneg_int(cfg.get("review_reserve"), 0),
            "local_slots": cfg.get("local_slots", DEFAULT_LOCAL_SLOTS), "load": cfg.get("load"), "cpus": _pos_int(cfg.get("cpus")) or DEFAULT_CPUS,
            "live_local": cfg["live_local"] if "live_local" in cfg else sum(1 for r in open_att.values() if r.get("workspace") != "amp"),
            "live_total": len(open_att), "live_review": sum(1 for r in open_att.values() if r["kind"] in REVIEW_KINDS or r["attempt"].startswith(REVIEW_PREFIXES)),
            "open_attempts": open_att, "receipts": receipts, "failed_tries": failed_tries, "dropped_keys": dropped_keys, "failed_models": failed_models,
            "blocked": blocked, "orb_cooled": orb_reset_at > now, "capacity": capacity, "active_counts": ac, "pr_builders": pr_builders,
            "pr_builder_sel": pr_builder_sel, "head_authors": head_authors, "reconciled": reconciled, "unknown": unk}

def _repo_meta(repo: str | None, pid: str | None, repos: Mapping[str, Any]) -> tuple[str | None, Mapping[str, Any]]:
    if repo and repo in repos and isinstance(repos[repo], Mapping): return repo, repos[repo]
    low = repo.casefold() if repo else ""
    for name, row in repos.items():
        if not isinstance(row, Mapping): continue
        if (low and (name.casefold() == low or name.casefold().rsplit("/", 1)[-1] == low)) or (pid and row.get("projectId") == pid): return name, row
    return repo, {}

def _place(repo: str | None, repo_cfg: Mapping[str, Any], *, scratch: bool, st: Mapping[str, Any]) -> tuple[str | None, str]:
    if scratch: return "local", "scratch"
    if repo_cfg.get("platform") == "ios": return ("amp", "iOS requires the M1 runner") if st["m1_available"] else (None, "ios_runner_unavailable")
    if (name := (repo or "").casefold().rstrip("/").rsplit("/", 1)[-1]) and name in st["local_repos"]: return "local", "local repository"
    slots, load, live = st["local_slots"], _finite(st["load"]), st["live_local"]
    if type(slots) is not int or slots <= 0: return "local", "slots unread"
    if load is None or load < 0: return "local", "load unread"
    if type(live) is not int or live < 0: return "local", "live unread"
    limit = 0.75 * st["cpus"]
    if live < slots and load < limit: return "local", f"{live}/{slots} slots, load {load:.1f}"
    if st["orb_cooled"]: return "local", "learned provider pressure"
    return "amp", (f"load {load:.1f}" if load >= limit else f"{live}/{slots} slots, load {load:.1f}")

def _is_blk(sel: Mapping[str, Any], blocked: set[str], models: Mapping[str, Any]) -> bool:
    rv = vendor_of(sel, models)
    return identity(sel) in blocked or _s(sel.get("instanceId")) in blocked or (rv is not None and rv in blocked)

def _pick(entries: Iterable[Mapping[str, Any]], *, task_type: str, pref: str | None, blocked: AbstractSet[str], require_amp: bool,
          cap: Mapping[str, float], ac: Counter[str], ex_v: AbstractSet[str] = frozenset(), no_oapi: bool = False) -> dict[str, Any] | None:
    cand = []
    for idx, e in enumerate(entries):
        sel = e.get("selection") if isinstance(e, Mapping) else None
        if not isinstance(sel, Mapping): continue
        eid, vendor = _s(e.get("id")), _s(e.get("vendor"))
        if (no_oapi and sel.get("instanceId") == "openai-api") or (eid != pref and e.get("only") and task_type not in e["only"]): continue
        if (vendor and vendor in ex_v) or identity(sel) in blocked or _s(sel.get("instanceId")) in blocked or (vendor and vendor in blocked): continue
        if require_amp and not supports_amp(sel): continue
        prov = str(sel["instanceId"])
        pload, cap_v = sum(c for k, c in ac.items() if k.partition(":")[0] == prov), cap.get(prov)
        cand.append(((0 if eid == pref else (1 if task_type in (e.get("leads") or ()) else 2), cap_v is not None and pload >= cap_v, idx), sel))
    return _copy_sel(min(cand, key=lambda x: x[0])[1]) if cand else None

def _select_model(w: Mapping[str, Any], kind: str, task_type: str, repo: str | None, pr: int | None, head: str | None,
                  attempt: str, *, require_amp: bool, st: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    models, list_name = st["models"], ("review" if task_type == "review" else "fix" if task_type == "fix" else "panel" if task_type == "panel" else "build")
    entries = models.get(list_name) or ()
    refused = {x for x in (w.get("refused") or ()) if isinstance(x, str) and x}
    after_refusal = bool(w.get("afterRefusal") or w.get("after_refusal"))
    blocked = set(st["blocked"]) | refused | (st["failed_models"].get(":".join(attempt.split(":")[:3]) if attempt.startswith(REVIEW_PREFIXES) else attempt, set()) if kind in REVIEW_KINDS else set())

    flat_bm: list[Any] = [m for k in ("builder_models", "builderModels") if isinstance(w.get(k), Iterable) and not isinstance(w.get(k), (str, bytes)) for m in w[k]]
    if _s(w.get("builder_model")): flat_bm.append(w["builder_model"])
    if repo and pr: flat_bm.extend(st["pr_builders"].get((repo, pr), ()))
    if repo and pr and head: flat_bm.extend(st["head_authors"].get((repo, pr, head), ()))
    b_vendors = {v for m in flat_bm for v in (vendor_of(m, models),) if v}

    exp_sel = w.get("modelSelection") if "modelSelection" in w else w.get("model_selection")
    if exp_sel is not None:
        if task_type != "panel" and model_shape_ok(exp_sel) and is_retired(exp_sel): exp_sel = None
        else:
            if not model_shape_ok(exp_sel) or (task_type == "panel" and not any(identity(e.get("selection")) == identity(exp_sel) for e in entries if isinstance(e, Mapping))):
                return None, "bad_model_selection"
            if list_name == "build" and exp_sel.get("instanceId") == "openai-api": return None, "openai_api_build_forbidden"
            if kind in REVIEW_KINDS and (rv := vendor_of(exp_sel, models)) and rv in b_vendors: return None, "same_vendor_reviewer"
            is_blk, is_unsup = _is_blk(exp_sel, blocked, models), require_amp and not supports_amp(exp_sel)
            if is_blk or is_unsup:
                if not after_refusal: return None, ("model_blocked" if is_blk else "model_unsupported_on_amp")
                exp_sel = None
            else: return _copy_sel(exp_sel), None

    if task_type == "panel": return None, "panel_requires_model"
    pref = _s(w.get("preferred")) or _s(w.get("builder")) or _s(w.get("model"))
    if pref and not any(isinstance(e, Mapping) and e.get("id") == pref for e in entries):
        pref = next((e["id"] for e in entries if isinstance(e, Mapping) and isinstance(e.get("selection"), Mapping)
                     and e["selection"].get("model", "").rsplit("/", 1)[-1] == pref.rsplit("/", 1)[-1]), None)

    if kind in REVIEW_KINDS:
        ex = {v for v in (w.get("exclude_vendors") or ()) if isinstance(v, str) and v}
        picked = (_pick(entries, task_type="review", pref=pref, blocked=blocked, require_amp=require_amp, cap=st["capacity"], ac=st["active_counts"], ex_v=b_vendors | ex)
                  or (ex and _pick(entries, task_type="review", pref=pref, blocked=blocked, require_amp=require_amp, cap=st["capacity"], ac=st["active_counts"], ex_v=b_vendors)) or None)
        return (picked, None) if picked else (None, "all_models_blocked")
    if task_type == "fix" and not pref and not after_refusal and repo and pr and (reused := st["pr_builder_sel"].get((repo, pr))):
        if model_shape_ok(reused) and not is_retired(reused) and not _is_blk(reused, blocked, models) and (not require_amp or supports_amp(reused)):
            return _copy_sel(reused), None
    picked = _pick(entries, task_type=task_type, pref=pref, blocked=blocked, require_amp=require_amp, cap=st["capacity"], ac=st["active_counts"], no_oapi=(list_name == "build"))
    return (picked, None) if picked else (None, "all_models_blocked")

def _ws_strategy(w: Mapping[str, Any], kind: str, head: str | None, base: str, base_sha: str | None, scratch: bool) -> tuple[dict[str, Any] | None, str | None]:
    raw_ws = w.get("workspaceStrategy") if "workspaceStrategy" in w else w.get("workspace_strategy")
    ws: dict[str, Any] | None = {"type": raw_ws} if isinstance(raw_ws, str) else (dict(raw_ws) if isinstance(raw_ws, Mapping) else None)
    if raw_ws is not None and ws is None: return None, "bad_workspace_strategy"
    if kind in REVIEW_KINDS:
        if _s(w.get("threadId")) or _s(w.get("thread_id")): return None, "gate_requires_new_thread"
        trusted_sha = base_sha if base_sha and _SHA_RE.match(base_sha) else None
        if not _BASE_REF_RE.fullmatch(base) or base.startswith("refs/pull/") or (base_sha is not None and trusted_sha is None): return None, "gate_requires_worktree"
        allowed_refs = {f"origin/{base}"} | ({trusted_sha} if trusted_sha else set())
        if head and (head in allowed_refs or base_sha == head): return None, "gate_workspace_on_head"
        ws = ws or {"type": "worktree", "baseRef": trusted_sha or f"origin/{base}", "startFromOrigin": True}
        ref = _s(ws.get("baseRef"))
        if ws.get("type") != "worktree" or ws.get("startFromOrigin") is not True or not ref or not set(ws) <= {"type", "baseRef", "startFromOrigin"}: return None, "gate_requires_worktree"
        if (head and ref == head) or ref.startswith("refs/pull/"): return None, "gate_workspace_on_head"
        return (ws, None) if ref in allowed_refs and (not trusted_sha or ref == trusted_sha) else (None, "gate_requires_worktree")
    if scratch: return None, None
    if ws is None: return {"type": "worktree", "baseRef": f"origin/{base}" if base else DEFAULT_BASE_REF, "startFromOrigin": True}, None
    if ws.get("type") == "worktree" and not _s(ws.get("baseRef")): ws = {**ws, "baseRef": DEFAULT_BASE_REF}; ws.setdefault("startFromOrigin", True)
    return ws, None

def _attempt_id(w: Mapping[str, Any], kind: str, repo: str | None, ticket: int | None, pr: int | None, head: str | None, idx: int) -> str:
    if explicit := (_s(w.get("clientRequestId")) or _s(w.get("request")) or _s(w.get("attempt"))): return explicit
    if kind in REVIEW_KINDS and repo and pr and head: return f"{'prereview' if kind == 'prereview' else 'vote' if kind == 'vote' else 'gate'}:{repo}#{pr}:{head}"
    if kind in ("fix", "check") and repo and pr and head: return f"{kind}:{repo}#{pr}:{head}"
    if repo and ticket: return f"ticket:{repo}#{ticket}:a{_pos_int(w.get('attempt_num')) or _pos_int(w.get('attempt')) or 1}"
    return f"launch:{kind}:{w['item'] if w.get('item') is not None else idx}"

def plan(state: Any, want: Any) -> Plan:
    """Plan launch requests and attempt records purely from journal state and wanted work."""
    st = _fold_state(state)
    attempts, requests, skipped = list(st["reconciled"]), [], []
    if want is None: items: list[Any] = []
    elif isinstance(want, Mapping): items = [want]
    elif isinstance(want, Iterable) and not isinstance(want, (str, bytes)): items = list(want)
    else: return Plan((), tuple(attempts), ({"want_index": 0, "attempt": None, "reason": "bad_want"},), tuple(st["unknown"]))

    def skip(oi: int, reason: str, att: str | None = None, **extra: Any) -> None: skipped.append({"want_index": oi, "attempt": att, "reason": reason, **extra})
    def prio(pair: tuple[int, Any]) -> tuple[float, int]:
        v = pair[1].get("priority", 0) if isinstance(pair[1], Mapping) else 0
        return (-(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0), pair[0])
    planned, live_total, live_review = set(), st["live_total"], st["live_review"]
    build_lim, rev_lim = max(0, st["cap"] - st["review_reserve"]), min(st["review_max"], st["cap"])
    for oi, w in sorted(enumerate(items), key=prio):
        if st["stopped"] or not isinstance(w, Mapping): skip(oi, "dispatch_stopped" if st["stopped"] else "bad_want"); continue
        raw_kind = _s(w.get("kind"))
        tool = _s(w.get("tool")) or ("t3_thread_send" if raw_kind == "send" else "t3_thread_launch")
        if tool not in DISPATCHABLE_TOOLS: skip(oi, "undispatchable_tool"); continue
        raw_req = _s(w.get("clientRequestId")) or _s(w.get("request")) or _s(w.get("attempt")) or ""
        p = _parse_req(raw_req) if raw_req else {}
        kind = "review" if raw_kind == "prereview" and raw_req.startswith("prereview:") else (raw_kind or p.get("kind") or ("send" if tool == "t3_thread_send" else "build"))
        pid_in = _s(w.get("projectId")) or _s(w.get("project_id"))
        repo, repo_cfg = _repo_meta(_s(w.get("repo")) or p.get("repo"), pid_in, st["repos"])
        project_id = pid_in or _s(repo_cfg.get("projectId"))
        ticket, pr, head = _pos_int(w.get("ticket")) or _pos_int(w.get("issue")) or p.get("ticket"), _pos_int(w.get("pr")) or p.get("pr"), _s(w.get("head")) or p.get("head")
        base, base_sha, retry = _s(w.get("base")) or "main", _s(w.get("base_sha")) or _s(w.get("baseSha")), bool(w.get("retry"))
        attempt = _attempt_id(w, kind, repo, ticket, pr, head, oi)
        lclass = "review" if kind in REVIEW_KINDS or attempt.startswith(REVIEW_PREFIXES) else "build"
        dup_err = ("duplicate_in_batch" if attempt in planned else "already_active" if attempt in st["open_attempts"] else
                   "max_attempts" if (attempt in st["dropped_keys"] and not retry) or st["failed_tries"][attempt] >= MAX_ATTEMPTS else
                   "at_cap" if live_total >= st["cap"] else "review_at_cap" if lclass == "review" and live_review >= rev_lim else
                   "build_at_cap" if lclass == "build" and (live_total - live_review) >= build_lim else None)
        if attempt in st["receipts"] and not retry and dup_err in (None, "max_attempts"): skip(oi, "already_launched", attempt, thread=st["receipts"][attempt]); continue
        if dup_err: skip(oi, dup_err, attempt); continue
        brief_raw = w.get("brief") if "brief" in w else (w.get("message") if "message" in w else w.get("prompt"))
        brief, title, rt_mode = (brief_raw if isinstance(brief_raw, str) else ""), _s(w.get("title")) or attempt, _s(w.get("runtimeMode")) or _s(w.get("runtime_mode")) or "full-access"
        if rt_mode not in RUNTIME_MODES: skip(oi, "bad_runtime_mode", attempt); continue
        if tool == "t3_thread_send":
            if lclass == "review": skip(oi, "gate_requires_new_thread", attempt); continue
            if not (tid := _s(w.get("threadId")) or _s(w.get("thread_id"))): skip(oi, "missing_thread_id", attempt); continue
            task_type: str | None = None; sel: dict[str, Any] | None = None; workspace: str | None = "local"; ws_reason, ws_strat = "existing thread", None
            att_data: dict[str, Any] = {"provider": None, "taskType": None, "workspace": "local", "tool": tool}
        else:
            tid, task_type = None, _s(w.get("taskType")) or _s(w.get("task_type")) or ("review" if kind in REVIEW_KINDS else "fix" if kind in ("fix", "check") else "panel" if kind == "panel" else "standard")
            if task_type not in TASK_TYPES: skip(oi, "invalid_task_type", attempt); continue
            ws_strat, ws_err = _ws_strategy(w, kind, head, base, base_sha, bool(w.get("scratch")))
            if ws_err: skip(oi, ws_err, attempt); continue
            workspace, ws_reason = _place(repo, repo_cfg, scratch=bool(w.get("scratch")), st=st)
            if workspace is None: skip(oi, ws_reason, attempt); continue
            sel, mod_err = _select_model(w, kind, task_type, repo, pr, head, attempt, require_amp=(workspace == "amp"), st=st)
            if mod_err or sel is None: skip(oi, mod_err or "all_models_blocked", attempt); continue
            att_data = {"provider": sel["instanceId"], "taskType": task_type, "workspace": workspace, "workspaceStrategy": ws_strat}
        assert workspace is not None
        requests.append(LaunchRequest(attempt, tool, kind, task_type, sel, workspace, ws_reason, ws_strat, brief, title, project_id, repo, ticket, pr, head, tid, rt_mode))
        attempts.append({"event": "attempt_started", "actor": "launch", "attempt": attempt, "kind": kind, "repo": repo, "ticket": ticket, "pr": pr, "head": head,
                         "model": sel["model"] if sel else None, "item": w.get("item"), "thread": tid, "data": att_data})
        planned.add(attempt); live_total += 1
        if lclass == "review": live_review += 1
        if workspace == "local" and isinstance(st["live_local"], int): st["live_local"] += 1
        if sel: st["active_counts"][identity(sel)] += 1
    return Plan(tuple(requests), tuple(attempts), tuple(skipped), tuple(st["unknown"]))
