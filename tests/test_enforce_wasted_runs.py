"""Regression proof for MO-2127 / #2188: deterministic wasted-run refusals in v2 launch."""
from __future__ import annotations

import json, pathlib, sys, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.v2 import launch, tick  # noqa: E402

REPO_MO, REPO_TNR, HEAD_A = "shyamsivakumar/mac-ops", "shyamsivakumar/tunerise", "a" * 40
THR_EARLY = "thread:delegated-task:bbddbd43-fa34-4f51-ac87-10ef30cc5d2e"
THR_DEAD = "mcp:launch:6e28004a03eb6ab36dacda42cf11323cae5a62f42a068024918fe35f069a73ad"
_BODY = "".join(f"## {s}\nOk.\n" for s in ("Goal and why", "Context", "Scope and non-goals", "Design fit", "Blocked by", "Acceptance and proof", "Empirical proof", "CI", "Must not cause", "Data/secrets and stop conditions", "Failure behavior", "Rollback", "Gate", "Finish"))


def _early(ts: float, ordinal: int) -> dict:
    return {"v": 1, "ts": ts, "event": "run_early_end", "actor": "supervisor", "repo": REPO_TNR, "thread": THR_EARLY,
            "data": {"run": f"run:thread:{THR_EARLY}:ordinal:{ordinal}", "signature": "background_command_then_wait"}}


class EnforceWastedRunsTests(unittest.TestCase):
    def test_early_end_loop_refuses_resend_from_2026_12_06_evidence(self) -> None:
        e1, e2, e3 = _early(1796521998.266, 2), _early(1796522452.339, 4), _early(1796523384.893, 8)
        send = {"tool": "t3_thread_send", "kind": "send", "threadId": THR_EARLY, "message": "continue"}
        self.assertEqual(len(launch.plan([e1, e1], send).requests), 1)
        res2 = launch.plan([e1, e2], {**send, "retry": True})
        self.assertEqual((res2.requests, res2.skipped[0]["reason"], res2.unknown), ((), "early_end_loop", ()))
        res3 = launch.plan([e1, e2, e3], [send, {"kind": "build", "repo": REPO_MO, "ticket": 2188, "attempt_num": 1}])
        self.assertEqual(([r.attempt for r in res3.requests], [s["reason"] for s in res3.skipped]), ([f"ticket:{REPO_MO}#2188:a1"], ["early_end_loop"]))

    def test_dead_thread_and_run_reaped_refuse_resend_and_free_slot(self) -> None:
        dead_ev = {"v": 1, "ts": 1796569244.119, "event": "dead_run_reported", "actor": "lane", "repo": REPO_MO, "thread": THR_DEAD, "data": {"reason": "open PR head cannot be compared"}}
        res_dead = launch.plan([dead_ev], {"tool": "t3_thread_send", "threadId": THR_DEAD, "message": "ping"})
        self.assertEqual((res_dead.requests, res_dead.skipped[0]["reason"], res_dead.unknown), ((), "dead_thread", ()))
        stream = [
            {"v": 1, "ts": 100.0, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_MO}#41:a1", "kind": "build", "repo": REPO_MO, "ticket": 41, "thread": "T-reaped", "data": {"provider": "antigravity"}},
            {"v": 1, "ts": 800.0, "event": "run_reaped", "actor": "reap", "attempt": f"ticket:{REPO_MO}#41:a1", "kind": "build", "repo": REPO_MO, "ticket": 41, "thread": "T-reaped", "data": {"run_id": f"ticket:{REPO_MO}#41:a1", "category": "no_progress", "reason": "model_silence"}},
        ]
        res = launch.plan({"events": stream, "cap": 1}, [{"tool": "t3_thread_send", "threadId": "T-reaped", "message": "nudge"}, {"kind": "build", "repo": REPO_MO, "ticket": 41, "attempt_num": 2}])
        self.assertEqual(([s["reason"] for s in res.skipped], [r.attempt for r in res.requests]), (["dead_thread"], [f"ticket:{REPO_MO}#41:a2"]))

    def test_concurrent_ticket_build_refused_prevents_supersession(self) -> None:
        active = [{"v": 1, "ts": 100.0, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_MO}#1914:a1", "kind": "build", "repo": REPO_MO, "ticket": 1914, "data": {"provider": "antigravity"}}]
        res = launch.plan(active, [{"kind": "build", "repo": REPO_MO, "ticket": 1914, "attempt_num": 2}, {"kind": "fix", "repo": REPO_MO, "ticket": 1914, "pr": 1938, "head": HEAD_A}])
        self.assertEqual(([s["reason"] for s in res.skipped], [r.attempt for r in res.requests]), (["ticket_already_active"], [f"fix:{REPO_MO}#1938:{HEAD_A}"]))
        batch = launch.plan([], [{"kind": "build", "repo": REPO_MO, "ticket": 1914, "attempt_num": 1, "priority": 5}, {"kind": "build", "repo": REPO_MO, "ticket": 1914, "attempt_num": 2, "priority": 1}])
        self.assertEqual(([r.attempt for r in batch.requests], [s["reason"] for s in batch.skipped]), ([f"ticket:{REPO_MO}#1914:a1"], ["duplicate_ticket_in_batch"]))

    def test_wasted_runs_cap_refuses_fourth_attempt_and_unblocks_cleanly(self) -> None:
        two = [
            {"v": 1, "ts": 1796515773.17, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 1914, "attempt": 1, "data": {"status": "superseded"}},
            {"v": 1, "ts": 1796517232.01, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 1914, "attempt": 2, "data": {"status": "superseded"}},
            {"v": 1, "ts": 1796517233.00, "event": "run_reaped", "actor": "reap", "repo": "ShyamSivakumar/Mac-Ops", "ticket": 1914, "attempt": f"ticket:{REPO_MO}#1914:a2", "data": {"run_id": f"ticket:{REPO_MO}#1914:a2", "category": "superseded"}},
        ]
        self.assertEqual([r.attempt for r in launch.plan(two, {"kind": "build", "repo": REPO_MO, "ticket": 1914, "attempt_num": 3}).requests], [f"ticket:{REPO_MO}#1914:a3"])
        three = two + [{"v": 1, "ts": 1796570000.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 1914, "attempt": 3, "data": {"status": "failed"}}]
        want4 = {"kind": "build", "repo": REPO_MO, "ticket": 1914, "attempt_num": 4}
        res4 = launch.plan(three, want4)
        self.assertEqual((res4.requests, res4.skipped[0]["reason"], res4.skipped[0]["wasted"]), ((), "wasted_runs_cap", 3))
        self.assertEqual(len(launch.plan(three, {**want4, "fresh": True}).requests), 1)
        self.assertEqual(len(launch.plan(three, {**want4, "retry": True}).requests), 1)
        self.assertEqual(len(launch.plan(three + [{"v": 1, "ts": 1796571000.0, "event": "ticket_unparked", "repo": REPO_MO, "ticket": 1914, "data": {}}], want4).requests), 1)
        delivered = [ev for i in (1, 2, 3) for ev in (
            {"v": 1, "ts": i * 100.0, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_MO}#500:a{i}", "kind": "build", "repo": REPO_MO, "ticket": 500, "data": {}},
            {"v": 1, "ts": i * 100.0 + 50.0, "event": "merged", "actor": "merge_watch", "repo": REPO_MO, "ticket": 500, "pr": 600 + i, "data": {}},
            {"v": 1, "ts": i * 100.0 + 60.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 500, "attempt": i, "data": {"status": "superseded"}},
        )]
        self.assertEqual(len(launch.plan(delivered, {"kind": "build", "repo": REPO_MO, "ticket": 500, "attempt_num": 4}).requests), 1)
        for bad in (0, -2, True, "three"):
            rb = launch.plan({"events": [], "wasted_runs_cap": bad}, {"kind": "build", "repo": REPO_MO, "ticket": 77})
            self.assertEqual((rb.requests, rb.skipped[0]["reason"], rb.unknown[-1]["reason"]), ((), "bad_wasted_runs_cap", "bad_wasted_runs_cap"))

    def test_tick_blocks_fourth_wasted_build_and_unblocks_on_unpark(self) -> None:
        stream = [{"v": 1, "ts": 100.0, "event": "ticket_opened", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "data": {"key": "MO-999", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _BODY}}]
        for att in (1, 2, 3):
            stream += [{"v": 1, "ts": 200.0 * att, "event": "ticket_started", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": att, "data": {"taskType": "standard"}},
                       {"v": 1, "ts": 200.0 * att + 50.0, "event": "attempt_ended", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "attempt": att, "data": {"status": "failed"}}]
        cfg = {"repos": {REPO_MO: {"key": "MO", "projectId": "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33"}}}
        with tempfile.TemporaryDirectory() as tmp:
            jpath, dec = pathlib.Path(tmp) / "events-2026-12.jsonl", pathlib.Path(tmp) / "decisions.json"
            jpath.write_text("\n".join(json.dumps(r) for r in stream) + "\n", encoding="utf-8")
            res = tick.run_tick(jpath, dry_run=True, now=10_000.0, decisions_path=dec, config=cfg, loadavg=(1.0, 1.0))
            self.assertEqual([a for a in res.actions if a.kind == "t3_launch"], [])
            jpath.write_text("\n".join(json.dumps(r) for r in stream + [{"v": 1, "ts": 900.0, "event": "ticket_unparked", "actor": "ticket", "repo": REPO_MO, "ticket": 999, "data": {}}]) + "\n", encoding="utf-8")
            launches = [a for a in tick.run_tick(jpath, dry_run=True, now=10_000.0, decisions_path=dec, config=cfg, loadavg=(1.0, 1.0)).actions if a.kind == "t3_launch"]
            self.assertEqual([a.target for a in launches], [f"ticket:{REPO_MO}#999:a4"])


if __name__ == "__main__":
    unittest.main()
