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

from coordinator.v2 import launch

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


def replay_day(path: Path, day: str = "2026-12-05") -> dict:
    prior_warmup, day_rows = _load_dec_through_day(path, day)
    by_item: dict[int, list[tuple[int, dict]]] = collections.defaultdict(list)
    ts_by_item: dict[int, tuple[int, dict]] = {}
    for i, r in enumerate(day_rows):
        if r.get("item") is not None:
            by_item[r["item"]].append((i, r))
        if r.get("event") == "ticket_started":
            cq = str((r.get("data") or {}).get("coordq") or "")
            if "queued #" in cq:
                try:
                    ts_by_item[int(cq.split("queued #")[1].split()[0])] = (i, r)
                except ValueError:
                    pass

    total = planned = model_agree = provider_agree = ws_agree = ws_with_load_agree = exact_agree = 0
    max_unknown = len(launch.plan(prior_warmup + day_rows, None).unknown)
    differences: list[dict] = []

    for i, r in enumerate(day_rows):
        if r.get("event") != "launched":
            continue
        d = r.get("data") or {}
        tool = d.get("tool") or "t3_thread_launch"
        item_id = r.get("item")
        evs = [(j, e) for j, e in by_item.get(item_id, []) if j < i]
        atts = [(j, e) for j, e in evs if e["event"] == "attempt_started"]
        if not atts:
            continue
        att_idx, att = atts[-1]
        att_d = att.get("data") or {}
        req_id = att.get("attempt")
        actual_model, actual_prov = r.get("model"), att_d.get("provider")
        actual_ws = "amp" if str(r.get("thread") or "").startswith(("runner:", "T-")) else "local"

        # Non-circular want: strictly from pre-launch sources BEFORE att_idx.
        # Reviewer / gate models are NEVER copied from gate_queued or prereview_queued.
        enq = next((e for j, e in evs if j < att_idx and e["event"] == "enqueued"), None)
        gq = next((e for j, e in evs if j < att_idx and e["event"] == "gate_queued"), None)
        ts_ev = ts_by_item[item_id][1] if item_id in ts_by_item and ts_by_item[item_id][0] < att_idx else None

        want: dict = {"attempt": req_id, "tool": tool, "item": item_id, "title": d.get("title") or req_id}
        if tool == "t3_thread_send":
            want.update(kind="send", threadId=r.get("thread"))
        elif gq is not None:
            want.update(kind="gate", taskType="review", repo=gq.get("repo"), pr=gq.get("pr"), head=gq.get("head"))
        elif req_id and req_id.startswith("prereview:"):
            want.update(kind="prereview", taskType="review")
        elif ts_ev is not None:
            tsd = ts_ev.get("data") or {}
            want.update(kind="build", taskType=tsd.get("taskType") or "standard",
                        repo=ts_ev.get("repo"), ticket=ts_ev.get("ticket"), builder=tsd.get("builder"))
        elif enq is not None:
            ed = enq.get("data") or {}
            kind = enq.get("kind") or "build"
            if kind == "other":
                kind = "check" if str(req_id or "").startswith("check:") else ("fix" if ed.get("taskType") == "fix" else "build")
            want.update(kind=kind, taskType=ed.get("taskType") or ("review" if kind == "gate" else "standard"),
                        repo=enq.get("repo"), pr=enq.get("pr"), ticket=enq.get("ticket"), head=enq.get("head"))
            if kind != "gate" and isinstance(ed.get("modelSelection"), dict):
                want["modelSelection"] = ed["modelSelection"]
        else:
            want.update(kind=att.get("kind") or "fix", repo=att.get("repo"), pr=att.get("pr"), head=att.get("head"))

        prior = prior_warmup + day_rows[:att_idx]
        res = launch.plan(prior, want)
        max_unknown = max(max_unknown, len(res.unknown))
        total += 1

        if not res.requests:
            reason = res.skipped[0]["reason"] if res.skipped else "unknown"
            cls = ("old_bug_duplicate_launch" if reason == "already_launched"
                   else "old_bug_retry_loop_after_drop" if reason == "max_attempts"
                   else "unexpected_skip")
            differences.append({
                "item": item_id, "attempt": req_id, "kind": "skipped", "reason": reason,
                "class": cls, "old": (actual_prov, actual_model, actual_ws),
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

        # For workspace-only diffs where old harness overflowed on transient host load,
        # check whether supplying the recorded pre-launch placement load reproduces amp.
        load_reproduced = False
        if m_ok and p_ok and not w_ok and actual_ws == "amp":
            prev_pl = [x for x in day_rows[max(0, i - 15):i] if x.get("event") == "placement"]
            pl_reason = str(((prev_pl[-1].get("data") or {}).get("reason")) or "") if prev_pl else ""
            if pl_reason.startswith("load "):
                load_val = float(pl_reason.split()[1])
                res_load = launch.plan({"events": prior, "load": load_val, "cpus": 14}, want)
                if res_load.requests and res_load.requests[0].workspace == "amp":
                    load_reproduced = True
                    ws_with_load_agree += 1

        cls = ("external_host_load_overflow" if load_reproduced
               else "old_route_astra_flip" if (w_ok and pm == "gpt-6.2-astra" and actual_model == "claude-opus-5-5")
               else "mismatch")
        differences.append({
            "item": item_id, "attempt": req_id, "kind": "diff", "class": cls,
            "v2": (pp, pm, pw, req.workspace_reason), "old": (actual_prov, actual_model, actual_ws),
            "load_reproduced": load_reproduced,
        })

    return {
        "day": day, "total": total, "planned": planned, "unknown_shapes": max_unknown,
        "model_agree": model_agree, "provider_agree": provider_agree,
        "ws_agree": ws_agree, "ws_with_load_agree": ws_with_load_agree,
        "exact_agree": exact_agree, "differences": differences,
    }


class V2LaunchConstraintsTests(unittest.TestCase):
    def test_pure_stdlib_no_io_and_size_constraints(self) -> None:
        source = LAUNCH_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 400, f"launch.py has {len(lines)} lines (target <= 400)")
        tree = ast.parse(source)
        allowed = {"__future__", "collections", "collections.abc", "math", "re", "typing"}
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
        # API providers probe-failed -> picks subscription codex:gpt-6.2-astra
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
        self.assertEqual(res.attempts[0]["attempt"], f"gate:{REPO_MO}#10:{HEAD_A}")

        # After provider_unblocked, openai-api becomes eligible again
        unblocked = blocked_api + [{"event": "provider_unblocked", "ts": 200.0, "data": {"provider": "openai-api:gpt-6.2-astra"}}]
        res_unb = launch.plan(unblocked, {"kind": "gate", "repo": REPO_MO, "pr": 10, "head": HEAD_A})
        self.assertEqual(res_unb.requests[0].model_selection, {"instanceId": "openai-api", "model": "openai/gpt-6.2-astra"})

        # Reviewer vendor independence on fix-authored head (not just build!)
        fix_authored = blocked_api + [
            {"event": "launched", "ts": 110.0, "repo": REPO_MO, "pr": 11, "head": HEAD_A, "kind": "fix",
             "model": "gpt-6.2-sol", "thread": "T-fixer"},
        ]
        res_ind = launch.plan(fix_authored, {"kind": "gate", "repo": REPO_MO, "pr": 11, "head": HEAD_A})
        self.assertEqual(res_ind.requests[0].model_selection, {"instanceId": "claudeAgent", "model": "claude-opus-5-5"})
        # Explicit same-vendor reviewer is rejected
        res_same = launch.plan(fix_authored, {"kind": "gate", "repo": REPO_MO, "pr": 11, "head": HEAD_A,
                                              "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-astra"}})
        self.assertEqual(res_same.requests, ())
        self.assertEqual(res_same.skipped[0]["reason"], "same_vendor_reviewer")

        # Timed provider_exhausted blocks before reset_at and unblocks at reset_at
        exhausted = [{"event": "provider_exhausted", "ts": 100.0, "data": {"provider": "antigravity:gemini-4-neon", "reset_at": 500.0}}]
        res_ex = launch.plan({"events": exhausted, "now": 300.0}, {"kind": "build", "repo": REPO_MO, "ticket": 5})
        self.assertEqual(res_ex.requests[0].model_selection, {"instanceId": "cursor", "model": "default"})
        res_ok = launch.plan({"events": exhausted, "now": 500.0}, {"kind": "build", "repo": REPO_MO, "ticket": 5})
        self.assertEqual(res_ok.requests[0].model_selection, {"instanceId": "antigravity", "model": "gemini-4-neon"})

        # Retired morph / router selection falls back cleanly; openai-api forbidden on build; panel needs explicit model
        res_morph = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 6,
                                     "modelSelection": {"instanceId": "morph", "model": "morph/fast"}})
        self.assertEqual(res_morph.requests[0].model_selection["model"], "gemini-4-neon")
        res_oapi = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 7,
                                    "modelSelection": {"instanceId": "openai-api", "model": "openai/gpt-6.2-astra"}})
        self.assertEqual(res_oapi.skipped[0]["reason"], "openai_api_build_forbidden")
        res_panel = launch.plan([], {"kind": "panel", "repo": REPO_MO})
        self.assertEqual(res_panel.skipped[0]["reason"], "panel_requires_model")

    def test_workspace_placement_coercion_and_gate_trust(self) -> None:
        # iOS -> amp (M1); m1_available=False -> refused
        res_ios = launch.plan([], {"kind": "gate", "repo": REPO_IOS, "pr": 167, "head": HEAD_A,
                                   "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-astra"}})
        self.assertEqual((res_ios.requests[0].workspace, res_ios.requests[0].workspace_reason), ("amp", "iOS requires the M1 runner"))
        res_no_m1 = launch.plan({"events": [], "m1_available": False}, {"kind": "gate", "repo": REPO_IOS, "pr": 167, "head": HEAD_A})
        self.assertEqual(res_no_m1.skipped[0]["reason"], "ios_runner_unavailable")

        # Pinned local repo stays local even under high host load
        res_local = launch.plan({"events": [], "load": 25.0, "cpus": 14}, {"kind": "build", "repo": REPO_MO, "ticket": 8})
        self.assertEqual((res_local.requests[0].workspace, res_local.requests[0].workspace_reason), ("local", "local repository"))

        # Non-pinned repo overflows to amp on high load, falls back to local on orb quota cooldown
        res_amp = launch.plan({"events": [], "load": 13.2, "cpus": 14}, {"kind": "fix", "repo": REPO_AT, "pr": 761, "head": HEAD_A})
        self.assertEqual((res_amp.requests[0].workspace, res_amp.requests[0].workspace_reason), ("amp", "load 13.2"))
        orb_cool = [{"event": "provider_exhausted", "ts": 100.0, "data": {"provider": "amp", "reset_at": 900.0}}]
        res_cool = launch.plan({"events": orb_cool, "now": 200.0, "load": 13.2, "cpus": 14},
                               {"kind": "fix", "repo": REPO_AT, "pr": 761, "head": HEAD_A})
        self.assertEqual((res_cool.requests[0].workspace, res_cool.requests[0].workspace_reason), ("local", "learned provider pressure"))

        # Coercion: string workspaceStrategy and prompt -> brief; worktree default baseRef
        res_coerce = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 9, "workspaceStrategy": "worktree", "prompt": "build it"})
        self.assertEqual(res_coerce.requests[0].brief, "build it")
        self.assertEqual(res_coerce.requests[0].workspace_strategy, {"type": "worktree", "baseRef": "origin/main", "startFromOrigin": True})
        res_root = launch.plan([], {"kind": "build", "repo": REPO_MO, "ticket": 10, "workspaceStrategy": "root"})
        self.assertEqual(res_root.requests[0].workspace_strategy, {"type": "root"})

        # Gate trust: base-pinned SHA, refuses workspace on PR head, existing_worktree, or threadId
        res_base = launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "base_sha": BASE_SHA})
        self.assertEqual(res_base.requests[0].workspace_strategy["baseRef"], BASE_SHA)
        res_on_head = launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "base_sha": HEAD_A})
        self.assertEqual(res_on_head.skipped[0]["reason"], "gate_workspace_on_head")
        res_exist = launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A,
                                     "workspaceStrategy": {"type": "existing_worktree", "worktreePath": "/tmp/x"}})
        self.assertEqual(res_exist.skipped[0]["reason"], "gate_requires_worktree")
        res_thr = launch.plan([], {"kind": "gate", "repo": REPO_MO, "pr": 20, "head": HEAD_A, "threadId": "T-old"})
        self.assertEqual(res_thr.skipped[0]["reason"], "gate_requires_new_thread")

    def test_failure_path_mid_wait_state_changes(self) -> None:
        want = {"kind": "gate", "repo": REPO_MO, "pr": 30, "head": HEAD_A}
        att_id = f"gate:{REPO_MO}#30:{HEAD_A}"
        # Before start: planned
        p0 = launch.plan([], want)
        self.assertEqual(len(p0.requests), 1)
        # Mid-wait: attempt_started arrived -> already_active
        s1 = [p0.attempts[0]]
        p1 = launch.plan(s1, want)
        self.assertEqual((p1.requests, p1.skipped[0]["reason"]), ((), "already_active"))
        # Mid-wait: launched arrived -> still already_active
        s2 = s1 + [{"event": "launched", "attempt": att_id, "thread": "T-1", "repo": REPO_MO, "pr": 30, "head": HEAD_A, "kind": "gate"}]
        p2 = launch.plan(s2, want)
        self.assertEqual(p2.skipped[0]["reason"], "already_active")
        # Mid-wait: job_ended arrived without attempt_ended -> reconciles attempt_ended, receipt blocks non-retry, allows retry=True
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
            {"event": "launch_mystery_event", "data": {}},
            {"event": "attempt_started", "attempt": None, "data": {}},
            {"event": "attempt_ended", "attempt": None, "data": {}},
            {"event": "provider_blocked", "data": {}},
            {"event": "route_observed", "data": {"provider": "codex", "success": "yes"}},
            {"event": "placement", "data": {"where": "mars"}},
            {"event": "slots", "data": {"live": True, "cap": 10}},
        ]
        res = launch.plan(bad_events, None)
        self.assertEqual(len(res.unknown), 11)
        self.assertEqual(
            [u["reason"] for u in res.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_launch_event",
             "bad_attempt_started", "bad_attempt_ended", "bad_provider_event", "bad_route_observed",
             "bad_placement_payload", "bad_slots_payload"],
        )
        # Bad state and bad want fail safe without raising
        bad_state = launch.plan(12345, {"kind": "build", "repo": REPO_MO, "ticket": 1})
        self.assertEqual(bad_state.unknown[0]["reason"], "bad_state")
        bad_ev_field = launch.plan({"events": "not-iterable-events"}, None)
        self.assertEqual(bad_ev_field.unknown[0]["reason"], "bad_events")
        self.assertEqual(launch.plan([], 999).skipped[0]["reason"], "bad_want")
        self.assertEqual(launch.plan([], {"tool": "rm_rf", "repo": REPO_MO}).skipped[0]["reason"], "undispatchable_tool")
        self.assertEqual(launch.plan([], {"kind": "send"}).skipped[0]["reason"], "missing_thread_id")
        self.assertEqual(launch.plan([], {"kind": "build", "taskType": "bogus"}).skipped[0]["reason"], "invalid_task_type")
        self.assertEqual(launch.plan([], {"kind": "build", "runtimeMode": "unsafe"}).skipped[0]["reason"], "bad_runtime_mode")
        self.assertEqual(launch.plan([], {"kind": "build", "workspaceStrategy": 42}).skipped[0]["reason"], "bad_workspace_strategy")

    def test_failure_path_partial_failure(self) -> None:
        # Mixed stream: malformed event + exhausted neon + 3x failed attempt + valid build + invalid want
        stream = [
            {"event": "launch_unknown_shape", "data": {}},
            {"event": "provider_exhausted", "ts": 100.0, "data": {"provider": "antigravity:gemini-4-neon", "reset_at": 900.0}},
            {"event": "launch_failed", "attempt": f"gate:{REPO_MO}#50:{HEAD_A}", "data": {"tries": 3}},
        ]
        wants = [
            {"kind": "gate", "repo": REPO_MO, "pr": 50, "head": HEAD_A},       # max_attempts
            {"kind": "build", "repo": REPO_MO, "ticket": 51, "afterRefusal": True,
             "modelSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"}},  # falls back to cursor
            "corrupt-want",                                                    # bad_want
        ]
        res = launch.plan({"events": stream, "now": 200.0}, wants)
        self.assertEqual(len(res.unknown), 1)
        self.assertEqual(len(res.requests), 1)
        self.assertEqual(res.requests[0].attempt, f"ticket:{REPO_MO}#51:a1")
        self.assertEqual(res.requests[0].model_selection, {"instanceId": "cursor", "model": "default"})
        self.assertEqual({s["reason"] for s in res.skipped}, {"max_attempts", "bad_want"})

    def test_failure_path_multi_value_batch_caps_priority_and_overflow(self) -> None:
        wants = [
            {"kind": "build", "repo": REPO_AT, "ticket": 1, "priority": 1},
            {"kind": "gate", "repo": REPO_AT, "pr": 2, "head": HEAD_A, "priority": 10},
            {"kind": "gate", "repo": REPO_AT, "pr": 2, "head": HEAD_A, "priority": 5},  # duplicate_in_batch
            {"kind": "gate", "repo": REPO_AT, "pr": 3, "head": HEAD_B, "priority": 9},  # review_at_cap (review_max=1)
            {"kind": "build", "repo": REPO_AT, "ticket": 4, "priority": 8},             # local slot 2 -> overflows to amp!
            {"kind": "build", "repo": REPO_AT, "ticket": 5, "priority": 0},             # at_cap (cap=3)
        ]
        res = launch.plan({"events": [], "cap": 3, "review_max": 1, "local_slots": 2, "load": 4.0, "cpus": 14}, wants)
        # Priority order: gate#2 (10, local 0/2) -> build#4 (8, local 1/2) -> build#1 (1, amp 2/2 overflow!)
        self.assertEqual([r.attempt for r in res.requests], [
            f"gate:{REPO_AT}#2:{HEAD_A}", f"ticket:{REPO_AT}#4:a1", f"ticket:{REPO_AT}#1:a1",
        ])
        self.assertEqual([r.workspace for r in res.requests], ["local", "local", "amp"])
        self.assertEqual({s["reason"] for s in res.skipped}, {"duplicate_in_batch", "review_at_cap", "at_cap"})
        self.assertEqual(len(res.attempts), 3)


class V2LaunchReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_reproduces_old_harness_launches(self) -> None:
        journal_path = resolve_journal_path()
        self.assertTrue(journal_path.is_file(), f"journal missing: {journal_path}")
        summary = replay_day(journal_path, "2026-12-05")
        self.assertGreater(summary["total"], 100, "zero/tiny-witness replay is invalid")
        self.assertEqual(summary["unknown_shapes"], 0)
        # Non-skipped launches match model >= 97% and workspace >= 98% (100% with host load)
        self.assertGreaterEqual(summary["model_agree"] / summary["planned"], 0.97, f"diffs: {summary['differences']}")
        self.assertGreaterEqual(summary["ws_agree"] / summary["planned"], 0.98, f"diffs: {summary['differences']}")
        self.assertEqual(summary["ws_with_load_agree"], summary["planned"], f"diffs: {summary['differences']}")
        # Overall across all 176 launches (including 5 old-harness duplicate/loop skips) >= 94% model, >= 95% ws
        self.assertGreaterEqual(summary["model_agree"] / summary["total"], 0.94, f"diffs: {summary['differences']}")
        self.assertGreaterEqual(summary["ws_agree"] / summary["total"], 0.95, f"diffs: {summary['differences']}")
        allowed_classes = {
            "old_bug_duplicate_launch", "old_bug_retry_loop_after_drop",
            "old_route_astra_flip", "external_host_load_overflow",
        }
        for diff in summary["differences"]:
            self.assertIn(diff["class"], allowed_classes, f"unclassified difference: {diff}")


if __name__ == "__main__":
    unittest.main()
