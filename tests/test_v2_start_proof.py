"""Proof tests and 2026-12-05 / 2026-12-06 journal replay for coordinator/v2/start.py (Refs #2117)."""
from __future__ import annotations

import ast
import datetime
import json
import os
from pathlib import Path
import pwd
import unittest
from typing import Any

from coordinator.v2 import start

ROOT = Path(__file__).resolve().parents[1]
START_PATH = ROOT / "coordinator" / "v2" / "start.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL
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
    override = os.environ.get("V2_START_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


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
    return {
        "repo": repo,
        "number": num,
        "state": "OPEN",
        "title": title if title is not None else f"{prefix}-{num} · Sample ticket",
        "labels": labels if labels is not None else ["stage:todo", "type:standard", "priority:1"],
        "body": body if body is not None else _full_body(scope_in=f"- `coordinator/v2/mod_{num}.py`"),
        **kw,
    }


def replay_days(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    full_res = start.ready(rows)

    day_summaries: dict[str, dict[str, Any]] = {}
    for day in ("2026-12-05", "2026-12-06"):
        starts_day = [
            (i, r) for i, r in enumerate(rows)
            if isinstance(r.get("ts"), (int, float))
            and datetime.datetime.fromtimestamp(r["ts"], datetime.timezone.utc).strftime("%Y-%m-%d") == day
            and r.get("event") == "ticket_started"
        ]
        agreed = 0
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
            res = start.ready({"events": rows[:cut], "candidates": [{"repo": repo, "ticket": tnum}], "now": ts - 0.1})
            if {(c.repo, c.ticket) for c in res.start} == {(repo, tnum)}:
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
        day_summaries[day] = {"total": len(starts_day), "agreed": agreed, "diffs": diffs}

    # Replay 2026-12-06 loose-merged missing-type tickets across 15 consecutive passes
    dec6_upto = [
        r for r in rows
        if isinstance(r.get("ts"), (int, float))
        and datetime.datetime.fromtimestamp(r["ts"], datetime.timezone.utc).strftime("%Y-%m-%d") <= "2026-12-06"
    ]
    opened_with_type = {
        (r.get("repo"), r.get("ticket"))
        for r in dec6_upto
        if r.get("event") == "ticket_opened"
        and any(isinstance(l, str) and l.startswith("type:") for l in ((r.get("data") or {}).get("labels") or ()))
    }
    loose_missing_type = sorted({
        r["ticket"]
        for r in dec6_upto
        if isinstance(r.get("ts"), (int, float))
        and datetime.datetime.fromtimestamp(r["ts"], datetime.timezone.utc).strftime("%Y-%m-%d") == "2026-12-06"
        and r.get("event") == "merged"
        and r.get("repo") == REPO
        and isinstance(r.get("ticket"), int)
        and (r.get("data") or {}).get("verdict") == "FAIL"
        and (REPO, r["ticket"]) not in opened_with_type
    })

    stream = list(dec6_upto)
    cands = [{"repo": REPO, "ticket": t} for t in loose_missing_type]
    refusal_logs: dict[int, int] = {}
    park_actions: dict[int, list[start.ParkAction]] = {}
    pass_events: dict[int, int] = {}
    for pno in range(1, 16):
        res = start.ready({"events": stream, "candidates": cands, "pass_no": pno})
        pass_events[pno] = len(res.events)
        for ev in res.events:
            if ev["event"] == "start_refused":
                refusal_logs[ev["ticket"]] = refusal_logs.get(ev["ticket"], 0) + 1
        for pa in res.parked:
            park_actions.setdefault(pa.ticket, []).append(pa)
        stream.extend(res.events)

    return {
        "total_rows": len(rows),
        "unknown_shapes": len(full_res.unknown),
        "days": day_summaries,
        "loose_missing_type": loose_missing_type,
        "refusal_logs": refusal_logs,
        "park_actions": park_actions,
        "pass_events": pass_events,
    }


class V2StartConstraintsTests(unittest.TestCase):
    def test_stdlib_only_and_zero_io(self) -> None:
        source = START_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "datetime", "math", "posixpath", "re", "typing"}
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
    def test_template_completeness_canonical_headings_and_labels(self) -> None:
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

        # Canonical heading/label variant accepted ("Data, secrets, stop conditions" + bold Label: text)
        canon_body = _full_body().replace("## Data/secrets and stop conditions", "**Data, secrets, stop conditions**:")
        canon = start.ready({"candidates": [_cand(4, body=canon_body)]})
        self.assertEqual([c.ticket for c in canon.start], [4])

    def test_labels_hold_closed_and_key_rules(self) -> None:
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
        ]
        res = start.ready({"candidates": [c for c, _ in cases], "config": cfg})
        self.assertEqual(res.start, ())
        got = {r.ticket: r.category for r in res.refused}
        for c, expected_cat in cases:
            self.assertEqual(got.get(c["number"]), expected_cat, f"ticket #{c['number']} mismatch")

        # Legacy builder aliases (deepseek/kimi/router -> neon) are allowed
        legacy = start.ready({"candidates": [_cand(23, labels=["stage:todo", "type:standard", "builder:router"])], "config": cfg})
        self.assertEqual([c.ticket for c in legacy.start], [23])

    def test_pull_guard_open_merged_partial_docs_only_restart_and_loose(self) -> None:
        open_pr = {"repo": REPO, "number": 100, "ticket": 30, "state": "open", "createdAt": "2026-12-06T01:00:00Z"}
        merged_pr = {"repo": REPO, "number": 101, "ticket": 31, "state": "merged", "merged": True, "mergedAt": "2026-12-06T01:00:00Z"}
        partial_pr = {"repo": REPO, "number": 102, "ticket": 32, "state": "merged", "merged": True, "partial": True, "mergedAt": "2026-12-06T01:00:00Z"}
        docs_pr = {"repo": REPO, "number": 103, "ticket": 33, "state": "merged", "merged": True, "files": ["docs/plan.md", "evidence/MO-33/runs.md"]}
        rule_md_pr = {"repo": REPO, "number": 104, "ticket": 34, "state": "merged", "merged": True, "files": [".agents/skills/x/SKILL.md"]}
        docs_closed_pr = {"repo": REPO, "number": 105, "ticket": 35, "state": "merged", "merged": True, "files": ["docs/a.md"]}
        restarted_pr = {"repo": REPO, "number": 106, "ticket": 36, "state": "merged", "merged": True, "mergedAt": "2026-12-06T01:00:00Z"}
        loose_pr = {"repo": REPO, "number": 107, "ticket": 37, "state": "merged", "merged": True, "loose_fail": True}

        cands = [
            _cand(30), _cand(31), _cand(32), _cand(33), _cand(34),
            _cand(35, comments=[{"body": "VERDICT: PASS. Merged via #105."}]),
            _cand(36, comments=[{"body": "Coordinator: redo this ticket after merge.", "createdAt": "2026-12-06T02:00:00Z"}]),
            _cand(37),
        ]
        res = start.ready({"candidates": cands, "prs": [open_pr, merged_pr, partial_pr, docs_pr, rule_md_pr, docs_closed_pr, restarted_pr, loose_pr]})
        self.assertEqual([c.ticket for c in res.start], [32, 33, 36, 37])
        ref_map = {r.ticket: r.category for r in res.refused}
        self.assertEqual(ref_map, {30: "open_pr", 31: "already_merged", 34: "already_merged", 35: "already_merged"})

    def test_blockers_approval_and_single_blocker_stacking(self) -> None:
        # Structured blocker open vs closed, text blocker, details ignored, approval required, single-blocker stack
        evs = [{"event": "ticket_closed", "repo": REPO, "ticket": 400, "ts": 10.0, "data": {}}]
        cands = [
            _cand(40, blockedBy={"totalCount": 1, "nodes": [{"number": 401, "state": "OPEN", "repository": {"nameWithOwner": REPO}}]}),
            _cand(41, blockedBy={"totalCount": 1, "nodes": [{"number": 400, "state": "OPEN", "repository": {"nameWithOwner": REPO}}]}),
            _cand(42, body=_full_body(blocked_by="#402", scope_in="- `coordinator/v2/mod_42.py`")),
            _cand(43, body=_full_body(blocked_by="None.\n<details>\n## Blocked by\n#402\n</details>", scope_in="- `coordinator/v2/mod_43.py`")),
            _cand(44, body=_full_body(extra="\nBuild only after Shyam approval.", scope_in="- `coordinator/v2/mod_44.py`")),
            _cand(45, body=_full_body(extra="\nBuild only after Shyam approval.", scope_in="- `coordinator/v2/mod_45.py`"), comments=[{"body": "VERDICT: PASS"}]),
            _cand(46, body=_full_body(blocked_by="#403", scope_in="- `coordinator/v2/mod_46.py`")),
        ]
        stack_pr = {
            "repo": REPO, "number": 900, "ticket": 403, "state": "open", "draft": False,
            "base": "main", "branch": "mo403-base", "head": HEAD_A,
            "body": f"Refs #403\nBuilder check: PASS {HEAD_A}\n",
        }
        res = start.ready({"events": evs, "candidates": cands, "prs": [stack_pr]})
        self.assertEqual([c.ticket for c in res.start], [41, 43, 45, 46])
        stacked = next(c for c in res.start if c.ticket == 46)
        self.assertEqual((stacked.stack_ref, stacked.stacked_on), ("origin/mo403-base", f"900:{HEAD_A}"))
        ref_map = {r.ticket: r.category for r in res.refused}
        self.assertEqual(ref_map, {40: "blocked", 42: "blocked", 44: "approval_required"})

    def test_claim_overlap_narrowing_expiry_batch_and_hot_files(self) -> None:
        evs = [
            # Live claim on fn1 of learner.py
            {"event": "claim", "repo": REPO, "ticket": 500, "ts": 100.0,
             "data": {"action": "acquire", "claim_id": "c1", "files": ["coordinator/bin/learner.py::fn1"], "expires_at": 500.0}},
            # Expired claim on expired.py
            {"event": "claim", "repo": REPO, "ticket": 501, "ts": 10.0,
             "data": {"action": "acquire", "claim_id": "c2", "files": ["coordinator/bin/expired.py"], "expires_at": 150.0}},
        ]
        cands = [
            # Disjoint function fn2 (narrowed from bare learner.py + learner.py::fn2) -> ALLOWED!
            _cand(50, scope=["coordinator/bin/learner.py", "coordinator/bin/learner.py::fn2"]),
            # Same function fn1 -> BLOCKED!
            _cand(51, scope=["coordinator/bin/learner.py::fn1"]),
            # Expired claim -> ALLOWED!
            _cand(52, scope=["coordinator/bin/expired.py"]),
            # Batch overlap: #53 (p1) and #54 (p2) both touch shared.py -> #53 starts, #54 defers!
            _cand(53, labels=["stage:todo", "type:standard", "priority:1"], scope=["coordinator/v2/shared.py"]),
            _cand(54, labels=["stage:todo", "type:standard", "priority:2"], scope=["coordinator/v2/shared.py"]),
            # Hot file touched by another open PR -> BLOCKED!
            _cand(55, scope=["coordinator/bin/coordq"]),
        ]
        hot_pr = {"repo": REPO, "number": 888, "ticket": 599, "state": "open", "files": ["coordinator/bin/coordq"]}
        res = start.ready({"events": evs, "candidates": cands, "prs": [hot_pr], "now": 200.0})
        self.assertEqual([c.ticket for c in res.start], [50, 52, 53])
        self.assertEqual({r.ticket: r.category for r in res.refused}, {51: "claim_overlap", 54: "claim_overlap", 55: "hot_file"})

    def test_load_slots_paused_active_and_attempt_cap(self) -> None:
        # Paused iOS repo (maxBuilders=0), load5>=40, load1>20 cap, slot cap, active window, attempt cap
        cands = [_cand(60, repo=REPO_IOS), _cand(61), _cand(62), _cand(63)]
        high_load = start.ready({"candidates": cands, "load5": 42.0})
        self.assertEqual(high_load.start, ())
        self.assertEqual({r.ticket: r.category for r in high_load.refused}, {60: "paused", 61: "load", 62: "load", 63: "load"})

        throttled = start.ready({"candidates": [_cand(61), _cand(62), _cand(63)], "load1": 24.0, "live_builders": 2})
        self.assertEqual([c.ticket for c in throttled.start], [61])
        self.assertEqual({r.ticket: r.category for r in throttled.refused}, {62: "load", 63: "load"})

        floor_hit = start.ready({"candidates": [_cand(61)], "load1": 24.0, "live_builders": 6})
        self.assertEqual(floor_hit.start, ())
        self.assertEqual(floor_hit.refused[0].category, "load")

        slot_hit = start.ready({"candidates": [_cand(61), _cand(62)], "used_slots": 4, "slot_cap": 5})
        self.assertEqual([c.ticket for c in slot_hit.start], [61])
        self.assertEqual(slot_hit.refused[0].category, "load")

        active_evs = [{"event": "ticket_started", "repo": REPO, "ticket": 61, "attempt": 1, "ts": 100.0, "data": {}}]
        active_res = start.ready({"events": active_evs, "candidates": [_cand(61), _cand(62, attempts=3)], "now": 200.0, "enforce_attempt_cap": True})
        self.assertEqual(active_res.start, ())
        self.assertEqual({r.ticket: r.category for r in active_res.refused}, {61: "active", 62: "attempts_cap"})


class V2StartLivenessAndFailurePathsTests(unittest.TestCase):
    def test_liveness_dedupe_and_park_once_after_three_passes(self) -> None:
        # Missing type label: logged ONCE on pass 1, silent pass 2, parked ONCE on pass 3, silent passes 4..8
        broken = _cand(70, labels=["stage:todo", "priority:1"])
        stream: list[dict[str, Any]] = []

        r1 = start.ready({"events": stream, "candidates": [broken], "pass_no": 1})
        self.assertEqual((r1.refused[0].log, r1.refused[0].consecutive, r1.refused[0].park), (True, 1, False))
        self.assertEqual(len(r1.events), 1)
        self.assertEqual(r1.events[0]["event"], "start_refused")
        self.assertEqual(r1.parked, ())
        stream.extend(r1.events)

        # Idempotent re-evaluation within the same pass_no=1
        r1_dup = start.ready({"events": stream, "candidates": [broken], "pass_no": 1})
        self.assertEqual((r1_dup.refused[0].log, r1_dup.refused[0].consecutive, r1_dup.refused[0].park), (False, 1, False))
        self.assertEqual(r1_dup.events, ())

        # Pass 2: no re-log, not parked yet
        r2 = start.ready({"events": stream, "candidates": [broken], "pass_no": 2})
        self.assertEqual((r2.refused[0].log, r2.refused[0].consecutive, r2.refused[0].park), (False, 2, False))
        self.assertEqual(r2.events, ())
        self.assertEqual(r2.parked, ())

        # Pass 3: parked ONCE with label and comment naming the reason, no second start_refused log
        r3 = start.ready({"events": stream, "candidates": [broken], "pass_no": 3})
        self.assertEqual((r3.refused[0].log, r3.refused[0].consecutive, r3.refused[0].park), (False, 3, True))
        self.assertEqual(len(r3.parked), 1)
        self.assertEqual(r3.parked[0].label, start.PARK_LABEL)
        self.assertIn("missing type label", r3.parked[0].comment)
        self.assertEqual([e["event"] for e in r3.events], ["ticket_parked"])
        stream.extend(r3.events)

        # Passes 4..8: stays parked, 0 events, 0 park actions, never retried
        for pno in range(4, 9):
            rn = start.ready({"events": stream, "candidates": [broken], "pass_no": pno})
            self.assertEqual(rn.start, ())
            self.assertEqual((rn.refused[0].category, rn.refused[0].log, rn.refused[0].park), ("parked", False, False))
            self.assertEqual(rn.parked, ())
            self.assertEqual(rn.events, ())

        # Pure journal tick/start_pass progression (without explicit pass_no) also parks once on pass 3
        tstream: list[dict[str, Any]] = []
        p1 = start.ready({"events": tstream, "candidates": [broken]})
        self.assertTrue(p1.refused[0].log and not p1.refused[0].park)
        tstream.extend(p1.events)
        tstream.append({"event": "start_pass"})
        p2 = start.ready({"events": tstream, "candidates": [broken]})
        self.assertEqual((p2.refused[0].log, p2.refused[0].consecutive, p2.refused[0].park), (False, 2, False))
        tstream.append({"event": "start_pass"})
        p3 = start.ready({"events": tstream, "candidates": [broken]})
        self.assertEqual((p3.refused[0].log, p3.refused[0].consecutive, p3.refused[0].park), (False, 3, True))
        self.assertEqual(len(p3.parked), 1)

        # Transient load refusal deduplicates logs without falsely parking healthy tickets
        healthy = _cand(71)
        lstream: list[dict[str, Any]] = []
        for pno in range(1, 5):
            rl = start.ready({"events": lstream, "candidates": [healthy], "load5": 45.0, "pass_no": pno})
            self.assertEqual(rl.refused[0].category, "load")
            self.assertEqual(rl.refused[0].log, pno == 1)
            self.assertFalse(rl.refused[0].park)
            self.assertEqual(rl.parked, ())
            lstream.extend(rl.events)
        # Once load drops, healthy ticket starts cleanly!
        recovered = start.ready({"events": lstream, "candidates": [healthy], "load5": 4.0, "pass_no": 5})
        self.assertEqual([c.ticket for c in recovered.start], [71])

    def test_failure_path_mid_wait_state_change(self) -> None:
        # 1. Blocker closes mid-wait -> starts
        c = _cand(80, body=_full_body(blocked_by="#800"))
        self.assertEqual(start.ready({"candidates": [c]}).refused[0].category, "blocked")
        evs = [{"event": "ticket_closed", "repo": REPO, "ticket": 800, "ts": 50.0, "data": {}}]
        self.assertEqual([x.ticket for x in start.ready({"events": evs, "candidates": [c]}).start], [80])

        # 2. Claim released mid-wait -> starts
        c2 = _cand(81, scope=["coordinator/v2/a.py"])
        cl_acq = {"event": "claim", "repo": REPO, "ticket": 801, "ts": 10.0,
                  "data": {"action": "acquire", "claim_id": "c-mid", "files": ["coordinator/v2/a.py"], "expires_at": 900.0}}
        self.assertEqual(start.ready({"events": [cl_acq], "candidates": [c2], "now": 20.0}).refused[0].category, "claim_overlap")
        cl_rel = {"event": "claim_released", "repo": REPO, "ticket": 801, "ts": 30.0, "data": {"claim_id": "c-mid"}}
        self.assertEqual([x.ticket for x in start.ready({"events": [cl_acq, cl_rel], "candidates": [c2], "now": 35.0}).start], [81])

        # 3. Parked ticket gets type:standard added -> unparks and starts cleanly (never permanently stranded)
        parked_evs = [{"event": "ticket_parked", "repo": REPO, "ticket": 82, "ts": 10.0, "data": {"reason": "missing type label"}}]
        fixed = _cand(82, labels=["stage:todo", "type:standard", "priority:1"])
        self.assertEqual([x.ticket for x in start.ready({"events": parked_evs, "candidates": [fixed]}).start], [82])
        # While stage:parked label remains on GitHub, it stays parked until removed
        still_labeled = _cand(82, labels=["stage:todo", "type:standard", "stage:parked"])
        self.assertEqual(start.ready({"events": parked_evs, "candidates": [still_labeled]}).refused[0].category, "parked")

    def test_failure_path_bad_input_and_unknown_event_shapes(self) -> None:
        for bad_state in (None, 42, "not-events", b"bytes", {"events": "bad"}, {"now": float("nan")}, {"now": True},
                          {"pass_no": 0}, {"load": float("inf")}, {"load5": True}):
            res = start.ready(bad_state)
            self.assertEqual(res.start, ())
            self.assertGreaterEqual(len(res.unknown), 1, f"expected unknown entry for {bad_state!r}")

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
            {"event": "claim", "repo": REPO, "ticket": 90, "data": {"action": "teleport"}},
            {"event": "start_refused", "repo": REPO, "ticket": 90, "data": {}},
            {"event": "ticket_parked", "repo": REPO, "ticket": 90, "data": {}},
        ]
        res = start.ready({"events": bad_events, "candidates": ["bad-cand", {"repo": "", "number": 1}, _cand(91)]})
        self.assertEqual([c.ticket for c in res.start], [91])
        self.assertEqual(len(res.unknown), 14)
        self.assertEqual(
            [u["reason"] for u in res.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_event",
             "bad_ticket", "bad_ticket", "bad_item", "bad_item", "bad_claim_action",
             "bad_start_refused", "bad_ticket_parked", "bad_candidate", "bad_candidate_target"],
        )

    def test_failure_path_partial_failure(self) -> None:
        mixed_events: list[Any] = [
            {"event": "unknown_future_event", "repo": REPO, "ticket": 95, "data": {"labels": []}},
            {"event": "claim", "repo": REPO, "ticket": 95, "data": {"action": "acquire", "claim_id": "c-str", "files": "not-a-list"}},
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
        # AT-201 (p1, different repo) and MO-102 (p1) start; MO-101 (p2) defers on a.py against MO-102; STS-301 paused
        self.assertEqual([(c.repo, c.ticket) for c in res.start], [(REPO, 102), (REPO_AT, 201)])
        self.assertEqual({(r.repo, r.ticket): r.category for r in res.refused}, {
            (REPO, 101): "claim_overlap",
            (REPO_IOS, 301): "paused",
        })


class V2StartReplayTests(unittest.TestCase):
    def test_replay_2026_12_05_and_2026_12_06_starts_and_31_loose_merged_parked_once(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        summary = replay_days(jpath)

        self.assertGreater(summary["total_rows"], 35000, "zero/tiny-witness replay is invalid")
        self.assertEqual(summary["unknown_shapes"], 0)

        # 2026-12-05: starts what the loop started (14/16 raw; only 2 diffs are #1912 a5/a6 past 3-loose-requeue cap)
        dec5 = summary["days"]["2026-12-05"]
        self.assertEqual(dec5["total"], 16)
        self.assertEqual(dec5["agreed"], 14)
        self.assertTrue(all(d["class"] == "old_bug_loose_requeue_loop" for d in dec5["diffs"]), f"unexpected Dec 5 diffs: {dec5['diffs']}")

        # 2026-12-06: starts what the loop started (20/21 raw; only 1 diff is #2094 a3 unlogged restart comment)
        dec6 = summary["days"]["2026-12-06"]
        self.assertGreaterEqual(dec6["total"], 21)
        self.assertEqual(dec6["agreed"], dec6["total"] - len(dec6["diffs"]))
        self.assertTrue(all(d["class"] == "old_harness_unlogged_restart_comment" for d in dec6["diffs"]), f"unexpected Dec 6 diffs: {dec6['diffs']}")

        # 2026-12-06 liveness: all 31 Stage-2 loose-merged missing-type tickets (+ #1964 = 32) refused ONCE and parked ONCE
        loose = summary["loose_missing_type"]
        for t in STAGE2_LOOSE_MERGED_31:
            self.assertIn(t, loose, f"missing expected loose-merged ticket #{t}")
        self.assertGreaterEqual(len(loose), 31)
        for t in loose:
            self.assertEqual(summary["refusal_logs"].get(t), 1, f"ticket #{t} logged {summary['refusal_logs'].get(t)} times (expected 1)")
            parks = summary["park_actions"].get(t, [])
            self.assertEqual(len(parks), 1, f"ticket #{t} parked {len(parks)} times (expected 1)")
            self.assertEqual(parks[0].label, start.PARK_LABEL)
            self.assertIn("missing type label", parks[0].comment)
            self.assertEqual(parks[0].consecutive, 3)

        # Pass 1 logs once per ticket, pass 2 logs 0, pass 3 parks once per ticket, passes 4..15 emit 0 events
        self.assertEqual(summary["pass_events"][1], len(loose))
        self.assertEqual(summary["pass_events"][2], 0)
        self.assertEqual(summary["pass_events"][3], len(loose))
        for pno in range(4, 16):
            self.assertEqual(summary["pass_events"][pno], 0, f"pass {pno} emitted unexpected events")


if __name__ == "__main__":
    unittest.main()
