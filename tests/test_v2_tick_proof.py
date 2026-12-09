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
from unittest import mock

from coordinator.v2 import ask, claims, fix, gate, journal, land, launch, reap, route, start, tick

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


def _make_gh_mock(calls: list[list[str]], *, merged_heads: dict[tuple[str, str], str] | None = None, base: str = "main"):
    heads = merged_heads if merged_heads is not None else {}

    def fake_gh(args):
        argv = list(args)
        calls.append(argv)
        if argv[:2] == ["pr", "merge"]:
            pr_s, repo = argv[2], argv[argv.index("-R") + 1]
            if "--match-head-commit" in argv:
                heads[(repo, pr_s)] = argv[argv.index("--match-head-commit") + 1]
            return 0, "merged"
        if argv[:2] == ["pr", "view"]:
            pr_s, repo = argv[2], argv[argv.index("-R") + 1]
            head = heads.get((repo, pr_s), HEAD_1)
            return 0, json.dumps({"state": "MERGED", "mergedAt": "2026-12-06T12:00:00Z", "baseRefName": base, "headRefOid": head})
        return 0, "ok"

    return fake_gh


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

    def test_no_other_v2_module_has_write_or_external_io(self) -> None:
        forbidden_imports = {"subprocess", "urllib", "socket", "http", "fcntl", "shutil", "tempfile"}
        forbidden_attrs = {"write_text", "write_bytes", "unlink", "rmdir", "mkdir", "makedirs", "rename", "chmod", "touch"}
        forbidden_os_attrs = {"replace", "open", "remove", "unlink", "rename", "mkdir", "makedirs"}
        for path in sorted(V2_DIR.glob("*.py")):
            if path.name == "tick.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".", 1)[0], forbidden_imports, f"I/O import {alias.name} in {path.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".", 1)[0], forbidden_imports, f"I/O import {node.module} in {path.name}")
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id == "open":
                        # Only read-only journal.read may call open(..., "rb")
                        self.assertEqual(path.name, "journal.py", f"open() forbidden in {path.name}")
                        self.assertTrue(len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value == "rb")
                    elif isinstance(node.func, ast.Attribute):
                        if node.func.attr in forbidden_attrs:
                            self.fail(f"write I/O call .{node.func.attr}() forbidden in {path.name}")
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "os" and node.func.attr in forbidden_os_attrs:
                            self.fail(f"os.{node.func.attr}() forbidden in {path.name}")

    def test_exact_axiomatic_tier_order_via_instrumented_reducers(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 100, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 1, "head": HEAD_1, "data": {"base": "main"}},
            ])
            calls: list[str] = []

            def wrap(name, fn):
                def _inner(*a, **kw):
                    if not calls or calls[-1] != name:
                        calls.append(name)
                    return fn(*a, **kw)
                return _inner

            with (
                mock.patch.object(journal, "read", side_effect=wrap("journal", journal.read)),
                mock.patch.object(claims, "reduce", side_effect=wrap("claims", claims.reduce)),
                mock.patch.object(route, "fold", side_effect=wrap("route", route.fold)),
                mock.patch.object(launch, "plan", side_effect=wrap("launch", launch.plan)),
                mock.patch.object(gate, "decide", side_effect=wrap("gate", gate.decide)),
                mock.patch.object(fix, "decide", side_effect=wrap("fix", fix.decide)),
                mock.patch.object(land, "decide", side_effect=wrap("land", land.decide)),
                mock.patch.object(reap, "dead", side_effect=wrap("reap", reap.dead)),
                mock.patch.object(start, "ready", side_effect=wrap("start", start.ready)),
                mock.patch.object(ask, "evaluate", side_effect=wrap("ask", ask.evaluate)),
            ):
                res = tick.run_tick(
                    jfile, dry_run=True, now=now,
                    decisions_path=Path(td) / "decisions.json",
                    owner_board_path=Path(td) / "owner.json",
                )
            self.assertEqual(res.tiers, tick.TIERS)
            # First occurrence of every reducer matches exact axiomatic tier order
            first_seen = list(dict.fromkeys(calls))
            self.assertEqual(tuple(first_seen), tick.TIERS)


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
            fake_gh = _make_gh_mock(gh_calls)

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

            expected_kinds = {"gh_merge", "gh_close", "gh_label", "gh_comment", "t3_launch", "t3_send", "t3_settle", "claim_release", "board_sync", "journal_event"}
            self.assertTrue(expected_kinds.issubset(set(r1.counts.keys())), f"missing kinds: {expected_kinds - set(r1.counts.keys())}")

            self.assertTrue(any(c[:4] == ["pr", "merge", "10", "-R"] and "--match-head-commit" in c for c in gh_calls))
            self.assertTrue(any(c[:4] == ["pr", "view", "10", "-R"] for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "close", "102", "-R"] for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "edit", "301", "-R"] and "stage:started" in c for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "edit", "302", "-R"] and "stage:parked" in c for c in gh_calls))
            self.assertTrue(any(c[:4] == ["pr", "comment", "14", "-R"] and "v2-tick:" in c[-1] for c in gh_calls))
            self.assertTrue(any(c[:4] == ["issue", "comment", "302", "-R"] and "v2-tick:" in c[-1] for c in gh_calls))
            self.assertTrue(any(tool == "t3_thread_send" and args["threadId"] == "thr-live-99" for tool, args in t3_calls))
            self.assertTrue(any(tool == "t3_thread_organize" and args["threadId"] == "thr-dead-202" for tool, args in t3_calls))
            launch_cids = {args["clientRequestId"] for tool, args in t3_calls if tool == "t3_thread_launch"}
            self.assertIn(f"gate:{REPO_AT}#12:{HEAD_3}", launch_cids)
            self.assertIn(f"fix:{REPO_AT}#13:{HEAD_4}", launch_cids)
            self.assertIn(f"ticket:{REPO_AT}#301:a1", launch_cids)

            dec_board = json.loads(dec_file.read_text(encoding="utf-8"))
            own_board = json.loads(own_file.read_text(encoding="utf-8"))
            self.assertTrue(any(it["id"] == f"round-cap:{REPO_AT}#14" for it in dec_board["items"]))
            self.assertTrue(any(it["id"] == f"merge-hold:{REPO_MO}#55" for it in own_board["items"]))

            re_stream = journal.read(jfile)
            self.assertEqual(re_stream.unknown, ())
            self.assertEqual(re_stream.unreadable, 0)
            appended_names = {ev["event"] for ev in r1.appended}
            for req_ev in ("merge_intent", "merged", "ticket_closed", "attempt_started", "attempt_ended", "launched", "gate_queued", "fix_sent", "ticket_started", "claim", "claim_released", "run_reaped", "round_cap", "route_observed", "decision_raised", "start_refused"):
                self.assertIn(req_ev, appended_names, f"missing journaled event {req_ev}")

            # Tick 2: idempotency — nothing from Tick 1 duplicated (only newly merged PR #10 closes ticket #101!)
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

    def test_dry_run_writes_nothing_including_no_lock_file(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 500, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 10, "ticket": 101, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 400, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 10, "head": HEAD_1, "thread": "thr-g10", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                {"v": 1, "ts": now - 300, "event": "merge_held", "actor": "lane", "repo": REPO_MO, "pr": 22, "head": HEAD_2, "data": {"reason": "manual"}},
            ])
            before = jfile.read_bytes()
            dec_file, own_file = Path(td) / "decisions.json", Path(td) / "owner.json"
            called: list[str] = []

            res = tick.run_tick(
                jfile, dry_run=True, now=now, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (called.append(f"gh:{a}") or (0, "")),
                t3=lambda t, a: (called.append(f"t3:{t}") or (0, "")),
            )
            self.assertTrue(res.dry_run)
            self.assertEqual(called, [])
            self.assertEqual(res.appended, ())
            self.assertEqual(jfile.read_bytes(), before)
            self.assertFalse(dec_file.exists())
            self.assertFalse(own_file.exists())
            self.assertFalse((Path(td) / ".v2-tick.lock").exists())
            self.assertGreater(len(res.actions), 0)
            self.assertTrue(all(r.skipped for r in res.results))

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = tick.main(["--dry-run", "--json", "--journal", str(jfile), "--decisions", str(dec_file), "--owner-board", str(own_file), "--now", str(now)])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertTrue(parsed["dry_run"])
            self.assertEqual(parsed["failed"], 0)
            self.assertEqual(parsed["appended"], 0)
            self.assertEqual(parsed["tiers"], list(tick.TIERS))
            self.assertFalse((Path(td) / ".v2-tick.lock").exists())


class V2TickFailurePathsTests(unittest.TestCase):
    def test_transitive_pr_index_matches_full_gate_reducer(self) -> None:
        now = 1_796_500_000.0
        att = f"gate:{REPO_AT}#50:{HEAD_1}"
        # 3-row transitive chain: PR-scoped gate_queued(attempt) -> unscoped enqueued(attempt, item=72) -> unscoped job_ended(item=72)
        rows = [
            {"v": 1, "ts": now - 300, "event": "gate_queued", "actor": "lane", "repo": REPO_AT, "pr": 50, "head": HEAD_1, "attempt": att, "kind": "gate", "data": {"base": "main"}},
            {"v": 1, "ts": now - 290, "event": "enqueued", "actor": "coordq", "attempt": att, "item": 72, "kind": "gate", "data": {}},
            {"v": 1, "ts": now - 200, "event": "job_ended", "actor": "runner", "item": 72, "data": {"outcome": "completed"}},
        ]
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", rows)
            stream = journal.read(jfile)
            self.assertEqual(stream.unknown, ())
            full_verdict = gate.decide(stream, REPO_AT, 50, HEAD_1, base="main").verdict
            slice_evs, _ = tick._build_pr_index(stream)(REPO_AT, 50)
            slice_verdict = gate.decide(slice_evs, REPO_AT, 50, HEAD_1, base="main").verdict
            self.assertEqual(full_verdict, "none")
            self.assertEqual(slice_verdict, full_verdict)
            res = tick.run_tick(jfile, dry_run=True, now=now, decisions_path=Path(td) / "d.json", owner_board_path=Path(td) / "o.json")
            self.assertTrue(any(a.kind == "t3_launch" and a.target == att for a in res.actions))

    def test_merge_confirmation_merge_queue_base_moved_and_stale_intent_reconciliation(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            # 1. Merge queue returns rc=0 on `pr merge` but `pr view` shows OPEN -> must NOT emit `merged`!
            j_mq = _write_jsonl(Path(td) / "mq.jsonl", [
                {"v": 1, "ts": now - 200, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 60, "ticket": 601, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 150, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 60, "head": HEAD_1, "thread": "thr-g60", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
            ])
            mq_state = ["OPEN"]

            def gh_mq(args):
                if args[:2] == ["pr", "merge"]:
                    return 0, "queued"
                if args[:2] == ["pr", "view"]:
                    return 0, json.dumps({"state": mq_state[0], "mergedAt": "2026-12-06T12:00:00Z" if mq_state[0] == "MERGED" else None,
                                          "baseRefName": "main", "headRefOid": HEAD_1})
                return 0, "ok"

            r1 = tick.run_tick(j_mq, now=now, decisions_path=dec_file, owner_board_path=own_file, gh=gh_mq, t3=lambda t, a: (0, "{}"))
            self.assertTrue(any(e["event"] == "merge_intent" for e in r1.appended))
            self.assertFalse(any(e["event"] == "merged" for e in r1.appended), "merge-queued OPEN PR must not emit merged")

            # Tick 2: PR finishes merging in queue -> gh_reconcile_merge confirms MERGED and records `merged`!
            mq_state[0] = "MERGED"
            r2 = tick.run_tick(j_mq, now=now + 30, decisions_path=dec_file, owner_board_path=own_file, gh=gh_mq, t3=lambda t, a: (0, "{}"))
            self.assertIn("gh_reconcile_merge", r2.counts)
            self.assertTrue(any(e["event"] == "merged" and e.get("pr") == 60 for e in r2.appended))

            # 2. Stale merge_intent where PR is still OPEN on same head -> retries merge and confirms MERGED!
            j_stale = _write_jsonl(Path(td) / "stale.jsonl", [
                {"v": 1, "ts": now - 200, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 61, "ticket": 602, "head": HEAD_2, "data": {"base": "main"}},
                {"v": 1, "ts": now - 150, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 61, "head": HEAD_2, "thread": "thr-g61", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                {"v": 1, "ts": now - 100, "event": "merge_intent", "actor": "tick", "repo": REPO_AT, "pr": 61, "ticket": 602, "head": HEAD_2, "data": {"base": "main"}},
            ])
            retried_state = ["OPEN"]

            def gh_retry(args):
                if args[:2] == ["pr", "merge"]:
                    retried_state[0] = "MERGED"
                    return 0, "merged"
                if args[:2] == ["pr", "view"]:
                    return 0, json.dumps({"state": retried_state[0], "mergedAt": "2026-12-06T12:00:00Z" if retried_state[0] == "MERGED" else None,
                                          "baseRefName": "main", "headRefOid": HEAD_2})
                return 0, "ok"

            r_stale = tick.run_tick(j_stale, now=now, decisions_path=dec_file, owner_board_path=own_file, gh=gh_retry, t3=lambda t, a: (0, "{}"))
            self.assertTrue(any(e["event"] == "merged" and e.get("pr") == 61 for e in r_stale.appended))

            # 3. Base moved between review and merge -> records actual landed_base AND emits merge_held(base_moved:...)
            j_bm = _write_jsonl(Path(td) / "bm.jsonl", [
                {"v": 1, "ts": now - 200, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 62, "ticket": 603, "head": HEAD_3, "data": {"base": "main"}},
                {"v": 1, "ts": now - 150, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 62, "head": HEAD_3, "thread": "thr-g62", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_3)}},
            ])
            gh_bm = _make_gh_mock([], base="release-other")
            r_bm = tick.run_tick(j_bm, now=now, decisions_path=dec_file, owner_board_path=own_file, gh=gh_bm, t3=lambda t, a: (0, "{}"))
            merged_rows = [e for e in r_bm.appended if e["event"] == "merged"]
            self.assertEqual(len(merged_rows), 1)
            self.assertEqual(merged_rows[0]["data"]["landed_base"], "release-other")
            self.assertTrue(any(e["event"] == "merge_held" and "base_moved:release-other" in str(e["data"].get("reason")) for e in r_bm.appended))

    def test_zero_witness_finding_blocks_both_merge_and_close(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # Open PR with PASS + zero-witness finding -> must HOLD, never merge!
                {"v": 1, "ts": now - 300, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 65, "ticket": 651, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 250, "event": "gate_finding", "actor": "lane", "repo": REPO_AT, "pr": 65, "head": HEAD_1,
                 "data": {"severity": "minor", "text": "zero-witness proof: 0 matched cases in replay"}},
                {"v": 1, "ts": now - 200, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 65, "head": HEAD_1, "thread": "thr-g65", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                # Already-merged PR with zero-witness finding -> must HOLD, never close ticket!
                {"v": 1, "ts": now - 300, "event": "gate_finding", "actor": "lane", "repo": REPO_AT, "pr": 66, "ticket": 652, "head": HEAD_2,
                 "data": {"severity": "minor", "text": "zero-witness proof: 0 replayed records"}},
                {"v": 1, "ts": now - 250, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 66, "ticket": 652, "head": HEAD_2, "thread": "thr-g66", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                {"v": 1, "ts": now - 200, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 66, "ticket": 652, "head": HEAD_2, "data": {"verdict": "PASS"}},
            ])
            gh_calls: list[list[str]] = []
            res = tick.run_tick(jfile, now=now, decisions_path=Path(td) / "d.json", owner_board_path=Path(td) / "o.json", gh=_make_gh_mock(gh_calls), t3=lambda t, a: (0, "{}"))
            self.assertEqual(gh_calls, [], f"zero-witness PR must neither merge nor close: {gh_calls}")
            self.assertTrue(any(e["event"] == "merge_held" and e.get("pr") == 65 and e["data"].get("reason") == "zero_witness_proof" for e in res.appended))

    def test_mid_wait_state_changes_head_move_rate_limit_and_external_merge(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 100, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 20, "ticket": 201, "head": HEAD_1, "data": {"base": "main"}},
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

            with open(jfile, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"v": 1, "ts": now + 10, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 20, "head": HEAD_3, "data": {"base": "main"}}) + "\n")
                fh.write(json.dumps({"v": 1, "ts": now + 12, "event": "merged_outside_lane", "actor": "lane", "repo": REPO_AT, "pr": 21, "ticket": 202, "head": HEAD_2, "data": {}}) + "\n")

            first_model = launched_models[0]
            launched_models.clear()
            gh_calls: list[list[str]] = []
            r2 = tick.run_tick(jfile, now=now + 20, decisions_path=dec_file, owner_board_path=own_file, gh=_make_gh_mock(gh_calls), t3=t3_rate_limited)
            self.assertEqual(len(launched_models), 1)
            self.assertNotEqual(launched_models[0], first_model, "Tick 2 must reroute around learned rate limit")
            self.assertTrue(any(ev.get("event") == "gate_queued" and ev.get("head") == HEAD_3 for ev in r2.appended))
            self.assertFalse(any(c[:2] == ["pr", "merge"] for c in gh_calls), "externally merged PR must never be merged again")

    def test_bad_input_live_window_rejection_unknowns_malformed_board_and_untrusted_targets(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                "{not-valid-json",
                {"v": 1, "ts": now - 50, "event": "totally_invented_event", "actor": "test", "data": {}},
                {"v": 1, "ts": now - 40, "event": "claim", "actor": "test", "repo": REPO_AT, "ticket": 9, "data": {"action": "acquire"}},
                {"v": 1, "ts": now - 30, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 30, "head": HEAD_1, "data": {"base": "main"}},
            ])
            res = tick.run_tick(jfile, dry_run=True, now=now, decisions_path=Path(td) / "d.json", owner_board_path=Path(td) / "o.json")
            self.assertGreaterEqual(len(res.unknown), 3)
            self.assertGreaterEqual(res.unreadable, 1)
            self.assertTrue(any(a.kind == "t3_launch" and f"gate:{REPO_AT}#30:{HEAD_1}" == a.target for a in res.actions))

            # Live mode forbids --since / --until
            with self.assertRaises(ValueError):
                tick.run_tick(jfile, dry_run=False, now=now, since=now - 100)
            with self.assertRaises(ValueError):
                tick.run_tick(jfile, dry_run=False, now=now, until=now)
            # Live mode aborts on unreadable file
            with self.assertRaises(OSError):
                tick.run_tick(Path(td) / "nonexistent.jsonl", dry_run=False, now=now)

            # Missing journal path prints one stderr line, no traceback, exits 1
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = tick.main(["--dry-run", "--journal", str(Path(td) / "missing.jsonl")])
            self.assertEqual(rc, 1)
            err_lines = [ln for ln in err_buf.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(err_lines), 1)
            self.assertNotIn("Traceback", err_buf.getvalue())

            with self.assertRaises(ValueError):
                tick.run_tick(jfile, dry_run=True, now=float("nan"))

            # Malformed board JSON fails board_sync and withholds decision_raised receipt!
            bad_dec = Path(td) / "bad_decisions.json"
            bad_dec.write_text("{broken json", encoding="utf-8")
            j_card = _write_jsonl(Path(td) / "card.jsonl", [
                {"v": 1, "ts": now - 20, "event": "merge_held", "actor": "lane", "repo": REPO_AT, "pr": 35, "head": HEAD_1, "data": {"reason": "manual"}},
            ])
            r_bad_b = tick.run_tick(j_card, now=now, decisions_path=bad_dec, owner_board_path=Path(td) / "o.json", gh=lambda a: (0, "ok"), t3=lambda t, a: (0, "{}"))
            board_res = [r for r in r_bad_b.results if r.action.kind == "board_sync"]
            self.assertEqual(len(board_res), 1)
            self.assertFalse(board_res[0].ok)
            self.assertFalse(any(e["event"] == "decision_raised" for e in r_bad_b.appended), "unwritten board must withhold decision_raised")

            # Untrusted flag/shell-injection values rejected before invoking gh/t3
            invoked: list[str] = []
            bad_actions = [
                tick.Action("gh_merge", "bad", "bad", {"repo": "--evil/repo", "pr": 1, "head": HEAD_1}),
                tick.Action("gh_merge", "bad", "bad", {"repo": REPO_AT, "pr": 1, "head": "not-a-sha;rm -rf"}),
                tick.Action("gh_label", "bad", "bad", {"repo": REPO_AT, "ticket": 1, "label": "--add-admin"}),
                tick.Action("t3_settle", "bad", "bad", {"thread": "$(whoami)"}),
            ]
            jstate, rstate = journal.state(()), route.fold(())
            for act in bad_actions:
                out = tick._execute_action(
                    act, now=now, jstate=jstate, route_state=rstate,
                    in_tick_prov=tick.Counter(), failed_keys=set(),
                    gh=lambda a: (invoked.append(str(a)) or (0, "")),
                    t3=lambda t, a: (invoked.append(t) or (0, "")),
                    sync_board=lambda b, c, w: False, append_batch=lambda rs: None,
                )
                self.assertFalse(out.ok)
            self.assertEqual(invoked, [])

    def test_partial_failure_missing_thread_id_park_label_failure_and_cli_nonzero(self) -> None:
        now = 1_796_500_000.0
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # PR 40 PASS -> merge FAILS
                {"v": 1, "ts": now - 200, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 40, "ticket": 401, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 180, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 40, "head": HEAD_1, "thread": "thr-g40", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                # PR 41 PASS -> merge SUCCEEDS
                {"v": 1, "ts": now - 200, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 41, "ticket": 402, "head": HEAD_2, "data": {"base": "main"}},
                {"v": 1, "ts": now - 180, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 41, "head": HEAD_2, "thread": "thr-g41", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                # Merged PR 42 -> close FAILS
                {"v": 1, "ts": now - 300, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 42, "ticket": 403, "head": HEAD_3, "thread": "thr-g42", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_3)}},
                {"v": 1, "ts": now - 250, "event": "merged", "actor": "lane", "repo": REPO_AT, "pr": 42, "ticket": 403, "head": HEAD_3, "data": {"verdict": "PASS"}},
                # Ready ticket 404 -> t3_launch returns rc=0 with EMPTY/MALFORMED response (no threadId) -> MUST fail & skip stage:started!
                {"v": 1, "ts": now - 100, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 404,
                 "data": {"key": "AT-404", "labels": ["stage:todo", "type:standard", "priority:1"], "body": _valid_ticket_body("src/no_tid.py")}},
                # Parkable ticket 405 -> gh_label stage:parked FAILS -> MUST skip gh_comment & start_refused(parked=True)!
                {"v": 1, "ts": now - 200, "event": "ticket_opened", "actor": "ticket", "repo": REPO_AT, "ticket": 405,
                 "data": {"key": "AT-405", "labels": ["stage:todo"], "body": _valid_ticket_body("src/park_fail.py")}},
                {"v": 1, "ts": now - 180, "event": "start_refused", "actor": "start", "repo": REPO_AT, "ticket": 405, "data": {"reason": "missing type label", "category": "type_label", "consecutive": 1}},
                {"v": 1, "ts": now - 150, "event": "start_refused", "actor": "start", "repo": REPO_AT, "ticket": 405, "data": {"reason": "missing type label", "category": "type_label", "consecutive": 2}},
            ])
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            gh_calls: list[list[str]] = []
            base_gh = _make_gh_mock(gh_calls)

            def partial_gh(args):
                argv = list(args)
                if argv[:3] == ["pr", "merge", "40"]:
                    gh_calls.append(argv); return 1, "Pull request is not mergeable"
                if argv[:3] == ["issue", "close", "403"]:
                    gh_calls.append(argv); return 1, "HTTP 502 Bad Gateway"
                if argv[:3] == ["issue", "edit", "405"]:
                    gh_calls.append(argv); return 1, "label API error"
                return base_gh(argv)

            def malformed_t3(tool, args):
                return 0, "{}"  # rc=0 but missing threadId!

            res = tick.run_tick(jfile, now=now, decisions_path=dec_file, owner_board_path=own_file, gh=partial_gh, t3=malformed_t3)
            ev_by_type = [(e["event"], e.get("pr"), e.get("ticket")) for e in res.appended]
            self.assertIn(("merge_held", 40, 401), ev_by_type)
            self.assertNotIn(("merged", 40, 401), ev_by_type)
            self.assertIn(("merged", 41, 402), ev_by_type)
            self.assertIn(("close_failed", 42, 403), ev_by_type)
            # Ticket 404: missing threadId must record launch_failed, NOT launched/ticket_started, and skip gh_label!
            self.assertTrue(any(e["event"] == "launch_failed" and e.get("ticket") == 404 for e in res.appended))
            self.assertFalse(any(e["event"] in ("launched", "ticket_started") and e.get("ticket") == 404 for e in res.appended))
            self.assertFalse(any(c[:3] == ["issue", "edit", "404"] for c in gh_calls))
            # Ticket 405: failed park label must skip park comment and parked receipt!
            self.assertFalse(any(c[:3] == ["issue", "comment", "405"] for c in gh_calls))
            self.assertFalse(any(e["event"] == "start_refused" and e.get("ticket") == 405 and e["data"].get("parked") is True for e in res.appended))
            # Board cards for merge_held (PR 40) and close_failed (403) raised in same tick
            card_ids = {it["id"] for it in json.loads(dec_file.read_text(encoding="utf-8"))["items"]}
            self.assertIn(f"merge-hold:{REPO_AT}#40", card_ids)
            self.assertIn(f"close-failed:{REPO_AT}#403", card_ids)

            # CLI returns exit 1 when a live action fails (e.g. malformed board file; isolated journal needs no gh/t3 calls)
            j_cli = _write_jsonl(Path(td) / "cli_fail.jsonl", [
                {"v": 1, "ts": now, "event": "merge_held", "actor": "lane", "repo": REPO_AT, "pr": 49, "head": HEAD_1, "data": {"reason": "manual"}},
            ])
            bad_dec = Path(td) / "corrupt.json"
            bad_dec.write_text("{corrupt", encoding="utf-8")
            out_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf):
                rc = tick.main(["--json", "--journal", str(j_cli), "--decisions", str(bad_dec), "--owner-board", str(own_file), "--now", str(now + 10)])
            self.assertEqual(rc, 1)
            payload = json.loads(out_buf.getvalue())
            self.assertGreater(payload["failed"], 0)

    def test_multi_value_journal_files_one_shot_generator_and_boards(self) -> None:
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

            # Pass a one-shot generator (must be materialized once and write into replay-visible f2!)
            res = tick.run_tick(
                (p for p in (f1, f2)), now=now, decisions_path=dec_file, owner_board_path=own_file,
                gh=_make_gh_mock(gh_calls), t3=fake_t3,
            )
            self.assertEqual(res.unknown, ())
            self.assertTrue(any(c[:3] == ["pr", "merge", "70"] and REPO_SRW in c for c in gh_calls))
            started_cids = {a["clientRequestId"] for a in t3_launches}
            self.assertIn(f"ticket:{REPO_AT}#801:a1", started_cids)
            self.assertNotIn(f"ticket:{REPO_AT}#802:a1", started_cids, "overlapping ticket #802 must be deferred")
            self.assertTrue(any(it["id"] == f"merge-hold:{REPO_SRW}#71" for it in json.loads(dec_file.read_text())["items"]))
            self.assertTrue(any(it["id"] == f"merge-hold:{REPO_MO}#80" for it in json.loads(own_file.read_text())["items"]))
            # Multi-file live tick whose monthly target is NOT in input files must fail closed
            f_other = _write_jsonl(Path(td) / "events-2026-10.jsonl", [])
            with self.assertRaises(ValueError):
                tick.run_tick([f_other, f1], now=now, decisions_path=dec_file, owner_board_path=own_file)

    def test_reconcile_merge_holds_retargeted_open_pr_and_fails_closed_on_missing_base(self) -> None:
        now = 1_796_500_000.0
        # 1. Direct _execute_action: open PR on reviewed head but retargeted base -> hold, zero merge calls
        calls: list[list[str]] = []
        appended: list[dict] = []

        def gh_retargeted(args):
            calls.append(list(args[:2]))
            if args[:2] == ["pr", "view"]:
                return 0, json.dumps({"state": "OPEN", "mergedAt": None, "baseRefName": "release-other", "headRefOid": HEAD_2})
            return 1, "unexpected merge"

        action = tick.Action(
            "gh_reconcile_merge", f"{REPO_AT}#61", "retry",
            {"repo": REPO_AT, "pr": 61, "ticket": 602, "head": HEAD_2, "base": "main", "retry_eligible": True},
        )
        res = tick._execute_action(
            action, now=now, jstate=journal.state(()), route_state=route.fold(()),
            in_tick_prov=tick.Counter(), failed_keys=set(), gh=gh_retargeted, t3=lambda t, a: (0, "{}"),
            sync_board=lambda b, c, w: False, append_batch=lambda rows: appended.extend(dict(r) for r in rows),
        )
        self.assertNotIn(["pr", "merge"], calls)
        self.assertTrue(res.ok)
        self.assertEqual(len(appended), 1)
        self.assertEqual(appended[0]["event"], "merge_held")
        self.assertEqual(appended[0]["data"]["reason"], "base_moved:release-other")

        # 2. Non-retry-eligible reconcile observing retargeted base also holds with zero merge calls
        calls.clear()
        appended.clear()
        action_no_retry = tick.Action(
            "gh_reconcile_merge", f"{REPO_AT}#61", "reconcile",
            {"repo": REPO_AT, "pr": 61, "ticket": 602, "head": HEAD_2, "base": "main", "retry_eligible": False},
        )
        res_nr = tick._execute_action(
            action_no_retry, now=now, jstate=journal.state(()), route_state=route.fold(()),
            in_tick_prov=tick.Counter(), failed_keys=set(), gh=gh_retargeted, t3=lambda t, a: (0, "{}"),
            sync_board=lambda b, c, w: False, append_batch=lambda rows: appended.extend(dict(r) for r in rows),
        )
        self.assertNotIn(["pr", "merge"], calls)
        self.assertTrue(res_nr.ok)
        self.assertEqual([e["data"]["reason"] for e in appended], ["base_moved:release-other"])

        # 3. Retry-eligible reconcile missing baseRefName fails closed with zero merge calls
        calls.clear()
        appended.clear()

        def gh_missing_base(args):
            calls.append(list(args[:2]))
            if args[:2] == ["pr", "view"]:
                return 0, json.dumps({"state": "OPEN", "mergedAt": None, "baseRefName": "", "headRefOid": HEAD_2})
            return 1, "unexpected merge"

        res_mb = tick._execute_action(
            action, now=now, jstate=journal.state(()), route_state=route.fold(()),
            in_tick_prov=tick.Counter(), failed_keys=set(), gh=gh_missing_base, t3=lambda t, a: (0, "{}"),
            sync_board=lambda b, c, w: False, append_batch=lambda rows: appended.extend(dict(r) for r in rows),
        )
        self.assertNotIn(["pr", "merge"], calls)
        self.assertFalse(res_mb.ok)
        self.assertEqual(appended, [])

        # 4. End-to-end two-tick run_tick: retargeted open PR with merge_intent is held, boarded, and settled
        with tempfile.TemporaryDirectory() as td:
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            j_rt = _write_jsonl(Path(td) / "retargeted.jsonl", [
                {"v": 1, "ts": now - 200, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 61, "ticket": 602, "head": HEAD_2, "data": {"base": "main"}},
                {"v": 1, "ts": now - 150, "event": "gate_verdict", "actor": "lane", "repo": REPO_AT, "pr": 61, "head": HEAD_2, "thread": "thr-g61", "model": "gpt-6.2-astra",
                 "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
                {"v": 1, "ts": now - 100, "event": "merge_intent", "actor": "tick", "repo": REPO_AT, "pr": 61, "ticket": 602, "head": HEAD_2, "data": {"base": "main"}},
            ])
            e2e_calls: list[list[str]] = []

            def gh_e2e(args):
                e2e_calls.append(list(args[:2]))
                if args[:2] == ["pr", "view"]:
                    return 0, json.dumps({"state": "OPEN", "mergedAt": None, "baseRefName": "release-other", "headRefOid": HEAD_2})
                return 1, "unexpected merge"

            r1 = tick.run_tick(j_rt, now=now, decisions_path=dec_file, owner_board_path=own_file, gh=gh_e2e, t3=lambda t, a: (0, "{}"))
            self.assertNotIn(["pr", "merge"], e2e_calls)
            self.assertTrue(any(e["event"] == "merge_held" and e["data"].get("reason") == "base_moved:release-other" for e in r1.appended))
            self.assertFalse(any(e["event"] == "merged" for e in r1.appended))
            self.assertTrue(any(it["id"] == f"merge-hold:{REPO_AT}#61" for it in json.loads(dec_file.read_text(encoding="utf-8"))["items"]))

            e2e_calls.clear()
            r2 = tick.run_tick(j_rt, now=now + 30.0, decisions_path=dec_file, owner_board_path=own_file, gh=gh_e2e, t3=lambda t, a: (0, "{}"))
            self.assertEqual(e2e_calls, [])
            self.assertEqual(r2.actions, ())

        # 5. Missing/unrecognized state on retry_eligible reconcile fails closed with zero merge calls
        calls.clear()
        appended.clear()

        def gh_unknown_state(args):
            calls.append(list(args[:2]))
            if args[:2] == ["pr", "view"]:
                return 0, json.dumps({"state": "", "mergedAt": None, "baseRefName": "main", "headRefOid": HEAD_2})
            return 1, "unexpected merge"

        res_us = tick._execute_action(
            action, now=now, jstate=journal.state(()), route_state=route.fold(()),
            in_tick_prov=tick.Counter(), failed_keys=set(), gh=gh_unknown_state, t3=lambda t, a: (0, "{}"),
            sync_board=lambda b, c, w: False, append_batch=lambda rows: appended.extend(dict(r) for r in rows),
        )
        self.assertNotIn(["pr", "merge"], calls)
        self.assertFalse(res_us.ok)
        self.assertEqual(appended, [])

        # 6. MERGED view missing baseRefName or headRefOid must NOT fabricate a merged receipt
        for missing_view in (
            {"state": "MERGED", "mergedAt": "2026-12-06T12:00:00Z", "baseRefName": "", "headRefOid": HEAD_2},
            {"state": "MERGED", "mergedAt": "2026-12-06T12:00:00Z", "baseRefName": "main", "headRefOid": None},
        ):
            appended.clear()
            res_mv = tick._execute_action(
                action, now=now, jstate=journal.state(()), route_state=route.fold(()),
                in_tick_prov=tick.Counter(), failed_keys=set(),
                gh=lambda a, mv=missing_view: (0, json.dumps(mv)),
                t3=lambda t, a: (0, "{}"), sync_board=lambda b, c, w: False,
                append_batch=lambda rows: appended.extend(dict(r) for r in rows),
            )
            self.assertFalse(res_mv.ok)
            self.assertEqual(appended, [])


class V2TickRealJournalReplayTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("V2_LIVE_JOURNAL") == "1", "reads the live journal, which gains new event kinds hourly; zero unknowns is #2155's acceptance (run with V2_LIVE_JOURNAL=1)")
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

    def test_replay_complete_real_journal_prefixes_compared_with_old_harness(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        day_start = _utc_ts(2026, 12, 5, 0, 0, 0)
        day_end = _utc_ts(2026, 12, 6, 23, 59, 59)
        day_stream = journal.read(jpath, since=day_start, until=day_end)
        self.assertGreater(len(day_stream), 100, "expected real 2026-12-05..06 journal events")

        # Identify real decision points using COMPLETE prefixes (keeping all PRs, unscoped rows, and merge_intents)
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
                if key in verdict_info and verdict_info[key][1] == "PASS" and key not in seen_merges and len(merge_points) < 6:
                    seen_merges.add(key)
                    # Cut right after gate_verdict PASS (before old harness emitted merge_intent/merged)
                    merge_points.append((verdict_info[key][0] + 1, ev.repo, ev.pr, ev.head))
            elif ev.event == "fix_sent" and ev.repo and ev.pr and ev.head and ev.repo != REPO_MO:
                key = (ev.repo, ev.pr, ev.head)
                if key in verdict_info and verdict_info[key][1] == "FAIL" and key not in seen_fixes and len(fix_points) < 5:
                    seen_fixes.add(key)
                    fix_points.append((verdict_info[key][0] + 1, ev.repo, ev.pr, ev.head))

        self.assertGreaterEqual(len(merge_points), 5, "expected real PASS->merged decision points on 2026-12-05..06")
        self.assertGreaterEqual(len(fix_points), 3, "expected real FAIL->fix_sent decision points on 2026-12-05..06")

        # Verify indexed PR slice matches full-stream gate/fix/land on the real day stream
        day_state = journal.state(day_stream)
        slicer = tick._build_pr_index(day_stream)
        for (repo, pr_num), pv in list(day_state.open_prs.items())[:15]:
            if not pv.head:
                continue
            sub, _ = slicer(repo, pr_num)
            self.assertEqual(gate.decide(sub, repo, pr_num, pv.head, base=pv.base).verdict, gate.decide(day_stream, repo, pr_num, pv.head, base=pv.base).verdict)
            self.assertEqual(fix.decide(sub, {"repo": repo, "pr": pr_num, "head": pv.head, "base": pv.base})[:4], fix.decide(day_stream, {"repo": repo, "pr": pr_num, "head": pv.head, "base": pv.base})[:4])
            self.assertEqual(land.decide(sub, repo, pr_num, head=pv.head, base=pv.base)[:4], land.decide(day_stream, repo, pr_num, head=pv.head, base=pv.base)[:4])

        with tempfile.TemporaryDirectory() as td:
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            raw_lines = [journal.serialize(e) for e in day_stream]
            merge_hits = 0
            for cut_idx, repo, pr_num, head in merge_points:
                tmp_j = Path(td) / f"full_merge_{cut_idx}.jsonl"
                tmp_j.write_text("".join(raw_lines[:cut_idx]), encoding="utf-8")
                res = tick.run_tick(tmp_j, dry_run=True, now=day_stream[cut_idx - 1].ts + 1.0, decisions_path=dec_file, owner_board_path=own_file)
                if any(a.kind == "gh_merge" and a.target == f"{repo}#{pr_num}" and a.payload.get("head") == head for a in res.actions):
                    merge_hits += 1

            fix_hits = 0
            for cut_idx, repo, pr_num, head in fix_points:
                tmp_j = Path(td) / f"full_fix_{cut_idx}.jsonl"
                tmp_j.write_text("".join(raw_lines[:cut_idx]), encoding="utf-8")
                res = tick.run_tick(tmp_j, dry_run=True, now=day_stream[cut_idx - 1].ts + 1.0, decisions_path=dec_file, owner_board_path=own_file)
                if any(a.kind == "t3_launch" and a.target == f"fix:{repo}#{pr_num}:{head}" for a in res.actions):
                    fix_hits += 1

            dec5_end = _utc_ts(2026, 12, 6, 0, 0, 0)
            res_day5 = tick.run_tick(jpath, dry_run=True, since=day_start, until=dec5_end, now=dec5_end, decisions_path=dec_file, owner_board_path=own_file)
            self.assertLess(res_day5.elapsed_seconds, 10.0)
            self.assertEqual(res_day5.unknown, ())
            self.assertEqual(res_day5.tiers, tick.TIERS)
            self.assertGreater(len(res_day5.actions), 0)
            self.assertEqual(merge_hits, len(merge_points), f"complete-prefix merge agreement {merge_hits}/{len(merge_points)}")
            self.assertEqual(fix_hits, len(fix_points), f"complete-prefix fix agreement {fix_hits}/{len(fix_points)}")


class V2TickS10WorkflowAndPlacementTests(unittest.TestCase):
    def test_workflow_state_folds_all_eight_states_and_cli(self) -> None:
        now = 1_796_570_000.0
        base_open = {"v": 1, "ts": now, "event": "ticket_opened", "actor": "start", "repo": REPO_AT, "ticket": 500, "data": {"labels": ["stage:todo", "type:standard"]}}
        self.assertEqual(tick.workflow_state([base_open], REPO_AT, 500).state, "queued")

        placed_ev = {"v": 1, "ts": now + 1, "event": "placed", "actor": "tick", "repo": REPO_AT, "ticket": 500, "kind": "build", "attempt": f"build:{REPO_AT}#500:-:a1", "data": {"runner": "m4"}}
        self.assertEqual(tick.workflow_state([base_open, placed_ev], REPO_AT, 500).state, "placed")
        self.assertEqual(tick.workflow_state([base_open, placed_ev], REPO_AT, 500).runner, "m4")

        started_ev = {"v": 1, "ts": now + 2, "event": "activity_started", "actor": "tick", "repo": REPO_AT, "ticket": 500, "kind": "build", "thread": "thr-1", "attempt": f"build:{REPO_AT}#500:-:a1", "data": {"runner": "m4"}}
        self.assertEqual(tick.workflow_state([base_open, placed_ev, started_ev], REPO_AT, 500).state, "building")

        gate_q = {"v": 1, "ts": now + 10, "event": "gate_queued", "actor": "tick", "repo": REPO_AT, "ticket": 500, "pr": 50, "head": HEAD_1, "kind": "gate", "data": {"base": "main"}}
        self.assertEqual(tick.workflow_state([base_open, started_ev, gate_q], REPO_AT, 500).state, "gating")

        gate_fail = {"v": 1, "ts": now + 20, "event": "gate_verdict", "actor": "gate", "repo": REPO_AT, "pr": 50, "head": HEAD_1, "thread": "thr-g1", "data": {"verdict": "FAIL", "reply": _fail_reply(HEAD_1)}}
        self.assertEqual(tick.workflow_state([base_open, gate_q, gate_fail], REPO_AT, 500).state, "fixing")

        gate_pass = {"v": 1, "ts": now + 30, "event": "gate_verdict", "actor": "gate", "repo": REPO_AT, "pr": 50, "head": HEAD_2, "thread": "thr-g2", "data": {"verdict": "PASS", "reply": _pass_reply(HEAD_2)}}
        self.assertEqual(tick.workflow_state([base_open, gate_q, gate_pass], REPO_AT, 500).state, "landing")

        closed_ev = {"v": 1, "ts": now + 40, "event": "ticket_closed", "actor": "tick", "repo": REPO_AT, "ticket": 500, "pr": 50, "data": {}}
        self.assertEqual(tick.workflow_state([base_open, gate_q, gate_pass, closed_ev], REPO_AT, 500).state, "closed")

        wait_ev = {"v": 1, "ts": now + 5, "event": "place_wait", "actor": "place", "repo": REPO_AT, "ticket": 501, "data": {"reason": "over_admission_line", "owner": "place", "deadline": now + 305}}
        wf_wait = tick.workflow_state([wait_ev], REPO_AT, 501)
        self.assertEqual((wf_wait.state, wf_wait.reason, wf_wait.owner), ("waiting", "over_admission_line", "place"))

        # Check workflow-states scenario & CLI --workflow
        wf_journal = ROOT / "coordinator" / "replay" / "scenarios" / "workflow-states" / "journal.jsonl"
        wf_stream = journal.read(wf_journal)
        self.assertEqual(tick.workflow_state(wf_stream, REPO_AT, 4001).state, "closed")
        self.assertEqual(tick.workflow_state(wf_stream, REPO_AT, 4002).state, "fixing")
        self.assertEqual(tick.workflow_state(wf_stream, REPO_AT, 4003).state, "waiting")

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tick.main(["--journal", str(wf_journal), "--workflow", f"{REPO_AT}#4002", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["state"], "fixing")

    def test_place_wiring_activity_lifecycle_ids_retry_and_tick_ended(self) -> None:
        now = 1_796_600_000.0
        with tempfile.TemporaryDirectory() as td:
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"
            # 1. m4 over admission line, m1 healthy -> places onto m1, emits placed/activity_scheduled/activity_started/tick_ended
            j_place = _write_jsonl(Path(td) / "place.jsonl", [
                {"v": 1, "ts": now - 10, "event": "runner_health", "actor": "runner_health", "data": {"runner": "m4", "load": 40.0, "cpus": 14, "admission_load": 28.0, "heavy_slots": {"live": 1, "cap": 4, "free": 3}}},
                {"v": 1, "ts": now - 10, "event": "runner_health", "actor": "runner_health", "data": {"runner": "m1", "load": 2.0, "cpus": 8, "admission_load": 12.0, "heavy_slots": {"live": 0, "cap": 2, "free": 2}}},
                {"v": 1, "ts": now - 5, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 710, "ticket": 7100, "head": HEAD_1, "data": {"base": "main"}},
                # Prior timed_out gate attempt -> retry must increment ID to :a2 via ids.py!
                {"v": 1, "ts": now - 400, "event": "activity_started", "actor": "tick", "repo": REPO_AT, "pr": 710, "head": HEAD_1, "kind": "gate", "thread": "thr-old-g1", "attempt": f"gate:{REPO_AT}#710:{HEAD_1[:7]}:a1", "data": {}},
                {"v": 1, "ts": now - 100, "event": "activity_ended", "actor": "reap", "repo": REPO_AT, "pr": 710, "head": HEAD_1, "kind": "gate", "thread": "thr-old-g1", "attempt": f"gate:{REPO_AT}#710:{HEAD_1[:7]}:a1", "data": {"outcome": "timed_out"}},
            ])
            t3_calls: list[tuple[str, dict]] = []
            res = tick.run_tick(
                j_place, now=now, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"),
                t3=lambda t, a: (t3_calls.append((t, dict(a))) or (0, json.dumps({"threadId": "thr-retry-a2"}))),
            )
            self.assertEqual(res.unknown, ())
            cids = [a["clientRequestId"] for t, a in t3_calls if t == "t3_thread_launch"]
            self.assertEqual(cids, [f"gate:{REPO_AT}#710:{HEAD_1[:7]}:a2"])
            evs = {e["event"]: e for e in res.appended}
            self.assertIn("placed", evs)
            self.assertEqual(evs["placed"]["data"]["runner"], "m1")
            self.assertIn("activity_scheduled", evs)
            self.assertIn("activity_started", evs)
            self.assertIn("tick_ended", evs)
            self.assertGreaterEqual(evs["tick_ended"]["data"]["ms"], 0.0)
            self.assertEqual(evs["tick_ended"]["data"]["unknown_kinds"], 0)

            # 2. All capable runners over admission line -> emits place_wait once (not duplicated on Tick 2)
            j_wait = _write_jsonl(Path(td) / "place_wait.jsonl", [
                {"v": 1, "ts": now - 10, "event": "runner_health", "actor": "runner_health", "data": {"runner": "m4", "load": 99.0, "cpus": 14, "admission_load": 28.0}},
                {"v": 1, "ts": now - 10, "event": "runner_health", "actor": "runner_health", "data": {"runner": "m1", "load": 99.0, "cpus": 8, "admission_load": 12.0}},
                {"v": 1, "ts": now - 10, "event": "runner_health", "actor": "runner_health", "data": {"runner": "cloud", "load": 150.0, "cpus": 8, "admission_load": 100.0}},
                {"v": 1, "ts": now - 5, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 711, "ticket": 7110, "head": HEAD_2, "data": {"base": "main"}},
            ])
            t3_wait_calls: list[str] = []
            rw1 = tick.run_tick(
                j_wait, now=now, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"),
                t3=lambda t, a: (t3_wait_calls.append(t) or (0, json.dumps({"threadId": "thr-bad"}))),
            )
            self.assertEqual(t3_wait_calls, [])
            self.assertTrue(any(e["event"] == "place_wait" and e["data"]["reason"] == "over_admission_line" for e in rw1.appended))
            rw2 = tick.run_tick(
                j_wait, now=now + 30.0, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"),
                t3=lambda t, a: (t3_wait_calls.append(t) or (0, json.dumps({"threadId": "thr-bad"}))),
            )
            self.assertFalse(any(e["event"] == "place_wait" for e in rw2.appended))

            # 3. Single-lane mac-ops merge guard: only 1 mac-ops gh_merge planned per tick
            j_mo = _write_jsonl(Path(td) / "mo_lane.jsonl", [
                {"v": 1, "ts": now - 100, "event": "scope_checked", "actor": "lane", "repo": REPO_MO, "pr": 81, "ticket": 810, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 90, "event": "gate_verdict", "actor": "gate", "repo": REPO_MO, "pr": 81, "head": HEAD_1, "thread": "thr-81", "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_1)}},
                {"v": 1, "ts": now - 80, "event": "scope_checked", "actor": "lane", "repo": REPO_MO, "pr": 82, "ticket": 820, "head": HEAD_2, "data": {"base": "main"}},
                {"v": 1, "ts": now - 70, "event": "gate_verdict", "actor": "gate", "repo": REPO_MO, "pr": 82, "head": HEAD_2, "thread": "thr-82", "data": {"verdict": "PASS", "base": "main", "reply": _pass_reply(HEAD_2)}},
            ])
            r_mo = tick.run_tick(j_mo, dry_run=True, now=now, decisions_path=dec_file, owner_board_path=own_file)
            mo_merges = [a for a in r_mo.actions if a.kind == "gh_merge"]
            self.assertEqual(len(mo_merges), 1)

    def test_live_health_failover_and_dedup_props(self) -> None:
        now = 1_796_700_000.0
        with tempfile.TemporaryDirectory() as td:
            dec_file, own_file = Path(td) / "d.json", Path(td) / "o.json"

            # 1. emit_runner_health emits m4 runner_health once per 30s without subprocesses
            j_health = _write_jsonl(Path(td) / "health.jsonl", [])
            rh1 = tick.run_tick(
                j_health, now=now, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"), t3=lambda t, a: (0, "{}"),
                extra_state={"emit_runner_health": True},
            )
            m4_rows = [e for e in rh1.appended if e["event"] == "runner_health"]
            self.assertEqual(len(m4_rows), 1)
            self.assertEqual(m4_rows[0]["data"]["runner"], "m4")
            self.assertGreater(m4_rows[0]["data"]["cpus"], 0)

            rh2 = tick.run_tick(
                j_health, now=now + 10.0, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"), t3=lambda t, a: (0, "{}"),
                extra_state={"emit_runner_health": True},
            )
            self.assertFalse(any(e["event"] == "runner_health" for e in rh2.appended))

            # 2. Gate 3-attempt model failover -> rotates from opus-sub to opus-api, then hits gate_retry_cap
            custom_models = {
                "review": [
                    {"id": "opus-sub", "runner": "t3", "selection": {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}, "vendor": "anthropic"},
                    {"id": "opus-api", "runner": "t3", "selection": {"instanceId": "anthropic-api", "model": "anthropic/claude-opus-5-5"}, "vendor": "anthropic"},
                ]
            }
            fail_rows = [
                {"v": 1, "ts": now - 900, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 910, "ticket": 9100, "head": HEAD_1, "data": {"base": "main"}},
                {"v": 1, "ts": now - 800, "event": "launched", "actor": "tick", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "model": "claude-opus-5-5", "thread": "thr-r1", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a1", "data": {"provider": "claudeAgent"}},
                {"v": 1, "ts": now - 700, "event": "run_reaped", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r1", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a1", "data": {"reason": "model_silence"}},
                {"v": 1, "ts": now - 700, "event": "activity_ended", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r1", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a1", "data": {"outcome": "reaped"}},
                {"v": 1, "ts": now - 600, "event": "launched", "actor": "tick", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "model": "claude-opus-5-5", "thread": "thr-r2", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a2", "data": {"provider": "claudeAgent"}},
                {"v": 1, "ts": now - 500, "event": "run_reaped", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r2", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a2", "data": {"reason": "model_silence"}},
                {"v": 1, "ts": now - 500, "event": "activity_ended", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r2", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a2", "data": {"outcome": "reaped"}},
            ]
            j_fail = _write_jsonl(Path(td) / "gate_failover.jsonl", fail_rows)
            t3_rot: list[dict] = []
            r_rot = tick.run_tick(
                j_fail, now=now, models=custom_models, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"),
                t3=lambda t, a: (t3_rot.append(dict(a)) or (0, json.dumps({"threadId": "thr-r3"}))),
            )
            self.assertEqual(r_rot.unknown, ())
            self.assertEqual(len(t3_rot), 1)
            self.assertEqual(t3_rot[0].get("modelSelection"), {"instanceId": "anthropic-api", "model": "anthropic/claude-opus-5-5"})

            # After opus-api also fails twice (4 failures, all review models exhausted), emits merge_held(gate_retry_cap)
            cap_rows = fail_rows + [
                {"v": 1, "ts": now - 400, "event": "launched", "actor": "tick", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "model": "anthropic/claude-opus-5-5", "thread": "thr-r3", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a3", "data": {"provider": "anthropic-api"}},
                {"v": 1, "ts": now - 300, "event": "run_reaped", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r3", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a3", "data": {"reason": "model_silence"}},
                {"v": 1, "ts": now - 300, "event": "activity_ended", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r3", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a3", "data": {"outcome": "reaped"}},
                {"v": 1, "ts": now - 200, "event": "launched", "actor": "tick", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "model": "anthropic/claude-opus-5-5", "thread": "thr-r4", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a4", "data": {"provider": "anthropic-api"}},
                {"v": 1, "ts": now - 100, "event": "run_reaped", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r4", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a4", "data": {"reason": "model_silence"}},
                {"v": 1, "ts": now - 100, "event": "activity_ended", "actor": "reap", "repo": REPO_AT, "pr": 910, "head": HEAD_1, "kind": "gate", "thread": "thr-r4", "attempt": f"gate:{REPO_AT}#910:{HEAD_1[:7]}:a4", "data": {"outcome": "reaped"}},
            ]
            j_cap = _write_jsonl(Path(td) / "gate_cap.jsonl", cap_rows)
            t3_cap: list[dict] = []
            r_cap = tick.run_tick(
                j_cap, now=now, models=custom_models, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"),
                t3=lambda t, a: (t3_cap.append(dict(a)) or (0, "{}")),
            )
            self.assertEqual(t3_cap, [])
            self.assertTrue(any(e["event"] == "merge_held" and e["data"].get("reason") == "gate_retry_cap" for e in r_cap.appended))
            self.assertTrue(any(e["event"] == "fix_ticket_opened" and e["data"].get("signature") == "gate_retry_cap" for e in r_cap.appended))

            # 3. run_props emits deduplicated property_violated/property_healed without repeating next tick
            j_props = _write_jsonl(Path(td) / "props.jsonl", [
                {"v": 1, "ts": now - 100, "event": "start_refused", "actor": "start", "repo": REPO_AT, "ticket": 920, "data": {"reason": "missing_type", "category": "type_label"}},
            ])
            rp1 = tick.run_tick(
                j_props, now=now, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"), t3=lambda t, a: (0, "{}"),
                extra_state={"run_props": True},
            )
            self.assertTrue(any(e["event"] == "property_violated" for e in rp1.appended))
            rp2 = tick.run_tick(
                j_props, now=now + 60.0, decisions_path=dec_file, owner_board_path=own_file,
                gh=lambda a: (0, "ok"), t3=lambda t, a: (0, "{}"),
                extra_state={"run_props": True},
            )
            self.assertFalse(any(e["event"] == "property_violated" for e in rp2.appended))


if __name__ == "__main__":
    unittest.main()
