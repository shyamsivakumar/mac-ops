"""Empirical proof tests for Harness v2 current-state-only tick planning (Refs #2155)."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from coordinator.v2 import journal, route, tick

REPO_AT = "shyamsivakumar/alpha-agent"
REPO_MO = "shyamsivakumar/mac-ops"
REPO_CJ = "shyamsivakumar/CineJar"
HEAD_1 = "1" * 40
HEAD_2 = "2" * 40
HEAD_3 = "3" * 40
HEAD_4 = "4" * 40
LOW_LOAD = (1.5, 1.2, 1.0)
TEST_MODELS = {k: [dict(e) for e in v] for k, v in route.DEFAULT_MODELS.items()}
TEST_CONFIG = {
    "repos": {
        REPO_AT: {"key": "AT", "projectId": "mcp:proj-at"},
        REPO_MO: {"key": "MO", "projectId": "mcp:proj-mo"},
        REPO_CJ: {"key": "JAR", "projectId": "mcp:proj-cj"},
    }
}


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows), encoding="utf-8")
    return path


def _pass_reply(head: str) -> str:
    return f"Review complete.\nCHECK: PASS {head}\nPROVIDES: PASS {head}\nVERDICT: PASS"


def _ticket_body(scope_lines: str = "- `src/feature.py`", blocked_by: str = "None.", requires: str | None = None) -> str:
    secs = [
        "## Goal and why\nShip feature.",
        "## Context\nClean module.",
        f"## Scope and non-goals\nIn:\n{scope_lines}\nOut:\n- none",
        "## Design fit\nFits module.",
        f"## Blocked by\n{blocked_by}",
    ]
    if requires is not None:
        secs.append(f"## Requires\n{requires}")
    secs.extend([
        "## Acceptance and proof\nUnit tests pass.",
        "## Empirical proof\nRuns green.",
        "## CI\nFast check.",
        "## Must not cause\nNo regressions.",
        "## Data/secrets and stop conditions\nNo secrets.",
        "## Failure behavior\nFail closed.",
        "## Rollback\nRevert commit.",
        "## Gate\nSol.",
        "## Finish\nRefs #1.",
    ])
    return "\n".join(secs)


def _conn(nodes: list[dict], *, has_next: bool = False) -> dict:
    return {"pageInfo": {"hasNextPage": has_next}, "nodes": nodes}


def _labels(names: list[str], *, has_next: bool = False) -> dict:
    return _conn([{"name": n} for n in names], has_next=has_next)


def _empty_repo() -> dict:
    return {"pullRequests": _conn([]), "issues": _conn([])}


class V2TickCurrentStateProofTests(unittest.TestCase):
    def test_settled_history_plans_nothing_and_only_open_work_is_planned(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # Historical PR #10: journal thinks open + PASS, already merged on GitHub
                {"v": 1, "ts": now - 5000, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 10, "ticket": 100, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 4900, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 10, "head": HEAD_1, "thread": "thr-g10", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                # Historical merged PR #11 -> ticket #101 already closed on GitHub
                {"v": 1, "ts": now - 4800, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 101, "data": {"labels": ["stage:started", "type:standard"]}},
                {"v": 1, "ts": now - 4700, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 11, "ticket": 101, "head": HEAD_2, "thread": "thr-g11", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                {"v": 1, "ts": now - 4600, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 11, "ticket": 101, "head": HEAD_2, "data": {"verdict": "PASS"}},
                # Reopened issue #206: PR #12 merged & closed #206 earlier, then issue reopened on GitHub -> must NOT re-close!
                {"v": 1, "ts": now - 4550, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 12, "ticket": 206, "head": HEAD_2, "thread": "thr-g12", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                {"v": 1, "ts": now - 4540, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 12, "ticket": 206, "head": HEAD_2, "data": {"verdict": "PASS"}},
                {"v": 1, "ts": now - 4530, "event": "ticket_closed", "actor": "lane", "repo": REPO_AT, "ticket": 206, "pr": 12, "data": {}},
                # Historical todo ticket #102 already closed on GitHub
                {"v": 1, "ts": now - 4500, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 102,
                 "data": {"key": "AT-102", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _ticket_body()}},
                # Historical dead run whose T3 thread is already settled
                {"v": 1, "ts": now - 20000, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_AT}#103:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 103, "thread": "thr-settled-old", "model": "gemini-4-neon", "data": {}},
                # Historical superseded claim that never emitted claim_released
                {"v": 1, "ts": now - 15000, "event": "claim", "actor": "claims", "repo": REPO_AT, "ticket": 104,
                 "data": {"claim_id": "claim-old-sup", "action": "acquire", "owner": f"ticket:{REPO_AT}#104:a1", "files": ["src/a.py"], "expires_at": now - 1000}},
                {"v": 1, "ts": now - 14000, "event": "claim", "actor": "claims", "repo": REPO_AT, "ticket": 104,
                 "data": {"claim_id": "claim-new-sup", "action": "acquire", "owner": f"ticket:{REPO_AT}#104:a2", "files": ["src/a.py"], "expires_at": now + 3600}},
                # Historical merge_held on already-closed PR #19 -> must not sync to board
                {"v": 1, "ts": now - 9000, "event": "merge_held", "actor": "lane", "repo": REPO_AT, "pr": 19, "head": HEAD_1, "data": {"reason": "manual"}},
                # Historical known old events that start.py previously flagged as unknown_event
                {"v": 1, "ts": now - 8000, "event": "ticket_abandoned", "actor": "ticket", "repo": REPO_AT, "ticket": 105, "data": {"reason": "superseded"}},
                {"v": 1, "ts": now - 7900, "event": "board_refused", "actor": "board", "repo": REPO_AT, "data": {"reason": "duplicate"}},
                {"v": 1, "ts": now - 7800, "event": "scope_read_failed", "actor": "lane", "repo": REPO_AT, "pr": 10, "data": {"error": "timeout"}},
                {"v": 1, "ts": now - 7700, "event": "dispatch_overrun", "actor": "supervisor", "data": {"reason": "awake_limit"}},
                # Genuinely open PR #20 with PASS verdict on current head -> MUST plan gh_merge
                {"v": 1, "ts": now - 400, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 20, "ticket": 200, "head": HEAD_3, "data": {"base": "main"}},
                {"v": 1, "ts": now - 300, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 20, "head": HEAD_3, "thread": "thr-g20", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_3)}},
                # Genuinely unsettled dead thread (early_end_loop -> park action) for LIVE ticket #201 -> MUST settle thread once, must NOT park live ticket #201!
                {"v": 1, "ts": now - 12000, "event": "attempt_started", "actor": "launch", "attempt": "build:dead1", "kind": "build",
                 "repo": REPO_AT, "ticket": 201, "thread": "thr-unsettled-dead", "model": "gemini-4-neon", "data": {}},
                {"v": 1, "ts": now - 11500, "event": "run_early_end", "actor": "runner", "attempt": "build:dead1", "thread": "thr-unsettled-dead", "data": {}},
                {"v": 1, "ts": now - 11400, "event": "run_early_end", "actor": "runner", "attempt": "build:dead1", "thread": "thr-unsettled-dead", "data": {}},
                {"v": 1, "ts": now - 11000, "event": "job_ended", "actor": "runner", "attempt": "build:dead1", "thread": "thr-unsettled-dead", "data": {"outcome": "interrupted"}},
                {"v": 1, "ts": now - 10900, "event": "attempt_started", "actor": "launch", "attempt": "build:dead2", "kind": "build",
                 "repo": REPO_AT, "ticket": 201, "thread": "thr-unsettled-dead", "model": "gemini-4-neon", "data": {}},
                {"v": 1, "ts": now - 10800, "event": "job_ended", "actor": "runner", "attempt": "build:dead2", "thread": "thr-unsettled-dead", "data": {"outcome": "interrupted"}},
                # Already-receipted launch for open ticket #204 -> must NOT launch again
                {"v": 1, "ts": now - 200, "event": "launched", "actor": "tick", "attempt": f"ticket:{REPO_AT}#204:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 204, "thread": "thr-rcpt-204", "model": "gemini-4-neon", "data": {}},
                # Brand-new global/unscoped pending decision -> MUST survive filtering and sync to board!
                {"v": 1, "ts": now - 50, "event": "approval_wait_started", "actor": "coord", "item": "global-spend-gate", "data": {"wait_id": "global-spend-gate", "owner": "shyam"}},
            ])
            current_state = {
                "open_prs": {
                    (REPO_AT, 20): {"repo": REPO_AT, "number": 20, "state": "open", "head": HEAD_3, "base": "main", "draft": False, "ticket": 200, "tickets": (200,), "labels": ()},
                },
                "open_issues": {
                    # Already started -> must not launch or relabel or refuse
                    (REPO_AT, 200): {"repo": REPO_AT, "number": 200, "state": "OPEN", "title": "AT-200 · Open", "body": _ticket_body(), "labels": ("stage:started", "type:standard", "priority:1")},
                    # Open todo WITH live running thread -> must not launch AND must not be parked by old dead thread
                    (REPO_AT, 201): {"repo": REPO_AT, "number": 201, "state": "OPEN", "title": "AT-201 · Live", "body": _ticket_body("- `src/live.py`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                    # Open todo WITH already-receipted launch -> must not launch
                    (REPO_AT, 204): {"repo": REPO_AT, "number": 204, "state": "OPEN", "title": "AT-204 · Receipted", "body": _ticket_body("- `src/rcpt.py`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                    # Reopened issue #206 -> must NOT be closed by historical PR #12
                    (REPO_AT, 206): {"repo": REPO_AT, "number": 206, "state": "OPEN", "title": "AT-206 · Reopened", "body": _ticket_body("- `src/reopen.py`"), "labels": ("stage:backlog", "type:standard", "priority:1")},
                    # Open todo whose entire scope is non-relative -> MUST refuse (never bypass claims.admit)
                    (REPO_AT, 207): {"repo": REPO_AT, "number": 207, "state": "OPEN", "title": "AT-207 · AbsOnly", "body": _ticket_body("- `/health`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                    # Genuinely ready open todo (valid relative file + '/health' token) -> MUST launch + label
                    (REPO_AT, 202): {"repo": REPO_AT, "number": 202, "state": "OPEN", "title": "AT-202 · Ready", "body": _ticket_body("- `src/ready.py`\n- `/health`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                },
                "unsettled_threads": {
                    "thr-live-201": {"status": "running", "title": "AT-201 · Live", "projectId": "mcp:proj-at", "updatedAt": now - 10},
                    "thr-unsettled-dead": {"status": "interrupted", "title": "old dead run", "projectId": "mcp:proj-at", "updatedAt": now - 10800},
                },
            }
            raw_state = journal.state(journal.read(jfile), now=now)
            rec_state = journal.reconcile(raw_state, current_state)
            self.assertEqual(set(rec_state.open_prs.keys()), {(REPO_AT, 20)})
            self.assertEqual(rec_state.tickets[(REPO_AT, 102)].stage, "closed")
            self.assertEqual(rec_state.runs[f"ticket:{REPO_AT}#103:a1"].status, "ended")

            dec, own = Path(td) / "decisions.json", Path(td) / "owner.json"
            with mock.patch.object(os, "getloadavg", side_effect=AssertionError("live getloadavg called")), \
                 mock.patch.object(tick, "_default_config", side_effect=AssertionError("live tickets.json read")), \
                 mock.patch.object(tick, "_load_json_optional", side_effect=AssertionError("live models.json read")):
                r1 = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, current_state=current_state, loadavg=LOW_LOAD)
                r2 = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, current_state=current_state, loadavg=LOW_LOAD)
                r_hi = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, current_state=current_state, loadavg=(50.0, 125.0, 120.0))

            self.assertEqual([a.target for a in r_hi.actions if a.kind == "t3_launch"], [])
            self.assertTrue(any(a.kind == "journal_event" and a.target == f"{REPO_AT}#202" and "load5" in a.detail for a in r_hi.actions))
            with self.assertRaises(ValueError):
                tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, current_state=current_state, loadavg=(-1.0, 1.0))

            self.assertIsNone(r1.error)
            self.assertEqual(r1.unknown, (), f"expected 0 unknowns, got {r1.unknown}")
            self.assertEqual([(a.kind, a.target, a.detail) for a in r1.actions], [(a.kind, a.target, a.detail) for a in r2.actions], "dry-run must be idempotent with no growth")

            by_kind: dict[str, list[str]] = {}
            for a in r1.actions:
                by_kind.setdefault(a.kind, []).append(a.target)
            self.assertEqual(by_kind.get("gh_merge", []), [f"{REPO_AT}#20"])
            self.assertEqual(by_kind.get("gh_close", []), [])
            self.assertEqual(by_kind.get("claim_release", []), [])
            self.assertEqual(by_kind.get("t3_settle", []), ["thr-unsettled-dead"])
            self.assertEqual(by_kind.get("t3_launch", []), [f"ticket:{REPO_AT}#202:a1"])
            self.assertEqual(by_kind.get("gh_label", []), [f"{REPO_AT}#202"])
            # New global decision reaches decisions board, while closed PR #19 does NOT
            board_acts = [a for a in r1.actions if a.kind == "board_sync"]
            self.assertEqual([a.target for a in board_acts], ["board:decisions"])
            self.assertEqual([c.id for c in board_acts[0].payload["cards"]], ["global-spend-gate"])

    def test_fetch_current_multi_repo_multi_ticket_pr_paginated_t3_and_mid_wait_changes(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 500, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 30, "ticket": 300, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 400, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 30, "head": HEAD_1, "thread": "thr-g30", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                # Historical merged PR #29 for #301 — open PR #30 ALSO references #301 so #301 must NOT be closed or started!
                {"v": 1, "ts": now - 600, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 29, "ticket": 301, "head": HEAD_4, "thread": "thr-g29", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_4)}},
                {"v": 1, "ts": now - 550, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 29, "ticket": 301, "head": HEAD_4, "data": {"verdict": "PASS"}},
                {"v": 1, "ts": now - 450, "event": "scope_checked", "actor": "lane", "repo": REPO_CJ, "pr": 40, "head": HEAD_2, "data": {"base": "main"}},
                {"v": 1, "ts": now - 350, "event": "gate_verdict", "actor": "lane", "repo": REPO_CJ, "pr": 40, "head": HEAD_2, "thread": "thr-g40", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
            ])
            pr30_head = [HEAD_1]
            pr40_open = [True]

            def fake_gh(args):
                self.assertEqual(args[:2], ["api", "graphql"])
                return 0, json.dumps({"data": {
                    "r0": {
                        "pullRequests": _conn([
                            {"number": 30, "headRefOid": pr30_head[0], "baseRefName": "main", "headRefName": "feat-30", "isDraft": False,
                             "title": "AT-300", "body": "```\nRefs #999\n```\nRefs #300", "createdAt": "2026-12-06T20:00:00Z",
                             "labels": _labels([]), "closingIssuesReferences": _conn([{"number": 301, "repository": {"nameWithOwner": REPO_AT}}])},
                            {"number": 31, "headRefOid": HEAD_4, "baseRefName": "main", "headRefName": "wip", "isDraft": True,
                             "title": "Draft", "body": "", "createdAt": "2026-12-06T20:00:00Z", "labels": _labels([]), "closingIssuesReferences": _conn([])},
                        ]),
                        "issues": _conn([
                            {"number": 300, "title": "AT-300 · First ref", "body": _ticket_body(), "state": "OPEN", "labels": _labels(["stage:todo", "type:standard", "priority:1"]), "blockedBy": {"totalCount": 0, "nodes": []}},
                            {"number": 301, "title": "AT-301 · Second ref", "body": _ticket_body("- `src/b.py`"), "state": "OPEN", "labels": _labels(["stage:todo", "type:standard", "priority:1"]), "blockedBy": {"totalCount": 0, "nodes": []}},
                        ]),
                    },
                    "r1": _empty_repo(),
                    "r2": {
                        "pullRequests": _conn(
                            [{"number": 40, "headRefOid": HEAD_2, "baseRefName": "main", "headRefName": "cj-40", "isDraft": False,
                              "title": "JAR-40", "body": "", "createdAt": "2026-12-06T20:00:00Z", "labels": _labels([]), "closingIssuesReferences": _conn([])}] if pr40_open[0] else []
                        ),
                        "issues": _conn([]),
                    },
                }})

            t3_pages_seen: list[object] = []

            def fake_t3(tool, args):
                self.assertEqual(tool, "t3_thread_list")
                t3_pages_seen.append(args.get("cursor"))
                if args.get("cursor") is None:
                    return 0, json.dumps({"threads": [{"threadId": "thr-already-settled", "status": "completed", "settled": True, "title": "done", "projectId": "mcp:proj-at", "updatedAt": "2026-12-06T21:00:00Z"}], "nextCursor": 1})
                return 0, json.dumps({"threads": [{"threadId": "thr-page2", "status": "completed", "settled": False, "title": "p2", "projectId": "mcp:proj-at", "updatedAt": "2026-12-06T22:00:00Z"}], "nextCursor": None})

            dec, own = Path(td) / "d.json", Path(td) / "o.json"
            with mock.patch.object(os, "getloadavg", side_effect=AssertionError("live getloadavg called")):
                r1 = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, gh=fake_gh, t3=fake_t3, fetch_current=True, loadavg=LOW_LOAD)
            self.assertIsNone(r1.error)
            self.assertEqual(t3_pages_seen, [None, 1])
            self.assertEqual(sorted(a.target for a in r1.actions if a.kind == "gh_merge"), [f"{REPO_CJ}#40", f"{REPO_AT}#30"])
            # Draft PR #31 skipped; BOTH #300 and #301 protected from start & close by multi-issue open PR #30
            self.assertFalse(any("#31" in a.target for a in r1.actions))
            self.assertEqual([a for a in r1.actions if a.kind == "gh_close"], [])
            self.assertEqual([a for a in r1.actions if a.kind == "t3_launch"], [])

            # Mid-wait state changes: PR #30 head moves to HEAD_3; PR #40 merges externally
            pr30_head[0] = HEAD_3
            pr40_open[0] = False
            with mock.patch.object(os, "getloadavg", side_effect=AssertionError("live getloadavg called")):
                r2 = tick.run_tick(jfile, dry_run=True, now=now + 60, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, gh=fake_gh, t3=fake_t3, fetch_current=True, loadavg=LOW_LOAD)
            self.assertIsNone(r2.error)
            self.assertEqual([a for a in r2.actions if a.kind == "gh_merge"], [])
            self.assertIn(f"gate:{REPO_AT}#30:{HEAD_3}", [a.target for a in r2.actions if a.kind == "t3_launch"])
            self.assertFalse(any(f"{REPO_CJ}#40" in a.target for a in r2.actions))

    def test_failure_paths_unreadable_partial_malformed_truncated_and_cli(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 100, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 50, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 90, "event": "totally_invented_event", "actor": "probe", "data": {}},
            ])
            dec, own = Path(td) / "d.json", Path(td) / "o.json"
            ok_gh = lambda a: (0, json.dumps({"data": {"r0": _empty_repo(), "r1": _empty_repo(), "r2": _empty_repo()}}))
            ok_t3 = lambda t, a: (0, json.dumps({"threads": [], "nextCursor": None}))

            bad_cases = [
                ("gh exit 1", lambda a: (1, "rate limit exceeded"), ok_t3, "github current state read failed"),
                ("gh bad json", lambda a: (0, "{not-json"), ok_t3, "malformed JSON"),
                ("gh graphql errors", lambda a: (0, json.dumps({"errors": [{"message": "forbidden"}], "data": {}})), ok_t3, "error"),
                ("gh partial repo missing", lambda a: (0, json.dumps({"data": {"r0": _empty_repo(), "r1": None, "r2": _empty_repo()}})), ok_t3, "malformed"),
                ("gh empty pullRequests dict", lambda a: (0, json.dumps({"data": {"r0": {"pullRequests": {}, "issues": _conn([])}, "r1": _empty_repo(), "r2": _empty_repo()}})), ok_t3, "malformed connection"),
                ("gh truncated PRs", lambda a: (0, json.dumps({"data": {"r0": {"pullRequests": _conn([], has_next=True), "issues": _conn([])}, "r1": _empty_repo(), "r2": _empty_repo()}})), ok_t3, "truncated"),
                ("gh truncated issue labels", lambda a: (0, json.dumps({"data": {"r0": {"pullRequests": _conn([]), "issues": _conn([{"number": 7, "title": "x", "body": "", "state": "OPEN", "labels": _labels(["stage:todo"], has_next=True)}])}, "r1": _empty_repo(), "r2": _empty_repo()}})), ok_t3, "truncated"),
                ("gh missing headRefOid", lambda a: (0, json.dumps({"data": {"r0": {"pullRequests": _conn([{"number": 9, "headRefOid": "", "isDraft": False, "labels": _labels([]), "closingIssuesReferences": _conn([])}]), "issues": _conn([])}, "r1": _empty_repo(), "r2": _empty_repo()}})), ok_t3, "missing headRefOid"),
                ("t3 exit 1", ok_gh, lambda t, a: (1, "t3 offline"), "t3 current state read failed"),
                ("t3 bad json", ok_gh, lambda t, a: (0, "oops"), "malformed JSON"),
                ("t3 malformed thread row", ok_gh, lambda t, a: (0, json.dumps({"threads": [{"threadId": "thr-1", "status": "", "settled": False}], "nextCursor": None})), "malformed thread row"),
                ("t3 truncated", ok_gh, lambda t, a: (0, json.dumps({"threads": [], "nextCursor": 99})), "truncated"),
            ]
            for label, gfn, tfn, needle in bad_cases:
                res = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, gh=gfn, t3=tfn, fetch_current=True, loadavg=LOW_LOAD)
                self.assertEqual(res.actions, (), f"{label}: must plan nothing")
                self.assertIsNotNone(res.error, f"{label}: must report error")
                self.assertIn(needle, res.error or "", f"{label}: unexpected error {res.error!r}")

            r_bad_cs = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, current_state={"open_prs": {}}, loadavg=LOW_LOAD)
            self.assertEqual(r_bad_cs.actions, ())
            self.assertEqual(r_bad_cs.error, "invalid current_state")

            # Truly unknown event is STILL surfaced (only journal.KNOWN_EVENTS are classified)
            with mock.patch.object(os, "getloadavg", side_effect=AssertionError("live getloadavg called")):
                r_ok = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, gh=ok_gh, t3=ok_t3, fetch_current=True, loadavg=LOW_LOAD)
            self.assertIsNone(r_ok.error)
            self.assertEqual(r_ok.actions, ())
            self.assertEqual([u.get("event") for u in r_ok.unknown], ["totally_invented_event"])

            cfg_file, mod_file = Path(td) / "tickets.json", Path(td) / "models.json"
            cfg_file.write_text(json.dumps(TEST_CONFIG), encoding="utf-8")
            mod_file.write_text(json.dumps(TEST_MODELS), encoding="utf-8")

            # CLI: --offline-replay forbidden without --dry-run
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc_off = tick.main(["--offline-replay", "--journal", str(jfile), "--config", str(cfg_file), "--models", str(mod_file), "--now", str(now)])
            self.assertEqual(rc_off, 1)
            self.assertIn("--offline-replay requires --dry-run", err_buf.getvalue())

            # CLI: custom journal directory enforces current-state fetch and reports failure cleanly
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with mock.patch.object(tick, "_read_current_state", return_value=(None, "github unreachable")), \
                 mock.patch.object(tick, "_default_config", side_effect=AssertionError("live tickets.json read")), \
                 mock.patch.object(tick, "_load_json_optional", side_effect=AssertionError("live models.json read")):
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = tick.main(["--dry-run", "--json", "--journal", td, "--decisions", str(dec), "--owner-board", str(own), "--config", str(cfg_file), "--models", str(mod_file), "--now", str(now)])
            self.assertEqual(rc, 1)
            self.assertEqual([ln for ln in err_buf.getvalue().splitlines() if ln.strip()], ["tick: github unreachable"])
            self.assertNotIn("Traceback", err_buf.getvalue())
            parsed = json.loads(out_buf.getvalue())
            self.assertEqual(parsed["actions"], [])
            self.assertEqual(parsed["error"], "github unreachable")


    def test_text_blocker_ref_states_unblocks_closed_github_issue_without_journal_event(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # Journal saw #403 close, but NEVER saw #400 or CineJar#77 close.
                {"v": 1, "ts": now - 500, "event": "ticket_closed", "actor": "lane", "repo": REPO_AT, "ticket": 403, "data": {}},
            ])
            dec, own = Path(td) / "d.json", Path(td) / "o.json"
            gh_queries: list[str] = []

            def fake_gh(args):
                self.assertEqual(args[:2], ["api", "graphql"])
                q = args[3]
                gh_queries.append(q)
                if "pullRequests(states:OPEN" in q:
                    return 0, json.dumps({"data": {
                        "r0": {
                            "pullRequests": _conn([]),
                            "issues": _conn([
                                {"number": 401, "title": "AT-401 · Still open", "body": _ticket_body(), "state": "OPEN", "labels": _labels(["stage:backlog", "type:standard", "priority:1"]), "blockedBy": {"totalCount": 0, "nodes": []}},
                                {"number": 501, "title": "AT-501 · Unblocked by GH closed", "body": _ticket_body("- `src/u501.py`", blocked_by="#400", requires=f"{REPO_CJ}#77"), "state": "OPEN", "labels": _labels(["stage:todo", "type:standard", "priority:1"]), "blockedBy": {"totalCount": 0, "nodes": []}},
                                {"number": 502, "title": "AT-502 · Blocked by open #401", "body": _ticket_body("- `src/u502.py`", blocked_by="#401"), "state": "OPEN", "labels": _labels(["stage:todo", "type:standard", "priority:1"]), "blockedBy": {"totalCount": 0, "nodes": []}},
                                {"number": 503, "title": "AT-503 · Unblocked by journal #403", "body": _ticket_body("- `src/u503.py`", blocked_by="#403"), "state": "OPEN", "labels": _labels(["stage:todo", "type:standard", "priority:1"]), "blockedBy": {"totalCount": 0, "nodes": []}},
                            ]),
                        },
                        "r1": _empty_repo(),
                        "r2": _empty_repo(),
                    }})
                if "issueOrPullRequest(" in q:
                    self.assertNotIn("number:401", q)
                    self.assertNotIn("number:403", q)
                    return 0, json.dumps({"data": {
                        "r0": {"n0": {"state": "CLOSED"}},
                        "r1": {"n0": {"state": "MERGED"}},
                    }})
                raise AssertionError(f"unexpected gh query: {q}")

            ok_t3 = lambda t, a: (0, json.dumps({"threads": [], "nextCursor": None}))
            with mock.patch.object(os, "getloadavg", side_effect=AssertionError("live getloadavg called")), \
                 mock.patch.object(tick, "_run_gh", side_effect=AssertionError("live _run_gh called")):
                res = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, gh=fake_gh, t3=ok_t3, fetch_current=True, loadavg=LOW_LOAD)

            self.assertIsNone(res.error)
            self.assertEqual(len(gh_queries), 2)
            self.assertEqual(sorted(a.target for a in res.actions if a.kind == "t3_launch"), [
                f"ticket:{REPO_AT}#501:a1",
                f"ticket:{REPO_AT}#503:a1",
            ])
            self.assertEqual([a.target for a in res.actions if a.kind == "journal_event" and a.payload["event"].get("event") == "start_refused" and a.payload["event"]["data"].get("category") == "blocked"], [f"{REPO_AT}#502"])

            # Fail closed if ref_states GraphQL query fails, and no live gh call when current_state is passed with gh=None
            def failing_ref_gh(args):
                q = args[3]
                if "pullRequests(states:OPEN" in q:
                    return fake_gh(args)
                return 1, "graphql unavailable"

            with mock.patch.object(os, "getloadavg", side_effect=AssertionError("live getloadavg called")), \
                 mock.patch.object(tick, "_run_gh", side_effect=AssertionError("live _run_gh called")):
                r_fail = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, gh=failing_ref_gh, t3=ok_t3, fetch_current=True, loadavg=LOW_LOAD)
                r_no_gh = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, current_state={"open_prs": {}, "open_issues": {(REPO_AT, 501): {"repo": REPO_AT, "number": 501, "state": "OPEN", "title": "AT-501", "body": _ticket_body("- `src/u501.py`", blocked_by="#400"), "labels": ("stage:todo", "type:standard", "priority:1")}}, "unsettled_threads": {}}, loadavg=LOW_LOAD)
                r_extra = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, models=TEST_MODELS, decisions_path=dec, owner_board_path=own, current_state={"open_prs": {}, "open_issues": {(REPO_AT, 501): {"repo": REPO_AT, "number": 501, "state": "OPEN", "title": "AT-501", "body": _ticket_body("- `src/u501.py`", blocked_by="#400"), "labels": ("stage:todo", "type:standard", "priority:1")}}, "unsettled_threads": {}}, gh=lambda a: (_ for _ in ()).throw(AssertionError("gh called despite extra ref_states")), extra_state={"ref_states": {(REPO_AT, 400): "closed"}}, loadavg=LOW_LOAD)

            self.assertEqual([a.target for a in r_fail.actions if a.kind == "t3_launch"], [f"ticket:{REPO_AT}#503:a1"])
            self.assertEqual([a.target for a in r_no_gh.actions if a.kind == "t3_launch"], [])
            self.assertEqual([a.target for a in r_extra.actions if a.kind == "t3_launch"], [f"ticket:{REPO_AT}#501:a1"])

if __name__ == "__main__":
    unittest.main()
