"""Proof tests, Astra review regressions, and 2026-12-05 replay for coordinator/v2/reap.py (Refs #2114)."""
from __future__ import annotations

import ast
import bisect
import datetime
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from coordinator.v2 import reap

ROOT = Path(__file__).resolve().parents[1]
REAP_PATH = ROOT / "coordinator" / "v2" / "reap.py"
FIXTURE_PATH = ROOT / "evidence" / "MO-2114" / "replay-fixture-2026-12-05.jsonl"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"

REPO_MO = "shyamsivakumar/mac-ops"
REPO_AT = "shyamsivakumar/alpha-agent"
REPO_TNR = "shyamsivakumar/tunerise"
HEAD_A = "1" * 40
HEAD_B = "2" * 40
HEAD_C = "3" * 40


def resolve_optional_private_journal() -> Path | None:
    override = os.environ.get("V2_REAP_JOURNAL")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    candidate = Path.home() / JOURNAL_REL
    return candidate if candidate.is_file() else None


def _utc_ts(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, minute, second, tzinfo=datetime.timezone.utc).timestamp()


def _ev(ts: float, event: str, **fields: object) -> dict[str, object]:
    data = fields.pop("data", {})
    row: dict[str, object] = {"v": 1, "ts": ts, "event": event, "actor": "test", "data": data}
    row.update(fields)
    return row


def _claim(ts: float, action: str, cid: str, repo: str, ticket: int, owner: str,
           expires_at: float, **extra: object) -> dict[str, object]:
    data: dict[str, object] = {
        "action": action, "claim_id": cid, "owner": owner, "files": ["a.py"], "expires_at": expires_at,
    }
    data.update(extra)
    return _ev(ts, "claim", actor="claims", repo=repo, ticket=ticket, data=data)


def _load_jsonl(path: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            if isinstance(row.get("ts"), (int, float)):
                rows.append(row)
    return rows


def _first_actionable(
    rows: list[dict[str, object]], target_run_id: str, start_ts: float, end_ts: float, step: float = 30.0,
) -> tuple[float, str, str] | None:
    """Monotonic forward scan to find the earliest timestamp a run is flagged (no non-monotonic binary search)."""
    t = start_ts
    while t <= end_ts:
        pl = reap.dead(rows, now=t)
        hit = next((r for r in pl.runs if r.run_id == target_run_id), None)
        if hit is not None:
            return t, hit.category, hit.reason
        t += step
    return None


class V2ReapConstraintsTests(unittest.TestCase):
    def test_pure_stdlib_only_and_zero_io(self) -> None:
        source = REAP_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "dataclasses", "math", "re", "types", "typing"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")

        banned_calls = {"open", "exec", "eval", "__import__"}
        banned_attrs = {"write_text", "write_bytes", "read_text", "read_bytes", "unlink", "mkdir", "system", "popen", "run"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, banned_calls, f"disallowed call: {node.func.id}")
            elif isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, banned_attrs, f"disallowed I/O attr: {node.attr}")


class V2ReapPolicyAndSafetyTests(unittest.TestCase):
    def test_dead_attempt_never_frees_newer_attempts_claim_raw_and_views(self) -> None:
        # Critical #1: a1 timed out while a2 freshly launched on another thread holding the current claim -> a2's claim MUST stay live!
        a1, a2 = f"ticket:{REPO_MO}#50:a1", f"ticket:{REPO_MO}#50:a2"
        stream = [
            _ev(100.0, "ticket_started", repo=REPO_MO, ticket=50, attempt=1),
            _ev(101.0, "attempt_started", repo=REPO_MO, ticket=50, attempt=a1, kind="build"),
            _ev(102.0, "launched", repo=REPO_MO, ticket=50, attempt=1, thread="T-a1", kind="build"),
            _claim(8000.0, "acquire", "c-a2", REPO_MO, 50, a2, 12000.0, thread="T-a2"),
            _ev(8001.0, "ticket_started", repo=REPO_MO, ticket=50, attempt=2),
            _ev(8002.0, "attempt_started", repo=REPO_MO, ticket=50, attempt=a2, kind="build"),
            _ev(8003.0, "launched", repo=REPO_MO, ticket=50, attempt=2, thread="T-a2", kind="build"),
        ]
        pl = reap.dead(stream, now=9000.0)
        self.assertEqual([(r.run_id, r.category) for r in pl.runs], [(a1, "no_progress")])
        self.assertEqual(pl.claims, ())  # a2's live claim MUST NOT be freed!

        # Same safety check on view input path
        view_state = SimpleNamespace(
            runs={
                a1: SimpleNamespace(run_id=a1, status="running", kind="build", repo=REPO_MO, ticket=50, pr=None, head=None, thread="T-a1", attempt=a1, item=None, started_ts=100.0, ended_ts=None, outcome=None, last_ts=100.0),
                a2: SimpleNamespace(run_id=a2, status="running", kind="build", repo=REPO_MO, ticket=50, pr=None, head=None, thread="T-a2", attempt=a2, item=None, started_ts=8000.0, ended_ts=None, outcome=None, last_ts=8000.0),
            },
            claims={(REPO_MO.lower(), 50): SimpleNamespace(claim_id="c-a2", repo=REPO_MO, ticket=50, owner=a2, files=("a.py",), expires_at=12000.0, action="acquire", thread="T-a2", pr=None, ts=8000.0)},
            stale_claims={}, tickets={}, open_prs={}, merged_prs={}, closed_prs={}, unknown=(),
        )
        pl_v = reap.dead(view_state, now=9000.0)
        self.assertEqual([(r.run_id, r.category) for r in pl_v.runs], [(a1, "no_progress")])
        self.assertEqual(pl_v.claims, ())

    def test_distinct_attempts_on_reused_thread_stay_separate(self) -> None:
        # Critical #2: a1 ended on T-shared; fresh a2 launches on T-shared at t=8500 -> a2 must NOT inherit a1's t=100 start!
        a1, a2 = f"ticket:{REPO_MO}#51:a1", f"ticket:{REPO_MO}#51:a2"
        stream = [
            _ev(100.0, "attempt_started", repo=REPO_MO, ticket=51, attempt=a1, kind="build"),
            _ev(101.0, "launched", repo=REPO_MO, ticket=51, attempt=1, thread="T-shared", kind="build"),
            _ev(200.0, "attempt_ended", actor="coordq", attempt=a1, thread="T-shared", data={"outcome": "completed"}),
            _ev(205.0, "attempt_ended", actor="ticket", repo=REPO_MO, ticket=51, attempt=1, data={"status": "superseded"}),
            _ev(8500.0, "ticket_started", repo=REPO_MO, ticket=51, attempt=2),
            _ev(8501.0, "attempt_started", repo=REPO_MO, ticket=51, attempt=a2, kind="build"),
            _ev(8502.0, "launched", repo=REPO_MO, ticket=51, attempt=2, thread="T-shared", kind="build"),
        ]
        pl = reap.dead(stream, now=8600.0)
        self.assertEqual(pl.runs, ())

    def test_partial_append_run_reaped_and_old_attempt_reap_generation(self) -> None:
        # Major #3: run_reaped for a1 must NOT clear a2's open attempt OR suppress unreleased claim c-a1!
        a1 = f"ticket:{REPO_MO}#52:a1"
        stream = [
            _claim(100.0, "acquire", "c-a1", REPO_MO, 52, a1, 12000.0),
            _ev(101.0, "ticket_started", repo=REPO_MO, ticket=52, attempt=1),
            _ev(102.0, "attempt_started", repo=REPO_MO, ticket=52, attempt=a1, kind="build"),
            # Crash right after appending run_reaped (before claim_released was written)
            _ev(9000.0, "run_reaped", repo=REPO_MO, ticket=52, attempt=a1, data={"run_id": a1, "claim_ids": ["c-a1"]}),
        ]
        pl_partial = reap.dead(stream, now=9001.0)
        self.assertEqual(pl_partial.runs, ())
        self.assertEqual([(c.claim_id, c.reason) for c in pl_partial.claims], [("c-a1", "run_reaped")])

        # Old run_reaped for a1 arriving after a2 started must NOT clear a2's open_attempt_ts
        stream2 = [
            _ev(100.0, "ticket_started", repo=REPO_MO, ticket=53, attempt=1),
            _ev(200.0, "ticket_started", repo=REPO_MO, ticket=53, attempt=2),
            _ev(201.0, "attempt_started", repo=REPO_MO, ticket=53, attempt=f"ticket:{REPO_MO}#53:a2", kind="build"),
            _ev(210.0, "run_reaped", repo=REPO_MO, ticket=53, attempt=f"ticket:{REPO_MO}#53:a1", data={"run_id": f"ticket:{REPO_MO}#53:a1"}),
            _ev(250.0, "attempt_ended", actor="coordq", attempt=f"ticket:{REPO_MO}#53:a2", data={"outcome": "completed"}),
        ]
        pl2 = reap.dead(stream2, now=700.0)
        self.assertEqual(pl2.run_ids, (f"ticket:{REPO_MO}#53:a2",))

    def test_merged_vs_partial_merged_interval_and_legacy_owner_pr(self) -> None:
        # Major #4 + #9: between merged (t=210) and partial_merged (t=214), ticket claim MUST stay protected,
        # while PR-scoped claims (including legacy head-less `fix:repo#17`) settle immediately on PR merge!
        att = f"ticket:{REPO_MO}#80:a1"
        stream = [
            _claim(100.0, "acquire", "c-tk", REPO_MO, 80, att, 5000.0),
            _claim(100.0, "acquire", "c-pr-legacy", REPO_MO, 999, f"fix:{REPO_MO}#801", 5000.0),
            _ev(101.0, "ticket_started", repo=REPO_MO, ticket=80, attempt=1, data={"taskType": "standard"}),
            _ev(102.0, "attempt_started", repo=REPO_MO, ticket=80, attempt=att, kind="build"),
            _ev(200.0, "attempt_ended", actor="coordq", attempt=att, data={"outcome": "completed"}),
            _ev(210.0, "merged", actor="merge_watch", repo=REPO_MO, ticket=80, pr=801, head=HEAD_A),
            _ev(214.0, "partial_merged", actor="ticket", repo=REPO_MO, ticket=80, pr=801, head=HEAD_A),
        ]
        # Prefix between merged (210) and partial_merged (214): PR claim frees immediately, ticket claim stays protected!
        pl_mid = reap.dead(stream[:6], now=212.0)
        self.assertEqual([(c.claim_id, c.reason) for c in pl_mid.claims], [("c-pr-legacy", "pr_merged")])
        # After partial_merged (214) and past grace (550): finished_without_pr + c-tk freed as run_reaped!
        pl_past = reap.dead(stream, now=550.0)
        self.assertEqual([(r.run_id, r.category, r.reason) for r in pl_past.runs], [(att, "finished_no_pr", "finished_without_pr")])
        self.assertEqual({(c.claim_id, c.reason) for c in pl_past.claims}, {("c-pr-legacy", "pr_merged"), ("c-tk", "run_reaped")})
        # If no partial_merged arrives past PARTIAL_MERGE_GRACE (10s), ticket claim settles as pr_merged
        pl_full = reap.dead(stream[:6], now=225.0)
        self.assertEqual({(c.claim_id, c.reason) for c in pl_full.claims}, {("c-pr-legacy", "pr_merged"), ("c-tk", "pr_merged")})

    def test_head_progression_short_sha_reopen_round_cap_and_chronology(self) -> None:
        # Major #5, #6, #8, #11:
        # - short SHA matches full SHA without false head_moved
        # - late verdict on old head does not revert latest head
        # - pr_new_head advances head
        # - pr_opened after pr_closed reopens PR and restores ticket open-PR protection
        # - round_cap_extended clears cap; stale-head PASS does NOT clear newer head's round_cap
        # - out-of-order launched (ts=100) delivered after attempt_ended (ts=200) does NOT resurrect run
        short_a = "abcdef0"
        full_a = "abcdef0" + "1" * 33
        stream = [
            # Short vs full SHA on PR 10: must NOT trigger head_moved
            _ev(100.0, "pr_opened", repo=REPO_MO, pr=10, head=full_a, ticket=10),
            _ev(105.0, "attempt_started", repo=REPO_MO, pr=10, head=short_a, attempt=f"gate:{REPO_MO}#10:{short_a}", kind="gate"),
            # PR 11: head advances to HEAD_B via pr_new_head; late proof_run for HEAD_A must NOT overwrite HEAD_B
            _ev(100.0, "pr_opened", repo=REPO_MO, pr=11, head=HEAD_A),
            _ev(110.0, "pr_new_head", repo=REPO_MO, pr=11, head=HEAD_B),
            _ev(115.0, "attempt_started", repo=REPO_MO, pr=11, head=HEAD_B, attempt=f"gate:{REPO_MO}#11:{HEAD_B}", kind="gate"),
            _ev(120.0, "proof_run", repo=REPO_MO, pr=11, head=HEAD_A),
            # PR 12: closed then reopened -> ticket 12 keeps open-PR protection, run on PR 12 not settled
            _ev(100.0, "ticket_started", repo=REPO_MO, ticket=12, attempt=1),
            _ev(101.0, "attempt_started", repo=REPO_MO, ticket=12, attempt=f"ticket:{REPO_MO}#12:a1", kind="build"),
            _ev(105.0, "pr_opened", repo=REPO_MO, pr=12, head=HEAD_A, ticket=12),
            _ev(110.0, "pr_closed", repo=REPO_MO, pr=12, head=HEAD_A, ticket=12),
            _ev(115.0, "pr_opened", repo=REPO_MO, pr=12, head=HEAD_B, ticket=12),
            _ev(120.0, "attempt_ended", actor="coordq", attempt=f"ticket:{REPO_MO}#12:a1", data={"outcome": "completed"}),
            # PR 13: round_cap on HEAD_B NOT cleared by stale PASS on HEAD_A; PR 14: round_cap_extended clears cap
            _ev(100.0, "attempt_started", repo=REPO_MO, pr=13, head=HEAD_B, attempt=f"fix:{REPO_MO}#13:{HEAD_B}", kind="fix"),
            _ev(110.0, "round_cap", repo=REPO_MO, pr=13, head=HEAD_B),
            _ev(115.0, "gate_verdict", repo=REPO_MO, pr=13, head=HEAD_A, data={"verdict": "PASS"}),
            _ev(100.0, "attempt_started", repo=REPO_MO, pr=14, head=HEAD_A, attempt=f"fix:{REPO_MO}#14:{HEAD_A}", kind="fix"),
            _ev(110.0, "round_cap", repo=REPO_MO, pr=14, head=HEAD_A),
            _ev(115.0, "round_cap_extended", repo=REPO_MO, pr=14, head=HEAD_A),
            # Out-of-order: end (ts=200) appears in input BEFORE launch (ts=100) -> run stays ended (not resurrected)
            _ev(200.0, "attempt_ended", actor="coordq", attempt="job:ooo", data={"outcome": "completed"}),
            _ev(100.0, "attempt_started", attempt="job:ooo", kind="other"),
        ]
        pl = reap.dead(stream, now=600.0)
        # Only PR 13's round_cap fixer should be flagged (PR 10 short SHA, PR 11 late proof, PR 12 reopened, PR 14 extended, job:ooo all clean!)
        self.assertEqual([(r.run_id, r.category, r.reason) for r in pl.runs], [
            (f"fix:{REPO_MO}#13:{HEAD_B}", "looping", "round_cap"),
        ])

    def test_no_progress_verified_learned_timeout_and_deduped_loop_counts(self) -> None:
        # Major #7 & #10:
        # - Learned timeout ignored unless progress_verified=True (and run_id matches)
        # - Paired job_ended(failed) + attempt_ended(failed) + dropped on ONE attempt count ONCE (not 3x!)
        # - Paired run_early_end + resend count as ONE incident (not 2x!)
        stream = [
            _ev(1000.0, "attempt_started", repo=REPO_MO, ticket=10, attempt=f"ticket:{REPO_MO}#10:a1", kind="build"),
            _ev(1001.0, "launched", repo=REPO_MO, ticket=10, attempt=1, thread="T-tool", kind="build"),
            # One failed gate attempt emitting job_ended + attempt_ended + dropped -> count = 1 (< 3, NOT retry_loop)
            _ev(1000.0, "attempt_started", repo=REPO_AT, pr=40, head=HEAD_A, attempt=f"gate:{REPO_AT}#40:{HEAD_A}", kind="gate"),
            _ev(1010.0, "job_ended", attempt=f"gate:{REPO_AT}#40:{HEAD_A}", data={"outcome": "failed"}),
            _ev(1010.1, "attempt_ended", attempt=f"gate:{REPO_AT}#40:{HEAD_A}", data={"outcome": "failed"}),
            _ev(1010.2, "dropped", attempt=f"gate:{REPO_AT}#40:{HEAD_A}"),
            # One early end + paired resend within 60s -> count = 1 (< 2, NOT early_end_loop)
            _ev(1000.0, "launched", repo=REPO_MO, pr=41, head=HEAD_A, thread="T-e1", attempt=f"fix:{REPO_MO}#41:{HEAD_A}", kind="fix"),
            _ev(1020.0, "attempt_ended", thread="T-e1", attempt=f"fix:{REPO_MO}#41:{HEAD_A}", data={"outcome": "completed"}),
            _ev(1025.0, "run_early_end", repo=REPO_MO, thread="T-e1", data={"run": "r-1"}),
            _ev(1030.0, "resend", repo=REPO_MO, thread="T-e1", data={"key": "k-1"}),
        ]
        # Without progress_verified=True, learned unittest=1200s must NOT cut working tool at silence=1500s (incumbent tool_silence=3000s applies)
        pl_unverified = reap.dead({
            "events": stream,
            "limits": {"unittest": 1200.0},
            "activity": {"T-tool": {"last_activity_ts": 1050.0, "tool_in_progress": True, "command_kind": "unittest"}},
        }, now=2600.0)
        self.assertEqual(pl_unverified.runs, ())

        # With progress_verified=True + run-bound effective_silence_seconds=1300s > 1200s -> cuts with learned_unittest!
        pl_verified = reap.dead({
            "events": stream,
            "limits": {"unittest": 1200.0},
            "activity": {"T-tool": {
                "run_id": f"ticket:{REPO_MO}#10:a1", "effective_silence_seconds": 1300.0,
                "tool_in_progress": True, "command_kind": "unittest", "progress_verified": True,
            }},
        }, now=2600.0)
        self.assertEqual([(r.run_id, r.category, r.reason) for r in pl_verified.runs], [
            (f"ticket:{REPO_MO}#10:a1", "no_progress", "learned_unittest"),
        ])

    def test_bad_inputs_overflow_missing_status_and_view_roundtrip(self) -> None:
        # Major #12, #13, #14 & Minor #15, #19:
        for bad_now in (float("nan"), float("inf"), -1.0, True, "100", None, 10**400):
            with self.assertRaises(ValueError):
                reap.dead([], bad_now)  # type: ignore[arg-type]
        for bad_state in (None, 123, "bad", b"bytes", {"wrong": []}, {"events": "not-list"}):
            with self.assertRaises(ValueError):
                reap.dead(bad_state, 100.0)

        # Terminal row missing status/outcome & bad claim_released & 10**400 ts must be reported as unknown without mutating state!
        mixed = [
            "not-a-dict",
            {"ts": 10.0},
            {"event": "launched", "ts": 10**400},
            {"event": "future_mystery_event", "ts": 10.0, "data": {}},
            {"event": "launched", "ts": 10.0, "data": "bad"},
            {"event": "launched", "ts": 10.0, "pr": True, "data": {}},
            {"event": "launched", "ts": 10.0, "repo": 123, "data": {}},
            {"event": "launched", "ts": 10.0, "item": ["unhashable"], "data": {}},
            {"event": "attempt_ended", "ts": 150.0, "attempt": f"ticket:{REPO_MO}#2:a1", "data": {}},             # missing status/outcome!
            {"event": "claim", "ts": 10.0, "repo": REPO_MO, "ticket": 2, "data": {"claim_id": "x", "action": []}},
            {"event": "claim_released", "ts": 150.0, "repo": REPO_MO, "ticket": 2, "data": {"claim_id": 123}},     # invalid claim_id!
            {"event": "run_reaped", "ts": 10.0, "data": {}},
            # Valid active ticket 2 (must stay healthy and keep its claim!) + stuck ticket 1 (>8100s) + expired claim
            _claim(100.0, "acquire", "c-old", REPO_MO, 3, "fix:a#3:1111111", 5000.0),
            _ev(100.0, "attempt_started", repo=REPO_MO, ticket=1, attempt=f"ticket:{REPO_MO}#1:a1", kind="build"),
            _claim(8900.0, "acquire", "c-live", REPO_MO, 2, f"ticket:{REPO_MO}#2:a1", 9999.0),
            _ev(8900.0, "attempt_started", repo=REPO_MO, ticket=2, attempt=f"ticket:{REPO_MO}#2:a1", kind="build"),
        ]
        pl = reap.dead(iter(mixed), now=9000.0)
        self.assertEqual(pl.unknown_count, 12)
        self.assertEqual(pl.run_ids, (f"ticket:{REPO_MO}#1:a1",))
        self.assertEqual([(c.claim_id, c.reason) for c in pl.claims], [("c-old", "lease_expired")])

        # Convergence with IDENTICAL stall_ticks preserved across both passes!
        stall_ctx = {"events": [_ev(100.0, "attempt_started", repo=REPO_MO, pr=9, head=HEAD_A, attempt=f"gate:{REPO_MO}#9:{HEAD_A}", kind="gate")],
                     "stall_ticks": {"pr:shyamsivakumar/mac-ops#9": 3}}
        p1 = reap.dead(stall_ctx, now=200.0)
        self.assertEqual(p1.run_ids, ("pr:shyamsivakumar/mac-ops#9",))
        p2 = reap.dead({"events": list(stall_ctx["events"]) + list(p1.events), "stall_ticks": stall_ctx["stall_ticks"]}, now=200.0)
        self.assertEqual((p2.runs, p2.claims), ((), ()))

        # View path: future ended_ts > now ignored; already-reaped suppresses stall_ticks; ID-only claim_released round-trips with 0 unknowns!
        view_state = SimpleNamespace(
            runs={
                "r-fut": SimpleNamespace(run_id="r-fut", status="ended", kind="build", repo=REPO_MO, ticket=60, pr=None, head=None, thread="T-f", attempt="r-fut", item=None, started_ts=100.0, ended_ts=500.0, outcome="failed", last_ts=500.0),
                "r-done": SimpleNamespace(run_id="r-done", status="reaped", kind="gate", repo=REPO_MO, ticket=None, pr=61, head=HEAD_A, thread="T-d", attempt="r-done", item=None, started_ts=100.0, ended_ts=150.0, outcome="reaped", last_ts=150.0),
            },
            claims={},
            stale_claims={"c-id-only": "lease_expired"},
            tickets={}, open_prs={}, merged_prs={}, closed_prs={}, unknown=(),
        )
        pl_v = reap.dead({"runs": view_state.runs, "claims": view_state.claims, "stale_claims": view_state.stale_claims,
                          "tickets": {}, "open_prs": {}, "merged_prs": {}, "closed_prs": {}, "stall_ticks": {"r-done": 4}}, now=200.0)
        self.assertEqual(pl_v.runs, ())  # r-fut ended_ts=500 > now=200; r-done already reaped so stall_ticks ignored!
        self.assertEqual([(c.claim_id, c.repo, c.ticket, c.reason) for c in pl_v.claims], [("c-id-only", None, None, "lease_expired")])
        # Replaying emitted ID-only claim_released event produces 0 unknowns and releases c-id-only!
        rt = reap.dead([_claim(50.0, "acquire", "c-id-only", REPO_MO, 62, "fix:a#62", 100.0)] + list(pl_v.events), now=200.0)
        self.assertEqual((rt.unknown_count, rt.claims), (0, ()))


class V2ReapReplayTests(unittest.TestCase):
    def test_sanitized_2026_12_05_fixture_replay_exact_timing_sets_and_sensitivity(self) -> None:
        self.assertTrue(FIXTURE_PATH.is_file(), f"replay fixture missing: {FIXTURE_PATH}")
        rows = _load_jsonl(FIXTURE_PATH)
        self.assertGreater(len(rows), 500)
        eod = _utc_ts(2026, 12, 5, 23, 59, 59)

        # Zero unknown shapes across the entire sanitized fixture
        pl_all = reap.dead(rows, now=eod)
        self.assertEqual(pl_all.unknown_count, 0)

        # 1. Turn-cap / No-progress runs: monotonic forward scan & explicit timing tolerance vs old harness
        t_1050 = _utc_ts(2026, 12, 5, 10, 50, 0)
        tnr_hit = _first_actionable(rows, "tnr:tf2", _utc_ts(2026, 12, 5, 7, 45, 0), t_1050, step=60.0)
        self.assertIsNotNone(tnr_hit)
        assert tnr_hit is not None
        self.assertEqual((tnr_hit[1], tnr_hit[2]), ("no_progress", "backstop_timeout"))
        # Old turn_cap hit 09:42Z, coordq interrupted 10:53Z -> flagged at 10:02Z (within 20 min of cap hit)
        self.assertLessEqual(abs(tnr_hit[0] - _utc_ts(2026, 12, 5, 9, 42, 0)), 21 * 60)

        fix_763 = "fix:shyamsivakumar/alpha-agent#763:ae3687a15d2b5cc042b7eb5c16f3b1004dc21919"
        fix_hit = _first_actionable(rows, fix_763, _utc_ts(2026, 12, 5, 7, 45, 0), t_1050, step=60.0)
        self.assertIsNotNone(fix_hit)
        assert fix_hit is not None
        # Superseded 5m after new head 81212280 arrived at 08:13:15Z (08:19Z), and hits backstop by 10:00Z
        self.assertEqual((fix_hit[1], fix_hit[2]), ("superseded", "head_moved"))
        self.assertLessEqual(abs(fix_hit[0] - _utc_ts(2026, 12, 5, 8, 18, 15)), 120)
        pl_1050 = reap.dead(rows, now=t_1050)
        self.assertEqual(next(r for r in pl_1050.runs if r.run_id == fix_763).reason, "backstop_timeout")

        # 2. Finished-without-PR builder runs: exact prefix with legacy release withheld + explicit timing tolerance
        t_1913_old = _utc_ts(2026, 12, 5, 20, 33, 52)
        pre_1913 = [r for r in rows if float(r["ts"]) < t_1913_old - 1.0]  # type: ignore[arg-type]
        hit_1913 = _first_actionable(pre_1913, f"ticket:{REPO_MO}#1913:a1", _utc_ts(2026, 12, 5, 20, 27, 0), t_1913_old + 120.0, step=15.0)
        self.assertIsNotNone(hit_1913)
        assert hit_1913 is not None
        self.assertEqual((hit_1913[1], hit_1913[2]), ("finished_no_pr", "finished_without_pr"))
        self.assertLessEqual(abs(hit_1913[0] - t_1913_old), 60.0)  # within 60s of old harness (20:33:52 -> 20:34:37)!
        pl_1913 = reap.dead(pre_1913, now=hit_1913[0])
        self.assertEqual([(c.ticket, c.owner, c.reason) for c in pl_1913.claims if c.ticket == 1913],
                         [(1913, f"ticket:{REPO_MO}#1913:a1", "run_reaped")])

        t_1911_old = _utc_ts(2026, 12, 5, 21, 35, 56)
        pre_1911 = [r for r in rows if float(r["ts"]) < t_1911_old - 1.0]  # type: ignore[arg-type]
        hit_1911 = _first_actionable(pre_1911, f"ticket:{REPO_MO}#1911:a3", _utc_ts(2026, 12, 5, 21, 24, 0), t_1911_old, step=30.0)
        self.assertIsNotNone(hit_1911)
        assert hit_1911 is not None
        self.assertEqual((hit_1911[1], hit_1911[2]), ("finished_no_pr", "finished_without_pr"))
        self.assertLessEqual(abs(hit_1911[0] - t_1911_old), 5 * 60.0)  # within 5m of old harness (21:31:56 vs 21:35:56)

        # 3. Retry loops: assert EACH distinct head individually (both #761 heads + #756 + #731)
        loop_targets = [
            (_utc_ts(2026, 12, 5, 6, 10, 0), 761, "c59a9687e5c22f365c65187362b11037cd330d78"),
            (_utc_ts(2026, 12, 5, 7, 3, 0), 761, "111422bb01906caf52d0064ce33aacda5eba3262"),
            (_utc_ts(2026, 12, 5, 20, 44, 0), 756, "2defa9ad56e9f963cc6a5ded6cea47fc2225e7c3"),
            (_utc_ts(2026, 12, 5, 20, 58, 0), 731, "6ab5d881056f6593fbca2c51ddea71a748f93bcf"),
        ]
        for check_ts, pr_num, head_sha in loop_targets:
            pl_l = reap.dead(rows, now=check_ts)
            self.assertTrue(
                any(r.category == "looping" and r.reason == "retry_loop" and r.pr == pr_num and r.head == head_sha for r in pl_l.runs),
                f"missing retry_loop for #{pr_num} {head_sha[:8]} at {check_ts}",
            )

        # 4. Complete claim action-set check on thread_completed & lease_expired (no extra live claims freed!)
        le_ts = next(float(r["ts"]) for r in rows if r.get("event") == "claim" and isinstance(r.get("data"), dict) and r["data"].get("reason") == "lease_expired")  # type: ignore[arg-type]
        le_pre = [r for r in rows if float(r["ts"]) < le_ts]  # type: ignore[arg-type]
        pl_le = reap.dead(le_pre, now=le_ts)
        self.assertEqual([(c.claim_id, c.reason) for c in pl_le.claims], [("ab947ffe3c8a42a8be9478468545a30f", "lease_expired")])

        # 5. Healthy completed runs (build:762, rebase:756, mac-ops#1914:a1) have ZERO false positives for any category
        for healthy_id, check_ts in (
            ("build:762", _utc_ts(2026, 12, 5, 8, 19, 0)),
            ("rebase:756", _utc_ts(2026, 12, 5, 7, 13, 0)),
            (f"ticket:{REPO_MO}#1914:a1", _utc_ts(2026, 12, 5, 21, 5, 0)),
        ):
            pl_h = reap.dead(rows, now=check_ts)
            self.assertIsNone(next((r for r in pl_h.runs if r.run_id == healthy_id), None), f"false positive on {healthy_id}")

        # 6. Fixed-point convergence at EOD on fixture
        pl_eod_after = reap.dead(rows + list(pl_all.events), now=eod)
        self.assertEqual((pl_eod_after.runs, pl_eod_after.claims), ((), ()))

        # 7. Proof sensitivity: disabling BACKSTOP_SECONDS or LOOP_FAILURE_CAP breaks replay detection!
        with mock.patch.object(reap, "BACKSTOP_SECONDS", 10**9):
            self.assertNotIn("tnr:tf2", reap.dead(rows, now=t_1050).run_ids)
        with mock.patch.object(reap, "LOOP_FAILURE_CAP", 999):
            pl_no_loop = reap.dead(rows, now=_utc_ts(2026, 12, 5, 7, 3, 0))
            self.assertFalse(any(r.reason == "retry_loop" and r.pr == 761 for r in pl_no_loop.runs))

    @unittest.skipUnless(os.environ.get("V2_LIVE_JOURNAL") == "1", "reads the live journal, which gains new event kinds; run with V2_LIVE_JOURNAL=1")
    def test_optional_full_private_december_journal_replay(self) -> None:
        jpath = resolve_optional_private_journal()
        if jpath is None:
            self.skipTest("private December journal not present in isolated HOME; sanitized fixture replay ran above")
        rows = _load_jsonl(jpath)
        row_ts = [float(r["ts"]) for r in rows]  # type: ignore[arg-type]
        sod, eod = _utc_ts(2026, 12, 5, 0, 0, 0), _utc_ts(2026, 12, 5, 23, 59, 59)
        day_lo, day_hi = bisect.bisect_left(row_ts, sod), bisect.bisect_right(row_ts, eod)

        self.assertGreater(len(rows), 30000)
        self.assertEqual(reap.dead(rows, now=eod).unknown_count, 0)

        # All Dec 5 claim releases: 15/15 thread_completed, 15/15 pr_merged (11 exact + 4 after 10s partial-merge grace), 24/24 Dec 1-5 lease_expired
        pm_grace = pm_tot = tc_ok = tc_tot = le_ok = le_tot = 0
        for i, r in enumerate(rows[:day_hi]):
            if r.get("event") != "claim":
                continue
            d = r.get("data")
            if not isinstance(d, dict) or d.get("action") != "release":
                continue
            rts, rsn, cid = row_ts[i], d.get("reason"), d.get("claim_id")
            lo_w = bisect.bisect_left(row_ts, rts - 24 * 3600, 0, i)
            if rsn == "pr_merged" and sod <= rts <= eod:
                pm_tot += 1
                pl = reap.dead(rows[lo_w:i], now=rts + reap.PARTIAL_MERGE_GRACE)
                if any(c.claim_id == cid and c.reason == "pr_merged" for c in pl.claims):
                    pm_grace += 1
            elif rsn == "thread_completed" and sod <= rts <= eod:
                tc_tot += 1
                pl = reap.dead(rows[lo_w:i], now=rts)
                if any(c.claim_id == cid and c.reason == "thread_completed" for c in pl.claims):
                    tc_ok += 1
            elif rsn == "lease_expired":
                le_tot += 1
                pl = reap.dead(rows[lo_w:i], now=rts)
                if any(c.claim_id == cid and c.reason == "lease_expired" for c in pl.claims):
                    le_ok += 1
        self.assertEqual((pm_tot, pm_grace), (15, 15))
        self.assertEqual((tc_tot, tc_ok), (15, 15))
        self.assertGreater(le_tot, 20)
        self.assertEqual(le_ok, le_tot)

        # Zero false positives for no_progress / looping / finished_no_pr across all 164 normally-completed Dec 5 runs
        completed = [
            (j, row_ts[j], r["attempt"])
            for j in range(day_lo, day_hi)
            for r in (rows[j],)
            if r.get("event") == "attempt_ended" and r.get("actor") == "coordq"
            and isinstance(r.get("data"), dict) and r["data"].get("outcome") == "completed"
            and isinstance(r.get("attempt"), str)
        ]
        self.assertGreater(len(completed), 100)
        fp = [
            att for j, end_ts, att in completed
            if any(d.run_id == att and d.category in ("no_progress", "looping", "finished_no_pr")
                   for d in reap.dead(rows[day_lo:j], now=end_ts - 0.5).runs)
        ]
        self.assertEqual(fp, [])


class V2ReapS4ActivityTimeoutTests(unittest.TestCase):
    def test_first_heartbeat_model_tool_and_backstop_timeouts(self) -> None:
        # 1. Start to first heartbeat: 120s (catches launch returning dead thread with no heartbeat)
        att_hb = f"gate:{REPO_MO}#600:1a2b3c4:a1"
        s_dead_start = [
            _claim(100.0, "acquire", "c-hb1", REPO_MO, 600, att_hb, 5000.0, thread="T-dead-hb", pr=600),
            _ev(100.0, "activity_started", repo=REPO_MO, pr=600, head="1a2b3c4" + "0" * 33, attempt=att_hb, kind="gate", thread="T-dead-hb"),
        ]
        self.assertEqual(reap.dead(s_dead_start, now=220.0).runs, ())
        pl_120 = reap.dead(s_dead_start, now=221.0)
        self.assertEqual([(r.run_id, r.category, r.reason, r.action) for r in pl_120.runs], [(att_hb, "no_progress", "first_heartbeat_timeout", "settle")])
        self.assertEqual([(c.claim_id, c.reason) for c in pl_120.claims], [("c-hb1", "run_reaped")])
        act_ended = [e for e in pl_120.events if e.get("event") == "activity_ended"]
        self.assertEqual(len(act_ended), 1)
        self.assertEqual(act_ended[0]["attempt"], att_hb)
        self.assertEqual(act_ended[0]["data"]["outcome"], "timed_out")
        self.assertEqual(act_ended[0]["data"]["reason"], "first_heartbeat_timeout")
        # Fixed-point convergence after reaping
        self.assertEqual(reap.dead(s_dead_start + list(pl_120.events), now=221.0).runs, ())

        # 2. Heartbeat silence: 600s model silence vs 3000s inside a tool call
        att_model = f"fix:{REPO_MO}#601:2b3c4d5:a1"
        s_hb = [
            _ev(100.0, "activity_started", repo=REPO_MO, pr=601, head="2b3c4d5" + "0" * 33, attempt=att_model, kind="fix", thread="T-hb-1"),
            _ev(150.0, "activity_heartbeat", repo=REPO_MO, pr=601, attempt=att_model, kind="fix", thread="T-hb-1", data={"progress_signature": "step1"}),
        ]
        # Heartbeat arrived, so 120s first-heartbeat no longer fires at t=250, and model silence <= 600s is healthy at t=750
        self.assertEqual(reap.dead(s_hb, now=250.0).runs, ())
        self.assertEqual(reap.dead(s_hb, now=750.0).runs, ())
        pl_model = reap.dead(s_hb, now=751.0)
        self.assertEqual([(r.run_id, r.reason, r.action) for r in pl_model.runs], [(att_model, "model_silence", "settle")])
        self.assertTrue(any(e["event"] == "activity_ended" and e["data"]["outcome"] == "timed_out" for e in pl_model.events))

        # Tool call silence allows up to 3000s
        s_tool = s_hb + [
            _ev(200.0, "activity_heartbeat", repo=REPO_MO, pr=601, attempt=att_model, kind="fix", thread="T-hb-1", data={"tool_in_progress": True, "progress_signature": "bash"}),
        ]
        self.assertEqual(reap.dead(s_tool, now=1200.0).runs, ())
        self.assertEqual(reap.dead(s_tool, now=3200.0).runs, ())
        pl_tool = reap.dead(s_tool, now=3201.0)
        self.assertEqual([(r.run_id, r.reason, r.action) for r in pl_tool.runs], [(att_model, "tool_silence", "settle")])

        # 3. Start to close max: 8100s even with continuous heartbeats
        att_long = f"build:{REPO_MO}#602:-:a1"
        s_long = [_ev(100.0, "activity_started", repo=REPO_MO, ticket=602, attempt=att_long, kind="build", thread="T-long")]
        for hb_t in range(400, 8201, 300):
            s_long.append(_ev(float(hb_t), "activity_heartbeat", repo=REPO_MO, ticket=602, attempt=att_long, kind="build", thread="T-long", data={"progress_signature": f"s-{hb_t}"}))
        self.assertEqual(reap.dead(s_long, now=8200.0).runs, ())
        pl_max = reap.dead(s_long, now=8201.0)
        self.assertEqual([(r.run_id, r.reason, r.action) for r in pl_max.runs], [(att_long, "backstop_timeout", "settle")])
        self.assertTrue(any(e["event"] == "activity_ended" and e["data"]["outcome"] == "timed_out" for e in pl_max.events))

        # 4. Per-activity-kind timeout overrides in limits
        pl_override = reap.dead({"events": s_dead_start, "limits": {"gate": {"first_heartbeat_seconds": 50.0}}}, now=151.0)
        self.assertEqual([(r.run_id, r.reason) for r in pl_override.runs], [(att_hb, "first_heartbeat_timeout")])

        # 5. Clean activity_ended(outcome="ok") is never reaped for timeout
        s_done = s_long + [
            _ev(450.0, "pr_opened", repo=REPO_MO, pr=602, ticket=602, head=HEAD_A),
            _ev(500.0, "activity_ended", repo=REPO_MO, ticket=602, attempt=att_long, kind="build", thread="T-long", data={"outcome": "ok"}),
        ]
        self.assertEqual(reap.dead(s_done, now=9000.0).runs, ())

    def test_dead_thread_holds_slot_scenario_frees_slot_and_claims_same_tick(self) -> None:
        from coordinator.v2 import launch

        sc_path = ROOT / "coordinator" / "replay" / "scenarios" / "dead-thread-holds-slot" / "journal.jsonl"
        rows = _load_jsonl(sc_path)
        prefix = [r for r in rows if float(r["ts"]) < 1765236150.0]  # type: ignore[arg-type]
        head = "2b3c4d5" + "0" * 33
        want_gate = {"kind": "gate", "repo": REPO_MO, "pr": 2156, "head": head}

        # Before reap, dead thread holds the single slot (cap=1)
        self.assertEqual(launch.plan({"events": prefix, "cap": 1}, want_gate).skipped[0]["reason"], "already_active")

        pl = reap.dead(prefix, now=1765236150.0)
        self.assertEqual([(r.run_id, r.reason, r.action) for r in pl.runs], [(f"gate:{REPO_MO}#2156:2b3c4d5:a1", "first_heartbeat_timeout", "settle")])
        self.assertEqual([(c.claim_id, c.reason) for c in pl.claims], [("claim-2156-a1", "run_reaped")])
        self.assertEqual([e["event"] for e in pl.events], ["run_reaped", "activity_ended", "claim_released"])
        self.assertEqual(pl.events[1]["data"]["outcome"], "timed_out")

        # After applying reap events in the same tick: reap converges, slot is free, and :a2 launches!
        after_reap = prefix + list(pl.events)
        pl_conv = reap.dead(after_reap, now=1765236150.0)
        self.assertEqual((pl_conv.runs, pl_conv.claims, pl_conv.unknown_count), ((), (), 0))
        next_launch = launch.plan({"events": after_reap, "cap": 1}, want_gate)
        self.assertEqual(len(next_launch.requests), 1)
        self.assertEqual(next_launch.requests[0].attempt, f"gate:{REPO_MO}#2156:2b3c4d5:a2")

    def test_early_end_loop_ignores_historical_and_coordq_send_runs_on_reused_thread(self) -> None:
        thr = "mcp:launch:reused-coordq-thread"
        rows = [
            _ev(100.0, "launched", repo=REPO_MO, ticket=10, thr=thr, attempt=f"ticket:{REPO_MO}#10:a1", kind="build"),
            _ev(110.0, "attempt_ended", repo=REPO_MO, ticket=10, thread=thr, attempt=f"ticket:{REPO_MO}#10:a1", data={"status": "finished"}),
            _ev(115.0, "run_early_end", actor="supervisor", thread=thr, data={"run": "run-1"}),
            _ev(200.0, "launched", actor="coordq", thread=thr, item=21822, attempt="coordq:21822:0", kind="other"),
            _ev(210.0, "attempt_ended", actor="coordq", thread=thr, item=21822, attempt="coordq:21822:0", data={"status": "completed"}),
            _ev(215.0, "run_early_end", actor="supervisor", thread=thr, data={"run": "run-2"}),
            _ev(300.0, "attempt_started", repo=REPO_MO, ticket=11, thread=thr, attempt=f"ticket:{REPO_MO}#11:a1", kind="build"),
            _ev(310.0, "attempt_ended", repo=REPO_MO, ticket=11, thread=thr, attempt=f"ticket:{REPO_MO}#11:a1", data={"outcome": "interrupted"}),
        ]
        pl = reap.dead(rows, now=400.0)
        ids_flagged = [r.run_id for r in pl.runs if r.reason == "early_end_loop"]
        self.assertNotIn(f"ticket:{REPO_MO}#10:a1", ids_flagged)
        self.assertNotIn("coordq:21822:0", ids_flagged)
        self.assertEqual(ids_flagged, [f"ticket:{REPO_MO}#11:a1"])


if __name__ == "__main__":
    unittest.main()
