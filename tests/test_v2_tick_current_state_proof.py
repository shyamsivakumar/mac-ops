"""Empirical proof tests for Harness v2 current-state-only tick planning (Refs #2155)."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from coordinator.v2 import journal, tick

REPO_AT = "shyamsivakumar/alpha-agent"
REPO_MO = "shyamsivakumar/mac-ops"
REPO_CJ = "shyamsivakumar/CineJar"
HEAD_1 = "1" * 40
HEAD_2 = "2" * 40
HEAD_3 = "3" * 40
HEAD_4 = "4" * 40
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


def _ticket_body(scope_lines: str = "- `src/feature.py`") -> str:
    return "\n".join([
        "## Goal and why\nShip feature.",
        "## Context\nClean module.",
        f"## Scope and non-goals\nIn:\n{scope_lines}\nOut:\n- none",
        "## Design fit\nFits module.",
        "## Blocked by\nNone.",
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


class V2TickCurrentStateProofTests(unittest.TestCase):
    def test_settled_history_plans_nothing_and_only_open_work_is_planned(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # Historical PR #10: journal thinks open + PASS, but already merged on GitHub
                {"v": 1, "ts": now - 5000, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 10, "ticket": 100, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 4900, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 10, "head": HEAD_1, "thread": "thr-g10", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                # Historical merged PR #11 -> ticket #101 already closed on GitHub
                {"v": 1, "ts": now - 4800, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 101, "data": {"labels": ["stage:started", "type:standard"]}},
                {"v": 1, "ts": now - 4700, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 11, "ticket": 101, "head": HEAD_2, "thread": "thr-g11", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                {"v": 1, "ts": now - 4600, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 11, "ticket": 101, "head": HEAD_2, "data": {"verdict": "PASS"}},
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
                # Genuinely open PR #20 with PASS verdict on current head -> MUST plan gh_merge
                {"v": 1, "ts": now - 400, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 20, "ticket": 200, "head": HEAD_3, "data": {"base": "main"}},
                {"v": 1, "ts": now - 300, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 20, "head": HEAD_3, "thread": "thr-g20", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_3)}},
                # Genuinely unsettled dead thread referenced by two dead runs -> MUST plan exactly ONE t3_settle
                {"v": 1, "ts": now - 12000, "event": "attempt_started", "actor": "launch", "attempt": "build:dead1", "kind": "build",
                 "repo": REPO_AT, "ticket": 205, "thread": "thr-unsettled-dead", "model": "gemini-4-neon", "data": {}},
                {"v": 1, "ts": now - 11000, "event": "job_ended", "actor": "runner", "attempt": "build:dead1", "thread": "thr-unsettled-dead", "data": {"outcome": "interrupted"}},
                {"v": 1, "ts": now - 10900, "event": "attempt_started", "actor": "launch", "attempt": "build:dead2", "kind": "build",
                 "repo": REPO_AT, "ticket": 205, "thread": "thr-unsettled-dead", "model": "gemini-4-neon", "data": {}},
                {"v": 1, "ts": now - 10800, "event": "job_ended", "actor": "runner", "attempt": "build:dead2", "thread": "thr-unsettled-dead", "data": {"outcome": "interrupted"}},
                # Already-receipted launch for open ticket #204 -> must NOT launch again
                {"v": 1, "ts": now - 200, "event": "launched", "actor": "tick", "attempt": f"ticket:{REPO_AT}#204:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 204, "thread": "thr-rcpt-204", "model": "gemini-4-neon", "data": {}},
            ])
            current_state = {
                "open_prs": {
                    (REPO_AT, 20): {"repo": REPO_AT, "number": 20, "state": "open", "head": HEAD_3, "base": "main", "draft": False, "ticket": 200, "labels": ()},
                },
                "open_issues": {
                    # Already started -> must not launch or relabel or refuse
                    (REPO_AT, 200): {"repo": REPO_AT, "number": 200, "state": "OPEN", "title": "AT-200 · Open", "body": _ticket_body(), "labels": ("stage:started", "type:standard", "priority:1")},
                    # Open todo WITH live running thread -> must not launch
                    (REPO_AT, 201): {"repo": REPO_AT, "number": 201, "state": "OPEN", "title": "AT-201 · Live", "body": _ticket_body("- `src/live.py`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                    # Open todo WITH already-receipted launch -> must not launch
                    (REPO_AT, 204): {"repo": REPO_AT, "number": 204, "state": "OPEN", "title": "AT-204 · Receipted", "body": _ticket_body("- `src/rcpt.py`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                    # Genuinely ready open todo (also includes non-relative '/health' token in scope) -> MUST launch + label
                    (REPO_AT, 202): {"repo": REPO_AT, "number": 202, "state": "OPEN", "title": "AT-202 · Ready", "body": _ticket_body("- `src/ready.py`\n- `/health`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                },
                "unsettled_threads": {
                    "thr-live-201": {"status": "running", "title": "AT-201 · Live", "projectId": "mcp:proj-at", "updatedAt": now - 10},
                    "thr-unsettled-dead": {"status": "interrupted", "title": "old dead run", "projectId": "mcp:proj-at", "updatedAt": now - 10800},
                },
            }
            # Direct journal.reconcile check: drops closed/merged PRs, closes absent tickets, ends settled runs
            raw_state = journal.state(journal.read(jfile), now=now)
            rec_state = journal.reconcile(raw_state, current_state)
            self.assertEqual(set(rec_state.open_prs.keys()), {(REPO_AT, 20)})
            self.assertEqual(rec_state.tickets[(REPO_AT, 102)].stage, "closed")
            self.assertEqual(rec_state.runs[f"ticket:{REPO_AT}#103:a1"].status, "ended")

            dec, own = Path(td) / "decisions.json", Path(td) / "owner.json"
            r1 = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, decisions_path=dec, owner_board_path=own, current_state=current_state)
            r2 = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, decisions_path=dec, owner_board_path=own, current_state=current_state)

            self.assertIsNone(r1.error)
            self.assertEqual(r1.unknown, (), f"expected 0 unknowns, got {r1.unknown}")
            self.assertEqual([(a.kind, a.target, a.detail) for a in r1.actions], [(a.kind, a.target, a.detail) for a in r2.actions], "dry-run must be idempotent with no growth")

            by_kind: dict[str, list[str]] = {}
            for a in r1.actions:
                by_kind.setdefault(a.kind, []).append(a.target)
            # Zero actions for already-merged PR #10, closed issue #101/#102, settled thread, superseded claim, or closed board card
            self.assertEqual(by_kind.get("gh_merge", []), [f"{REPO_AT}#20"])
            self.assertEqual(by_kind.get("gh_close", []), [])
            self.assertEqual(by_kind.get("claim_release", []), [])
            self.assertEqual(by_kind.get("board_sync", []), [])
            self.assertEqual(by_kind.get("t3_settle", []), ["thr-unsettled-dead"])
            self.assertEqual(by_kind.get("t3_launch", []), [f"ticket:{REPO_AT}#202:a1"])
            self.assertEqual(by_kind.get("gh_label", []), [f"{REPO_AT}#202"])

    def test_fetch_current_multi_repo_paginated_t3_and_mid_wait_state_changes(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 500, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 30, "ticket": 300, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 400, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 30, "head": HEAD_1, "thread": "thr-g30", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                {"v": 1, "ts": now - 450, "event": "scope_checked", "actor": "lane", "repo": REPO_CJ, "pr": 40, "head": HEAD_2, "data": {"base": "main"}},
                {"v": 1, "ts": now - 350, "event": "gate_verdict", "actor": "lane", "repo": REPO_CJ, "pr": 40, "head": HEAD_2, "thread": "thr-g40", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
            ])
            # Multi-value state: 3 repos + paginated T3 threads (2 pages) + draft PR + PR body with fenced code ref
            pr30_head = [HEAD_1]
            pr40_open = [True]

            def fake_gh(args):
                self.assertEqual(args[:2], ["api", "graphql"])
                return 0, json.dumps({"data": {
                    "r0": {
                        "pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [
                            {"number": 30, "headRefOid": pr30_head[0], "baseRefName": "main", "headRefName": "feat-30", "isDraft": False,
                             "title": "AT-300", "body": "```\nRefs #999\n```\nRefs #300", "createdAt": "2026-12-06T20:00:00Z", "labels": {"nodes": []}},
                            {"number": 31, "headRefOid": HEAD_4, "baseRefName": "main", "headRefName": "wip", "isDraft": True,
                             "title": "Draft", "body": "", "createdAt": "2026-12-06T20:00:00Z", "labels": {"nodes": []}},
                        ]},
                        "issues": {"pageInfo": {"hasNextPage": False}, "nodes": [
                            {"number": 300, "title": "AT-300 · Has PR", "body": _ticket_body(), "state": "OPEN", "labels": {"nodes": [{"name": "stage:todo"}, {"name": "type:standard"}, {"name": "priority:1"}]}, "blockedBy": {"totalCount": 0, "nodes": []}},
                        ]},
                    },
                    "r1": {
                        "pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                        "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                    },
                    "r2": {
                        "pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": (
                            [{"number": 40, "headRefOid": HEAD_2, "baseRefName": "main", "headRefName": "cj-40", "isDraft": False,
                              "title": "JAR-40", "body": "", "createdAt": "2026-12-06T20:00:00Z", "labels": {"nodes": []}}] if pr40_open[0] else []
                        )},
                        "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []},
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
            r1 = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, decisions_path=dec, owner_board_path=own, gh=fake_gh, t3=fake_t3, fetch_current=True)
            self.assertIsNone(r1.error)
            self.assertEqual(t3_pages_seen, [None, 1])
            merges1 = sorted(a.target for a in r1.actions if a.kind == "gh_merge")
            self.assertEqual(merges1, [f"{REPO_CJ}#40", f"{REPO_AT}#30"])
            # Draft PR #31 is never gated/merged; issue #300 is blocked by open PR #30 (Refs #300 parsed, not fenced #999)
            self.assertFalse(any("#31" in a.target for a in r1.actions))
            self.assertFalse(any(a.kind == "t3_launch" and "300" in a.target for a in r1.actions))

            # Mid-wait state changes: PR #30 head moves to HEAD_3; PR #40 merges externally
            pr30_head[0] = HEAD_3
            pr40_open[0] = False
            r2 = tick.run_tick(jfile, dry_run=True, now=now + 60, config=TEST_CONFIG, decisions_path=dec, owner_board_path=own, gh=fake_gh, t3=fake_t3, fetch_current=True)
            self.assertIsNone(r2.error)
            self.assertEqual([a for a in r2.actions if a.kind == "gh_merge"], [], "moved head and externally merged PR must not merge")
            self.assertIn(f"gate:{REPO_AT}#30:{HEAD_3}", [a.target for a in r2.actions if a.kind == "t3_launch"])
            self.assertFalse(any(f"{REPO_CJ}#40" in a.target for a in r2.actions))

    def test_failure_paths_unreadable_partial_malformed_and_true_unknowns(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 100, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 50, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 90, "event": "totally_invented_event", "actor": "probe", "data": {}},
            ])
            dec, own = Path(td) / "d.json", Path(td) / "o.json"
            ok_gh = lambda a: (0, json.dumps({"data": {f"r{i}": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}} for i in range(3)}}))
            ok_t3 = lambda t, a: (0, json.dumps({"threads": [], "nextCursor": None}))

            # 1. Bad/partial/truncated GitHub and T3 reads MUST plan nothing and report why
            bad_cases = [
                ("gh exit 1", lambda a: (1, "rate limit exceeded"), ok_t3, "github current state read failed"),
                ("gh bad json", lambda a: (0, "{not-json"), ok_t3, "malformed JSON"),
                ("gh graphql errors", lambda a: (0, json.dumps({"errors": [{"message": "forbidden"}], "data": {}})), ok_t3, "error"),
                ("gh partial repo missing", lambda a: (0, json.dumps({"data": {"r0": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}, "r1": None, "r2": None}})), ok_t3, "malformed"),
                ("gh truncated", lambda a: (0, json.dumps({"data": {"r0": {"pullRequests": {"pageInfo": {"hasNextPage": True}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}, "r1": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}, "r2": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}}})), ok_t3, "truncated"),
                ("gh missing headRefOid", lambda a: (0, json.dumps({"data": {"r0": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [{"number": 9, "headRefOid": "", "isDraft": False}]}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}, "r1": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}, "r2": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}}})), ok_t3, "missing headRefOid"),
                ("t3 exit 1", ok_gh, lambda t, a: (1, "t3 offline"), "t3 current state read failed"),
                ("t3 bad json", ok_gh, lambda t, a: (0, "oops"), "malformed JSON"),
                ("t3 truncated", ok_gh, lambda t, a: (0, json.dumps({"threads": [], "nextCursor": 99})), "truncated"),
            ]
            for label, gfn, tfn, needle in bad_cases:
                res = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, decisions_path=dec, owner_board_path=own, gh=gfn, t3=tfn, fetch_current=True)
                self.assertEqual(res.actions, (), f"{label}: must plan nothing")
                self.assertIsNotNone(res.error, f"{label}: must report error")
                self.assertIn(needle, res.error or "", f"{label}: unexpected error {res.error!r}")

            # 2. Malformed explicit current_state fails closed
            r_bad_cs = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, decisions_path=dec, owner_board_path=own, current_state={"open_prs": {}})
            self.assertEqual(r_bad_cs.actions, ())
            self.assertEqual(r_bad_cs.error, "invalid current_state")

            # 3. Truly unknown event is STILL surfaced (only journal.KNOWN_EVENTS are classified)
            r_ok = tick.run_tick(jfile, dry_run=True, now=now, config=TEST_CONFIG, decisions_path=dec, owner_board_path=own, gh=ok_gh, t3=ok_t3, fetch_current=True)
            self.assertIsNone(r_ok.error)
            self.assertEqual(r_ok.actions, ())
            self.assertEqual([u.get("event") for u in r_ok.unknown], ["totally_invented_event"])

            # 4. CLI failure reporting: prints one stderr line, no traceback, JSON has error + empty actions, exits 1
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with mock.patch.object(tick, "DEFAULT_JOURNAL_DIR", Path(td)), \
                 mock.patch.object(tick, "_read_current_state", return_value=(None, "github unreachable")):
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = tick.main(["--dry-run", "--json", "--decisions", str(dec), "--owner-board", str(own)])
            self.assertEqual(rc, 1)
            self.assertEqual([ln for ln in err_buf.getvalue().splitlines() if ln.strip()], ["tick: github unreachable"])
            self.assertNotIn("Traceback", err_buf.getvalue())
            parsed = json.loads(out_buf.getvalue())
            self.assertEqual(parsed["actions"], [])
            self.assertEqual(parsed["error"], "github unreachable")


if __name__ == "__main__":
    unittest.main()
