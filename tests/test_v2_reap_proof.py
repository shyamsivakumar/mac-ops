"""Proof tests and real journal replay for coordinator/v2/reap.py (Refs #2114)."""
from __future__ import annotations

import ast
import bisect
import datetime
import json
import os
from pathlib import Path
import pwd
from types import SimpleNamespace
import unittest

from coordinator.v2 import reap

ROOT = Path(__file__).resolve().parents[1]
REAP_PATH = ROOT / "coordinator" / "v2" / "reap.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL

REPO_MO = "shyamsivakumar/mac-ops"
REPO_AT = "shyamsivakumar/alpha-agent"
REPO_TNR = "shyamsivakumar/tunerise"
HEAD_A = "1" * 40
HEAD_B = "2" * 40


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_REAP_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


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


def replay_dec5(journal_path: Path) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    with journal_path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            if isinstance(row.get("ts"), (int, float)):
                rows.append(row)

    sod = _utc_ts(2026, 12, 5, 0, 0, 0)
    eod = _utc_ts(2026, 12, 5, 23, 59, 59)
    row_ts = [float(r["ts"]) for r in rows]  # type: ignore[arg-type]
    day_lo = bisect.bisect_left(row_ts, sod)
    day_hi = bisect.bisect_right(row_ts, eod)
    day_rows = rows[day_lo:day_hi]
    day_ts = row_ts[day_lo:day_hi]

    # 0. Zero unknown shapes across entire Dec journal up to EOD 2026-12-05
    cum_plan = reap.dead(rows, now=eod)

    # 1. Turn-cap / backstop runs on 2026-12-05 (tnr:tf2 and fix:alpha-agent#763:ae3687a1)
    t_1050 = _utc_ts(2026, 12, 5, 10, 50, 0)
    day_1050 = day_rows[:bisect.bisect_right(day_ts, t_1050)]
    plan_1050 = reap.dead(day_1050, now=t_1050)
    by_id_1050 = {r.run_id: r for r in plan_1050.runs}

    first_flagged: dict[str, tuple[float, str, str] | None] = {}
    for target in ("tnr:tf2", "fix:shyamsivakumar/alpha-agent#763:ae3687a15d2b5cc042b7eb5c16f3b1004dc21919"):
        lo_t, hi_t = _utc_ts(2026, 12, 5, 7, 45, 0), t_1050
        hit_info: tuple[float, str, str] | None = None
        while hi_t - lo_t > 1.0:
            mid = (lo_t + hi_t) / 2.0
            pl = reap.dead(day_1050, now=mid)
            hit = next((r for r in pl.runs if r.run_id == target), None)
            if hit is not None:
                hit_info = (mid, hit.category, hit.reason)
                hi_t = mid
            else:
                lo_t = mid
        first_flagged[target] = hit_info

    # 2. Finished-without-PR builder runs on 2026-12-05 (mac-ops#1913:a1 and mac-ops#1911:a3)
    t_1913_old = _utc_ts(2026, 12, 5, 20, 33, 52)
    pre_1913 = day_rows[:bisect.bisect_left(day_ts, t_1913_old - 1.0)]
    plan_1913 = reap.dead(pre_1913, now=t_1913_old + 47.0)

    t_1911_old = _utc_ts(2026, 12, 5, 21, 35, 56)
    pre_1911 = day_rows[:bisect.bisect_left(day_ts, t_1911_old - 1.0)]
    plan_1911 = reap.dead(pre_1911, now=t_1911_old - 1.0)

    # 3. Retry/drop loops on 2026-12-05
    loop_checks = {
        "alpha761_c59a": reap.dead(day_rows, now=_utc_ts(2026, 12, 5, 6, 10, 0)),
        "alpha761_1114": reap.dead(day_rows, now=_utc_ts(2026, 12, 5, 7, 3, 0)),
        "alpha756_2def": reap.dead(day_rows, now=_utc_ts(2026, 12, 5, 20, 44, 0)),
        "alpha731_6ab5": reap.dead(day_rows, now=_utc_ts(2026, 12, 5, 20, 58, 0)),
    }

    # 4. Claim releases: 2026-12-05 pr_merged + thread_completed, and Dec 1-5 lease_expired
    pm_ok = pm_tot = tc_ok = tc_tot = le_ok = le_tot = 0
    for i, r in enumerate(rows[:day_hi]):
        if r.get("event") != "claim":
            continue
        data = r.get("data")
        if not isinstance(data, dict) or data.get("action") != "release":
            continue
        rts = row_ts[i]
        rsn, cid = data.get("reason"), data.get("claim_id")
        if rsn in ("pr_merged", "thread_completed") and sod <= rts <= eod:
            lo_w = bisect.bisect_left(row_ts, rts - 24 * 3600, 0, i)
            pl = reap.dead(rows[lo_w:i], now=rts)
            hit = next((c for c in pl.claims if c.claim_id == cid), None)
            if rsn == "pr_merged":
                pm_tot += 1
                if hit is not None and hit.reason == "pr_merged":
                    pm_ok += 1
            else:
                tc_tot += 1
                if hit is not None and hit.reason == "thread_completed":
                    tc_ok += 1
        elif rsn == "lease_expired":
            lo_w = bisect.bisect_left(row_ts, rts - 24 * 3600, 0, i)
            pl = reap.dead(rows[lo_w:i], now=rts)
            hit = next((c for c in pl.claims if c.claim_id == cid), None)
            le_tot += 1
            if hit is not None and hit.reason == "lease_expired":
                le_ok += 1

    # 5. False-positive check across all normally-completed 2026-12-05 runs
    completed_runs = [
        (day_ts[j], r["attempt"])
        for j, r in enumerate(day_rows)
        if r.get("event") == "attempt_ended" and r.get("actor") == "coordq"
        and isinstance(r.get("data"), dict) and r["data"].get("outcome") == "completed"
        and isinstance(r.get("attempt"), str)
    ]
    fp_no_progress: list[str] = []
    for end_ts, att in completed_runs:
        end_idx = bisect.bisect_left(day_ts, end_ts)
        pl = reap.dead(day_rows[:end_idx], now=end_ts - 0.5)
        if any(d.run_id == att and d.category == "no_progress" for d in pl.runs):
            fp_no_progress.append(att)

    # 6. Fixed-point idempotency at EOD
    plan_eod = reap.dead(day_rows, now=eod)
    plan_eod_after = reap.dead(day_rows + list(plan_eod.events), now=eod)

    return {
        "dec_rows": len(rows),
        "day_rows": len(day_rows),
        "unknown_count": cum_plan.unknown_count,
        "by_id_1050": by_id_1050,
        "first_flagged": first_flagged,
        "plan_1913": plan_1913,
        "plan_1911": plan_1911,
        "loop_checks": loop_checks,
        "pm_ok": pm_ok, "pm_tot": pm_tot,
        "tc_ok": tc_ok, "tc_tot": tc_tot,
        "le_ok": le_ok, "le_tot": le_tot,
        "completed_total": len(completed_runs),
        "fp_no_progress": fp_no_progress,
        "eod_runs": len(plan_eod.runs),
        "eod_after_runs": len(plan_eod_after.runs),
        "eod_after_claims": len(plan_eod_after.claims),
    }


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


class V2ReapPolicyTests(unittest.TestCase):
    def test_no_progress_turn_cap_silence_backstop_pause_and_exemptions(self) -> None:
        stream = [
            _ev(1000.0, "attempt_started", repo=REPO_MO, ticket=10, attempt=f"ticket:{REPO_MO}#10:a1", kind="build"),
            _ev(1001.0, "launched", repo=REPO_MO, ticket=10, attempt=1, thread="T-model", kind="build"),
            _ev(1000.0, "attempt_started", repo=REPO_MO, ticket=11, attempt=f"ticket:{REPO_MO}#11:a1", kind="build"),
            _ev(1001.0, "launched", repo=REPO_MO, ticket=11, attempt=1, thread="T-tool", kind="build"),
            _ev(1000.0, "attempt_started", repo=REPO_MO, ticket=12, attempt=f"ticket:{REPO_MO}#12:a1", kind="build"),
            _ev(1001.0, "launched", repo=REPO_MO, ticket=12, attempt=1, thread="T-exempt", kind="build",
                data={"title": "Staging test and promote alpha-agent"}),
            _ev(1000.0, "attempt_started", repo=REPO_MO, ticket=13, attempt=f"ticket:{REPO_MO}#13:a1", kind="build"),
            _ev(1001.0, "launched", repo=REPO_MO, ticket=13, attempt=1, thread="T-heavy", kind="build"),
        ]
        # Model silence > 600s cuts T-model; tool_in_progress stays alive at 700s; learned limit cuts T-tool at 2000s
        pl_model = reap.dead({
            "events": stream,
            "activity": {
                "T-model": {"last_activity_ts": 1050.0, "tool_in_progress": False},
                "T-tool": {"last_activity_ts": 1050.0, "tool_in_progress": True, "command_kind": "unittest"},
                "T-heavy": {"last_activity_ts": 1000.0, "waiting_heavy": True},
            },
        }, now=1700.0)
        self.assertEqual([(r.run_id, r.category, r.reason) for r in pl_model.runs], [
            (f"ticket:{REPO_MO}#10:a1", "no_progress", "model_silence"),
        ])
        self.assertGreaterEqual(len(pl_model.warnings), 1)

        # Learned limit cuts unittest at silence > 1500s; paused_seconds protects T-model; exempt title skipped
        pl_learned = reap.dead({
            "events": stream,
            "limits": {"unittest": 1500.0},
            "activity": {
                "T-model": {"last_activity_ts": 1050.0, "item_paused_seconds": 1500.0, "paused_seconds": 1500.0},
                "T-tool": {"last_activity_ts": 1050.0, "tool_in_progress": True, "command_kind": "unittest"},
                "T-heavy": {"waiting_heavy": True},
            },
        }, now=2600.0)
        self.assertEqual([(r.run_id, r.reason) for r in pl_learned.runs], [
            (f"ticket:{REPO_MO}#11:a1", "learned_unittest"),
        ])

        # Backstop timeout (> 8100s) cuts journal-only runs, never exempt titles or excluded repos
        pl_backstop = reap.dead({
            "events": stream,
            "activity": {"T-heavy": {"pinned": True}},
        }, now=9200.0)
        self.assertEqual(
            {r.run_id for r in pl_backstop.runs},
            {f"ticket:{REPO_MO}#10:a1", f"ticket:{REPO_MO}#11:a1"},
        )
        self.assertTrue(all(r.reason == "backstop_timeout" for r in pl_backstop.runs))

    def test_looping_retry_round_cap_relaunch_cap_stall_and_early_end(self) -> None:
        stream = [
            # 3 failed gate attempts on same PR head -> retry_loop
            _ev(100.0, "attempt_started", repo=REPO_AT, pr=50, head=HEAD_A, attempt=f"gate:{REPO_AT}#50:{HEAD_A}", kind="gate"),
            _ev(110.0, "attempt_ended", attempt=f"gate:{REPO_AT}#50:{HEAD_A}", data={"outcome": "failed"}),
            _ev(120.0, "attempt_started", repo=REPO_AT, pr=50, head=HEAD_A, attempt=f"gate:{REPO_AT}#50:{HEAD_A}:retry1", kind="gate"),
            _ev(130.0, "attempt_ended", attempt=f"gate:{REPO_AT}#50:{HEAD_A}:retry1", data={"outcome": "failed"}),
            _ev(140.0, "attempt_started", repo=REPO_AT, pr=50, head=HEAD_A, attempt=f"gate:{REPO_AT}#50:{HEAD_A}:retry2", kind="gate"),
            _ev(150.0, "attempt_ended", attempt=f"gate:{REPO_AT}#50:{HEAD_A}:retry2", data={"outcome": "failed"}),
            # round_cap while fixer is active on HEAD_B -> round_cap
            _ev(200.0, "attempt_started", repo=REPO_AT, pr=51, head=HEAD_B, attempt=f"fix:{REPO_AT}#51:{HEAD_B}", kind="fix"),
            _ev(210.0, "round_cap", repo=REPO_AT, pr=51, head=HEAD_B),
            # 2 early ends on same thread -> early_end_loop
            _ev(300.0, "launched", repo=REPO_MO, pr=52, head=HEAD_A, thread="T-early", attempt=f"fix:{REPO_MO}#52:{HEAD_A}", kind="fix"),
            _ev(310.0, "attempt_ended", thread="T-early", attempt=f"fix:{REPO_MO}#52:{HEAD_A}", data={"outcome": "completed"}),
            _ev(315.0, "run_early_end", repo=REPO_MO, thread="T-early"),
            _ev(325.0, "run_early_end", repo=REPO_MO, thread="T-early"),
            # Daily relaunch cap (>= 2 failed ticket attempts on same day -> park)
            _ev(400.0, "ticket_started", repo=REPO_MO, ticket=70, attempt=1),
            _ev(410.0, "attempt_ended", actor="ticket", repo=REPO_MO, ticket=70, attempt=1, data={"status": "failed"}),
            _ev(420.0, "ticket_started", repo=REPO_MO, ticket=70, attempt=2),
            _ev(430.0, "attempt_ended", actor="ticket", repo=REPO_MO, ticket=70, attempt=2, data={"status": "failed"}),
            _ev(440.0, "ticket_started", repo=REPO_MO, ticket=70, attempt=3),
            _ev(441.0, "attempt_started", repo=REPO_MO, ticket=70, attempt=f"ticket:{REPO_MO}#70:a3", kind="build"),
            _ev(460.0, "attempt_ended", actor="coordq", attempt=f"ticket:{REPO_MO}#70:a3", data={"outcome": "failed"}),
        ]
        pl = reap.dead({"events": stream, "stall_ticks": {"pr:shyamsivakumar/mac-ops#99": 3}}, now=500.0)
        reasons = {r.run_id: (r.category, r.reason, r.action) for r in pl.runs}
        self.assertEqual(reasons[f"gate:{REPO_AT}#50:{HEAD_A}:retry2"], ("looping", "retry_loop", "park"))
        self.assertEqual(reasons[f"fix:{REPO_AT}#51:{HEAD_B}"], ("looping", "round_cap", "park"))
        self.assertEqual(reasons[f"fix:{REPO_MO}#52:{HEAD_A}"], ("looping", "early_end_loop", "park"))
        self.assertEqual(reasons[f"ticket:{REPO_MO}#70:a3"], ("looping", "relaunch_cap", "park"))
        self.assertEqual(reasons["pr:shyamsivakumar/mac-ops#99"], ("looping", "stall_cap", "park"))

        # Fixed-point convergence: feeding plan.events back yields 0 runs and 0 claims
        pl2 = reap.dead(stream + list(pl.events), now=500.0)
        self.assertEqual((pl2.runs, pl2.claims), ((), ()))

    def test_mid_wait_state_changes_partial_merge_and_journal_views(self) -> None:
        att = f"ticket:{REPO_MO}#80:a1"
        stream = [
            _claim(100.0, "acquire", "c80", REPO_MO, 80, att, 1000.0),
            _ev(101.0, "ticket_started", repo=REPO_MO, ticket=80, attempt=1, data={"taskType": "standard"}),
            _ev(102.0, "attempt_started", repo=REPO_MO, ticket=80, attempt=att, kind="build"),
            _ev(103.0, "launched", repo=REPO_MO, ticket=80, attempt=1, thread="T-80", kind="build"),
            _ev(200.0, "attempt_ended", actor="coordq", attempt=att, thread="T-80", data={"outcome": "completed"}),
            # Partial PR #801 merged (merge_watch emits merged, ticket follows with partial_merged 4s later)
            _ev(210.0, "merged", actor="merge_watch", repo=REPO_MO, ticket=80, pr=801, head=HEAD_A),
            _ev(214.0, "partial_merged", actor="ticket", repo=REPO_MO, ticket=80, pr=801, head=HEAD_A),
        ]
        # Mid-run (running at t=150): not dead, claim not freed
        self.assertEqual(reap.dead(stream[:4], now=150.0).runs, ())
        self.assertEqual(reap.dead(stream[:4], now=150.0).claims, ())
        # Right after partial_merged (t=250 < 214 + 300 grace): not dead yet
        self.assertEqual(reap.dead(stream, now=250.0).runs, ())
        # Past grace (t=550 > 214 + 300): partial PR keeps ticket open -> finished_without_pr + claim run_reaped!
        pl_past = reap.dead(stream, now=550.0)
        self.assertEqual([(r.run_id, r.category, r.reason, r.action) for r in pl_past.runs], [
            (att, "finished_no_pr", "finished_without_pr", "relaunch"),
        ])
        self.assertEqual([(c.claim_id, c.reason) for c in pl_past.claims], [("c80", "run_reaped")])
        # After appending plan.events (mid-wait convergence): empty!
        pl_after = reap.dead(stream + list(pl_past.events), now=550.0)
        self.assertEqual((pl_after.runs, pl_after.claims), ((), ()))

        # Interop with JournalState-style view objects (coordinator/v2/journal.py schema)
        fake_state = SimpleNamespace(
            runs={
                "r1": SimpleNamespace(run_id="r1", status="running", kind="gate", repo=REPO_MO, ticket=None, pr=5,
                                      head=HEAD_A, thread="T-r1", attempt="r1", started_ts=100.0, ended_ts=None, outcome=None, last_ts=100.0),
            },
            claims={
                (REPO_MO.lower(), 5): SimpleNamespace(claim_id="c-exp", repo=REPO_MO, ticket=5, owner="r1",
                                                      files=("a.py",), expires_at=200.0, action="acquire", thread="T-r1", pr=5, ts=100.0),
            },
            stale_claims={"c-stale": "pr_merged"},
            tickets={},
            open_prs={(REPO_MO, 5): SimpleNamespace(head=HEAD_B, ticket=None, last_ts=150.0)},
            merged_prs={},
            closed_prs={},
            unknown=({"index": 0, "event": "bad", "reason": "unknown_event"},),
        )
        pl_view = reap.dead(fake_state, now=250.0)
        self.assertEqual([(r.run_id, r.category, r.reason) for r in pl_view.runs], [("r1", "superseded", "head_moved")])
        self.assertEqual({(c.claim_id, c.reason) for c in pl_view.claims}, {("c-stale", "pr_merged"), ("c-exp", "lease_expired")})
        self.assertEqual(pl_view.unknown_count, 1)

    def test_bad_inputs_unknown_shapes_and_partial_failure(self) -> None:
        for bad_now in (float("nan"), float("inf"), -1.0, True, "100", None):
            with self.assertRaises(ValueError):
                reap.dead([], bad_now)  # type: ignore[arg-type]
        for bad_state in (None, 123, "bad", b"bytes", {"wrong": []}, {"events": "not-list"}):
            with self.assertRaises(ValueError):
                reap.dead(bad_state, 100.0)

        # Partial failure: 11 malformed/unknown rows mixed with 1 stuck run, 1 healthy run, 1 expired claim, 1 valid claim
        mixed = [
            "not-a-dict",
            {"ts": 10.0},                                                                  # missing_event
            {"event": "launched", "ts": float("nan")},                                     # bad_ts
            {"event": "launched", "ts": True},                                             # bad_ts
            {"event": "future_mystery_event", "ts": 10.0, "data": {}},                     # unknown_event
            {"event": "launched", "ts": 10.0, "data": "bad"},                              # bad_data
            {"event": "launched", "ts": 10.0, "pr": True, "data": {}},                     # bad_target_id
            {"event": "launched", "ts": 10.0, "repo": 123, "data": {}},                    # bad_field_type
            {"event": "launched", "ts": 10.0, "item": ["unhashable"], "data": {}},         # bad_identity
            {"event": "attempt_ended", "ts": 10.0, "data": {"status": ["bad"]}},           # bad_status
            {"event": "claim", "ts": 10.0, "repo": REPO_MO, "ticket": 1, "data": {"claim_id": "x", "action": []}},  # bad_claim_payload
            {"event": "run_reaped", "ts": 10.0, "data": {}},                               # bad_reap_payload
            # Valid stuck run (> 8100s) + healthy run (100s) + expired claim + live claim
            _ev(100.0, "attempt_started", repo=REPO_MO, ticket=1, attempt=f"ticket:{REPO_MO}#1:a1", kind="build"),
            _ev(8900.0, "attempt_started", repo=REPO_MO, ticket=2, attempt=f"ticket:{REPO_MO}#2:a1", kind="build"),
            _claim(100.0, "acquire", "c-old", REPO_MO, 3, "fix:a#3:1111111", 5000.0),
            _claim(8900.0, "acquire", "c-live", REPO_MO, 2, f"ticket:{REPO_MO}#2:a1", 9999.0),
        ]
        pl = reap.dead(iter(mixed), now=9000.0)
        self.assertEqual(pl.unknown_count, 12)
        self.assertEqual(
            [u["reason"] for u in pl.unknown],
            ["not_a_mapping", "missing_event", "bad_ts", "bad_ts", "unknown_event", "bad_data",
             "bad_target_id", "bad_field_type", "bad_identity", "bad_status", "bad_claim_payload", "bad_reap_payload"],
        )
        self.assertEqual(pl.run_ids, (f"ticket:{REPO_MO}#1:a1",))
        self.assertEqual([(c.claim_id, c.reason) for c in pl.claims], [("c-old", "lease_expired")])

    def test_multi_value_interleaved_repos_prs_and_claims(self) -> None:
        stream = [
            # Repo 1 PR 10: gate on HEAD_A superseded immediately by HEAD_B
            _ev(100.0, "attempt_started", repo=REPO_MO, pr=10, head=HEAD_A, attempt=f"gate:{REPO_MO}#10:{HEAD_A}", kind="gate"),
            _ev(120.0, "pr_updated", repo=REPO_MO, pr=10, head=HEAD_B),
            # Repo 2 PR 10: gate on HEAD_A still valid (different repo!)
            _ev(100.0, "attempt_started", repo=REPO_AT, pr=10, head=HEAD_A, attempt=f"gate:{REPO_AT}#10:{HEAD_A}", kind="gate"),
            # Repo 3 ticket 5: claim freed by ticket_closed; Repo 2 PR 20: claim freed by coordq item thread_completed
            _claim(100.0, "acquire", "c-tnr", REPO_TNR, 5, f"ticket:{REPO_TNR}#5:a1", 5000.0),
            _ev(110.0, "ticket_closed", repo=REPO_TNR, ticket=5),
            _claim(100.0, "acquire", "c-at20", REPO_AT, 20, f"fix:{REPO_AT}#20:{HEAD_A} (coordq #777)", 5000.0),
            _ev(105.0, "attempt_ended", actor="coordq", item=777, attempt=f"fix:{REPO_AT}#20:{HEAD_A}:retry1", data={"outcome": "failed"}),
            # Superseded claim on Repo 1 ticket 9
            _claim(100.0, "acquire", "c-sup1", REPO_MO, 9, f"ticket:{REPO_MO}#9:a1", 5000.0),
            _claim(115.0, "acquire", "c-sup2", REPO_MO, 9, f"ticket:{REPO_MO}#9:a2", 5000.0),
        ]
        pl = reap.dead(iter(stream), now=130.0)
        self.assertEqual([(r.run_id, r.category, r.reason) for r in pl.runs], [
            (f"gate:{REPO_MO}#10:{HEAD_A}", "superseded", "head_moved"),
        ])
        self.assertEqual({(c.claim_id, c.reason) for c in pl.claims}, {
            ("c-tnr", "ticket_closed"),
            ("c-at20", "thread_completed"),
            ("c-sup1", "superseded"),
        })


class V2ReapReplay20261205Tests(unittest.TestCase):
    def test_replay_2026_12_05_flags_old_harness_releases_and_claims(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        summary = replay_dec5(jpath)

        self.assertGreater(summary["dec_rows"], 30000)
        self.assertGreater(summary["day_rows"], 3000)
        self.assertEqual(summary["unknown_count"], 0)

        # 1. Both turn_cap.py cap-hit runs on 2026-12-05 flagged right in the old-harness window (09:42Z..10:53Z)
        by_id_1050 = summary["by_id_1050"]
        self.assertIn("tnr:tf2", by_id_1050)  # type: ignore[operator]
        self.assertEqual(by_id_1050["tnr:tf2"].category, "no_progress")  # type: ignore[index]
        self.assertEqual(by_id_1050["tnr:tf2"].reason, "backstop_timeout")  # type: ignore[index]

        fix_763 = "fix:shyamsivakumar/alpha-agent#763:ae3687a15d2b5cc042b7eb5c16f3b1004dc21919"
        self.assertIn(fix_763, by_id_1050)  # type: ignore[operator]
        self.assertEqual(by_id_1050[fix_763].category, "no_progress")  # type: ignore[index]

        first = summary["first_flagged"]
        tnr_first = first["tnr:tf2"]  # type: ignore[index]
        self.assertIsNotNone(tnr_first)
        # Old turn_cap hit 09:42Z, coordq interrupted 10:53:05Z -> flagged at 10:02Z (within 20m of turn_cap)
        self.assertLessEqual(abs(tnr_first[0] - _utc_ts(2026, 12, 5, 9, 42, 0)), 25 * 60)
        fix_first = first[fix_763]  # type: ignore[index]
        self.assertIsNotNone(fix_first)
        self.assertEqual((fix_first[1], fix_first[2]), ("superseded", "head_moved"))

        # 2. Both idle-after-nudge finished-without-PR builder runs on 2026-12-05 flagged at ~same time
        plan_1913 = summary["plan_1913"]
        r1913 = next((r for r in plan_1913.runs if r.run_id == f"ticket:{REPO_MO}#1913:a1"), None)  # type: ignore[attr-defined]
        self.assertIsNotNone(r1913)
        self.assertEqual((r1913.category, r1913.reason, r1913.action), ("finished_no_pr", "finished_without_pr", "relaunch"))  # type: ignore[union-attr]
        self.assertTrue(any(c.ticket == 1913 and c.reason == "run_reaped" for c in plan_1913.claims))  # type: ignore[attr-defined]

        plan_1911 = summary["plan_1911"]
        r1911 = next((r for r in plan_1911.runs if r.run_id == f"ticket:{REPO_MO}#1911:a3"), None)  # type: ignore[attr-defined]
        self.assertIsNotNone(r1911)
        self.assertEqual((r1911.category, r1911.reason, r1911.action), ("finished_no_pr", "finished_without_pr", "relaunch"))  # type: ignore[union-attr]

        # 3. All 4 retry/drop loops on 2026-12-05 caught as looping/retry_loop
        loops = summary["loop_checks"]
        self.assertTrue(any(r.category == "looping" and r.reason == "retry_loop" and r.pr == 761 for r in loops["alpha761_c59a"].runs))  # type: ignore[index]
        self.assertTrue(any(r.category == "looping" and r.reason == "retry_loop" and r.pr == 761 for r in loops["alpha761_1114"].runs))  # type: ignore[index]
        self.assertTrue(any(r.category == "looping" and r.reason == "retry_loop" and r.pr == 756 for r in loops["alpha756_2def"].runs))  # type: ignore[index]
        self.assertTrue(any(r.category == "looping" and r.reason == "retry_loop" and r.pr == 731 for r in loops["alpha731_6ab5"].runs))  # type: ignore[index]

        # 4. 100% claim-release parity on 2026-12-05 pr_merged & thread_completed + Dec 1-5 lease_expired
        self.assertEqual(summary["pm_tot"], 15)
        self.assertEqual(summary["pm_ok"], summary["pm_tot"])
        self.assertEqual(summary["tc_tot"], 15)
        self.assertEqual(summary["tc_ok"], summary["tc_tot"])
        self.assertGreater(summary["le_tot"], 20)
        self.assertEqual(summary["le_ok"], summary["le_tot"])

        # 5. Zero false positives across all 164 normally-completed 2026-12-05 runs
        self.assertGreater(summary["completed_total"], 100)
        self.assertEqual(summary["fp_no_progress"], [])

        # 6. Fixed-point convergence at EOD
        self.assertGreater(summary["eod_runs"], 0)
        self.assertEqual(summary["eod_after_runs"], 0)
        self.assertEqual(summary["eod_after_claims"], 0)


if __name__ == "__main__":
    unittest.main()
