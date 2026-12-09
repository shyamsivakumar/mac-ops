"""Proof tests and 2026-12-05 / 2026-12-06 journal replay for coordinator/v2/start.py (Refs #2117)."""
from __future__ import annotations

import ast
import datetime
import gzip
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from typing import Any

from coordinator.v2 import start

ROOT = Path(__file__).resolve().parents[1]
START_PATH = ROOT / "coordinator" / "v2" / "start.py"
SNAPSHOT_JOURNAL = ROOT / "evidence" / "MO-2117" / "journal-2026-12-05-06.jsonl.gz"
REPO = "shyamsivakumar/mac-ops"
REPO_AT = "shyamsivakumar/alpha-agent"
REPO_IOS = "shyamsivakumar/scripture-scroll"
HEAD_A = "a" * 40

STAGE2_LOOSE_MERGED_31: tuple[int, ...] = (
    1992, 1999, 2006, 2011, 2022, 2025, 2026, 2027, 2029, 2036, 2037,
    2038, 2039, 2040, 2046, 2047, 2049, 2050, 2056, 2057, 2059, 2060,
    2066, 2068, 2069, 2070, 2076, 2077, 2078, 2086, 2087,
)


def resolve_journal_path() -> Path:
    return SNAPSHOT_JOURNAL


def _full_body(*, blocked_by: str = "None.", scope_in: str = "- `coordinator/v2/start.py`", extra: str = "") -> str:
    return (
        "## Goal and why\nBuild pure start readiness.\n\n"
        "## Context\nOld ticket start and refill.\n\n"
        f"## Scope and non-goals\nIn:\n{scope_in}\nOut:\n- old harness\n\n"
        "## Design fit\nPure function in v2.\n\n"
        f"## Blocked by\n{blocked_by}\n\n"
        "## Acceptance and proof\nReplays Dec 5 and Dec 6.\n\n"
        "## CI\nfast check.\n\n"
        "## Must not cause\nAny I/O.\n\n"
        "## Data/secrets and stop conditions\nNo secrets.\n\n"
        "## Rollback\nDelete the file.\n\n"
        "## Gate\nSol.\n\n"
        f"## Finish\nRefs #1.{extra}\n"
    )


def _cand(num: int, *, repo: str = REPO, title: str | None = None, labels: list[str] | None = None,
          body: str | None = None, **kw: Any) -> dict[str, Any]:
    prefix = "MO" if repo == REPO else ("AT" if repo == REPO_AT else "STS")
    rec: dict[str, Any] = {
        "repo": repo,
        "number": num,
        "state": "OPEN",
        "title": title if title is not None else f"{prefix}-{num} · Sample ticket",
        "labels": labels if labels is not None else ["stage:todo", "type:standard", "priority:1"],
        **kw,
    }
    if body is not None:
        rec["body"] = body
    elif "omit_body" not in kw:
        rec["body"] = _full_body(scope_in=f"- `coordinator/v2/mod_{num}.py`")
    rec.pop("omit_body", None)
    return rec


def replay_days(path: Path) -> dict[str, Any]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    full_res = start.ready(rows)

    # 1. Full-candidate-pool replay on 2026-12-05 and 2026-12-06 (never restricted to the historical winner)
    dec5_ts = datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc).timestamp()
    day_summaries: dict[str, dict[str, Any]] = {}
    for day in ("2026-12-05", "2026-12-06"):
        starts_day = [
            (i, r) for i, r in enumerate(rows)
            if isinstance(r.get("ts"), (int, float))
            and datetime.datetime.fromtimestamp(r["ts"], datetime.timezone.utc).strftime("%Y-%m-%d") == day
            and r.get("event") == "ticket_started"
        ]
        agreed = 0
        max_pool = 0
        false_missing_type_starts: list[tuple[int, int]] = []
        diffs: list[dict[str, Any]] = []
        for idx, r in starts_day:
            repo, tnum, ts = r["repo"], r["ticket"], r["ts"]
            cut = idx
            for j in range(idx - 1, max(-1, idx - 30), -1):
                prev = rows[j]
                p_ts = prev.get("ts")
                if not isinstance(p_ts, (int, float)) or (ts - p_ts) > 15.0:
                    break
                if prev.get("repo") == repo and prev.get("ticket") == tnum and prev.get("event") in (
                    "claim", "assigned", "enqueued", "attempt_ended",
                ):
                    cut = j
            pool_keys = sorted({
                (e["repo"], e["ticket"])
                for e in rows[:cut]
                if isinstance(e.get("ts"), (int, float)) and e["ts"] >= dec5_ts
                and e.get("repo") == repo and isinstance(e.get("ticket"), int)
                and e.get("event") in ("ticket_opened", "merged")
            })
            max_pool = max(max_pool, len(pool_keys))
            cands = [{"repo": rk, "ticket": tk} for rk, tk in pool_keys]
            res = start.ready({"events": rows[:cut], "candidates": cands, "now": ts - 0.1})
            started_keys = {(c.repo, c.ticket) for c in res.start}
            for c in res.start:
                if c.ticket in STAGE2_LOOSE_MERGED_31 or c.ticket == 1964:
                    false_missing_type_starts.append((idx, c.ticket))
            if (repo, tnum) in started_keys:
                agreed += 1
            else:
                ref = next((x for x in res.refused if (x.repo, x.ticket) == (repo, tnum)), None)
                cls = (
                    "old_bug_loose_requeue_loop"
                    if (repo, tnum) == (REPO, 1912) and r.get("attempt") in (5, 6)
                    else "old_harness_unlogged_restart_comment"
                    if (repo, tnum) == (REPO, 2094) and r.get("attempt") == 3
                    else "new_bug"
                )
                diffs.append({
                    "repo": repo, "ticket": tnum, "attempt": r.get("attempt"),
                    "reason": ref.reason if ref else None, "class": cls,
                })
        day_summaries[day] = {
            "total": len(starts_day), "agreed": agreed, "max_pool": max_pool,
            "false_missing_type_starts": false_missing_type_starts, "diffs": diffs,
        }

    # 2. Chronological pass-by-pass replay over actual 2026-12-06 journal pass boundaries (03:00Z..14:00Z)
    dec6_start = datetime.datetime(2026, 12, 6, 0, 0, tzinfo=datetime.timezone.utc).timestamp()
    t0 = datetime.datetime(2026, 12, 6, 3, 0, tzinfo=datetime.timezone.utc).timestamp()
    t1 = datetime.datetime(2026, 12, 6, 14, 0, tzinfo=datetime.timezone.utc).timestamp()
    dec6_rows = [r for r in rows if isinstance(r.get("ts"), (int, float)) and dec6_start <= r["ts"] <= t1]
    pass_ts: list[float] = []
    last_p = 0.0
    for r in dec6_rows:
        ts = r["ts"]
        if ts >= t0 and r.get("event") == "slots" and ts - last_p >= 180.0:
            pass_ts.append(ts)
            last_p = ts

    stream: list[dict[str, Any]] = []
    cursor = 0
    refusal_logs: dict[int, int] = {}
    first_refusal_pass: dict[int, int] = {}
    park_actions: dict[int, list[start.ParkAction]] = {}
    park_pass: dict[int, int] = {}
    post_park_events: dict[int, int] = {}
    for pno, pts in enumerate(pass_ts, 1):
        while cursor < len(dec6_rows) and dec6_rows[cursor]["ts"] <= pts:
            stream.append(dec6_rows[cursor])
            cursor += 1
        res = start.ready({"events": stream, "now": pts, "pass_no": pno})
        for ev in res.events:
            t_ev = ev.get("ticket")
            if ev["event"] == "start_refused" and isinstance(t_ev, int):
                if t_ev in park_pass:
                    post_park_events[t_ev] = post_park_events.get(t_ev, 0) + 1
                refusal_logs[t_ev] = refusal_logs.get(t_ev, 0) + 1
                first_refusal_pass.setdefault(t_ev, pno)
            elif ev["event"] == "ticket_parked" and isinstance(t_ev, int) and t_ev in park_pass:
                post_park_events[t_ev] = post_park_events.get(t_ev, 0) + 1
        for pa in res.parked:
            park_actions.setdefault(pa.ticket, []).append(pa)
            park_pass.setdefault(pa.ticket, pno)
        stream.extend(res.events)

    return {
        "total_rows": len(rows),
        "unknown_shapes": len(full_res.unknown),
        "days": day_summaries,
        "chronological_passes": len(pass_ts),
        "refusal_logs": refusal_logs,
        "first_refusal_pass": first_refusal_pass,
        "park_actions": park_actions,
        "park_pass": park_pass,
        "post_park_events": post_park_events,
    }


class V2StartConstraintsTests(unittest.TestCase):
    def test_stdlib_only_and_zero_io(self) -> None:
        source = START_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "coordinator.v2", "datetime", "math", "posixpath", "re", "typing"}
        imported: set[str] = set()
        forbidden_calls = {"open", "exec", "eval", "__import__", "compile"}
        bad_calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
                bad_calls.append(node.func.id)
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")
        self.assertEqual(bad_calls, [], f"forbidden I/O or dynamic calls: {bad_calls}")


class V2StartRulesTests(unittest.TestCase):
    def test_template_completeness_evidence_and_ticket_opened_body(self) -> None:
        ok = start.ready({"candidates": [_cand(1)]})
        self.assertEqual([(c.repo, c.ticket, c.attempt) for c in ok.start], [(REPO, 1, 1)])
        self.assertEqual(ok.refused, ())

        # Missing section refused
        missing = start.ready({"candidates": [_cand(2, body="## Goal and why\nOnly one section.\n")]})
        self.assertEqual(missing.start, ())
        self.assertEqual(missing.refused[0].category, "template")
        self.assertIn("Context (missing)", missing.refused[0].reason)

        # HTML-comment-only section is empty
        empty_body = _full_body().replace("Old ticket start and refill.", "<!-- placeholder -->")
        empty = start.ready({"candidates": [_cand(3, body=empty_body)]})
        self.assertEqual(empty.refused[0].category, "template")
        self.assertIn("Context (empty)", empty.refused[0].reason)

        # Canonical heading/label variant accepted
        canon_body = _full_body().replace("## Data/secrets and stop conditions", "**Data, secrets, stop conditions**:")
        canon = start.ready({"candidates": [_cand(4, body=canon_body)]})
        self.assertEqual([c.ticket for c in canon.start], [4])

        # Candidate with neither body nor affirmative template_ok is refused
        no_evidence = start.ready({"candidates": [_cand(5, omit_body=True)]})
        self.assertEqual(no_evidence.start, ())
        self.assertEqual(no_evidence.refused[0].category, "template")
        # Affirmative template_ok=True allows bodyless candidate
        with_ok = start.ready({"candidates": [_cand(6, omit_body=True, template_ok=True)]})
        self.assertEqual([c.ticket for c in with_ok.start], [6])
        # ticket_opened carrying an incomplete body validates that body (never blindly trusts template_ok)
        ev_bad_body = [{"event": "ticket_opened", "repo": REPO, "ticket": 7, "ts": 10.0,
                        "data": {"key": "MO-7", "labels": ["stage:todo", "type:standard"], "body": "## Goal and why\nIncomplete.\n"}}]
        bad_open = start.ready(ev_bad_body)
        self.assertEqual(bad_open.start, ())
        self.assertEqual(bad_open.refused[0].category, "template")

    def test_labels_hold_closed_key_and_non_ascii_priority(self) -> None:
        cfg = {"labels": {"builder": ["neon", "sol"], "reviewer": ["astra-sub"]}}
        cases = [
            (_cand(10, state="CLOSED", labels=["stage:hold"]), "hold"),
            (_cand(11, state="CLOSED"), "closed"),
            (_cand(12, title="Missing key title"), "key"),
            (_cand(13, title="AT-13 · Wrong repo key"), "key"),
            (_cand(14, labels=["stage:todo", "priority:1"]), "type_label"),
            (_cand(15, labels=["stage:todo", "type:standard", "type:risky"]), "type_label"),
            (_cand(16, labels=["stage:todo", "type:bogus"]), "type_label"),
            (_cand(17, labels=["type:standard"]), "stage_label"),
            (_cand(18, labels=["stage:started", "type:standard"]), "stage_label"),
            (_cand(19, labels=["stage:todo", "type:standard", "priority:1", "priority:2"]), "label"),
            (_cand(20, labels=["stage:todo", "type:standard", "priority:9"]), "label"),
            (_cand(21, labels=["stage:todo", "type:standard", "builder:unknown-x"]), "label"),
            (_cand(22, labels=["stage:todo", "type:standard", "reviewer:unknown-y"]), "label"),
            (_cand(24, labels=["stage:todo", "type:standard", "priority:\u00b2"]), "label"),
        ]
        res = start.ready({"candidates": [c for c, _ in cases], "config": cfg})
        self.assertEqual(res.start, ())
        got = {r.ticket: r.category for r in res.refused}
        for c, expected_cat in cases:
            self.assertEqual(got.get(c["number"]), expected_cat, f"ticket #{c['number']} mismatch")

        # Legacy builder aliases allowed; nested list in configured type labels fails safe via unknown
        legacy = start.ready({"candidates": [_cand(23, labels=["stage:todo", "type:standard", "builder:router"])], "config": cfg})
        self.assertEqual([c.ticket for c in legacy.start], [23])
        bad_cfg = start.ready({"candidates": [_cand(25)], "config": {"labels": {"type": [["standard"]]}}})
        self.assertTrue(any(u["reason"] == "bad_label_type" for u in bad_cfg.unknown))

    def test_pull_guard_case_normalization_partial_docs_restart_and_loose(self) -> None:
        # Uppercase state="OPEN" and state="merged" without separate merged=True flag both block!
        open_upper = {"repo": REPO, "number": 100, "ticket": 30, "state": "OPEN", "createdAt": "2026-12-06T01:00:00Z"}
        merged_state_only = {"repo": REPO, "number": 101, "ticket": 31, "state": "merged", "mergedAt": "2026-12-06T01:00:00Z"}
        partial_pr = {"repo": REPO, "number": 102, "ticket": 32, "state": "MERGED", "partial": True}
        docs_pr = {"repo": REPO, "number": 103, "ticket": 33, "state": "MERGED", "files": ["docs/plan.md", "evidence/MO-33/runs.md"]}
        rule_md_pr = {"repo": REPO, "number": 104, "ticket": 34, "state": "MERGED", "files": [".agents/skills/x/SKILL.md"]}
        docs_closed_pr = {"repo": REPO, "number": 105, "ticket": 35, "state": "MERGED", "files": ["docs/a.md"]}
        restarted_pr = {"repo": REPO, "number": 106, "ticket": 36, "state": "MERGED", "mergedAt": "2026-12-06T01:00:00Z"}
        loose_pr = {"repo": REPO, "number": 107, "ticket": 37, "state": "MERGED", "loose_fail": True}

        cands = [
            _cand(30), _cand(31), _cand(32), _cand(33), _cand(34),
            _cand(35, comments=[{"body": "VERDICT: PASS. Merged via #105."}]),
            _cand(36, comments=[{"body": "Coordinator: redo this ticket after merge.", "createdAt": "2026-12-06T02:00:00Z"}]),
            _cand(37),
            # Candidate-attached PR with uppercase OPEN and state="merged" without merged flag
            _cand(38, pulls=[{"number": 108, "state": "OPEN"}]),
            _cand(39, pulls=[{"number": 109, "state": "merged"}]),
        ]
        res = start.ready({"candidates": cands, "prs": [open_upper, merged_state_only, partial_pr, docs_pr, rule_md_pr, docs_closed_pr, restarted_pr, loose_pr]})
        self.assertEqual([c.ticket for c in res.start], [32, 33, 36, 37])
        self.assertEqual({r.ticket: r.category for r in res.refused}, {
            30: "open_pr", 31: "already_merged", 34: "already_merged", 35: "already_merged",
            38: "open_pr", 39: "already_merged",
        })

    def test_blockers_approval_stacking_and_unresolved_refs(self) -> None:
        evs = [{"event": "ticket_closed", "repo": REPO, "ticket": 400, "ts": 10.0, "data": {}}]
        cands = [
            _cand(40, blockedBy={"totalCount": 1, "nodes": [{"number": 401, "state": "OPEN", "repository": {"nameWithOwner": REPO}}]}),
            _cand(41, blockedBy={"totalCount": 1, "nodes": [{"number": 400, "state": "OPEN", "repository": {"nameWithOwner": REPO}}]}),
            _cand(42, body=_full_body(blocked_by="#402", scope_in="- `coordinator/v2/mod_42.py`")),
            _cand(43, body=_full_body(blocked_by="None.\n<details>\n## Blocked by\n#402\n</details>", scope_in="- `coordinator/v2/mod_43.py`")),
            _cand(44, body=_full_body(extra="\nBuild only after Shyam approval.", scope_in="- `coordinator/v2/mod_44.py`")),
            _cand(45, body=_full_body(extra="\nBuild only after Shyam approval.", scope_in="- `coordinator/v2/mod_45.py`"), comments=[{"body": "VERDICT: PASS"}]),
            _cand(46, body=_full_body(blocked_by="#403", scope_in="- `coordinator/v2/mod_46.py`")),
            # Stackable #403 PLUS unresolved MO-999 must NOT allow stacking!
            _cand(47, body=_full_body(blocked_by="#403 and MO-999", scope_in="- `coordinator/v2/mod_47.py`")),
            # OPEN blocker node with number but no repository or url must still block!
            _cand(48, blockedBy={"totalCount": 1, "nodes": [{"number": 409, "state": "OPEN"}]}),
        ]
        stack_pr = {
            "repo": REPO, "number": 900, "ticket": 403, "state": "OPEN", "draft": False,
            "base": "main", "branch": "mo403-base", "head": HEAD_A,
            "body": f"Refs #403\nBuilder check: PASS {HEAD_A}\n",
        }
        res = start.ready({"events": evs, "candidates": cands, "prs": [stack_pr]})
        self.assertEqual([c.ticket for c in res.start], [41, 43, 45, 46])
        stacked = next(c for c in res.start if c.ticket == 46)
        self.assertEqual((stacked.stack_ref, stacked.stacked_on), ("origin/mo403-base", f"900:{HEAD_A}"))
        self.assertEqual({r.ticket: r.category for r in res.refused}, {
            40: "blocked", 42: "blocked", 44: "approval_required", 47: "blocked", 48: "blocked",
        })

    def test_claim_overlap_narrowing_learned_lease_batch_and_hot_files(self) -> None:
        evs = [
            {"event": "claim_lease_learned", "ts": 5.0, "data": {"limits": {"standard": 100.0}}},
            {"event": "claim", "repo": REPO, "ticket": 500, "ts": 100.0,
             "data": {"action": "acquire", "claim_id": "c1", "files": ["coordinator/bin/learner.py::fn1"], "expires_at": 500.0}},
            # No expires_at and no lease -> uses learned standard lease (100s), so expired at now=200.0!
            {"event": "ticket_opened", "repo": REPO, "ticket": 501, "ts": 5.0,
             "data": {"key": "MO-501", "labels": ["stage:todo", "type:standard"]}},
            {"event": "claim", "repo": REPO, "ticket": 501, "ts": 50.0,
             "data": {"action": "acquire", "claim_id": "c2", "files": ["coordinator/bin/expired.py"]}},
        ]
        cands = [
            _cand(50, scope=["coordinator/bin/learner.py", "coordinator/bin/learner.py::fn2"]),
            _cand(51, scope=["coordinator/bin/learner.py::fn1"]),
            _cand(52, scope=["coordinator/bin/expired.py"]),
            _cand(53, labels=["stage:todo", "type:standard", "priority:1"], scope=["coordinator/v2/shared.py"]),
            _cand(54, labels=["stage:todo", "type:standard", "priority:2"], scope=["coordinator/v2/shared.py"]),
            _cand(55, scope=["coordinator/v2/tick.py"]),
        ]
        hot_pr = {"repo": REPO, "number": 888, "ticket": 599, "state": "OPEN", "files": ["coordinator/v2/tick.py"]}
        res = start.ready({"events": evs, "candidates": cands, "prs": [hot_pr], "now": 200.0})
        self.assertEqual([c.ticket for c in res.start], [50, 52, 53])
        self.assertEqual({r.ticket: r.category for r in res.refused}, {51: "claim_overlap", 54: "claim_overlap", 55: "hot_file"})

    def test_delayed_attempt1_end_caps_zero_bool_and_state_runs(self) -> None:
        # Delayed attempt 1 completion MUST NOT clear active attempt 2
        evs = [
            {"event": "ticket_started", "repo": REPO, "ticket": 60, "attempt": 1, "ts": 100.0, "data": {}},
            {"event": "attempt_started", "repo": REPO, "ticket": 60, "attempt": f"ticket:{REPO}#60:a1", "item": 1001, "thread": "T-1", "ts": 101.0, "data": {}},
            {"event": "ticket_started", "repo": REPO, "ticket": 60, "attempt": 2, "ts": 150.0, "data": {}},
            {"event": "attempt_started", "repo": REPO, "ticket": 60, "attempt": f"ticket:{REPO}#60:a2", "item": 1002, "thread": "T-2", "ts": 151.0, "data": {}},
            {"event": "job_ended", "repo": REPO, "ticket": 60, "attempt": f"ticket:{REPO}#60:a1", "item": 1001, "thread": "T-1", "ts": 160.0, "data": {"outcome": "finished"}},
        ]
        still_active = start.ready({"events": evs, "candidates": [_cand(60)], "now": 170.0})
        self.assertEqual(still_active.start, ())
        self.assertEqual(still_active.refused[0].category, "active")
        # Ending attempt 2 clears active state
        evs.append({"event": "job_ended", "repo": REPO, "ticket": 60, "attempt": f"ticket:{REPO}#60:a2", "ts": 180.0, "data": {"outcome": "finished"}})
        cleared = start.ready({"events": evs, "candidates": [_cand(60)], "now": 190.0})
        self.assertEqual([c.ticket for c in cleared.start], [60])

        # max_starts_per_pass=0 starts 0 tickets; bool fails closed; maxBuilders=True rejected
        zero_cap = start.ready({"candidates": [_cand(61)], "max_starts_per_pass": 0})
        self.assertEqual(zero_cap.start, ())
        self.assertEqual(zero_cap.refused[0].category, "load")
        bool_pass = start.ready({"candidates": [_cand(61)], "max_starts_per_pass": True})
        self.assertEqual(bool_pass.start, ())
        self.assertTrue(any(u["reason"] == "bad_max_starts_per_pass" for u in bool_pass.unknown))
        bool_mb = start.ready({"candidates": [_cand(61)], "max_builders": {REPO: True}})
        self.assertEqual(bool_mb.start, ())
        self.assertEqual(bool_mb.refused[0].category, "unreadable_state")
        self.assertTrue(any(u["reason"] == "bad_max_builders" for u in bool_mb.unknown))

        # State object exposing .events and .runs blocks active ticket
        st_obj = SimpleNamespace(
            events=[],
            candidates=[_cand(62)],
            runs=[{"repo": REPO, "ticket": 62, "attempt": f"ticket:{REPO}#62:a1", "status": "running", "ts": 100.0}],
            now=120.0,
        )
        obj_res = start.ready(st_obj)
        self.assertEqual(obj_res.start, ())
        self.assertEqual(obj_res.refused[0].category, "active")

        # Load, paused repo, slots, attempt cap
        high_load = start.ready({"candidates": [_cand(63, repo=REPO_IOS), _cand(64)], "load5": 42.0})
        self.assertEqual({r.ticket: r.category for r in high_load.refused}, {63: "paused", 64: "load"})
        throttled = start.ready({"candidates": [_cand(64), _cand(65)], "load1": 24.0, "live_builders": 2})
        self.assertEqual([c.ticket for c in throttled.start], [64])
        self.assertEqual(throttled.refused[0].category, "load")
        att_cap = start.ready({"candidates": [_cand(66, attempts=3)], "enforce_attempt_cap": True})
        self.assertEqual(att_cap.refused[0].category, "attempts_cap")


class V2StartLivenessAndFailurePathsTests(unittest.TestCase):
    def test_liveness_dedupe_adjacent_streak_gap_reset_and_unrelated_update(self) -> None:
        broken = _cand(70, labels=["stage:todo", "priority:1"])
        stream: list[dict[str, Any]] = []

        # Pass 1: logged ONCE
        r1 = start.ready({"events": stream, "candidates": [broken], "pass_no": 1})
        self.assertEqual((r1.refused[0].log, r1.refused[0].consecutive, r1.refused[0].park), (True, 1, False))
        self.assertEqual([e["event"] for e in r1.events], ["start_refused"])
        stream.extend(r1.events)

        # Same-pass idempotency
        r1_dup = start.ready({"events": stream, "candidates": [broken], "pass_no": 1})
        self.assertEqual((r1_dup.refused[0].log, r1_dup.refused[0].consecutive, r1_dup.refused[0].park), (False, 1, False))
        self.assertEqual(r1_dup.events, ())

        # Non-adjacent gap (pass 1 -> pass 11): resets streak to 1, NEVER jumps to 11 or parks!
        r_gap = start.ready({"events": stream, "candidates": [broken], "pass_no": 11})
        self.assertEqual((r_gap.refused[0].log, r_gap.refused[0].consecutive, r_gap.refused[0].park), (True, 1, False))
        self.assertEqual(r_gap.parked, ())

        # Unrelated ticket_updated (no label/body/state change) preserves streak!
        stream.append({"event": "ticket_updated", "repo": REPO, "ticket": 70, "ts": 20.0, "data": {"assignee": "alice"}})

        # Pass 2: adjacent to pass 1 -> consecutive=2, NO second start_refused log, emits compact pass checkpoint
        r2 = start.ready({"events": stream, "candidates": [broken], "pass_no": 2})
        self.assertEqual((r2.refused[0].log, r2.refused[0].consecutive, r2.refused[0].park), (False, 2, False))
        self.assertEqual([e["event"] for e in r2.events], ["start_pass"])
        self.assertEqual(r2.parked, ())
        stream.extend(r2.events)

        # Pass 3: adjacent to pass 2 -> consecutive=3, parked ONCE with label + comment, NO second start_refused
        r3 = start.ready({"events": stream, "candidates": [broken], "pass_no": 3})
        self.assertEqual((r3.refused[0].log, r3.refused[0].consecutive, r3.refused[0].park), (False, 3, True))
        self.assertEqual(len(r3.parked), 1)
        self.assertEqual(r3.parked[0].label, start.PARK_LABEL)
        self.assertIn("missing type label", r3.parked[0].comment)
        self.assertEqual([e["event"] for e in r3.events], ["ticket_parked"])
        stream.extend(r3.events)

        # Passes 4..8: parked, ZERO events of any kind, ZERO park actions
        for pno in range(4, 9):
            rn = start.ready({"events": stream, "candidates": [broken], "pass_no": pno})
            self.assertEqual((rn.refused[0].category, rn.refused[0].log, rn.refused[0].park), ("parked", False, False))
            self.assertEqual(rn.parked, ())
            self.assertEqual(rn.events, ())

        # Transient load refusal deduplicates logs without parking healthy tickets
        healthy = _cand(71)
        lstream: list[dict[str, Any]] = []
        for pno in range(1, 5):
            rl = start.ready({"events": lstream, "candidates": [healthy], "load5": 45.0, "pass_no": pno})
            self.assertEqual((rl.refused[0].category, rl.refused[0].park), ("load", False))
            self.assertEqual(rl.parked, ())
            lstream.extend(rl.events)
        self.assertEqual([c.ticket for c in start.ready({"events": lstream, "candidates": [healthy], "load5": 4.0, "pass_no": 5}).start], [71])

    def test_failure_path_mid_wait_state_change(self) -> None:
        c = _cand(80, body=_full_body(blocked_by="#800"))
        self.assertEqual(start.ready({"candidates": [c]}).refused[0].category, "blocked")
        evs = [{"event": "ticket_closed", "repo": REPO, "ticket": 800, "ts": 50.0, "data": {}}]
        self.assertEqual([x.ticket for x in start.ready({"events": evs, "candidates": [c]}).start], [80])

        c2 = _cand(81, scope=["coordinator/v2/a.py"])
        cl_acq = {"event": "claim", "repo": REPO, "ticket": 801, "ts": 10.0,
                  "data": {"action": "acquire", "claim_id": "c-mid", "files": ["coordinator/v2/a.py"], "expires_at": 900.0}}
        self.assertEqual(start.ready({"events": [cl_acq], "candidates": [c2], "now": 20.0}).refused[0].category, "claim_overlap")
        cl_rel = {"event": "claim_released", "repo": REPO, "ticket": 801, "ts": 30.0, "data": {"claim_id": "c-mid"}}
        self.assertEqual([x.ticket for x in start.ready({"events": [cl_acq, cl_rel], "candidates": [c2], "now": 35.0}).start], [81])

        parked_evs = [{"event": "ticket_parked", "repo": REPO, "ticket": 82, "ts": 10.0, "data": {"reason": "missing type label"}}]
        fixed = _cand(82, labels=["stage:todo", "type:standard", "priority:1"])
        self.assertEqual([x.ticket for x in start.ready({"events": parked_evs, "candidates": [fixed]}).start], [82])
        still_labeled = _cand(82, labels=["stage:todo", "type:standard", "stage:parked"])
        self.assertEqual(start.ready({"events": parked_evs, "candidates": [still_labeled]}).refused[0].category, "parked")

    def test_failure_path_bad_input_unreadable_history_and_unknown_event_shapes(self) -> None:
        # Unreadable events stream fails closed even when explicit valid candidates are supplied!
        bad_with_cand = start.ready({"events": "not-an-iterable-stream", "candidates": [_cand(89)]})
        self.assertEqual(bad_with_cand.start, ())
        self.assertEqual([u["reason"] for u in bad_with_cand.unknown], ["bad_events"])

        for bad_state in (None, 42, "not-events", b"bytes", {"now": float("nan")}, {"now": True},
                          {"pass_no": 0}, {"load": float("inf")}, {"load5": True}):
            res = start.ready(bad_state)
            self.assertEqual(res.start, ())
            self.assertGreaterEqual(len(res.unknown), 1, f"expected unknown entry for {bad_state!r}")

        # Malformed claim in REPO_AT withholds REPO_AT starts (unreadable_state) while unrelated REPO still starts!
        bad_events: list[Any] = [
            "not-a-dict",
            None,
            {"event": 123},
            {"event": "ticket_opened", "data": "not-a-dict"},
            {"event": "start_mystery_v9", "repo": REPO, "ticket": 90, "data": {}},
            {"event": "ticket_opened", "repo": REPO, "ticket": True, "data": {}},
            {"event": "ticket_opened", "repo": REPO, "ticket": [90], "data": {}},
            {"event": "enqueued", "repo": REPO, "item": True, "data": {}},
            {"event": "enqueued", "repo": REPO, "item": [1, 2], "data": {}},
            {"event": "claim", "repo": REPO_AT, "ticket": 90, "data": {"action": "teleport"}},
            {"event": "claim", "repo": REPO_AT, "ticket": 90, "data": {"action": "acquire", "claim_id": "c-bad", "files": "not-a-list"}},
            {"event": "start_refused", "repo": REPO, "ticket": 90, "data": {}},
            {"event": "ticket_parked", "repo": REPO, "ticket": 90, "data": {}},
        ]
        res = start.ready({"events": bad_events, "candidates": ["bad-cand", {"repo": "", "number": 1}, _cand(91), _cand(92, repo=REPO_AT)]})
        self.assertEqual([(c.repo, c.ticket) for c in res.start], [(REPO, 91)])
        self.assertEqual([(r.repo, r.ticket, r.category) for r in res.refused], [(REPO_AT, 92, "unreadable_state")])
        self.assertEqual(len(res.unknown), 15)
        self.assertEqual(
            [u["reason"] for u in res.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_event",
             "bad_ticket", "bad_ticket", "bad_item", "bad_item", "bad_claim_action", "bad_claim_files",
             "bad_start_refused", "bad_ticket_parked", "bad_candidate", "bad_candidate_target"],
        )

    def test_failure_path_partial_failure(self) -> None:
        mixed_events: list[Any] = [
            {"event": "unknown_future_event", "repo": REPO, "ticket": 95, "data": {"labels": []}},
            {"event": "ticket_opened", "repo": REPO, "ticket": 95, "ts": 10.0,
             "data": {"key": "MO-95", "labels": ["stage:todo", "type:standard", "priority:1"]}},
            {"event": "merged", "repo": REPO, "ticket": 96, "pr": 960, "ts": 11.0, "data": {"verdict": "FAIL"}},
        ]
        res = start.ready(iter(mixed_events))
        self.assertEqual(len(res.unknown), 1)
        self.assertEqual([c.ticket for c in res.start], [95])
        self.assertEqual([(r.ticket, r.reason, r.log) for r in res.refused], [(96, "missing type label", True)])

    def test_failure_path_multi_value_interleaved_stream(self) -> None:
        evs = [
            {"event": "ticket_opened", "repo": REPO, "ticket": 101, "ts": 1.0,
             "data": {"key": "MO-101", "labels": ["stage:todo", "type:standard", "priority:2"], "scope": ["a.py"]}},
            {"event": "ticket_opened", "repo": REPO_AT, "ticket": 201, "ts": 2.0,
             "data": {"key": "AT-201", "labels": ["stage:todo", "type:risky", "priority:1"], "scope": ["a.py"]}},
            {"event": "ticket_opened", "repo": REPO, "ticket": 102, "ts": 3.0,
             "data": {"key": "MO-102", "labels": ["stage:todo", "type:standard", "priority:1"], "scope": ["a.py"]}},
            {"event": "ticket_opened", "repo": REPO_IOS, "ticket": 301, "ts": 4.0,
             "data": {"key": "STS-301", "labels": ["stage:todo", "type:standard", "priority:1"]}},
        ]
        res = start.ready(iter(evs))
        self.assertEqual([(c.repo, c.ticket) for c in res.start], [(REPO, 102), (REPO_AT, 201)])
        self.assertEqual({(r.repo, r.ticket): r.category for r in res.refused}, {
            (REPO, 101): "claim_overlap",
            (REPO_IOS, 301): "paused",
        })


class V2StartReplayTests(unittest.TestCase):
    def test_replay_2026_12_05_and_2026_12_06_full_pool_and_chronological_parking(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        summary = replay_days(jpath)

        self.assertEqual(summary["total_rows"], 7644, "snapshot row count changed")
        self.assertEqual(summary["unknown_shapes"], 0)

        # 2026-12-05 full-candidate-pool replay: 14/16 agreed; exact refusal reasons asserted on #1912 a5/a6
        dec5 = summary["days"]["2026-12-05"]
        self.assertEqual(dec5["total"], 16)
        self.assertEqual(dec5["agreed"], 14)
        self.assertEqual(dec5["false_missing_type_starts"], [])
        self.assertEqual(
            [(d["ticket"], d["attempt"], d["reason"], d["class"]) for d in dec5["diffs"]],
            [
                (1912, 5, "already merged via #1932; close the issue", "old_bug_loose_requeue_loop"),
                (1912, 6, "already merged via #1933; close the issue", "old_bug_loose_requeue_loop"),
            ],
        )

        # 2026-12-06 full-candidate-pool replay (up to 87 competing tickets): 20/21 agreed; exact refusal on #2094 a3
        dec6 = summary["days"]["2026-12-06"]
        self.assertEqual(dec6["total"], 21)
        self.assertEqual(dec6["agreed"], 20)
        self.assertGreaterEqual(dec6["max_pool"], 50)
        self.assertEqual(dec6["false_missing_type_starts"], [])
        self.assertEqual(
            [(d["ticket"], d["attempt"], d["reason"], d["class"]) for d in dec6["diffs"]],
            [(2094, 3, "already merged via #2102; close the issue", "old_harness_unlogged_restart_comment")],
        )

        # Chronological pass-by-pass 2026-12-06 liveness replay across real journal pass boundaries (03:00Z..11:00Z)
        self.assertGreaterEqual(summary["chronological_passes"], 50)
        for t in (*STAGE2_LOOSE_MERGED_31, 1964):
            self.assertEqual(summary["refusal_logs"].get(t), 1, f"ticket #{t} logged {summary['refusal_logs'].get(t)} times (expected 1)")
            parks = summary["park_actions"].get(t, [])
            self.assertEqual(len(parks), 1, f"ticket #{t} parked {len(parks)} times (expected 1)")
            self.assertEqual(parks[0].label, start.PARK_LABEL)
            self.assertIn("missing type label", parks[0].comment)
            self.assertEqual(parks[0].consecutive, 3)
            self.assertEqual(summary["park_pass"][t] - summary["first_refusal_pass"][t], 2, f"ticket #{t} not parked on 3rd consecutive pass")
            self.assertEqual(summary["post_park_events"].get(t, 0), 0, f"ticket #{t} emitted events after parking")


class V2StrictScopeParserTests(unittest.TestCase):
    def test_strict_scope_parser_rejects_prose_and_emits_scope_missing_once(self) -> None:
        prose_cases = (
            "Fix the parser so prose sentences and/or narrative notes like v1.2 are never misread.",
            "- Update the scope/parser logic in this module and handle pass/fail cleanly.",
            "We will edit start.py and gate.py so timeouts do not fail.",
            "- See `https://example.com/coordinator/v2/start.py` and `scope_missing` or `v1.2`.",
            "None.",
        )
        for scope_in in prose_cases:
            body = _full_body(scope_in=scope_in)
            self.assertEqual(start._extract_scope(body), (), f"prose misread as path: {scope_in!r}")
            r1 = start.ready({"candidates": [_cand(901, body=body)], "pass_no": 1})
            self.assertEqual(r1.start, ())
            self.assertEqual((r1.refused[0].reason, r1.refused[0].category, r1.refused[0].log), ("scope_missing", "scope_missing", True))
            self.assertEqual([(e["event"], e["data"]["reason"]) for e in r1.events], [("start_refused", "scope_missing")])
            # Pass 2 deduplicates start_refused so it is emitted once
            r2 = start.ready({"events": list(r1.events), "candidates": [_cand(901, body=body)], "pass_no": 2})
            self.assertEqual(r2.start, ())
            self.assertEqual((r2.refused[0].reason, r2.refused[0].log), ("scope_missing", False))
            self.assertEqual([e for e in r2.events if e["event"] == "start_refused"], [])

        # Explicit path entries (backticked, bare bullets, comma-separated, dir paths) are parsed cleanly
        self.assertEqual(
            start._extract_scope(_full_body(scope_in="- `coordinator/v2/start.py`: strict parsing\n- coordinator/v2/gate.py: load timeout\n- `coordinator/v2/`")),
            ("coordinator/v2/start.py", "coordinator/v2/gate.py", "coordinator/v2/"),
        )
        # Docs-only explicit scope does not refuse as scope_missing and keeps claim scope empty
        docs_res = start.ready({"candidates": [_cand(902, body=_full_body(scope_in="- `docs/runbook.md`"))]})
        self.assertEqual([(c.ticket, c.scope) for c in docs_res.start], [(902, ())])

    def test_scope_prose_misread_replay_scenario(self) -> None:
        sc_dir = ROOT / "coordinator" / "replay" / "scenarios" / "scope-prose-misread"
        rows = [json.loads(ln) for ln in (sc_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        expect = json.loads((sc_dir / "expect.json").read_text(encoding="utf-8"))
        res = start.ready({"events": rows, "pass_no": 1})
        self.assertEqual(list(res.start), expect["expected_start"]["started"])
        got_ref = [{"repo": r.repo, "ticket": r.ticket, "reason": r.reason, "category": r.category} for r in res.refused]
        self.assertEqual(got_ref, expect["expected_start"]["refused"])
        self.assertEqual([(e["event"], e["data"]["reason"]) for e in res.events], [("start_refused", "scope_missing")])


if __name__ == "__main__":
    unittest.main()
