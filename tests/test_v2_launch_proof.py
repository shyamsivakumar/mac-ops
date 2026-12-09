"""Proof tests and 2026-12-05 journal replay for coordinator/v2/launch.py (Refs #2110)."""
from __future__ import annotations

import ast
import collections
import datetime
import json
import os
from pathlib import Path
import pwd
import unittest

from coordinator.v2 import ids, launch

ROOT = Path(__file__).resolve().parents[1]
LAUNCH_PATH = ROOT / "coordinator" / "v2" / "launch.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL

REPO_MO = "shyamsivakumar/mac-ops"
REPO_AT = "shyamsivakumar/alpha-agent"
REPO_IOS = "shyamsivakumar/tunerise"
HEAD_A = "1" * 40
HEAD_B = "2" * 40
BASE_SHA = "a" * 40


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_LAUNCH_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


def _load_dec_through_day(path: Path, day: str = "2026-12-05") -> tuple[list[dict], list[dict]]:
    prior_warmup: list[dict] = []
    day_rows: list[dict] = []
    warmup_events = frozenset({
        "provider_probe_failed", "provider_blocked", "provider_exhausted",
        "provider_rate_limited", "provider_unblocked", "route_observed",
    })
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            ts = row.get("ts")
            if not isinstance(ts, (int, float)):
                continue
            d = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d")
            if d < day:
                if row.get("event") in warmup_events:
                    prior_warmup.append(row)
            elif d == day:
                day_rows.append(row)
    return prior_warmup, day_rows


def _reconstruct_preattempt_want(
    item_id: int | None,
    att_idx: int,
    att_req: str | None,
    evs: list[tuple[int, dict]],
    pq_by_req: dict[str, tuple[int, dict]],
    ts_by_item: dict[int, tuple[int, dict]],
) -> tuple[dict | None, str | None]:
    """Reconstruct want strictly from pre-attempt journal records (< att_idx).

    Never reads tool, title, thread, model, or target fields from attempt_started or launched.
    Returns (want, None) when reconstructable, or (None, unverifiable_reason) when pre-launch
    inputs are absent from the journal.
    """
    enq = next((e for j, e in evs if j < att_idx and e["event"] == "enqueued"), None)
    gq = next((e for j, e in evs if j < att_idx and e["event"] == "gate_queued"), None)
    ts_ev = ts_by_item[item_id][1] if item_id in ts_by_item and ts_by_item[item_id][0] < att_idx else None
    pq_ev = pq_by_req[att_req][1] if att_req and att_req in pq_by_req and pq_by_req[att_req][0] < att_idx else None

    if gq is not None:
        repo, pr, head = gq.get("repo"), gq.get("pr"), gq.get("head")
        req_id = f"gate:{repo}#{pr}:{head}"
        return {
            "attempt": req_id, "tool": "t3_thread_launch", "kind": "gate", "taskType": "review",
            "repo": repo, "pr": pr, "head": head, "item": gq.get("item"),
        }, None

    if pq_ev is not None:
        req_id = (pq_ev.get("data") or {}).get("request")
        return {
            "attempt": req_id, "tool": "t3_thread_launch", "kind": "prereview", "taskType": "review",
            "item": item_id,
        }, None

    if ts_ev is not None:
        tsd = ts_ev.get("data") or {}
        repo, ticket, att_n = ts_ev.get("repo"), ts_ev.get("ticket"), ts_ev.get("attempt") or 1
        title = ((enq.get("data") or {}).get("title")) if enq is not None else f"ticket:{repo}#{ticket}:a{att_n}"
        return {
            "attempt": f"ticket:{repo}#{ticket}:a{att_n}", "tool": "t3_thread_launch", "kind": "build",
            "taskType": tsd.get("taskType") or "standard", "repo": repo, "ticket": ticket,
            "builder": tsd.get("builder"), "item": item_id, "title": title,
        }, None

    if enq is not None:
        ed = enq.get("data") or {}
        tool = ed.get("tool") or "t3_thread_launch"
        if tool == "t3_thread_send":
            return None, "unverifiable_send_missing_prelaunch_thread"
        kind = enq.get("kind") or "build"
        req_id = ed.get("request")
        if not req_id and kind in ("gate", "fix") and enq.get("repo") and enq.get("pr") and enq.get("head"):
            req_id = f"{kind}:{enq['repo']}#{enq['pr']}:{enq['head']}"
            if ed.get("suffix"):
                req_id = f"{req_id}:{ed['suffix']}"
        elif not req_id and kind == "build" and enq.get("repo") and enq.get("ticket"):
            req_id = f"ticket:{enq['repo']}#{enq['ticket']}:a{enq.get('attempt') or 1}"
        if kind == "other":
            kind = "check" if str(req_id or "").startswith("check:") else ("fix" if ed.get("taskType") == "fix" else "build")
        want: dict = {
            "attempt": req_id, "tool": tool, "kind": kind,
            "taskType": ed.get("taskType") or ("review" if kind == "gate" else "standard"),
            "repo": enq.get("repo"), "pr": enq.get("pr"), "ticket": enq.get("ticket"), "head": enq.get("head"),
            "item": enq.get("item"), "title": ed.get("title") or req_id,
        }
        if kind != "gate" and isinstance(ed.get("modelSelection"), dict):
            want["modelSelection"] = ed["modelSelection"]
        return want, None

    return None, "unverifiable_no_prelaunch_want"


def _independent_evidence(
    prior: list[dict],
    day_rows: list[dict],
    att_idx: int,
    launch_idx: int,
    req_id: str | None,
    actual_thread: str | None,
    repo: str | None,
    pr: int | None,
) -> dict:
    """Gather independent journal facts to verify why a replay difference occurred."""
    same_att_launched = [
        e for e in prior
        if e.get("event") == "launched"
        and ((e.get("attempt") == req_id) or ((e.get("data") or {}).get("request") == req_id)
             or (e.get("thread") and e.get("thread") == actual_thread))
    ]
    prior_dropped = any(
        e.get("event") == "dropped" and (
            e.get("attempt") == req_id
            or (e.get("data") or {}).get("request") == req_id
            or (req_id and req_id.startswith("gate:") and e.get("kind") == "gate"
                and f"gate:{e.get('repo')}#{e.get('pr')}:{e.get('head')}" == req_id)
        )
        for e in prior
    )
    att_ts = day_rows[att_idx].get("ts") or 0.0
    # Strict dispatch-window placement: between attempt_started and launched, within 5s of attempt_started
    dispatch_placements = [
        e for e in day_rows[att_idx:launch_idx]
        if e.get("event") == "placement"
        and isinstance(e.get("ts"), (int, float))
        and abs(e["ts"] - att_ts) <= 5.0
        and (e.get("data") or {}).get("where") == "amp"
        and str((e.get("data") or {}).get("reason") or "").startswith("load ")
    ]
    astra_blocked = False
    recent_astra_fail = False
    pr_has_openai_builder = False
    for e in prior:
        ev = e.get("event")
        ed = e.get("data") or {}
        if ev in ("provider_probe_failed", "provider_blocked", "provider_exhausted") and ed.get("provider") == "codex:gpt-6.2-astra":
            astra_blocked = True
        elif ev == "provider_unblocked" and ed.get("provider") == "codex:gpt-6.2-astra":
            astra_blocked = False
        if ev == "launch_failed" and e.get("model") == "gpt-6.2-astra" and isinstance(e.get("ts"), (int, float)) and 0 <= att_ts - e["ts"] <= 1800:
            recent_astra_fail = True
        if ev in ("launched", "attempt_started") and e.get("kind") == "build" and e.get("repo") == repo and e.get("pr") == pr:
            if launch.vendor_of(e.get("model")) == "openai":
                pr_has_openai_builder = True
    return {
        "prior_same_thread_launch": any(e.get("thread") == actual_thread for e in same_att_launched) if actual_thread else False,
        "prior_dropped": prior_dropped,
        "dispatch_amp_load": float(dispatch_placements[-1]["data"]["reason"].split()[1]) if dispatch_placements else None,
        "astra_blocked": astra_blocked,
        "recent_astra_fail": recent_astra_fail,
        "pr_has_openai_builder": pr_has_openai_builder,
    }


def replay_day(path: Path, day: str = "2026-12-05") -> dict:
    prior_warmup, day_rows = _load_dec_through_day(path, day)
    by_item: dict[int, list[tuple[int, dict]]] = collections.defaultdict(list)
    pq_by_req: dict[str, tuple[int, dict]] = {}
    ts_by_item: dict[int, tuple[int, dict]] = {}
    for i, r in enumerate(day_rows):
        if r.get("item") is not None:
            by_item[r["item"]].append((i, r))
        ev = r.get("event")
        d = r.get("data") or {}
        if ev == "prereview_queued" and d.get("request"):
            pq_by_req[d["request"]] = (i, r)
        if ev == "ticket_started":
            cq = str(d.get("coordq") or "")
            if "queued #" in cq:
                try:
                    ts_by_item[int(cq.split("queued #")[1].split()[0])] = (i, r)
                except ValueError:
                    pass

    total_launched = verifiable = planned = model_agree = provider_agree = ws_agree = ws_with_load_agree = exact_agree = 0
    max_unknown = len(launch.plan(prior_warmup + day_rows, None).unknown)
    differences: list[dict] = []
    unverifiable: list[dict] = []

    for i, r in enumerate(day_rows):
        if r.get("event") != "launched":
            continue
        item_id = r.get("item")
        evs = [(j, e) for j, e in by_item.get(item_id, []) if j < i]
        atts = [(j, e) for j, e in evs if e["event"] == "attempt_started"]
        if not atts:
            continue
        total_launched += 1
        att_idx, att = atts[-1]
        att_d = att.get("data") or {}
        req_id = att.get("attempt")
        actual_model, actual_prov = r.get("model"), att_d.get("provider")
        actual_thread = r.get("thread")
        actual_ws = "amp" if str(actual_thread or "").startswith(("runner:", "T-")) else "local"

        want, unv_reason = _reconstruct_preattempt_want(item_id, att_idx, req_id, evs, pq_by_req, ts_by_item)
        if want is None:
            unverifiable.append({"item": item_id, "attempt": req_id, "reason": unv_reason})
            continue

        verifiable += 1
        prior = prior_warmup + day_rows[:att_idx]
        res = launch.plan(prior, want)
        max_unknown = max(max_unknown, len(res.unknown))
        facts = _independent_evidence(prior, day_rows, att_idx, i, req_id, actual_thread, want.get("repo"), want.get("pr"))

        if not res.requests:
            reason = res.skipped[0]["reason"] if res.skipped else "unknown"
            cls = ("old_bug_duplicate_launch" if reason == "already_launched" and facts["prior_same_thread_launch"]
                   else "old_bug_retry_loop_after_drop" if reason == "max_attempts" and facts["prior_dropped"]
                   else "unexpected_skip")
            differences.append({
                "item": item_id, "attempt": req_id, "kind": "skipped", "reason": reason,
                "class": cls, "old": (actual_prov, actual_model, actual_ws), "facts": facts,
            })
            continue

        planned += 1
        req = res.requests[0]
        assert any(a["event"] == "attempt_started" and a["attempt"] == req.attempt for a in res.attempts)
        pm = req.model_selection["model"] if req.model_selection else None
        pp = req.model_selection["instanceId"] if req.model_selection else None
        pw = req.workspace
        m_ok, p_ok, w_ok = (pm == actual_model), (pp == actual_prov), (pw == actual_ws)
        if m_ok:
            model_agree += 1
        if p_ok:
            provider_agree += 1
        if w_ok:
            ws_agree += 1
            ws_with_load_agree += 1
        if m_ok and p_ok and w_ok:
            exact_agree += 1
            continue

        load_reproduced = False
        if m_ok and p_ok and not w_ok and actual_ws == "amp" and facts["dispatch_amp_load"] is not None:
            res_load = launch.plan({"events": prior, "load": facts["dispatch_amp_load"], "cpus": 14}, want)
            if res_load.requests and res_load.requests[0].workspace == "amp":
                load_reproduced = True
                ws_with_load_agree += 1

        is_verified_flip = (
            w_ok and pm == "gpt-6.2-astra" and actual_model == "claude-opus-5-5"
            and not facts["astra_blocked"] and facts["recent_astra_fail"] and not facts["pr_has_openai_builder"]
        )
        cls = ("external_host_load_overflow" if load_reproduced
               else "old_route_astra_flip" if is_verified_flip
               else "mismatch")
        differences.append({
            "item": item_id, "attempt": req_id, "kind": "diff", "class": cls,
            "v2": (pp, pm, pw, req.workspace_reason), "old": (actual_prov, actual_model, actual_ws),
            "load_reproduced": load_reproduced, "facts": facts,
        })

    return {
        "day": day, "total_launched": total_launched, "verifiable": verifiable, "unverifiable": unverifiable,
        "planned": planned, "unknown_shapes": max_unknown,
        "model_agree": model_agree, "provider_agree": provider_agree,
        "ws_agree": ws_agree, "ws_with_load_agree": ws_with_load_agree,
        "exact_agree": exact_agree, "differences": differences,
    }


class V2LaunchConstraintsTests(unittest.TestCase):
    def test_pure_stdlib_no_io_and_size_constraints(self) -> None:
        source = LAUNCH_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 420, f"launch.py has {len(lines)} lines (target <= 420)")
        tree = ast.parse(source)
        allowed = {"__future__", "collections", "collections.abc", "coordinator.v2", "math", "re", "typing"}
        imported: set[str] = set()
        forbidden_calls = {"open", "eval", "exec", "__import__"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, forbidden_calls, f"forbidden call {node.func.id}")
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")


class V2LaunchPolicyTests(unittest.TestCase):
    def test_model_selection_learned_blocks_and_reviewer_independence(self) -> None:
        blocked_api = [
            {"event": "provider_probe_failed", "ts": 100.0, "data": {"provider": "openai-api:gpt-6.2-astra"}},
            {"event": "provider_probe_failed", "ts": 100.0, "data": {"provider": "anthropic-api:claude-opus-5-5"}},
        ]
        res = launch.plan(blocked_api, {"kind": "gate", "repo": REPO_MO, "pr": 10, "head": HEAD_A, "brief": "review"})
        self.assertEqual(len(res.requests), 1)
        self.assertEqual(res.requests[0].model_selection, {"instanceId": "codex", "model": "gpt-6.2-astra"})
        self.assertEqual(res.requests[0].workspace, "local")
        self.assertEqual(res.requests[0].workspace_strategy, {"type": "worktree", "baseRef": "origin/main", "startFromOrigin": True})
        self.assertEqual(res.attempts[0]["event"], "attempt_started")
        self.assertEqual(res.attempts[0]["attempt"], f"gate:{REPO_MO}#10:{HEAD_A[:7]}:a1")

        unblocked = blocked_api + [{"event": "provider_unblocked", "ts": 200.0, "data": {"provider": "openai-api:gpt-6.2-astra"}}]
        res_unb = launch.plan(unblocked, {"kind": "gate", "repo": REPO_MO, "pr": 10, "head": HEAD_A})
        self.assertEqual(res_unb.requests[0].model_selection, {"instanceId": "openai-api", "model": "openai/gpt-6.2-astra"})

        fix_authored = blocked_api + [
            {"event": "launched", "ts": 110.0, "repo": REPO_MO, "pr": 11, "head": HEAD_A, "kind": "fix",
             "model": "gpt-6.2-sol", "thread": "T-fixer"},
        ]
        res_ind = launch.plan(fix_authored, {"kind": "gate", "repo": REPO_MO, "pr": 11, "head": HEAD_A})
        self.assertEqual(res_ind.requests[0].model_selection, {"instanceId": "claudeAgent", "model": "claude-opus-5-5"})
        res_same = launch.plan(fix_authored, {"kind": "gate", "repo": REPO_MO, "pr": 11, "head": HEAD_A,
                                              "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-astra"}})
        self.assertEqual(res_same.requests, ())
        self.assertEqual(res_same.skipped[0]["reason"], "same_vendor_reviewer")

        exhausted = [{"event": "provider_exhausted", "ts": 100.0, "data": {"provider": "antigravity:gemini-4-neon", "reset_at": 500.0}}]
        res_ex = launch.plan({"events": exhausted, "now": 300.0}, {"kind": "build", "repo": REPO_MO, "ticket": 5})
        self.assertEqual(res_ex.requests[0].model_selection, {"instanceId": "cursor", "model": "default"})
        res_ok = launch.plan({"events": exhausted, "now": 500.0}, {"kind": "build", "repo": REPO_MO, "ticket": 5})
        self.assertEqual(res_ok.requests[0].model_selection, {"instanceId": "antigravity", "model": "gemini-4-neon"})

        res_morph = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 6,
                                     "modelSelection": {"instanceId": "morph", "model": "morph/fast"}})
        self.assertEqual(res_morph.requests[0].model_selection["model"], "gemini-4-neon")
        res_oapi = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 7,
                                    "modelSelection": {"instanceId": "openai-api", "model": "openai/gpt-6.2-astra"}})
        self.assertEqual(res_oapi.skipped[0]["reason"], "openai_api_build_forbidden")
        res_panel = launch.plan([], {"kind": "panel", "repo": REPO_MO})
        self.assertEqual(res_panel.skipped[0]["reason"], "panel_requires_model")

    def test_workspace_placement_coercion_and_gate_trust(self) -> None:
        res_ios = launch.plan([], {"kind": "gate", "repo": REPO_IOS, "pr": 167, "head": HEAD_A,
                                   "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-astra"}})
        self.assertEqual((res_ios.requests[0].workspace, res_ios.requests[0].workspace_reason), ("amp", "iOS requires the M1 runner"))
        res_no_m1 = launch.plan({"events": [], "m1_available": False}, {"kind": "gate", "repo": REPO_IOS, "pr": 167, "head": HEAD_A})
        self.assertEqual(res_no_m1.skipped[0]["reason"], "ios_runner_unavailable")

        res_local = launch.plan({"events": [], "load": 25.0, "cpus": 14}, {"kind": "build", "repo": REPO_MO, "ticket": 8})
        self.assertEqual((res_local.requests[0].workspace, res_local.requests[0].workspace_reason), ("local", "local repository"))

        res_amp = launch.plan({"events": [], "load": 13.2, "cpus": 14}, {"kind": "fix", "repo": REPO_AT, "pr": 761, "head": HEAD_A})
        self.assertEqual((res_amp.requests[0].workspace, res_amp.requests[0].workspace_reason), ("amp", "load 13.2"))
        orb_cool = [{"event": "provider_exhausted", "ts": 100.0, "data": {"provider": "amp", "reset_at": 900.0}}]
        res_cool = launch.plan({"events": orb_cool, "now": 200.0, "load": 13.2, "cpus": 14},
                               {"kind": "fix", "repo": REPO_AT, "pr": 761, "head": HEAD_A})
        self.assertEqual((res_cool.requests[0].workspace, res_cool.requests[0].workspace_reason), ("local", "learned provider pressure"))

        res_coerce = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 9, "workspaceStrategy": "worktree", "prompt": "build it"})
        self.assertEqual(res_coerce.requests[0].brief, "build it")
        self.assertEqual(res_coerce.requests[0].workspace_strategy, {"type": "worktree", "baseRef": "origin/main", "startFromOrigin": True})
        res_root = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 10, "workspaceStrategy": "root"})
        self.assertEqual(res_root.requests[0].workspace_strategy, {"type": "root"})

        # Gate trust: base-pinned SHA, rejects head SHA, PR ref, conflicting branch override, existing_worktree, threadId, and t3_thread_send
        res_base = launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "base_sha": BASE_SHA})
        self.assertEqual(res_base.requests[0].workspace_strategy["baseRef"], BASE_SHA)
        self.assertEqual(launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "base_sha": HEAD_A}).skipped[0]["reason"], "gate_workspace_on_head")
        self.assertEqual(launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A,
                                          "workspaceStrategy": {"type": "worktree", "baseRef": "refs/pull/20/head", "startFromOrigin": True}}).skipped[0]["reason"], "gate_workspace_on_head")
        self.assertEqual(launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "base_sha": BASE_SHA,
                                          "workspaceStrategy": {"type": "worktree", "baseRef": "origin/main", "startFromOrigin": True}}).skipped[0]["reason"], "gate_requires_worktree")
        self.assertEqual(launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A,
                                          "workspaceStrategy": {"type": "worktree", "baseRef": "origin/feature-branch", "startFromOrigin": True}}).skipped[0]["reason"], "gate_requires_worktree")
        self.assertEqual(launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A,
                                          "workspaceStrategy": {"type": "existing_worktree", "worktreePath": "/tmp/x"}}).skipped[0]["reason"], "gate_requires_worktree")
        self.assertEqual(launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "threadId": "T-old"}).skipped[0]["reason"], "gate_requires_new_thread")
        # Review/gate MUST NOT use t3_thread_send (by kind or by request prefix)
        self.assertEqual(launch.plan([], {"tool": "t3_thread_send", "kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "threadId": "T-b"}).skipped[0]["reason"], "gate_requires_new_thread")
        self.assertEqual(launch.plan([], {"tool": "t3_thread_send", "attempt": f"gate:{REPO_MO}#20:{HEAD_A}", "threadId": "T-b"}).skipped[0]["reason"], "gate_requires_new_thread")

    def test_failure_path_mid_wait_state_changes_and_retry_after_launch_failed(self) -> None:
        want = {"kind": "gate", "repo": REPO_MO, "pr": 30, "head": HEAD_A}
        att_id = f"gate:{REPO_MO}#30:{HEAD_A[:7]}:a1"
        p0 = launch.plan([], want)
        self.assertEqual(len(p0.requests), 1)
        self.assertEqual(p0.requests[0].attempt, att_id)
        # Mid-wait: attempt_started arrived -> already_active
        s1 = [p0.attempts[0]]
        self.assertEqual(launch.plan(s1, want).skipped[0]["reason"], "already_active")
        # Mid-wait dispatch failure (tries=1 < MAX_ATTEMPTS): closes open attempt with attempt_ended(failed)
        # and allows retry immediately with incremented :a2 (not stranded on already_active), rotating past failed reviewer!
        s_fail1 = s1 + [{"event": "launch_failed", "ts": 25.0, "attempt": att_id, "model": "openai/gpt-6.2-astra", "data": {"tries": 1}}]
        p_retry = launch.plan(s_fail1, want)
        self.assertEqual(len(p_retry.requests), 1)
        self.assertEqual(p_retry.requests[0].attempt, f"gate:{REPO_MO}#30:{HEAD_A[:7]}:a2")
        self.assertEqual(p_retry.requests[0].model_selection, {"instanceId": "codex", "model": "gpt-6.2-astra"})
        self.assertEqual([a["event"] for a in p_retry.attempts], ["attempt_ended", "attempt_started"])
        self.assertEqual(p_retry.attempts[0]["data"]["outcome"], "failed")
        # Mid-wait: launched -> job_ended reconciles attempt_ended and preserves already_launched receipt
        s2 = s1 + [{"event": "launched", "attempt": att_id, "thread": "T-1", "repo": REPO_MO, "pr": 30, "head": HEAD_A, "kind": "gate"}]
        self.assertEqual(launch.plan(s2, want).skipped[0]["reason"], "already_active")
        s3 = s2 + [{"event": "job_ended", "ts": 50.0, "attempt": att_id, "data": {"job_id": att_id, "outcome": "finished"}}]
        p3 = launch.plan(s3, want)
        self.assertEqual(p3.attempts[0]["event"], "attempt_ended")
        self.assertEqual(p3.attempts[0]["data"]["outcome"], "completed")
        self.assertEqual((p3.skipped[0]["reason"], p3.skipped[0]["thread"]), ("already_launched", "T-1"))
        # Ticket-style integer attempt_ended closes ticket attempt and frees slot
        t_open = [{"event": "attempt_started", "attempt": f"ticket:{REPO_MO}#40:a1", "repo": REPO_MO, "ticket": 40, "kind": "build", "data": {"provider": "antigravity"}}]
        t_closed = t_open + [{"event": "attempt_ended", "attempt": 1, "repo": REPO_MO, "ticket": 40, "data": {"status": "completed"}}]
        self.assertEqual(launch.plan(t_open, {"kind": "build", "repo": REPO_MO, "ticket": 40}).skipped[0]["reason"], "already_active")
        self.assertEqual(len(launch.plan(t_closed, {"kind": "build", "repo": REPO_MO, "ticket": 40}).requests), 1)

    def test_failure_path_bad_input_and_unknown_event_shapes(self) -> None:
        bad_events = [
            "not-a-dict",
            None,
            {"event": 123},
            {"event": "launched", "data": "not-a-dict"},
            {"event": "attempt_started", "attempt": "a1", "item": [1, 2], "data": {}},
            {"event": "launched", "item": {"nested": 1}, "data": {}},
            {"event": "launch_mystery_event", "data": {}},
            {"event": "attempt_started", "attempt": None, "data": {}},
            {"event": "attempt_ended", "attempt": None, "data": {}},
            {"event": "provider_blocked", "data": {}},
            {"event": "route_observed", "data": {"provider": "codex", "success": "yes"}},
            {"event": "placement", "data": {"where": "mars"}},
            {"event": "slots", "data": {"live": True, "cap": 10}},
        ]
        res = launch.plan(bad_events, {"kind": "build", "repo": REPO_MO, "ticket": 99})
        self.assertEqual(len(res.requests), 1)
        self.assertEqual(len(res.unknown), 13)
        self.assertEqual(
            [u["reason"] for u in res.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "bad_item", "bad_item",
             "unknown_launch_event", "bad_attempt_started", "bad_attempt_ended", "bad_provider_event",
             "bad_route_observed", "bad_placement_payload", "bad_slots_payload"],
        )
        self.assertEqual(launch.plan(12345, {"kind": "build", "repo": REPO_MO, "ticket": 1}).unknown[0]["reason"], "bad_state")
        self.assertEqual(launch.plan({"events": "not-iterable-events"}, None).unknown[0]["reason"], "bad_events")
        self.assertEqual(launch.plan([], 999).skipped[0]["reason"], "bad_want")
        self.assertEqual(launch.plan([], {"tool": "rm_rf", "repo": REPO_MO}).skipped[0]["reason"], "undispatchable_tool")
        self.assertEqual(launch.plan([], {"kind": "send"}).skipped[0]["reason"], "missing_thread_id")
        self.assertEqual(launch.plan([], {"kind": "build", "taskType": "bogus"}).skipped[0]["reason"], "invalid_task_type")
        self.assertEqual(launch.plan([], {"kind": "build", "runtimeMode": "unsafe"}).skipped[0]["reason"], "bad_runtime_mode")
        self.assertEqual(launch.plan([], {"kind": "build", "workspaceStrategy": 42}).skipped[0]["reason"], "bad_workspace_strategy")

    def test_failure_path_partial_failure(self) -> None:
        stream = [
            {"event": "launch_unknown_shape", "data": {}},
            {"event": "provider_exhausted", "ts": 100.0, "data": {"provider": "antigravity:gemini-4-neon", "reset_at": 900.0}},
            {"event": "attempt_started", "ts": 110.0, "attempt": f"gate:{REPO_MO}#50:{HEAD_A[:7]}:a1", "data": {"provider": "codex"}},
            {"event": "launch_failed", "ts": 115.0, "attempt": f"gate:{REPO_MO}#50:{HEAD_A[:7]}:a1", "data": {"tries": 3}},
            {"event": "attempt_started", "ts": 120.0, "attempt": f"ticket:{REPO_MO}#52:a1", "data": {"provider": "antigravity"}},
            {"event": "launch_failed", "ts": 125.0, "attempt": f"ticket:{REPO_MO}#52:a1", "data": {"tries": 1}},
        ]
        wants = [
            {"kind": "gate", "repo": REPO_MO, "pr": 50, "head": HEAD_A},       # max_attempts
            {"kind": "build", "repo": REPO_MO, "ticket": 51, "afterRefusal": True,
             "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"}},  # falls back to cursor
            {"kind": "build", "repo": REPO_MO, "ticket": 52, "retry": True},  # retries as :a2 after 1 failed dispatch
            "corrupt-want",                                                    # bad_want
        ]
        res = launch.plan({"events": stream, "now": 200.0}, wants)
        self.assertEqual(len(res.unknown), 1)
        self.assertEqual([r.attempt for r in res.requests], [f"ticket:{REPO_MO}#51:a1", f"ticket:{REPO_MO}#52:a2"])
        self.assertEqual([r.model_selection for r in res.requests], [{"instanceId": "cursor", "model": "default"}] * 2)
        self.assertEqual({s["reason"] for s in res.skipped}, {"max_attempts", "bad_want"})

    def test_failure_path_multi_value_batch_caps_priority_and_overflow(self) -> None:
        wants = [
            {"kind": "build", "repo": REPO_AT, "ticket": 1, "priority": 1},
            {"kind": "gate", "repo": REPO_AT, "pr": 2, "head": HEAD_A, "priority": 10},
            {"kind": "gate", "repo": REPO_AT, "pr": 2, "head": HEAD_A, "priority": 5},
            {"kind": "gate", "repo": REPO_AT, "pr": 3, "head": HEAD_B, "priority": 9},
            {"kind": "build", "repo": REPO_AT, "ticket": 4, "priority": 8},
            {"kind": "build", "repo": REPO_AT, "ticket": 5, "priority": 0},
        ]
        res = launch.plan({"events": [], "cap": 3, "review_max": 1, "local_slots": 2, "load": 4.0, "cpus": 14}, wants)
        self.assertEqual([r.attempt for r in res.requests], [
            f"gate:{REPO_AT}#2:{HEAD_A[:7]}:a1", f"ticket:{REPO_AT}#4:a1", f"ticket:{REPO_AT}#1:a1",
        ])
        self.assertEqual([r.workspace for r in res.requests], ["local", "local", "amp"])
        self.assertEqual({s["reason"] for s in res.skipped}, {"duplicate_in_batch", "review_at_cap", "at_cap"})
        self.assertEqual(len(res.attempts), 3)


class V2LaunchReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_reproduces_old_harness_launches(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        summary = replay_day(journal_path, "2026-12-05")
        self.assertGreater(summary["verifiable"], 100, "zero/tiny-witness replay is invalid")
        self.assertEqual(summary["unknown_shapes"], 0)
        self.assertGreaterEqual(summary["model_agree"] / summary["planned"], 0.97, f"diffs: {summary['differences']}")
        self.assertGreaterEqual(summary["ws_agree"] / summary["planned"], 0.98, f"diffs: {summary['differences']}")
        self.assertEqual(summary["ws_with_load_agree"], summary["planned"], f"diffs: {summary['differences']}")
        self.assertGreaterEqual(summary["model_agree"] / summary["verifiable"], 0.95, f"diffs: {summary['differences']}")
        self.assertGreaterEqual(summary["ws_agree"] / summary["verifiable"], 0.96, f"diffs: {summary['differences']}")
        allowed_classes = {
            "old_bug_duplicate_launch", "old_bug_retry_loop_after_drop",
            "old_route_astra_flip", "external_host_load_overflow",
        }
        for diff in summary["differences"]:
            self.assertIn(diff["class"], allowed_classes, f"unclassified difference: {diff}")


class V2ActivityIdsAndS3Tests(unittest.TestCase):
    def test_format_and_parse_activity_id(self) -> None:
        self.assertEqual(
            ids.format_activity_id("gate", REPO_MO, 2155, "1a2b3c4deadbeef", attempt=2),
            f"gate:{REPO_MO}#2155:1a2b3c4:a2",
        )
        self.assertEqual(
            ids.format_activity_id("build", REPO_MO, 2155, head=None, attempt=1),
            f"build:{REPO_MO}#2155:-:a1",
        )
        parsed = ids.parse_activity_id(f"fix:{REPO_MO}#2155:1a2b3c4:a3")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(
            (parsed["kind"], parsed["repo"], parsed["number"], parsed["head"], parsed["attempt"], parsed["canonical"]),
            ("fix", REPO_MO, 2155, "1a2b3c4", 3, True),
        )
        legacy_t = ids.parse_activity_id(f"ticket:{REPO_MO}#99:a4")
        self.assertIsNotNone(legacy_t)
        assert legacy_t is not None
        self.assertEqual((legacy_t["kind"], legacy_t["number"], legacy_t["head"], legacy_t["attempt"]), ("build", 99, None, 4))
        self.assertIsNone(ids.parse_activity_id("not-an-id"))
        with self.assertRaises(ValueError):
            ids.format_activity_id("gate", "badrepo", 1, HEAD_A, 1)
        with self.assertRaises(ValueError):
            ids.format_activity_id("gate", REPO_MO, 0, HEAD_A, 1)
        with self.assertRaises(ValueError):
            ids.format_activity_id("gate", REPO_MO, 1, "not-hex", 1)

    def test_next_attempt_id_resends_active_and_increments_on_retryable_outcomes(self) -> None:
        head = "1a2b3c4" + "0" * 33
        self.assertEqual(ids.next_attempt_id([], "gate", REPO_MO, 2155, head=head), f"gate:{REPO_MO}#2155:1a2b3c4:a1")
        active = [{"event": "activity_started", "ts": 100.0, "attempt": f"gate:{REPO_MO}#2155:1a2b3c4:a1", "kind": "gate", "repo": REPO_MO, "pr": 2155, "head": head}]
        self.assertEqual(ids.next_attempt_id(active, "gate", REPO_MO, 2155, head=head), f"gate:{REPO_MO}#2155:1a2b3c4:a1")

        events = list(active)
        for idx, outcome in enumerate(("lost", "timed_out", "failed", "load_timeout"), 1):
            cur_id = f"gate:{REPO_MO}#2155:1a2b3c4:a{idx}"
            if idx > 1:
                events.append({"event": "activity_started", "ts": 100.0 + idx * 10, "attempt": cur_id, "kind": "gate", "repo": REPO_MO, "pr": 2155, "head": head})
            events.append({"event": "activity_ended", "ts": 105.0 + idx * 10, "attempt": cur_id, "data": {"outcome": outcome}})
            self.assertEqual(
                ids.next_attempt_id(events, "gate", REPO_MO, 2155, head=head),
                f"gate:{REPO_MO}#2155:1a2b3c4:a{idx + 1}",
            )

        # Separate head on same PR starts fresh at :a1
        self.assertEqual(ids.next_attempt_id(events, "gate", REPO_MO, 2155, head="9f8e7d6" + "0" * 33), f"gate:{REPO_MO}#2155:9f8e7d6:a1")

    def test_launch_plan_attempt_ids_for_gate_fix_build_and_request_id_reuse_scenario(self) -> None:
        head = "1a2b3c4" + "0" * 33
        # Gate, fix, and build all produce :a<n> IDs
        g1 = launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 70, "head": head})
        f1 = launch.plan([], {"kind": "fix", "repo": REPO_MO, "pr": 70, "head": head})
        b1 = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 70})
        self.assertEqual(g1.requests[0].attempt, f"gate:{REPO_MO}#70:1a2b3c4:a1")
        self.assertEqual(f1.requests[0].attempt, f"fix:{REPO_MO}#70:1a2b3c4:a1")
        self.assertEqual(b1.requests[0].attempt, f"ticket:{REPO_MO}#70:a1")

        # Pending activity_scheduled (not yet started) reuses :a1 on resend
        sched = [{"event": "activity_scheduled", "ts": 10.0, "attempt": g1.requests[0].attempt, "repo": REPO_MO, "pr": 70, "head": head, "kind": "gate"}]
        self.assertEqual(launch.plan(sched, {"kind": "gate", "repo": REPO_MO, "pr": 70, "head": head}).requests[0].attempt, g1.requests[0].attempt)

        # Retry after lost/timed_out/load_timeout increments attempt and caps at MAX_ATTEMPTS
        stream = [
            {"event": "activity_started", "ts": 10.0, "attempt": f"fix:{REPO_MO}#71:1a2b3c4:a1", "repo": REPO_MO, "pr": 71, "head": head, "kind": "fix"},
            {"event": "activity_ended", "ts": 20.0, "attempt": f"fix:{REPO_MO}#71:1a2b3c4:a1", "data": {"outcome": "lost"}},
        ]
        r2 = launch.plan(stream, {"kind": "fix", "repo": REPO_MO, "pr": 71, "head": head})
        self.assertEqual(r2.requests[0].attempt, f"fix:{REPO_MO}#71:1a2b3c4:a2")
        stream.extend([
            {"event": "activity_started", "ts": 30.0, "attempt": f"fix:{REPO_MO}#71:1a2b3c4:a2", "repo": REPO_MO, "pr": 71, "head": head, "kind": "fix"},
            {"event": "activity_ended", "ts": 40.0, "attempt": f"fix:{REPO_MO}#71:1a2b3c4:a2", "data": {"outcome": "load_timeout"}},
        ])
        r3 = launch.plan(stream, {"kind": "fix", "repo": REPO_MO, "pr": 71, "head": head})
        self.assertEqual(r3.requests[0].attempt, f"fix:{REPO_MO}#71:1a2b3c4:a3")
        stream.extend([
            {"event": "activity_started", "ts": 50.0, "attempt": f"fix:{REPO_MO}#71:1a2b3c4:a3", "repo": REPO_MO, "pr": 71, "head": head, "kind": "fix"},
            {"event": "activity_ended", "ts": 60.0, "attempt": f"fix:{REPO_MO}#71:1a2b3c4:a3", "data": {"outcome": "timed_out"}},
        ])
        r4 = launch.plan(stream, {"kind": "fix", "repo": REPO_MO, "pr": 71, "head": head})
        self.assertEqual(r4.requests, ())
        self.assertEqual(r4.skipped[0]["reason"], "max_attempts")

        # Replay request-id-reuse scenario from repo (hermetic, zero HOME reads)
        sc_path = ROOT / "coordinator" / "replay" / "scenarios" / "request-id-reuse" / "journal.jsonl"
        sc_rows = [json.loads(ln) for ln in sc_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        want_sc = {"kind": "gate", "repo": REPO_MO, "pr": 2155, "head": head}
        before_timeout = [r for r in sc_rows if float(r["ts"]) < 1765236145.0]
        self.assertEqual(launch.plan(before_timeout, want_sc).skipped[0]["reason"], "already_active")
        after_timeout = [r for r in sc_rows if float(r["ts"]) <= 1765236145.0]
        retry_plan = launch.plan(after_timeout, want_sc)
        self.assertEqual(len(retry_plan.requests), 1)
        self.assertEqual(retry_plan.requests[0].attempt, f"gate:{REPO_MO}#2155:1a2b3c4:a2")


if __name__ == "__main__":
    unittest.main()
