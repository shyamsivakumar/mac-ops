#!/usr/bin/env python3
"""Single-process Harness v2 tick: runs every pure v2 module in tier order and performs all I/O."""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from types import MappingProxyType
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from coordinator.v2 import ask, claims, fix, gate, journal, land, launch, reap, route, start  # noqa: E402

TIERS: tuple[str, ...] = ("journal", "claims", "route", "launch", "gate", "fix", "land", "reap", "start", "ask")
DEFAULT_JOURNAL_DIR = Path(os.environ.get("COORD_JOURNAL_DIR", "~/.local/state/coordinator/journal")).expanduser()
DEFAULT_DECISIONS_PATH = Path(os.environ.get("COORDINATOR_DECISIONS", "~/Code/coordinator/decisions.json")).expanduser()
DEFAULT_T3MCP, DEFAULT_GH, CMD_TIMEOUT = os.environ.get("COORDQ_T3MCP", "t3mcp"), os.environ.get("COORD_GH_BIN", "gh"), 60

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HEAD_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")
_THREAD_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_ATT_PR_RE = re.compile(r"^(?:gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+/[^#:\s]+)#(\d+):")
_TITLE_TK_RE = re.compile(r"\b[A-Z]{2,6}-(\d+)\s+review\s+#(\d+)\b")

_LAUNCH_EXTRA_KEYS = ("stopped", "kill_switch", "m1_available", "cap", "review_max", "review_reserve", "local_slots", "load", "cpus", "blocked")
_REAP_EXTRA_KEYS = ("limits", "activity", "stall_ticks", "excluded_repos", "harness_only_repos", "no_pr_grace", "open_prs")
_START_EXTRA_KEYS = (
    "tickets", "candidates", "issues", "prs", "pulls", "open_prs", "merged_prs", "claims", "runs", "ref_states",
    "load", "load1", "load5", "max_starts_per_pass", "max_builders", "kill_switch", "dispatch_stopped", "hold_starts",
    "frozen", "plan_tickets", "live_builders", "used_slots", "slot_cap", "cap", "build_slots", "build_cap",
    "park_after", "park_label", "pass_no", "strict_repos", "enforce_attempt_cap",
)

GhFn = Callable[[Sequence[str]], tuple[int, str]]
T3Fn = Callable[[str, Mapping[str, Any]], tuple[int, str]]
AppendFn = Callable[[Mapping[str, Any]], None]
BoardSyncFn = Callable[[str, Sequence[ask.Card], Sequence[ask.Withdrawal]], bool]


@dataclass(frozen=True)
class Action:
    kind: str
    target: str
    detail: str
    payload: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True)
class ActionResult:
    action: Action
    ok: bool
    output: str = ""
    events: tuple[dict[str, Any], ...] = ()
    skipped: bool = False


@dataclass(frozen=True)
class TickResult:
    ts: float
    elapsed_seconds: float
    dry_run: bool
    tiers: tuple[str, ...]
    actions: tuple[Action, ...]
    results: tuple[ActionResult, ...]
    appended: tuple[dict[str, Any], ...]
    unknown: tuple[dict[str, Any], ...]
    unreadable: int
    counts: Mapping[str, int]


def _valid_repo(v: Any) -> str | None: return v if isinstance(v, str) and not v.startswith("-") and _REPO_RE.fullmatch(v) else None
def _valid_head(v: Any) -> str | None: return v if isinstance(v, str) and _HEAD_RE.fullmatch(v) else None
def _valid_pos_int(v: Any) -> int | None: return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
def _valid_label(v: Any) -> str | None: return v if isinstance(v, str) and not v.startswith("-") and _LABEL_RE.fullmatch(v) else None
def _valid_thread(v: Any) -> str | None: return v if isinstance(v, str) and not v.startswith("-") and _THREAD_RE.fullmatch(v) else None


def _finite(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _load_json_optional(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _run_gh(args: Sequence[str], *, gh_bin: str = DEFAULT_GH, timeout: int = CMD_TIMEOUT) -> tuple[int, str]:
    try:
        proc = subprocess.run([gh_bin, *[str(a) for a in args]], capture_output=True, text=True, timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        return 1, f"gh timed out after {timeout}s"
    except OSError as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else (proc.stderr or proc.stdout)).strip()


def _run_t3(tool: str, args: Mapping[str, Any], *, t3_bin: str = DEFAULT_T3MCP, timeout: int = CMD_TIMEOUT) -> tuple[int, str]:
    try:
        payload = json.dumps(dict(args), separators=(",", ":"))
        proc = subprocess.run([t3_bin, "call", tool, "-"], input=payload, capture_output=True, text=True, timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        return 1, f"t3mcp {tool} timed out after {timeout}s"
    except (OSError, TypeError, ValueError) as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else (proc.stderr or proc.stdout)).strip()


def _append_journal_row(base_path: Path, row: Mapping[str, Any]) -> None:
    ts = _finite(row.get("ts"))
    target = base_path if base_path.suffix == ".jsonl" else base_path / f"events-{datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).strftime('%Y-%m')}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = journal.serialize(row).encode("utf-8")
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        view, written = memoryview(raw), 0
        while written < len(raw):
            written += os.write(fd, view[written:])
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _board_path_for(board: str, decisions_path: Path, owner_path: Path | None) -> Path:
    return (owner_path if owner_path is not None else decisions_path.with_name("mac-ops-owner.json")) if board == "owner" else decisions_path


def _read_board_items(path: Path) -> list[dict[str, Any]] | None:
    if not path.exists():
        return []
    raw = _load_json_optional(path)
    return [dict(it) for it in raw["items"] if isinstance(it, Mapping)] if isinstance(raw, Mapping) and isinstance(raw.get("items"), list) else None


def _reconcile_board(existing: Sequence[dict[str, Any]], cards: Sequence[ask.Card], withdrawals: Sequence[ask.Withdrawal]) -> tuple[list[dict[str, Any]], bool]:
    withdrawn = {w.id for w in withdrawals}
    legacy = {lid: c.id for c in cards for lid in c.legacy_ids}
    desired = {c.id: c.to_board_dict() for c in cards}
    kept: list[dict[str, Any]] = []
    placed: set[str] = set()
    for item in existing:
        cid = item.get("id")
        if not isinstance(cid, str):
            kept.append(item); continue
        if cid in withdrawn:
            continue
        mapped = legacy.get(cid, cid)
        if mapped in desired:
            if mapped not in placed:
                kept.append(desired[mapped]); placed.add(mapped)
        else:
            kept.append(item)
    for c in cards:
        if c.id not in placed:
            kept.append(desired[c.id]); placed.add(c.id)
    return kept, kept != list(existing)


def _sync_board_file(path: Path, cards: Sequence[ask.Card], withdrawals: Sequence[ask.Withdrawal], *, now: float) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    lfd = os.open(f"{path}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lfd, fcntl.LOCK_EX)
        existing = _read_board_items(path)
        if existing is None:
            return False
        items, changed = _reconcile_board(existing, cards, withdrawals)
        if not changed:
            return False
        body = json.dumps({"updated": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "items": items}, indent=2) + "\n"
        fd_tmp, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd_tmp, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.replace(tmp_name, path)
        except OSError:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lfd)


def _norm_row(row: Mapping[str, Any], *, now: float, actor: str = "tick") -> dict[str, Any]:
    out = dict(row)
    out.setdefault("v", journal.JOURNAL_VERSION)
    if _finite(out.get("ts")) is None:
        out["ts"] = now
    if not isinstance(out.get("actor"), str) or not out["actor"]:
        out["actor"] = actor
    for fld in journal.COMMON_FIELDS:
        out.setdefault(fld, None)
    out["data"] = dict(out["data"]) if isinstance(out.get("data"), Mapping) else {}
    return out


def _extract_thread_id(raw: str) -> str | None:
    try:
        obj = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(obj, Mapping):
        return None
    thr = obj.get("thread")
    for cand in (obj.get("threadId"), thr.get("threadId") if isinstance(thr, Mapping) else None, obj.get("id")):
        if (tid := _valid_thread(cand)) is not None:
            return tid
    return None


def _build_pr_index(events: Sequence[journal.Event]) -> Callable[[str, int], list[journal.Event]]:
    pr_idx: dict[tuple[str, int], list[int]] = {}
    tk_idx: dict[tuple[str, int], list[int]] = {}
    thr_idx: dict[str, list[int]] = {}
    item_idx: dict[Any, list[int]] = {}
    att_idx: dict[Any, list[int]] = {}
    pr_tks: dict[tuple[str, int], set[tuple[str, int]]] = {}
    tk_prs: dict[tuple[str, int], set[tuple[str, int]]] = {}
    pr_thrs: dict[tuple[str, int], set[str]] = {}
    pr_items: dict[tuple[str, int], set[Any]] = {}
    pr_atts: dict[tuple[str, int], set[Any]] = {}
    for i, ev in enumerate(events):
        pk: tuple[str, int] | None = (ev.repo, ev.pr) if ev.repo and ev.pr is not None else None
        if pk is None and isinstance(ev.attempt, str) and (m := _ATT_PR_RE.match(ev.attempt)):
            pk = (m.group(1), int(m.group(2)))
        if pk is not None:
            pr_idx.setdefault(pk, []).append(i)
            tk_num = ev.ticket
            if tk_num is None and isinstance(ev.data.get("title"), str) and (tm := _TITLE_TK_RE.search(ev.data["title"])) and int(tm.group(2)) == pk[1]:
                tk_num = int(tm.group(1))
            if tk_num is not None:
                pr_tks.setdefault(pk, set()).add((pk[0], tk_num))
                tk_prs.setdefault((pk[0], tk_num), set()).add(pk)
            if ev.thread: pr_thrs.setdefault(pk, set()).add(ev.thread)
            if ev.item not in (None, ""): pr_items.setdefault(pk, set()).add(ev.item)
            if ev.attempt not in (None, ""): pr_atts.setdefault(pk, set()).add(ev.attempt)
        if ev.repo and ev.ticket is not None: tk_idx.setdefault((ev.repo, ev.ticket), []).append(i)
        if ev.thread: thr_idx.setdefault(ev.thread, []).append(i)
        if ev.item not in (None, ""): item_idx.setdefault(ev.item, []).append(i)
        if ev.attempt not in (None, ""): att_idx.setdefault(ev.attempt, []).append(i)

    def slice_for(repo: str, pr_num: int) -> list[journal.Event]:
        pk = (repo, pr_num)
        idxs: set[int] = set(pr_idx.get(pk, ()))
        for tk_key in pr_tks.get(pk, ()):
            idxs.update(tk_idx.get(tk_key, ()))
            for sib in tk_prs.get(tk_key, ()): idxs.update(pr_idx.get(sib, ()))
        for th in pr_thrs.get(pk, ()): idxs.update(thr_idx.get(th, ()))
        for it in pr_items.get(pk, ()): idxs.update(item_idx.get(it, ()))
        for at in pr_atts.get(pk, ()): idxs.update(att_idx.get(at, ()))
        return [events[i] for i in sorted(idxs)]

    return slice_for


def _dedup_unknowns(*groups: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for grp in groups:
        for item in grp:
            if isinstance(item, Mapping):
                key = (item.get("source"), item.get("line"), item.get("index"), item.get("event"), item.get("reason"))
                if key not in seen:
                    seen.add(key); out.append(dict(item))
    return tuple(out)


def _plan_t3_action(req: launch.LaunchRequest, att_row: Mapping[str, Any] | None, extra: Mapping[str, Any]) -> Action:
    kind = "t3_send" if req.tool == "t3_thread_send" else "t3_launch"
    target = str(req.thread_id) if kind == "t3_send" else req.attempt
    mod = req.model_selection["model"] if req.model_selection else "default"
    detail = f"send {req.attempt} -> thread {req.thread_id}" if kind == "t3_send" else f"launch {req.kind} {req.attempt} on {req.workspace} ({mod})"
    return Action(kind, target, detail, MappingProxyType({"req": req, "attempt_row": dict(att_row) if att_row else None, "extra": dict(extra)}))


def _exec_t3_launch_or_send(
    action: Action, *, now: float, route_state: route.RouteState, in_tick_prov: Counter[str],
    failed_keys: set[str], t3: T3Fn, append_now: AppendFn,
) -> ActionResult:
    p = action.payload
    req: launch.LaunchRequest = p["req"]
    extra: Mapping[str, Any] = p.get("extra") or {}
    att_row: Mapping[str, Any] | None = p.get("attempt_row")
    if action.kind == "t3_send":
        tid = _valid_thread(req.thread_id)
        if not tid:
            failed_keys.add(req.attempt); return ActionResult(action, False, "invalid thread id")
        rc, out = t3("t3_thread_send", {"threadId": tid, "message": req.brief, "clientRequestId": req.attempt})
    else:
        args: dict[str, Any] = {"title": req.title, "message": req.brief, "runtimeMode": req.runtime_mode, "clientRequestId": req.attempt}
        if req.project_id: args["projectId"] = req.project_id
        if req.model_selection: args["modelSelection"] = dict(req.model_selection)
        if req.workspace_strategy: args["workspaceStrategy"] = dict(req.workspace_strategy)
        rc, out = t3("t3_thread_launch", args)
    sel = req.model_selection
    mod, prov = (sel["model"], sel["instanceId"]) if isinstance(sel, Mapping) else (None, None)
    evs: list[dict[str, Any]] = []
    if rc == 0:
        tid_out = req.thread_id if action.kind == "t3_send" else _extract_thread_id(out)
        if att_row is not None:
            ar = _norm_row(att_row, now=now)
            if tid_out: ar["thread"] = tid_out
            evs.append(ar)
        evs.append(_norm_row({"event": "launched", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                              "ticket": req.ticket, "pr": req.pr, "head": req.head, "thread": tid_out, "model": mod,
                              "data": {"request": req.attempt, "provider": prov, "workspace": req.workspace, "title": req.title}}, now=now))
        if isinstance(sel, Mapping) and prov and mod:
            in_tick_prov[prov] += 1
            dem = max(1, sum(v for k, v in route_state.active_counts.items() if k.partition(":")[0] == prov) + in_tick_prov[prov])
            evs.append(_norm_row(route.observe_event(sel, demand=dem, success=True, ts=now, actor="tick"), now=now))
        if req.kind == "gate" and req.repo and req.pr and req.head:
            evs.append(_norm_row({"event": "gate_queued", "repo": req.repo, "pr": req.pr, "head": req.head, "thread": tid_out,
                                  "attempt": req.attempt, "kind": "gate", "model": mod, "data": {"base": extra.get("base") or "main"}}, now=now))
        elif req.kind == "fix" and req.repo and req.pr and req.head:
            evs.append(_norm_row({"event": "fix_sent", "repo": req.repo, "pr": req.pr, "head": req.head, "thread": tid_out,
                                  "attempt": req.attempt, "kind": "fix", "model": mod, "data": {"reason": extra.get("fix_reason") or "failed_gate"}}, now=now))
        elif req.kind == "build" and req.repo and req.ticket is not None:
            scope = list(extra.get("scope") or ())
            evs.append(_norm_row({"event": "ticket_started", "repo": req.repo, "ticket": req.ticket, "attempt": _valid_pos_int(extra.get("attempt_num")) or 1,
                                  "thread": tid_out, "kind": "build", "model": mod, "data": {"taskType": req.task_type or "standard", "scope": scope}}, now=now))
            if scope:
                lease_s = float(extra.get("lease_seconds") or claims.DEFAULT_LEASE)
                evs.append(_norm_row({"event": "claim", "repo": req.repo, "ticket": req.ticket, "thread": tid_out,
                                      "data": {"claim_id": f"claim:{req.attempt}", "action": "acquire", "owner": req.attempt,
                                               "files": scope, "expires_at": now + lease_s, "thread": tid_out}}, now=now))
        for ev in evs: append_now(ev)
        return ActionResult(action, True, out, tuple(evs))
    failed_keys.add(req.attempt)
    evs.append(_norm_row({"event": "launch_failed", "attempt": req.attempt, "kind": req.kind, "repo": req.repo,
                          "ticket": req.ticket, "pr": req.pr, "head": req.head, "model": mod,
                          "data": {"error": out[:300] or f"exit {rc}", "request": req.attempt}}, now=now))
    if isinstance(sel, Mapping) and prov and mod:
        dem = max(1, sum(v for k, v in route_state.active_counts.items() if k.partition(":")[0] == prov) + in_tick_prov[prov] + 1)
        evs.append(_norm_row(route.observe_event(sel, demand=dem, success=False, ts=now, actor="tick"), now=now))
        prev_lim = route_state.limits.get(route.identity(sel)) or route_state.limits.get(prov)
        if (refusal := route.learn_refusal(sel, out, now=now, prev_strikes=(prev_lim.strikes if prev_lim else 0), actor="tick")) is not None:
            evs.append(_norm_row(refusal, now=now))
    for ev in evs: append_now(ev)
    return ActionResult(action, False, out, tuple(evs))


def _execute_action(
    action: Action, *, now: float, jstate: journal.JournalState, route_state: route.RouteState,
    in_tick_prov: Counter[str], failed_keys: set[str], gh: GhFn, t3: T3Fn, sync_board: BoardSyncFn, append_now: AppendFn,
) -> ActionResult:
    p = action.payload
    if isinstance(rk := p.get("require_key"), str) and rk in failed_keys:
        return ActionResult(action, False, f"skipped: dependency {rk} failed", (), skipped=True)
    if action.kind in ("journal_event", "claim_release"):
        row = _norm_row(p["event"], now=now)
        append_now(row)
        return ActionResult(action, True, row["event"] if action.kind == "journal_event" else f"released {p.get('claim_id', '')}", (row,))
    if action.kind == "gh_merge":
        repo, pr, head = _valid_repo(p.get("repo")), _valid_pos_int(p.get("pr")), _valid_head(p.get("head"))
        ticket, base = _valid_pos_int(p.get("ticket")), str(p.get("base") or "main")
        if not repo or pr is None or not head or base.startswith("-"):
            return ActionResult(action, False, "invalid merge target")
        intent = _norm_row({"event": "merge_intent", "repo": repo, "pr": pr, "head": head, "ticket": ticket, "data": {"base": base, "reason": p.get("reason")}}, now=now)
        append_now(intent)
        rc, out = gh(["pr", "merge", str(pr), "-R", repo, "--squash", "--match-head-commit", head])
        if rc == 0:
            merged_ev = journal.record_merge(jstate, repo, pr, head, ticket=ticket, base=base, landed_base=base, actor="tick", ts=now)
            if merged_ev is not None:
                mrow = merged_ev.to_dict(); append_now(mrow); return ActionResult(action, True, out, (intent, mrow))
            return ActionResult(action, True, out, (intent,))
        held = _norm_row({"event": "merge_held", "repo": repo, "pr": pr, "head": head, "ticket": ticket,
                          "data": {"reason": f"merge_failed: {out[:160] or f'exit {rc}'}"}}, now=now)
        append_now(held)
        return ActionResult(action, False, out, (intent, held))
    if action.kind == "gh_close":
        repo, ticket, pr, head = _valid_repo(p.get("repo")), _valid_pos_int(p.get("ticket")), _valid_pos_int(p.get("pr")), _valid_head(p.get("head"))
        if not repo or ticket is None:
            return ActionResult(action, False, "invalid close target")
        rc, out = gh(["issue", "close", str(ticket), "-R", repo, "--comment", str(p.get("comment") or f"Closed after PR #{pr} merged.")])
        if rc == 0:
            ev = _norm_row({"event": "ticket_closed", "repo": repo, "ticket": ticket, "pr": pr, "head": head, "data": {"reason": p.get("reason")}}, now=now)
            append_now(ev); return ActionResult(action, True, out, (ev,))
        if "already closed" in out.lower():
            ev = _norm_row({"event": "issue_already_closed", "repo": repo, "ticket": ticket, "pr": pr, "head": head, "data": {}}, now=now)
            append_now(ev); return ActionResult(action, True, out, (ev,))
        ev = _norm_row({"event": "close_failed", "repo": repo, "ticket": ticket, "pr": pr, "head": head,
                        "data": {"check": "gh_close", "error": out[:200] or f"exit {rc}"}}, now=now)
        append_now(ev); return ActionResult(action, False, out, (ev,))
    if action.kind == "gh_label":
        repo, ticket, label = _valid_repo(p.get("repo")), _valid_pos_int(p.get("ticket")), _valid_label(p.get("label"))
        if not repo or ticket is None or not label:
            return ActionResult(action, False, "invalid label target")
        argv = ["issue", "edit", str(ticket), "-R", repo, "--add-label", label]
        if (rem := _valid_label(p.get("remove_label"))) is not None: argv.extend(["--remove-label", rem])
        rc, out = gh(argv)
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ())) if rc == 0 else ()
        for ev in evs: append_now(ev)
        return ActionResult(action, rc == 0, out, evs)
    if action.kind == "gh_comment":
        repo, body, pr, ticket = _valid_repo(p.get("repo")), str(p.get("body") or ""), _valid_pos_int(p.get("pr")), _valid_pos_int(p.get("ticket"))
        if not repo or not body or (pr is None and ticket is None):
            return ActionResult(action, False, "invalid comment target")
        argv = ["pr", "comment", str(pr), "-R", repo, "--body", body] if pr is not None else ["issue", "comment", str(ticket), "-R", repo, "--body", body]
        rc, out = gh(argv)
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ())) if rc == 0 else ()
        for ev in evs: append_now(ev)
        return ActionResult(action, rc == 0, out, evs)
    if action.kind == "t3_settle":
        tid = _valid_thread(p.get("thread"))
        if not tid:
            if isinstance(p.get("run_id"), str): failed_keys.add(p["run_id"])
            return ActionResult(action, False, "invalid thread id")
        rc, out = t3("t3_thread_organize", {"threadId": tid, "action": "settle"})
        if rc != 0 and isinstance(p.get("run_id"), str): failed_keys.add(p["run_id"])
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ())) if rc == 0 else ()
        for ev in evs: append_now(ev)
        return ActionResult(action, rc == 0, out, evs)
    if action.kind in ("t3_launch", "t3_send"):
        return _exec_t3_launch_or_send(action, now=now, route_state=route_state, in_tick_prov=in_tick_prov, failed_keys=failed_keys, t3=t3, append_now=append_now)
    if action.kind == "board_sync":
        try:
            wrote = sync_board(str(p["board"]), p["cards"], p["withdrawals"])
        except OSError as exc:
            return ActionResult(action, False, str(exc))
        evs = tuple(_norm_row(e, now=now) for e in (p.get("events") or ()))
        for ev in evs: append_now(ev)
        return ActionResult(action, True, "wrote" if wrote else "unchanged", evs)
    return ActionResult(action, False, f"unknown action kind: {action.kind}")


def run_tick(
    journal_path: str | os.PathLike[str] | Iterable[str | os.PathLike[str]] = DEFAULT_JOURNAL_DIR,
    *, dry_run: bool = False, now: float | None = None, since: float | None = None, until: float | None = None,
    wants: Sequence[Mapping[str, Any]] = (), models: Mapping[str, Any] | None = None, config: Mapping[str, Any] | None = None,
    decisions_path: str | os.PathLike[str] = DEFAULT_DECISIONS_PATH, owner_board_path: str | os.PathLike[str] | None = None,
    gh: GhFn | None = None, t3: T3Fn | None = None, append_event: AppendFn | None = None, sync_board: BoardSyncFn | None = None,
    extra_state: Mapping[str, Any] | None = None, on_tier: Callable[[str], None] | None = None,
) -> TickResult:
    """Run all Harness v2 modules in axiomatic tier order, perform I/O, and journal every action."""
    t0 = time.monotonic()
    eff_now = _finite(now) if now is not None else time.time()
    if eff_now is None or eff_now < 0:
        raise ValueError(f"now must be a non-negative finite number, got {now!r}")
    cfg_raw = _load_json_optional(_ROOT / "coordinator" / "config" / "tickets.json") if config is None else config
    cfg: Mapping[str, Any] = cfg_raw if isinstance(cfg_raw, Mapping) else {}
    mod_raw = _load_json_optional(_ROOT / "coordinator" / "models.json") if models is None else models
    eff_models: Mapping[str, Any] = mod_raw if isinstance(mod_raw, Mapping) else route.DEFAULT_MODELS
    repos_cfg = cfg.get("repos") if isinstance(cfg.get("repos"), Mapping) else launch.DEFAULT_REPOS
    extra, tiers_ran = extra_state or {}, []

    def mark_tier(name: str) -> None:
        tiers_ran.append(name)
        if on_tier is not None: on_tier(name)

    # Tier 1: journal
    mark_tier("journal")
    stream = journal.read(journal_path, since=since, until=until)
    jstate = journal.state(stream, now=eff_now)
    slice_for_pr = _build_pr_index(stream)

    # Tier 2: claims, route
    mark_tier("claims")
    claims_state = claims.reduce(stream, now=eff_now)
    expired_claims = claims.release_events(claims_state)
    mark_tier("route")
    route_state = route.fold(stream, models=eff_models, now=eff_now)

    # Tier 3: launch
    mark_tier("launch")
    base_launch = {"events": stream, "models": eff_models, "repos": repos_cfg, "now": eff_now, **{k: extra[k] for k in _LAUNCH_EXTRA_KEYS if k in extra}}
    tier3_plan = launch.plan(base_launch, wants)
    actions: list[Action] = [
        Action("journal_event", str(ev.get("attempt") or "attempt"), f"reconcile attempt_ended {ev.get('attempt')}", MappingProxyType({"event": ev}))
        for ev in tier3_plan.attempts if ev.get("event") == "attempt_ended"
    ]
    t3_atts = {ev.get("attempt"): ev for ev in tier3_plan.attempts if ev.get("event") == "attempt_started" and ev.get("attempt")}
    actions.extend(_plan_t3_action(req, t3_atts.get(req.attempt), {}) for req in tier3_plan.requests)

    # Tier 4: gate
    mark_tier("gate")
    gate_decs: dict[tuple[str, int], gate.Decision] = {}
    pr_slices: dict[tuple[str, int], list[journal.Event]] = {}
    pr_unk: list[dict[str, Any]] = []
    for (repo, pr_num), pv in sorted(jstate.open_prs.items()):
        if not pv.head: continue
        sub = slice_for_pr(repo, pr_num)
        pr_slices[(repo, pr_num)] = sub
        gd = gate.decide(sub, repo, pr_num, pv.head, base=pv.base)
        gate_decs[(repo, pr_num)] = gd; pr_unk.extend(gd.unknown)

    # Tier 5: fix, land
    mark_tier("fix")
    fix_decs: dict[tuple[str, int], fix.Decision] = {}
    for (repo, pr_num), pv in sorted(jstate.open_prs.items()):
        if not pv.head: continue
        fd = fix.decide(pr_slices[(repo, pr_num)], {"repo": repo, "pr": pr_num, "head": pv.head, "base": pv.base})
        fix_decs[(repo, pr_num)] = fd; pr_unk.extend(fd.unknown)

    mark_tier("land")
    gen_wants: list[dict[str, Any]] = []
    want_extras: dict[str, dict[str, Any]] = {}
    start_labels: dict[str, Action] = {}
    for (repo, pr_num), pv in sorted(jstate.open_prs.items()):
        if not pv.head: continue
        sub, gd, fd = pr_slices[(repo, pr_num)], gate_decs[(repo, pr_num)], fix_decs[(repo, pr_num)]
        ld = land.decide(sub, repo, pr_num, head=pv.head, base=pv.base)
        pr_unk.extend(ld.unknown)
        if ld.action == "merge" and ld.head:
            actions.append(Action("gh_merge", f"{repo}#{pr_num}", f"merge {repo}#{pr_num} at {ld.head[:8]} ({ld.reason})",
                                  MappingProxyType({"repo": repo, "pr": pr_num, "head": ld.head, "ticket": ld.ticket or pv.ticket, "base": pv.base or "main", "reason": ld.reason})))
        elif fd.action == "send-fix" and fd.head and fd.brief:
            rd, att_id = route.pick(route_state, {"kind": "fix", "now": eff_now}), f"fix:{repo}#{pr_num}:{fd.head}"
            gen_wants.append({"kind": "fix", "taskType": "fix", "repo": repo, "pr": pr_num, "head": fd.head, "base": pv.base or "main",
                              "clientRequestId": att_id, "title": f"Fix {repo}#{pr_num}", "brief": fd.brief, "priority": 2,
                              **({"preferred": rd.entry_id} if not rd.fallback and rd.entry_id else {})})
            want_extras[att_id] = {"fix_reason": fd.reason}
        elif ld.action == "hold" and ld.head and pv.held_reason != ld.reason:
            actions.append(Action("journal_event", f"{repo}#{pr_num}", f"hold {repo}#{pr_num} ({ld.reason})",
                                  MappingProxyType({"event": {"event": "merge_held", "repo": repo, "pr": pr_num, "head": ld.head, "ticket": ld.ticket or pv.ticket, "data": {"reason": ld.reason}}})))
        elif gd.verdict == "none" and not pv.held_reason:
            rd, att_id = route.pick(route_state, {"kind": "gate", "now": eff_now}), f"gate:{repo}#{pr_num}:{pv.head}"
            gen_wants.append({"kind": "gate", "taskType": "review", "repo": repo, "pr": pr_num, "head": pv.head, "base": pv.base or "main",
                              "clientRequestId": att_id, "title": f"Gate {repo}#{pr_num}", "brief": f"Gate review {repo}#{pr_num} head {pv.head} against {pv.base or 'main'}.",
                              "priority": 3, **({"preferred": rd.entry_id} if not rd.fallback and rd.entry_id else {})})
            want_extras[att_id] = {"base": pv.base or "main"}
        if fd.action == "give-up" and fd.head and ld.action != "merge":
            if fd.reason == "round_cap" and not pv.round_cap:
                ev = {"event": "round_cap", "repo": repo, "pr": pr_num, "head": fd.head, "ticket": pv.ticket, "data": {"reviews": fd.rounds}}
                actions.append(Action("gh_comment", f"{repo}#{pr_num}", f"comment round_cap on {repo}#{pr_num}",
                                      MappingProxyType({"repo": repo, "pr": pr_num, "body": f"Gate round cap reached on {fd.head[:8]} ({fd.rounds} rounds). Stopping automatic fixes.", "events": (ev,)})))
            elif fd.reason == "fix_idle_exhausted" and not any(e.event == "fix_idle" and e.head == fd.head for e in sub):
                ev = {"event": "fix_idle", "repo": repo, "pr": pr_num, "head": fd.head, "ticket": pv.ticket, "data": {"reason": "fix_idle_exhausted"}}
                actions.append(Action("gh_comment", f"{repo}#{pr_num}", f"comment fix_idle on {repo}#{pr_num}",
                                      MappingProxyType({"repo": repo, "pr": pr_num, "body": f"Fixer stopped on {fd.head[:8]}: fix_idle_exhausted.", "events": (ev,)})))
            elif fd.reason == "repo_access_blocked" and pv.held_reason != "repo_access_blocked":
                ev = {"event": "merge_held", "repo": repo, "pr": pr_num, "head": fd.head, "ticket": pv.ticket, "data": {"reason": "repo_access_blocked"}}
                actions.append(Action("gh_comment", f"{repo}#{pr_num}", f"comment repo_access_blocked on {repo}#{pr_num}",
                                      MappingProxyType({"repo": repo, "pr": pr_num, "body": f"Fixer blocked on {fd.head[:8]}: repository access error.", "events": (ev,)})))

    for (repo, pr_num), pv in sorted(jstate.merged_prs.items()):
        if pv.partial or pv.ticket is None or ((tv := jstate.tickets.get((repo, pv.ticket))) is not None and tv.stage in ("closed", "abandoned")):
            continue
        ld = land.decide(slice_for_pr(repo, pr_num), repo, pr_num, head=pv.head, base=pv.base)
        pr_unk.extend(ld.unknown)
        if ld.action == "close" and ld.ticket is not None:
            actions.append(Action("gh_close", f"{repo}#{ld.ticket}", f"close {repo}#{ld.ticket} via merged PR #{pr_num} ({ld.reason})",
                                  MappingProxyType({"repo": repo, "ticket": ld.ticket, "pr": pr_num, "head": ld.head or pv.head,
                                                    "reason": ld.reason, "comment": f"Closed after PR #{pr_num} merged ({ld.reason})."})))

    # Tier 6: reap
    mark_tier("reap")
    reap_plan = reap.dead({"events": stream, **{k: extra[k] for k in _REAP_EXTRA_KEYS if k in extra}} if extra else stream, eff_now)
    reap_evs = {ev["data"].get("run_id"): ev for ev in reap_plan.events if ev.get("event") == "run_reaped"}
    for dr in reap_plan.runs:
        rev = reap_evs.get(dr.run_id)
        has_thr = bool(dr.thread and _valid_thread(dr.thread) and dr.action in ("settle", "release", "park"))
        if has_thr:
            actions.append(Action("t3_settle", str(dr.thread), f"settle dead run {dr.run_id} ({dr.category}:{dr.reason})",
                                  MappingProxyType({"thread": dr.thread, "run_id": dr.run_id, "events": (rev,) if rev else ()})))
        elif rev is not None:
            actions.append(Action("journal_event", dr.run_id, f"reap {dr.run_id} ({dr.category}:{dr.reason})", MappingProxyType({"event": rev})))
        if dr.action == "park" and dr.repo and dr.ticket is not None:
            actions.append(Action("gh_label", f"{dr.repo}#{dr.ticket}", f"label {dr.repo}#{dr.ticket} {start.PARK_LABEL} ({dr.reason})",
                                  MappingProxyType({"repo": dr.repo, "ticket": dr.ticket, "label": start.PARK_LABEL, **({"require_key": dr.run_id} if has_thr else {})})))

    seen_cids: set[str] = set()
    for cev in expired_claims:
        cid = str((cev.get("data") or {}).get("claim_id") or "")
        if cid and cid not in seen_cids:
            seen_cids.add(cid)
            actions.append(Action("claim_release", f"claim:{cid}", f"release claim {cid} ({cev['data'].get('reason')})", MappingProxyType({"claim_id": cid, "event": cev})))
    reap_c_evs = {ev["data"].get("claim_id"): ev for ev in reap_plan.events if ev.get("event") == "claim_released"}
    for cl in reap_plan.claims:
        if cl.claim_id not in seen_cids:
            seen_cids.add(cl.claim_id)
            cev = reap_c_evs.get(cl.claim_id) or {"event": "claim_released", "repo": cl.repo, "ticket": cl.ticket, "pr": cl.pr, "thread": cl.thread,
                                                  "data": {"claim_id": cl.claim_id, "owner": cl.owner, "reason": cl.reason}}
            actions.append(Action("claim_release", f"claim:{cl.claim_id}", f"release claim {cl.claim_id} ({cl.reason})", MappingProxyType({"claim_id": cl.claim_id, "event": cev})))

    # Tier 7: start
    mark_tier("start")
    start_res = start.ready({"events": stream, "now": eff_now, "config": cfg, **{k: extra[k] for k in _START_EXTRA_KEYS if k in extra}})
    claim_reqs = [claims.Request(c.repo, c.ticket, c.scope, f"ticket:{c.repo}#{c.ticket}:a{c.attempt}", eff_now, c.ticket_type) for c in start_res.start if c.scope]
    admitted = {(r.repo, r.ticket) for r in claims.admit(claims_state, claim_reqs, now=eff_now).admitted} if claim_reqs else set()
    for cand in start_res.start:
        if cand.scope and (cand.repo.lower(), cand.ticket) not in admitted:
            continue
        rd, att_id = route.pick(route_state, {"kind": "build", "task_type": cand.ticket_type or "standard", "now": eff_now}), f"ticket:{cand.repo}#{cand.ticket}:a{cand.attempt}"
        want: dict[str, Any] = {"kind": "build", "taskType": cand.ticket_type or "standard", "repo": cand.repo, "ticket": cand.ticket,
                                "attempt_num": cand.attempt, "clientRequestId": att_id, "title": f"{cand.key or f'#{cand.ticket}'} build",
                                "brief": f"Build {cand.repo}#{cand.ticket} (attempt {cand.attempt}).", "priority": 1,
                                **({"preferred": rd.entry_id} if not rd.fallback and rd.entry_id else {}),
                                **({"workspaceStrategy": {"type": "worktree", "baseRef": cand.stack_ref, "startFromOrigin": True}} if cand.stack_ref else {})}
        gen_wants.append(want)
        want_extras[att_id] = {"scope": cand.scope, "attempt_num": cand.attempt, "lease_seconds": claims.lease_seconds(claims_state, cand.ticket_type)}
        start_labels[att_id] = Action("gh_label", f"{cand.repo}#{cand.ticket}", f"label {cand.repo}#{cand.ticket} stage:started",
                                      MappingProxyType({"repo": cand.repo, "ticket": cand.ticket, "label": "stage:started", "remove_label": "stage:todo", "require_key": att_id}))
    for park in start_res.parked:
        park_ev = {"event": "start_refused", "repo": park.repo, "ticket": park.ticket,
                   "data": {"reason": park.reason, "category": "parked", "consecutive": park.consecutive, "parked": True, "label": park.label}}
        actions.append(Action("gh_label", f"{park.repo}#{park.ticket}", f"park {park.repo}#{park.ticket} ({park.label})", MappingProxyType({"repo": park.repo, "ticket": park.ticket, "label": park.label})))
        actions.append(Action("gh_comment", f"{park.repo}#{park.ticket}", f"comment parked on {park.repo}#{park.ticket}", MappingProxyType({"repo": park.repo, "ticket": park.ticket, "body": park.comment, "events": (park_ev,)})))
    parked_keys = {(p.repo, p.ticket) for p in start_res.parked}
    for sev in start_res.events:
        if sev.get("event") == "start_refused" and (sev.get("repo"), sev.get("ticket")) not in parked_keys:
            actions.append(Action("journal_event", f"{sev.get('repo')}#{sev.get('ticket')}", f"start_refused {sev.get('repo')}#{sev.get('ticket')} ({(sev.get('data') or {}).get('reason')})", MappingProxyType({"event": sev})))

    gen_unk: tuple[dict[str, Any], ...] = ()
    if gen_wants:
        gen_plan = launch.plan({**base_launch, "events": list(stream) + list(tier3_plan.attempts)}, gen_wants)
        gen_unk = gen_plan.unknown
        gen_atts = {ev.get("attempt"): ev for ev in gen_plan.attempts if ev.get("event") == "attempt_started" and ev.get("attempt")}
        for req in gen_plan.requests:
            actions.append(_plan_t3_action(req, gen_atts.get(req.attempt), want_extras.get(req.attempt, {})))
            if req.attempt in start_labels:
                actions.append(start_labels[req.attempt])

    gh_fn, t3_fn = (gh if gh is not None else _run_gh), (t3 if t3 is not None else _run_t3)
    dec_path, own_path = Path(decisions_path).expanduser(), (Path(owner_board_path).expanduser() if owner_board_path is not None else None)
    board_fn: BoardSyncFn = sync_board if sync_board is not None else (lambda b, cs, ws: _sync_board_file(_board_path_for(b, dec_path, own_path), cs, ws, now=eff_now))
    jbase = Path(os.fspath(journal_path)).expanduser() if isinstance(journal_path, (str, os.PathLike)) else (
        Path(os.fspath(jlist[-1])).expanduser().parent if (jlist := list(journal_path)) else DEFAULT_JOURNAL_DIR
    )
    append_fn: AppendFn = append_event if append_event is not None else (lambda r: _append_journal_row(jbase, r))
    results: list[ActionResult] = []
    appended: list[dict[str, Any]] = []
    preview_events: list[Mapping[str, Any]] = list(stream)
    in_tick_prov: Counter[str] = Counter()
    failed_keys: set[str] = set()

    def record_append(row: Mapping[str, Any]) -> None:
        rdict = dict(row); append_fn(rdict); appended.append(rdict); preview_events.append(rdict)

    def run_batch(batch: Sequence[Action]) -> None:
        for act in batch:
            results.append(ActionResult(act, True, "dry-run", (), skipped=True) if dry_run else _execute_action(
                act, now=eff_now, jstate=jstate, route_state=route_state, in_tick_prov=in_tick_prov,
                failed_keys=failed_keys, gh=gh_fn, t3=t3_fn, sync_board=board_fn, append_now=record_append,
            ))

    run_batch(actions)

    # Tier 8: ask
    mark_tier("ask")
    ask_state = ask.evaluate(preview_events, now=eff_now)
    ask_actions: list[Action] = []
    ask_ev_by_board: dict[str, list[dict[str, Any]]] = {"decisions": [], "owner": []}
    card_board = {c.id: c.board for c in ask_state.cards}
    for aev in ask_state.events:
        subj = str((aev.get("data") or {}).get("subject") or aev.get("item") or "")
        bname = (aev.get("data") or {}).get("board") or card_board.get(subj) or "decisions"
        ask_ev_by_board["owner" if bname == "owner" else "decisions"].append(aev)
    synced_boards: set[str] = set()
    for bname in ("decisions", "owner"):
        bcards = ask_state.by_board.get(bname, ())
        existing = _read_board_items(_board_path_for(bname, dec_path, own_path)) if sync_board is None else None
        needs_sync = bool(bcards or ask_state.withdrawn) if (sync_board is not None or existing is None) else _reconcile_board(existing, bcards, ask_state.withdrawn)[1]
        if needs_sync:
            synced_boards.add(bname)
            ask_actions.append(Action("board_sync", f"board:{bname}", f"sync {bname} board ({len(bcards)} cards, {len(ask_state.withdrawn)} withdrawn)",
                                      MappingProxyType({"board": bname, "cards": bcards, "withdrawals": ask_state.withdrawn, "events": tuple(ask_ev_by_board[bname])})))
    for bname in ("decisions", "owner"):
        if bname not in synced_boards:
            ask_actions.extend(Action("journal_event", str(aev.get("item") or "decision"), f"record {aev.get('event')} {aev.get('item')}", MappingProxyType({"event": aev})) for aev in ask_ev_by_board[bname])
    actions.extend(ask_actions)
    run_batch(ask_actions)

    all_unk = _dedup_unknowns(stream.unknown, jstate.unknown, claims_state.unknown, route_state.unknown,
                              tier3_plan.unknown, gen_unk, pr_unk, reap_plan.unknown, start_res.unknown, ask_state.unknown)
    return TickResult(eff_now, round(time.monotonic() - t0, 4), dry_run, tuple(tiers_ran), tuple(actions), tuple(results),
                      tuple(appended), all_unk, stream.unreadable, MappingProxyType(dict(Counter(a.kind for a in actions))))


def _format_summary(res: TickResult) -> str:
    lines = [
        f"tick [{'DRY-RUN' if res.dry_run else 'LIVE'}] elapsed={res.elapsed_seconds:.3f}s tiers={' -> '.join(res.tiers)}",
        f"actions={len(res.actions)} appended={len(res.appended)} unknown={len(res.unknown)} unreadable={res.unreadable}",
    ]
    if res.counts:
        lines.append("by_kind: " + ", ".join(f"{k}={v}" for k, v in sorted(res.counts.items())))
    lines.extend(f"  [{a.kind}] {a.target}: {a.detail}" for a in res.actions)
    if res.unknown:
        lines.append(f"unknown_shapes ({len(res.unknown)}):")
        lines.extend(f"  - {u}" for u in res.unknown[:20])
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run one Harness v2 tick over the event journal.")
    p.add_argument("--dry-run", action="store_true", help="Print planned actions without performing any I/O or writes.")
    p.add_argument("--journal", action="append", default=None, help="Journal file or directory (repeatable).")
    p.add_argument("--decisions", default=str(DEFAULT_DECISIONS_PATH), help="Path to decisions.json board file.")
    p.add_argument("--owner-board", default=None, help="Path to mac-ops-owner.json board file.")
    p.add_argument("--since", type=float, default=None, help="Only read events at or after this Unix timestamp.")
    p.add_argument("--until", type=float, default=None, help="Only read events at or before this Unix timestamp.")
    p.add_argument("--now", type=float, default=None, help="Override current Unix timestamp.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Print machine-readable JSON summary.")
    args = p.parse_args(list(argv) if argv is not None else None)
    jpaths = [Path(x).expanduser() for x in (args.journal or [str(DEFAULT_JOURNAL_DIR)])]
    for jp in jpaths:
        if not jp.exists():
            print(f"tick: journal path not found: {jp}", file=sys.stderr); return 1
        if jp.is_dir() and not list(jp.glob("events-*.jsonl")):
            print(f"tick: no events-*.jsonl files found in {jp}", file=sys.stderr); return 1
        if jp.is_file() and not os.access(jp, os.R_OK):
            print(f"tick: journal file not readable: {jp}", file=sys.stderr); return 1
    try:
        res = run_tick(jpaths[0] if len(jpaths) == 1 else jpaths, dry_run=args.dry_run, now=args.now, since=args.since,
                       until=args.until, decisions_path=args.decisions, owner_board_path=args.owner_board)
    except (OSError, ValueError) as exc:
        print(f"tick: {exc}", file=sys.stderr); return 1
    try:
        if args.as_json:
            print(json.dumps({"ts": res.ts, "elapsed_seconds": res.elapsed_seconds, "dry_run": res.dry_run, "tiers": list(res.tiers),
                              "counts": dict(res.counts), "appended": len(res.appended), "unknown_count": len(res.unknown),
                              "unknown": list(res.unknown[:50]), "unreadable": res.unreadable,
                              "actions": [{"kind": a.kind, "target": a.target, "detail": a.detail} for a in res.actions]}, indent=2))
        else:
            print(_format_summary(res))
    except BrokenPipeError:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
