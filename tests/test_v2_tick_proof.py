"""Proof tests and real journal replay for coordinator/v2/tick.py (Refs #2118)."""
from __future__ import annotations

import ast
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import pwd
import sys
import tempfile
import time
import unittest

from coordinator.v2 import journal, route, tick

ROOT = Path(__file__).resolve().parents[1]
V2_DIR = ROOT / "coordinator" / "v2"
TICK_PATH = V2_DIR / "tick.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
FALLBACK_FIXTURE = ROOT / "evidence" / "MO-2114" / "replay-fixture-2026-12-05.jsonl"

REPO_MO = "shyamsivakumar/mac-ops"
REPO_AT = "shyamsivakumar/alpha-agent"
REPO_SRW = "shyamsivakumar/strategy-replay-workbench"
HEAD_1 = "1" * 40
HEAD_2 = "2" * 40
HEAD_3 = "3" * 40
HEAD_4 = "4" * 40
HEAD_5 = "5" * 40


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_TICK_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        cand = home / JOURNAL_REL
        if cand.is_file():
            return cand
    return FALLBACK_FIXTURE


def _utc_ts(year: int, month: int, day: int, hh: int = 0, mm: int = 0, ss: int = 0) -> float:
    return datetime.datetime(year, month, day, hh, mm, ss, tzinfo=datetime.timezone.utc).timestamp()


def _write_jsonl(path: Path, rows: list[dict | str]) -> Path:
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write((row if isinstance(row, str) else json.dumps(row, separators=(",", ":"))) + "\n")
    return path


def _pass_reply(head: str) -> str:
    return f"Review complete.\nCHECK: PASS {head}\nPROVIDES: PASS {head}\nVERDICT: PASS"


def _fail_reply(head: str, path: str = "src/app.py", line: int = 42, text: str = "Missing nil guard") -> str:
    block = json.dumps({"verdict": "FAIL", "findings": [{"severity": "major", "path": path, "line": line, "text": text}]})
    return f"Review findings:\n```json\n{block}\n```\nCHECK: PASS {head}\nVERDICT: FAIL"


def _valid_ticket_body(scope_file: str = "src/feature.py") -> str:
    return "\n".join([
        "## Goal and why\nBuild the feature.",
        "## Context\nClean module.",
        f"## Scope and non-goals\nIn:\n- `{scope_file}`\nOut:\n- none",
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


class V2TickArchitectureTests(unittest.TestCase):
    def test_stdlib_only_and_no_old_harness_imports(self) -> None:
        tree = ast.parse(TICK_PATH.read_text(encoding="utf-8"), str(TICK_PATH))
        stdlib = getattr(sys, "stdlib_module_names", None)
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
        for mod in imports:
            self.assertFalse(mod.startswith(("coordinator.bin", "coordinator.overnight")), f"old harness import forbidden: {mod}")
            top = mod.split(".", 1)[0]
            if stdlib is not None:
                self.assertIn(top, stdlib | {"coordinator"}, f"non-stdlib import in tick.py: {mod}")

    def test_no_other_v2_module_has_external_io_imports(self) -> None:
        forbidden = {"subprocess", "urllib", "socket", "http", "fcntl", "shutil", "tempfile"}
        for path in sorted(V2_DIR.glob("*.py")):
            if path.name == "tick.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".", 1)[0], forbidden, f"I/O import {alias.name} in {path.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".", 1)[0], forbidden, f"I/O import {node.module} in {path.name}")

    def test_exact_axiomatic_tier_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [])
            seen: list[str] = []
            res = tick.run_tick(
                jfile, dry_run=True, now=1000.0,
                decisions_path=Path(td) / "decisions.json",
                owner_board_path=Path(td) / "owner.json",
                on_tier=seen.append,
            )
            self.assertEqual(tuple(seen), tick.TIERS)
            self.assertEqual(res.tiers, ("journal", "claims", "route", "launch", "gate", "fix", "land", "reap", "start", "ask"))


class V2TickActionKindsAndIdempotencyTests(unittest.TestCase):
    def test_every_action_kind_performed_and_journaled_once(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = Path(td) / "events-2026-12.jsonl"
            dec_file = Path(td) / "decisions.json"
            own_file = Path(td) / "mac-ops-owner.json"

            seed: list[dict] = [
                # 1. Open PR with PASS verdict -> gh_merge (then Ticket 101 closed on Tick 2)
                {"v": 1, "ts": now - 500, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 10, "ticket": 101, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 450, "event": "launched", "actor": "coordq", "repo": REPO_AT, "pr": 10, "head": HEAD_1, "kind": "build", "thread": "thr-build-10", "model": "gemini-4-neon", "data": {}},
                {"v": 1, "ts": now - 400, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 10, "head": HEAD_1, "thread": "thr-gate-10", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                # 2. Already-merged PASS PR with open ticket -> gh_close
                {"v": 1, "ts": now - 600, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 102, "data": {"labels": ["stage:started", "type:standard"]}},
                {"v": 1, "ts": now - 550, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 11, "ticket": 102, "head": HEAD_2, "thread": "thr-gate-11", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                {"v": 1, "ts": now - 500, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 11, "ticket": 102, "head": HEAD_2, "data": {"verdict": "PASS"}},
                # 3. Open PR with no verdict -> t3_launch (gate review)
                {"v": 1, "ts": now - 300, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 12, "ticket": 103, "head": HEAD_3, "data": {"base": "main"}},
                # 4. Open PR in non-loose repo with FAIL verdict -> t3_launch (fix)
                {"v": 1, "ts": now - 350, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 13, "ticket": 104, "head": HEAD_4, "data": {"base": "main"}},
                {"v": 1, "ts": now - 300, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 13, "head": HEAD_4, "thread": "thr-gate-13", "model": "gpt-6.2-astra",
                 "data": {"verdict": "FAIL", "base": "main", "reply": _fail_reply(HEAD_4)}},
                # 5. Open PR at round cap (3 failed heads) -> gh_comment (round_cap) + journal merge_held + board_sync
                {"v": 1, "ts": now - 900, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 14, "ticket": 105, "head": "a" * 40, "data": {"base": "main"}},
                {"v": 1, "ts": now - 850, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 14, "head": "a" * 40, "thread": "thr-g14a", "model": "gpt-6.2-astra",
                 "data": {"verdict": "FAIL", "base": "main", "reply": _fail_reply("a" * 40)}},
                {"v": 1, "ts": now - 800, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 14, "head": "b" * 40, "data": {"base": "main"}},
                {"v": 1, "ts": now - 750, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 14, "head": "b" * 40, "thread": "thr-g14b", "model": "gpt-6.2-astra",
                 "data": {"verdict": "FAIL", "base": "main", "reply": _fail_reply("b" * 40)}},
                {"v": 1, "ts": now - 700, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 14, "head": HEAD_5, "data": {"base": "main"}},
                {"v": 1, "ts": now - 650, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 14, "head": HEAD_5, "thread": "thr-g14c", "model": "gpt-6.2-astra",
                 "data": {"verdict": "FAIL", "base": "main", "reply": _fail_reply(HEAD_5)}},
                # 6. Expired claim -> claim_release
                {"v": 1, "ts": now - 2000, "event": "claim", "actor": "claims", "repo": REPO_AT, "ticket": 201,
                 "data": {"claim_id": "claim-exp-1", "action": "acquire", "owner": f"ticket:{REPO_AT}#201:a1", "files": ["src/old.py"], "expires_at": now - 100}},
                # 7. Dead silent run (older than BACKSTOP_SECONDS) -> t3_settle + run_reaped
                {"v": 1, "ts": now - 10000, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_AT}#202:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 202, "thread": "thr-dead-202", "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
                # 8. Finished attempt needing launch reconciliation -> journal_event (attempt_ended)
                {"v": 1, "ts": now - 500, "event": "attempt_started", "actor": "launch", "attempt": f"ticket:{REPO_AT}#203:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 203, "thread": "thr-done-203", "model": "gemini-4-neon", "data": {"provider": "antigravity"}},
                {"v": 1, "ts": now - 400, "event": "job_ended", "actor": "runner", "attempt": f"ticket:{REPO_AT}#203:a1", "thread": "thr-done-203",
                 "data": {"outcome": "completed"}},
                # 9. Ready ticket to start -> t3_launch (build) + gh_label (stage:started) + claim acquire + ticket_started
                {"v": 1, "ts": now - 120, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 301,
                 "data": {"key": "AT-301", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _valid_ticket_body("src/new_mod.py")}},
                # 10. Repeatedly refused ticket -> park (gh_label stage:parked + gh_comment + start_refused parked=True)
                {"v": 1, "ts": now - 200, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 302,
                 "data": {"key": "AT-302", "labels": ["stage:todo"], "body": _valid_ticket_body("src/broken.py")}},
                {"v": 1, "ts": now - 180, "event": "start_refused", "actor": "start", "repo": REPO_AT, "ticket": 302, "data": {"reason": "missing type label", "category": "type_label", "consecutive": 1}},
                {"v": 1, "ts": now - 150, "event": "start_refused", "actor": "start", "repo": REPO_AT, "ticket": 302, "data": {"reason": "missing type label", "category": "type_label", "consecutive": 2}},
                # 11. Owner-board merge hold -> board_sync (owner)
                {"v": 1, "ts": now - 100, "event": "merge_held", "actor": "lane", "repo": REPO_MO, "pr": 55, "head": HEAD_1, "data": {"reason": "manual check"}},
            ]
            _write_jsonl(jfile, seed)

            gh_calls: list[list[str]] = []
            t3_calls: list[tuple[str, dict]] = []
            thr_counter = [0]

            def fake_gh(args):
                gh_calls.append(list(args))
                return 0, "ok"

            def fake_t3(tool, args):
                t3_calls.append((tool, dict(args)))
                if tool == "t3_thread_launch":
                    thr_counter[0] += 1
                    return 0, json.dumps({"threadId": f"thr-new-{thr_counter[0]}"})
                return 0, json.dumps({"ok": True})

            explicit_wants = [{"tool": "t3_thread_send", "kind": "send", "threadId": "thr-live-99", "clientRequestId": "send:ping:1", "brief": "status check"}]

            # Tick 1
            r1 = tick.run_tick(
                jfile, now=now, wants=explicit_wants,
                decisions_path=dec_file, owner_board_path=own_file,
                gh=fake_gh, t3=fake_t3,
            )
            self.assertEqual(r1.tiers, tick.TIERS)
            self.assertEqual(r1.unknown, ())
            self.assertEqual(r1.unreadable, 0)
            self.assertTrue(all(ar.ok for ar in r1.results), f"unexpected failures: {[ar for ar in r1.results if not ar.ok]}")

            # Every single action kind was executed!
            expected_kinds = {"gh_merge", "gh_close", "gh_label", "gh_comment", "t3_launch", "t3_send", "t3_settle", "claim_release", "board_sync", "journal_event"}
            self.assertTrue(expected_kinds.issubset(set(r1.counts.keys())), f"missing kinds: {expected_kinds - set(r1.counts.keys())}")

            # Verify exact gh and t3 commands issued once
            self.assertTrue(any(c[:4] == ["pr", "merge", "10", "-R"] and "--match-head-commit" in c for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "close", "102", "-R"] for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "edit", "301", "-R"] and "stage:started" in c for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "edit", "302", "-R"] and "stage:parked" in c for c in gh_calls))
            self.assertTrue(any(c[:4] == ["pr", "comment", "14", "-R"] for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "comment", "302", "-R"] for c in gh_calls))
            self.assertTrue(any(tool == "t3_thread_send" and args["threadId"] == "thr-live-99" for tool, args in t3_calls))
            self.assertTrue(any(tool == "t3_thread_organize" and args["threadId"] == "thr-dead-202" for tool, args in t3_calls))
            launch_cids = {args["clientRequestId"] for tool, args in t3_calls if tool == "t3_thread_launch"}
            self.assertIn(f"gate:{REPO_AT}#12:{HEAD_3}", launch_cids)
            self.assertIn(f"fix:{REPO_AT}#13:{HEAD_4}", launch_cids)
            self.assertIn(f"ticket:{REPO_AT}#301:a1", launch_cids)

            # Verify both board files written
            dec_board = json.loads(dec_file.read_text(encoding="utf-8"))
            own_board = json.loads(own_file.read_text(encoding="utf-8"))
            self.assertTrue(any(it["id"] == f"round-cap:{REPO_AT}#14" for it in dec_board["items"]))
            self.assertTrue(any(it["id"] == f"merge-hold:{REPO_MO}#55" for it in own_board["items"]))

            # Every appended journal event re-parses with 0 unknowns
            re_stream = journal.read(jfile)
            self.assertEqual(re_stream.unknown, ())
            self.assertEqual(re_stream.unreadable, 0)
            appended_names = {ev["event"] for ev in r1.appended}
            for req_ev in ("merge_intent", "merged", "ticket_closed", "attempt_started", "attempt_ended", "launched", "gate_queued", "fix_sent", "ticket_started", "claim", "claim_released", "run_reaped", "round_cap", "route_observed", "decision_raised", "start_refused"):
                self.assertIn(req_ev, appended_names, f"missing journaled event {req_ev}")

            # Tick 2: idempotency — nothing from Tick 1 is duplicated (only newly merged PR #10 closes ticket #101!)
            gh_calls.clear()
            t3_calls.clear()
            r2 = tick.run_tick(
                jfile, now=now + 30.0, wants=explicit_wants,
                decisions_path=dec_file, owner_board_path=own_file,
                gh=fake_gh, t3=fake_t3,
            )
            self.assertEqual(r2.unknown, ())
            self.assertEqual(t3_calls, [], f"Tick 2 must not re-run t3 calls: {t3_calls}")
            self.assertEqual(gh_calls, [["issue", "close", "101", "-R", REPO_AT, "--comment", "Closed after PR #10 merged (merged_pass)."]])
            self.assertNotIn("board_sync", r2.counts)
            self.assertNotIn("claim_release", r2.counts)
            self.assertNotIn("gh_merge", r2.counts)

            # Tick 3: fully settled — zero external gh/t3/board actions
            gh_calls.clear()
            t3_calls.clear()
            r3 = tick.run_tick(
                jfile, now=now + 60.0, wants=explicit_wants,
                decisions_path=dec_file, owner_board_path=own_file,
                gh=fake_gh, t3=fake_t3,
            )
            self.assertEqual(gh_calls, [])
            self.assertEqual(t3_calls, [])
            self.assertEqual(r3.actions, ())

    def test_dry_run_writes_nothing(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 500, "event": "pr_opened", "actor": "lane", "repo": REPO_AT, "pr": 10, "ticket": 101, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 400, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 10, "head": HEAD_1, "thread": "thr-g10", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                {"v": 1, "ts": now - 300, "event": "merge_held", "actor": "lane", "repo": REPO_MO, "pr": 22, "head": HEAD_2, "data": {"reason": "manual"}},
            ])
            before = jfile.read_bytes()
            dec_file = Path(td) / "decisions.json"
            own_file = Path(td) / "owner.json"
            called: list[str] = []

            def fail_gh(args):
                called.append(f"gh:{args}")
                return 0, ""

            def fail_t3(tool, args):
                called.append(f"t3:{tool}")
                return 0, ""

            res = tick.run_tick(
                jfile, dry_run=True, now=now,
                decisions_path=dec_file, owner_board_path=own_file,
                gh=fail_gh, t3=fail_t3,
            )
            self.assertTrue(res.dry_run)
            self.assertEqual(called, [])
            self.assertEqual(res.appended, ())
            self.assertEqual(jfile.read_bytes(), before)
            self.assertFalse(dec_file.exists())
            self.assertFalse(own_file.exists())
            self.assertGreater(len(res.actions), 0)
            self.assertTrue(all(r.skipped for r in res.results))

            # CLI --dry-run --json also writes nothing and outputs valid JSON
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = tick.main(["--dry-run", "--json", "--journal", str(jfile), "--decisions", str(dec_file), "--owner-board", str(own_file), "--now", str(now)])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertTrue(parsed["dry_run"])
            self.assertEqual(parsed["appended"], 0)
            self.assertEqual(parsed["tiers"], list(tick.TIERS))
            self.assertEqual(jfile.read_bytes(), before)
            self.assertFalse(dec_file.exists())
            self.assertFalse(own_file.exists())


class V2TickFailurePathsTests(unittest.TestCase):
    def test_mid_wait_state_changes_head_move_rate_limit_and_external_merge(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # PR 20 has no verdict -> Tick 1 tries to gate HEAD_1, gets HTTP 429 from openai-api
                {"v": 1, "ts": now - 100, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 20, "ticket": 201, "head": HEAD_1, "data": {"base": "main"}},
                # PR 21 has no verdict -> Tick 1 gates HEAD_2, then externally merges before Tick 2
                {"v": 1, "ts": now - 100, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 21, "ticket": 202, "head": HEAD_2, "data": {"base": "main"}},
            ])
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            launched_models: list[str] = []
            fail_once = [True]

            def t3_rate_limited(tool, args):
                if tool == "t3_thread_launch":
                    sel = args.get("modelSelection") or {}
                    launched_models.append(f"{sel.get('instanceId')}:{sel.get('model')}")
                    if fail_once[0]:
                        fail_once[0] = False
                        return 1, json.dumps({"status": 429, "error": {"message": "rate limit exceeded, retry later"}})
                    return 0, json.dumps({"threadId": f"thr-{len(launched_models)}"})
                return 0, "{}"

            r1 = tick.run_tick(jfile, now=now, decisions_path=dec_file, owner_board_path=own_file, gh=lambda a: (0, "ok"), t3=t3_rate_limited)
            self.assertTrue(any(ev["event"] == "limit_learned" for ev in r1.appended), "429 must append limit_learned")

            # Mid-wait state change before Tick 2:
            # 1) PR 20 pushes HEAD_3 (stale HEAD_1 superseded)
            # 2) PR 21 merges outside the lane
            with open(jfile, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"v": 1, "ts": now + 10, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 20, "head": HEAD_3, "data": {"base": "main"}}) + "\n")
                fh.write(json.dumps({"v": 1, "ts": now + 12, "event": "merged_outside_lane", "actor": "lane", "repo": REPO_AT, "pr": 21, "ticket": 202, "head": HEAD_2, "data": {}}) + "\n")

            first_model = launched_models[0]
            launched_models.clear()
            gh_calls: list[list[str]] = []
            r2 = tick.run_tick(jfile, now=now + 20, decisions_path=dec_file, owner_board_path=own_file, gh=lambda a: (gh_calls.append(list(a)) or (0, "ok")), t3=t3_rate_limited)
            self.assertEqual(len(launched_models), 1)
            self.assertNotEqual(launched_models[0], first_model, "Tick 2 must reroute around learned rate limit")
            self.assertTrue(any(ev.get("event") == "gate_queued" and ev.get("head") == HEAD_3 for ev in r2.appended))
            self.assertFalse(any(c[:2] == ["pr", "merge"] for c in gh_calls), "externally merged PR must never be merged again")

    def test_bad_input_unknown_shapes_unreadable_and_untrusted_targets(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            # 1. Malformed JSON, unknown event shape, bad payload alongside a valid event
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                "{not-valid-json",
                {"v": 1, "ts": now - 50, "event": "totally_invented_event", "actor": "test", "data": {}},
                {"v": 1, "ts": now - 40, "event": "claim", "actor": "test", "repo": REPO_AT, "ticket": 9, "data": {"action": "acquire"}},
                {"v": 1, "ts": now - 30, "event": "pr_opened", "actor": "lane", "repo": REPO_AT, "pr": 30, "head": HEAD_1, "data": {"base": "main"}},
            ])
            res = tick.run_tick(jfile, dry_run=True, now=now, decisions_path=Path(td) / "d.json", owner_board_path=Path(td) / "o.json")
            self.assertGreaterEqual(len(res.unknown), 3)
            self.assertGreaterEqual(res.unreadable, 1)
            self.assertTrue(any(a.kind == "t3_launch" and f"gate:{REPO_AT}#30:{HEAD_1}" == a.target for a in res.actions))

            # 2. Missing journal path prints one stderr line, no traceback, exits 1
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = tick.main(["--dry-run", "--journal", str(Path(td) / "missing.jsonl")])
            self.assertEqual(rc, 1)
            err_lines = [ln for ln in err_buf.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(err_lines), 1)
            self.assertNotIn("Traceback", err_buf.getvalue())

            # 3. Invalid now rejected cleanly
            with self.assertRaises(ValueError):
                tick.run_tick(jfile, dry_run=True, now=float("nan"))

            # 4. Untrusted flag/shell-injection values rejected before invoking gh/t3
            invoked: list[str] = []
            bad_actions = [
                tick.Action("gh_merge", "bad", "bad", {"repo": "--evil/repo", "pr": 1, "head": HEAD_1}),
                tick.Action("gh_merge", "bad", "bad", {"repo": REPO_AT, "pr": 1, "head": "not-a-sha;rm -rf"}),
                tick.Action("gh_label", "bad", "bad", {"repo": REPO_AT, "ticket": 1, "label": "--add-admin"}),
                tick.Action("t3_settle", "bad", "bad", {"thread": "$(whoami)"}),
            ]
            jstate = journal.state(())
            rstate = route.fold(())
            for act in bad_actions:
                out = tick._execute_action(
                    act, now=now, jstate=jstate, route_state=rstate,
                    in_tick_prov=tick.Counter(), failed_keys=set(),
                    gh=lambda a: (invoked.append(str(a)) or (0, "")),
                    t3=lambda t, a: (invoked.append(t) or (0, "")),
                    sync_board=lambda b, c, w: False, append_now=lambda r: None,
                )
                self.assertFalse(out.ok)
            self.assertEqual(invoked, [])

    def test_partial_failure_isolates_errors_and_skips_dependent_label(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # PR 40 PASS -> merge FAILS (conflict)
                {"v": 1, "ts": now - 200, "event": "pr_opened", "actor": "lane", "repo": REPO_AT, "pr": 40, "ticket": 401, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 180, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 40, "head": HEAD_1, "thread": "thr-g40", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                # PR 41 PASS -> merge SUCCEEDS
                {"v": 1, "ts": now - 200, "event": "pr_opened", "actor": "lane", "repo": REPO_AT, "pr": 41, "ticket": 402, "head": HEAD_2, "data": {"base": "main"}},
                {"v": 1, "ts": now - 180, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 41, "head": HEAD_2, "thread": "thr-g41", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                # Merged PR 42 -> close FAILS (500 error)
                {"v": 1, "ts": now - 300, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 42, "ticket": 403, "head": HEAD_3, "thread": "thr-g42", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_3)}},
                {"v": 1, "ts": now - 250, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 42, "ticket": 403, "head": HEAD_3, "data": {"verdict": "PASS"}},
                # Ready ticket 404 -> t3_launch FAILS with 429 -> dependent gh_label stage:started MUST be skipped!
                {"v": 1, "ts": now - 100, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 404,
                 "data": {"key": "AT-404", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _valid_ticket_body("src/fail_launch.py")}},
            ])
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            gh_calls: list[list[str]] = []

            def partial_gh(args):
                gh_calls.append(list(args))
                if args[:3] == ["pr", "merge", "40"]:
                    return 1, "Pull request is not mergeable"
                if args[:3] == ["issue", "close", "403"]:
                    return 1, "HTTP 502 Bad Gateway"
                return 0, "ok"

            def partial_t3(tool, args):
                return 1, json.dumps({"status": 429, "error": "too many requests"})

            res = tick.run_tick(jfile, now=now, decisions_path=dec_file, owner_board_path=own_file, gh=partial_gh, t3=partial_t3)
            ev_by_type = [(e["event"], e.get("pr"), e.get("ticket")) for e in res.appended]
            # PR 40 held, PR 41 merged, ticket 403 close_failed, ticket 404 launch_failed + limit_learned
            self.assertIn(("merge_held", 40, 401), ev_by_type)
            self.assertNotIn(("merged", 40, 401), ev_by_type)
            self.assertIn(("merged", 41, 402), ev_by_type)
            self.assertIn(("close_failed", 42, 403), ev_by_type)
            self.assertTrue(any(e["event"] == "launch_failed" and e.get("ticket") == 404 for e in res.appended))
            self.assertTrue(any(e["event"] == "limit_learned" for e in res.appended))
            # Dependent gh_label for ticket 404 must NOT have been executed!
            self.assertFalse(any(c[:3] == ["issue", "edit", "404"] for c in gh_calls))
            # And ask still raised board cards for the failures in the same tick!
            dec_board = json.loads(dec_file.read_text(encoding="utf-8"))
            card_ids = {it["id"] for it in dec_board["items"]}
            self.assertIn(f"merge-hold:{REPO_AT}#40", card_ids)
            self.assertIn(f"close-failed:{REPO_AT}#403", card_ids)

    def test_multi_value_journal_files_repos_prs_tickets_and_boards(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            f1 = _write_jsonl(Path(td) / "events-2026-11.jsonl", [
                {"v": 1, "ts": now - 5000, "event": "scope_checked", "actor": "lane", "repo": REPO_SRW, "pr": 70, "ticket": 701, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 4900, "event": "merge_held", "actor": "lane", "repo": REPO_SRW, "pr": 71, "head": HEAD_2, "data": {"reason": "prompt hold"}},
            ])
            f2 = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 400, "event": "gate_verdict", "actor": "lane", "repo": REPO_SRW, "pr": 70, "head": HEAD_1, "thread": "thr-g70", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                {"v": 1, "ts": now - 300, "event": "merge_held", "actor": "lane", "repo": REPO_MO, "pr": 80, "head": HEAD_3, "data": {"reason": "manual"}},
                # Two ready tickets overlapping on the same file -> claims.admit admits lower ticket number only!
                {"v": 1, "ts": now - 200, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 801,
                 "data": {"key": "AT-801", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _valid_ticket_body("src/shared.py")}},
                {"v": 1, "ts": now - 190, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 802,
                 "data": {"key": "AT-802", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _valid_ticket_body("src/shared.py")}},
            ])
            dec_file, own_file = Path(td) / "decisions.json", Path(td) / "mac-ops-owner.json"
            t3_launches: list[dict] = []
            gh_calls: list[list[str]] = []

            def fake_t3(tool, args):
                if tool == "t3_thread_launch":
                    t3_launches.append(dict(args))
                    return 0, json.dumps({"threadId": f"thr-m-{len(t3_launches)}"})
                return 0, "{}"

            res = tick.run_tick(
                [f1, f2], now=now, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (gh_calls.append(list(a)) or (0, "ok")), t3=fake_t3,
            )
            self.assertEqual(res.unknown, ())
            self.assertTrue(any(c[:3] == ["pr", "merge", "70"] and REPO_SRW in c for c in gh_calls))
            started_cids = {a["clientRequestId"] for a in t3_launches}
            self.assertIn(f"ticket:{REPO_AT}#801:a1", started_cids)
            self.assertNotIn(f"ticket:{REPO_AT}#802:a1", started_cids, "overlapping ticket #802 must be deferred")
            # Both decisions and owner boards updated
            self.assertTrue(any(it["id"] == f"merge-hold:{REPO_SRW}#71" for it in json.loads(dec_file.read_text())["items"]))
            self.assertTrue(any(it["id"] == f"merge-hold:{REPO_MO}#80" for it in json.loads(own_file.read_text())["items"]))


class V2TickRealJournalReplayTests(unittest.TestCase):
    def test_live_journal_dry_run_under_10_seconds_and_zero_unknowns(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        with tempfile.TemporaryDirectory() as td:
            dec_file, own_file = Path(td) / "decisions.json", Path(td) / "mac-ops-owner.json"
            t0 = time.monotonic()
            res = tick.run_tick(jpath, dry_run=True, decisions_path=dec_file, owner_board_path=own_file)
            wall = time.monotonic() - t0
            self.assertLess(wall, 10.0, f"tick --dry-run took {wall:.2f}s (budget 10s)")
            self.assertEqual(res.tiers, tick.TIERS)
            self.assertEqual(res.unknown, (), f"unexpected unknown shapes: {res.unknown[:5]}")
            self.assertEqual(res.unreadable, 0)
            self.assertEqual(res.appended, ())
            self.assertGreater(len(res.actions), 0)
            self.assertFalse(dec_file.exists())
            self.assertFalse(own_file.exists())

    def test_replay_real_journal_days_compared_with_old_harness(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        day_start = _utc_ts(2026, 12, 5, 0, 0, 0)
        day_end = _utc_ts(2026, 12, 6, 23, 59, 59)
        day_stream = journal.read(jpath, since=day_start, until=day_end)
        self.assertGreater(len(day_stream), 100, "expected real 2026-12-05..06 journal events")

        # Identify real decision points where the old harness merged a PR after a gate PASS
        # or sent a fixer after a gate FAIL on a non-loose repo.
        verdict_info: dict[tuple[str, int, str], tuple[int, str]] = {}
        merge_points: list[tuple[int, str, int, str]] = []
        fix_points: list[tuple[int, str, int, str]] = []
        seen_merges: set[tuple[str, int, str]] = set()
        seen_fixes: set[tuple[str, int, str]] = set()
        for idx, ev in enumerate(day_stream):
            if ev.event == "gate_verdict" and ev.repo and ev.pr and ev.head:
                v = str(ev.data.get("verdict") or "")
                if v == "FAIL" or any(isinstance(ev.data.get(k), str) for k in ("lines", "reply", "text")):
                    verdict_info[(ev.repo, ev.pr, ev.head)] = (idx, v)
            elif ev.event == "merged" and ev.repo and ev.pr and ev.head:
                key = (ev.repo, ev.pr, ev.head)
                if key in verdict_info and verdict_info[key][1] == "PASS" and key not in seen_merges and len(merge_points) < 10:
                    seen_merges.add(key)
                    merge_points.append((idx, ev.repo, ev.pr, ev.head))
            elif ev.event == "fix_sent" and ev.repo and ev.pr and ev.head and ev.repo != REPO_MO:
                key = (ev.repo, ev.pr, ev.head)
                if key in verdict_info and verdict_info[key][1] == "FAIL" and key not in seen_fixes and len(fix_points) < 6:
                    seen_fixes.add(key)
                    # Replay right after gate_verdict FAIL, before old harness enqueued the fixer
                    fix_points.append((verdict_info[key][0] + 1, ev.repo, ev.pr, ev.head))

        self.assertGreaterEqual(len(merge_points), 5, "expected real PASS->merged decision points on 2026-12-05..06")
        self.assertGreaterEqual(len(fix_points), 3, "expected real FAIL->fix_sent decision points on 2026-12-05..06")

        with tempfile.TemporaryDirectory() as td:
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            merge_hits = 0
            for idx, repo, pr_num, head in merge_points:
                prefix = [e.to_dict() for e in day_stream[:idx] if e.repo == repo and e.pr == pr_num and e.event != "merge_intent"]
                tmp_j = _write_jsonl(Path(td) / f"merge_{idx}.jsonl", prefix)
                res = tick.run_tick(tmp_j, dry_run=True, now=day_stream[idx].ts, decisions_path=dec_file, owner_board_path=own_file)
                if any(a.kind == "gh_merge" and a.target == f"{repo}#{pr_num}" and a.payload.get("head") == head for a in res.actions):
                    merge_hits += 1

            fix_hits = 0
            for cut_idx, repo, pr_num, head in fix_points:
                prefix = [e.to_dict() for e in day_stream[:cut_idx] if e.repo == repo and e.pr == pr_num]
                tmp_j = _write_jsonl(Path(td) / f"fix_{cut_idx}.jsonl", prefix)
                res = tick.run_tick(tmp_j, dry_run=True, now=day_stream[cut_idx - 1].ts + 1.0, decisions_path=dec_file, owner_board_path=own_file)
                if any(a.kind == "t3_launch" and a.target == f"fix:{repo}#{pr_num}:{head}" for a in res.actions):
                    fix_hits += 1

            # Also replay full 2026-12-05 day end-to-end under 10s
            dec5_end = _utc_ts(2026, 12, 6, 0, 0, 0)
            res_day5 = tick.run_tick(jpath, dry_run=True, since=day_start, until=dec5_end, now=dec5_end, decisions_path=dec_file, owner_board_path=own_file)
            self.assertLess(res_day5.elapsed_seconds, 10.0)
            self.assertEqual(res_day5.unknown, ())
            self.assertEqual(res_day5.tiers, tick.TIERS)
            self.assertGreater(len(res_day5.actions), 0)
            self.assertEqual(merge_hits, len(merge_points), f"merge agreement {merge_hits}/{len(merge_points)}")
            self.assertEqual(fix_hits, len(fix_points), f"fix agreement {fix_hits}/{len(fix_points)}")


if __name__ == "__main__":
    unittest.main()
