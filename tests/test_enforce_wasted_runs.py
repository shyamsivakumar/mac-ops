"""Regression proof for MO-2127 / #2188: deterministic wasted-run cap in v2 start + launch."""
from __future__ import annotations

import json, pathlib, sys, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.v2 import launch, start, tick  # noqa: E402

REPO_MO, REPO_TNR, HEAD_A = "shyamsivakumar/mac-ops", "shyamsivakumar/tunerise", "a" * 40
THR_EARLY = "thread:delegated-task:bbddbd43-fa34-4f51-ac87-10ef30cc5d2e"
_SCOPE_IN = "In:\n- src/app.py"
_BODY = "".join(
    f"## {s}\n{_SCOPE_IN if s == 'Scope and non-goals' else 'Ok.'}\n"
    for s in start.DEFAULT_TEMPLATE
)


def _early(ts: float, ordinal: int) -> dict:
    return {"v": 1, "ts": ts, "event": "run_early_end", "actor": "supervisor", "repo": REPO_TNR, "thread": THR_EARLY,
            "data": {"run": f"run:thread:{THR_EARLY}:ordinal:{ordinal}", "signature": "background_command_then_wait"}}


def _cand(ticket: int, *, fresh: bool = False) -> dict:
    return {"repo": REPO_MO, "ticket": ticket, "title": f"MO-{ticket} test", "state": "OPEN",
            "labels": ["stage:todo", "type:standard", "priority:1"], "body": _BODY, **({"fresh": True} if fresh else {})}


class EnforceWastedRunsTests(unittest.TestCase):
    def test_start_and_tick_park_on_three_wasted_runs(self) -> None:
        opened = {"v": 1, "ts": 100.0, "event": "ticket_opened", "actor": "ticket", "repo": REPO_MO, "ticket": 999,
                  "data": {"key": "MO-999", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _BODY}}
        # Non-wasted events (superseded build, fix dead_run_reported) must NOT count toward attempts_cap.
        ignored = [
            {"v": 1, "ts": 150.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": 10, "data": {"status": "superseded"}},
            {"v": 1, "ts": 160.0, "event": "dead_run_reported", "actor": "lane", "repo": REPO_MO, "ticket": 999, "kind": "fix", "thread": "T-fix", "data": {}},
        ]
        # 3 wasted runs across failed, cut, and non-superseded run_reaped (+ deduplicated attempt_ended).
        wasted = [
            {"v": 1, "ts": 200.0, "event": "ticket_started", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": 1, "data": {"taskType": "standard"}},
            {"v": 1, "ts": 250.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": 1, "data": {"status": "FAILED"}},
            {"v": 1, "ts": 300.0, "event": "ticket_started", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": 2, "data": {"taskType": "standard"}},
            {"v": 1, "ts": 350.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": 2, "data": {"outcome": "Cut"}},
            {"v": 1, "ts": 400.0, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_MO}#999:a3", "kind": "build", "repo": REPO_MO, "ticket": 999, "thread": "T-3", "data": {}},
            {"v": 1, "ts": 450.0, "event": "run_reaped", "actor": "reap", "repo": "ShyamSivakumar/Mac-Ops", "ticket": 999, "attempt": f"ticket:{REPO_MO}#999:a3",
             "data": {"run_id": f"ticket:{REPO_MO}#999:a3", "category": "no_progress", "reason": "model_silence"}},
        ]
        self.assertEqual(len(start.ready({"events": [opened, *ignored, *wasted[:4]], "pass_no": 1}).start), 1)
        stream = [opened, *ignored, *wasted]
        r1 = start.ready({"events": stream, "pass_no": 1})
        self.assertEqual((r1.start, r1.refused[0].category, r1.refused[0].log, r1.refused[0].park), ((), "attempts_cap", True, False))
        stream.extend(r1.events)
        r2 = start.ready({"events": stream, "pass_no": 2})
        self.assertEqual((r2.refused[0].category, r2.refused[0].consecutive, r2.refused[0].park), ("attempts_cap", 2, False))
        stream.extend(r2.events)
        r3 = start.ready({"events": stream, "pass_no": 3})
        self.assertEqual((r3.refused[0].category, r3.refused[0].consecutive, r3.refused[0].park), ("attempts_cap", 3, True))
        self.assertEqual((r3.parked[0].label, "stage:parked" in r3.parked[0].comment), ("stage:parked", True))

        cfg = {"repos": {REPO_MO: {"key": "MO", "projectId": "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33"}}}
        with tempfile.TemporaryDirectory() as tmp:
            jpath, dec = pathlib.Path(tmp) / "events-2026-12.jsonl", pathlib.Path(tmp) / "decisions.json"
            jpath.write_text("\n".join(json.dumps(r) for r in [opened, *ignored, *wasted]) + "\n", encoding="utf-8")
            res_first = tick.run_tick(jpath, dry_run=True, now=10_000.0, decisions_path=dec, config=cfg, loadavg=(1.0, 1.0))
            self.assertEqual([a for a in res_first.actions if a.kind == "t3_launch"], [])
            self.assertTrue(any(a.kind == "journal_event" and (a.payload.get("event") or {}).get("data", {}).get("category") == "attempts_cap" for a in res_first.actions))
            res_park = tick.run_tick(jpath, dry_run=True, now=10_000.0, decisions_path=dec, config=cfg, loadavg=(1.0, 1.0), extra_state={"park_after": 1})
            self.assertEqual([a for a in res_park.actions if a.kind == "t3_launch"], [])
            self.assertTrue(any(a.kind == "gh_label" and a.payload.get("label") == "stage:parked" for a in res_park.actions))
            self.assertTrue(any(a.kind == "gh_comment" and "stage:parked" in str(a.payload.get("body", "")) for a in res_park.actions))

    def test_partial_merged_stacked_prs_and_superseded_reaps_not_capped(self) -> None:
        delivered = [ev for i in (1, 2, 3) for ev in (
            {"v": 1, "ts": i * 100.0, "event": "ticket_started", "actor": "ticket", "repo": REPO_MO, "ticket": 500, "attempt": i, "data": {"taskType": "standard"}},
            {"v": 1, "ts": i * 100.0 + 40.0, "event": "partial_merged", "actor": "merge_watch", "repo": REPO_MO, "ticket": 500, "pr": 600 + i, "data": {}},
            {"v": 1, "ts": i * 100.0 + 50.0, "event": "run_reaped", "actor": "reap", "repo": REPO_MO, "ticket": 500, "attempt": f"ticket:{REPO_MO}#500:a{i}",
             "data": {"run_id": f"ticket:{REPO_MO}#500:a{i}", "category": "superseded", "reason": "pr_merged"}},
        )]
        res = start.ready({"events": delivered, "candidates": [_cand(500)], "enforce_attempt_cap": True})
        self.assertEqual(([c.ticket for c in res.start], res.refused), ([500], ()))
        # Even without partial_merged PRs, superseded/exempt reaps must not enter wasted_runs.
        reap_only = [
            {"v": 1, "ts": 100.0, "event": "run_reaped", "actor": "reap", "repo": REPO_MO, "ticket": 501, "attempt": f"ticket:{REPO_MO}#501:a1", "data": {"category": "superseded", "reason": "pr_merged"}},
            {"v": 1, "ts": 200.0, "event": "run_reaped", "actor": "reap", "repo": REPO_MO, "ticket": 501, "attempt": f"ticket:{REPO_MO}#501:a2", "data": {"category": "stale", "reason": "head_moved"}},
            {"v": 1, "ts": 300.0, "event": "run_reaped", "actor": "reap", "repo": REPO_MO, "ticket": 501, "attempt": f"ticket:{REPO_MO}#501:a3", "data": {"category": "stale", "reason": "newer_attempt"}},
        ]
        res_reap = start.ready({"events": reap_only, "candidates": [_cand(501)]})
        self.assertEqual(([c.ticket for c in res_reap.start], res_reap.refused), ([501], ()))

    def test_ticket_unparked_and_fresh_override_attempts_cap(self) -> None:
        stream = [{"v": 1, "ts": 100.0, "event": "ticket_opened", "actor": "ticket", "repo": REPO_MO, "ticket": 999,
                   "data": {"key": "MO-999", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _BODY}},
                  {"v": 1, "ts": 200.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": 1, "data": {"status": "failed"}},
                  {"v": 1, "ts": 300.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": 2, "data": {"outcome": "cut"}},
                  {"v": 1, "ts": 400.0, "event": "dead_run_reported", "actor": "lane", "repo": REPO_MO, "ticket": 999, "thread": "T-dead", "data": {}}]
        self.assertEqual(start.ready({"events": stream}).refused[0].category, "attempts_cap")
        self.assertEqual([c.ticket for c in start.ready({"events": stream, "candidates": [_cand(999, fresh=True)]}).start], [999])
        unparked = stream + [{"v": 1, "ts": 500.0, "event": "ticket_unparked", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "data": {}}]
        self.assertEqual([c.ticket for c in start.ready({"events": unparked}).start], [999])
        cfg = {"repos": {REPO_MO: {"key": "MO", "projectId": "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33"}}}
        with tempfile.TemporaryDirectory() as tmp:
            jpath, dec = pathlib.Path(tmp) / "events-2026-12.jsonl", pathlib.Path(tmp) / "decisions.json"
            jpath.write_text("\n".join(json.dumps(r) for r in unparked) + "\n", encoding="utf-8")
            launches = [a for a in tick.run_tick(jpath, dry_run=True, now=10_000.0, decisions_path=dec, config=cfg, loadavg=(1.0, 1.0)).actions if a.kind == "t3_launch"]
            self.assertEqual([a.target for a in launches], [f"ticket:{REPO_MO}#999:a1"])

    def test_early_end_loop_refuses_resend_allows_fresh_launch(self) -> None:
        e1, e2, e3 = _early(1796521998.266, 2), _early(1796522452.339, 4), _early(1796523384.893, 8)
        send = {"tool": "t3_thread_send", "kind": "send", "threadId": THR_EARLY, "message": "continue"}
        self.assertEqual(len(launch.plan([e1, e1], send).requests), 1)
        res2 = launch.plan([e1, e2], {**send, "retry": True})
        self.assertEqual((res2.requests, res2.skipped[0]["reason"], res2.unknown), ((), "early_end_loop", ()))
        res3 = launch.plan([e1, e2, e3], [send, {"kind": "build", "repo": REPO_MO, "ticket": 2188, "attempt_num": 1}])
        self.assertEqual(([r.attempt for r in res3.requests], [s["reason"] for s in res3.skipped]), ([f"ticket:{REPO_MO}#2188:a1"], ["early_end_loop"]))

    def test_run_reaped_clears_ghost_open_attempts_slot(self) -> None:
        started = {"v": 1, "ts": 100.0, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_MO}#41:a1", "kind": "build", "repo": REPO_MO, "ticket": 41, "thread": "T-reaped", "data": {"provider": "antigravity"}}
        self.assertEqual(launch.plan({"events": [started], "cap": 1}, {"kind": "build", "repo": REPO_MO, "ticket": 41, "attempt_num": 2}).skipped[0]["reason"], "at_cap")
        ended = {"v": 1, "ts": 700.0, "event": "job_ended", "actor": "supervisor", "attempt": f"ticket:{REPO_MO}#41:a1", "thread": "T-reaped", "data": {"status": "failed"}}
        reaped = {"v": 1, "ts": 800.0, "event": "run_reaped", "actor": "reap", "attempt": f"ticket:{REPO_MO}#41:a1", "kind": "build", "repo": REPO_MO, "ticket": 41, "thread": "T-reaped", "data": {"run_id": f"ticket:{REPO_MO}#41:a1", "category": "no_progress", "reason": "model_silence"}}
        res = launch.plan({"events": [started, ended, reaped], "cap": 1}, {"kind": "build", "repo": REPO_MO, "ticket": 41, "attempt_num": 2})
        self.assertEqual(([r.attempt for r in res.requests], res.skipped, [e for e in res.attempts if e["event"] == "attempt_ended"]), ([f"ticket:{REPO_MO}#41:a2"], (), []))


if __name__ == "__main__":
    unittest.main()
