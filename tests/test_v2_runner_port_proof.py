"""Empirical proof tests for Harness v2 Runner port and T3 adapter (Refs #2213)."""
from __future__ import annotations

import ast
from collections import Counter
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import MappingProxyType
import unittest

import install_coordinator
from coordinator.v2 import journal, launch, route, runner, tick
from coordinator.v2.runners import t3 as t3_adapter

ROOT = Path(__file__).resolve().parents[1]
TICK_PATH = ROOT / "coordinator" / "v2" / "tick.py"
RUNNER_PATH = ROOT / "coordinator" / "v2" / "runner.py"
T3_ADAPTER_PATH = ROOT / "coordinator" / "v2" / "runners" / "t3.py"
MODELS_PATH = ROOT / "coordinator" / "models.json"
GH_SHIM_PATH = ROOT / "coordinator" / "shim" / "gh"
ACP_RUNNERS_PATH = ROOT / "coordinator" / "config" / "acp_runners.json"

REPO_AT = "shyamsivakumar/alpha-agent"
HEAD_1 = "1" * 40
HEAD_2 = "2" * 40
LOW_LOAD = (1.0, 1.0, 1.0)
TEST_CONFIG = {"repos": {REPO_AT: {"key": "AT", "projectId": "mcp:proj-at"}}}


def _ticket_body(scope: str = "- `src/app.py`") -> str:
    return "\n".join([
        "## Goal and why\nShip feature.",
        "## Context\nClean module.",
        f"## Scope and non-goals\nIn:\n{scope}\nOut:\n- none",
        "## Design fit\nFits module.",
        "## Blocked by\nNone.",
        "## Acceptance and proof\nUnit tests pass.",
        "## Empirical proof\nRuns green.",
        "## CI\nFast check.",
        "## Must not cause\nNo regressions.",
        "## Data/secrets and stop conditions\nNo secrets.",
        "## Failure behavior\nFail closed.",
        "## Rollback\nRevert commit.",
        "## Gate\nOpus.",
        "## Finish\nRefs #1.",
    ])


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows), encoding="utf-8")
    return path


class FakeRunner:
    """In-memory Runner implementation recording start/send/stop/status/list and emitting job_ended."""

    def __init__(
        self,
        name: str = "fake",
        *,
        sessions: dict[str, runner.SessionStatus] | None = None,
        fail_start_attempts: dict[str, Exception] | None = None,
        fail_stop_ids: dict[str, Exception] | None = None,
        fail_list: Exception | None = None,
    ) -> None:
        self.name = name
        self.sessions: dict[str, runner.SessionStatus] = dict(sessions or {})
        self.fail_start_attempts = dict(fail_start_attempts or {})
        self.fail_stop_ids = dict(fail_stop_ids or {})
        self.fail_list = fail_list
        self.started: list[runner.Job] = []
        self.sent: list[tuple[str, str, str | None]] = []
        self.stopped: list[str] = []
        self.status_calls: list[str] = []
        self.list_calls = 0
        self._ended: list[runner.JobEnded] = []
        self._seq = 0

    def start(self, job: runner.Job) -> str:
        self.started.append(job)
        if job.attempt in self.fail_start_attempts:
            raise self.fail_start_attempts[job.attempt]
        self._seq += 1
        sid = f"{self.name}-sess-{self._seq}"
        self.sessions[sid] = runner.SessionStatus(session_id=sid, status="running", active=True, title=job.title, runner=self.name)
        self._ended.append(runner.JobEnded(
            session=sid, outcome="finished", head=job.head or HEAD_1, final="done",
            runner=self.name, attempt=job.attempt, kind=job.kind, repo=job.repo,
            ticket=job.ticket, pr=job.pr, model=(job.model_selection or {}).get("model"),
        ))
        return sid

    def send(self, session_id: str, text: str, *, request_id: str | None = None) -> str:
        self.sent.append((session_id, text, request_id))
        return "sent"

    def stop(self, session_id: str) -> str:
        self.stopped.append(session_id)
        if session_id in self.fail_stop_ids:
            raise self.fail_stop_ids[session_id]
        self._ended.append(runner.JobEnded(session=session_id, outcome="stopped", final="reaped", runner=self.name))
        return "stopped"

    def status(self, session_id: str) -> runner.SessionStatus:
        self.status_calls.append(session_id)
        return self.sessions.get(session_id, runner.SessionStatus(session_id=session_id, status="completed", active=False, runner=self.name))

    def list(self) -> dict[str, runner.SessionStatus]:
        self.list_calls += 1
        if self.fail_list is not None:
            raise self.fail_list
        return dict(self.sessions)

    def drain_ended(self) -> tuple[runner.JobEnded, ...]:
        out = tuple(self._ended)
        self._ended.clear()
        return out


class V2RunnerPortProofTests(unittest.TestCase):
    def test_tick_has_no_direct_t3_thread_calls_and_port_is_pure(self) -> None:
        tick_src = TICK_PATH.read_text(encoding="utf-8")
        self.assertNotIn("t3_thread_", tick_src, "tick.py must have no direct t3_thread_* call")
        self.assertNotIn("_run_t3", tick_src, "tick.py must not invoke t3mcp directly")

        t3_src = T3_ADAPTER_PATH.read_text(encoding="utf-8")
        for tool in ("t3_thread_launch", "t3_thread_send", "t3_thread_read", "t3_thread_list", "t3_thread_organize"):
            self.assertIn(tool, t3_src, f"T3 adapter must wrap {tool}")
        self.assertIsInstance(t3_adapter.T3Runner(t3=lambda *_: (0, "{}")), runner.Runner)

        forbidden_imports = {"subprocess", "socket", "urllib", "http", "fcntl", "shutil", "tempfile"}
        tree = ast.parse(RUNNER_PATH.read_text(encoding="utf-8"), str(RUNNER_PATH))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".", 1)[0], forbidden_imports)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".", 1)[0], forbidden_imports)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotEqual(node.func.id, "open")

        planned = {src.relative_to(ROOT).as_posix() for src, _, _ in install_coordinator.v2_plan(ROOT, Path("/Users/example"))}
        self.assertIn("coordinator/v2/runner.py", planned)
        self.assertIn("coordinator/v2/runners/t3.py", planned)

    def test_models_json_runner_field_and_default_t3(self) -> None:
        disk = json.loads(MODELS_PATH.read_text(encoding="utf-8"))
        for ln in ("build", "fix", "review", "panel"):
            for entry in disk[ln]:
                self.assertEqual(runner.runner_for_selection(disk, entry["selection"], kind=ln), entry.get("runner", "t3"))

        custom = {
            "build": [{"id": "neon", "runner": "acp", "selection": {"instanceId": "antigravity", "model": "gemini-4-neon"}, "vendor": "google"}],
            "review": [{"id": "opus-sub", "selection": {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}, "vendor": "anthropic"}],
        }
        self.assertEqual(runner.runner_for_selection(custom, {"instanceId": "antigravity", "model": "gemini-4-neon"}, kind="build"), "acp")
        self.assertEqual(runner.runner_for_selection(custom, {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}, kind="gate"), "t3")
        self.assertEqual(runner.runner_for_selection(custom, {"instanceId": "unknown", "model": "none"}, kind="build"), "t3")

    def test_t3_adapter_wraps_five_calls_and_fail_closed_list(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_t3(tool: str, args: dict) -> tuple[int, str]:
            calls.append((tool, dict(args)))
            if tool == "t3_thread_launch":
                return 0, json.dumps({"threadId": "thr-1"})
            if tool == "t3_thread_send":
                return 0, json.dumps({"ok": True})
            if tool == "t3_thread_read":
                return 0, json.dumps({"thread": {"status": "completed", "activeRunId": "run-9"}})
            if tool == "t3_thread_organize":
                return 0, json.dumps({"ok": True})
            if tool == "t3_thread_list":
                if args.get("cursor") is None:
                    return 0, json.dumps({"threads": [{"threadId": "thr-1", "settled": False, "status": "running", "title": "t1"}], "nextCursor": "p2"})
                return 0, json.dumps({"threads": [{"threadId": "thr-2", "settled": True, "status": "completed", "title": "t2"}]})
            return 1, "unexpected"

        adapter = t3_adapter.T3Runner(t3=fake_t3)
        sid = adapter.start(runner.Job(attempt="a1", kind="build", title="T", brief="B", project_id="p1", model_selection={"instanceId": "antigravity", "model": "gemini-4-neon"}))
        self.assertEqual(sid, "thr-1")
        adapter.send(sid, "ping", request_id="r1")
        st = adapter.status(sid)
        self.assertTrue(st.is_live)
        adapter.stop(sid)
        listed = adapter.list()
        self.assertEqual(list(listed.keys()), ["thr-1"])
        self.assertEqual([t for t, _ in calls], ["t3_thread_launch", "t3_thread_send", "t3_thread_read", "t3_thread_organize", "t3_thread_list", "t3_thread_list"])

        bad_adapter = t3_adapter.T3Runner(t3=lambda tool, args: (0, "{bad-json"))
        with self.assertRaises(runner.RunnerError):
            bad_adapter.list()

    def test_fake_runner_receives_start_send_stop_and_job_ended_reaches_journal(self) -> None:
        now = 1_796_650_000.0
        models = {
            "build": [{"id": "neon", "runner": "fake", "selection": {"instanceId": "antigravity", "model": "gemini-4-neon"}, "vendor": "google"}],
            "fix": [{"id": "neon", "runner": "fake", "selection": {"instanceId": "antigravity", "model": "gemini-4-neon"}, "vendor": "google"}],
            "review": [{"id": "opus-sub", "runner": "t3", "selection": {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}, "vendor": "anthropic"}],
            "panel": [{"id": "fable", "runner": "t3", "selection": {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}, "vendor": "anthropic"}],
        }
        t3_calls: list[tuple[str, dict]] = []

        def fake_t3(tool: str, args: dict) -> tuple[int, str]:
            t3_calls.append((tool, dict(args)))
            if tool == "t3_thread_launch":
                return 0, json.dumps({"threadId": "thr-gate-1"})
            if tool == "t3_thread_list":
                return 0, json.dumps({"threads": []})
            return 0, json.dumps({"ok": True})

        fake = FakeRunner(
            "fake",
            sessions={
                "fake-dead-1": runner.SessionStatus(session_id="fake-dead-1", status="interrupted", active=False, title="dead", runner="fake", updated_at=now - 10000),
                "fake-live-1": runner.SessionStatus(session_id="fake-live-1", status="running", active=True, title="live", runner="fake", updated_at=now - 5),
            },
        )
        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                # Existing dead run owned by fake runner -> should be checked via status() and stopped via stop()
                {"v": 1, "ts": now - 10000, "event": "launched", "actor": "tick", "attempt": f"ticket:{REPO_AT}#10:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 10, "thread": "fake-dead-1", "model": "gemini-4-neon", "data": {"runner": "fake"}},
                # Existing live session owned by fake runner -> send() must route to fake runner
                {"v": 1, "ts": now - 100, "event": "launched", "actor": "tick", "attempt": f"ticket:{REPO_AT}#11:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 11, "thread": "fake-live-1", "model": "gemini-4-neon", "data": {"runner": "fake"}},
                # Open PR needing gate -> review entry uses runner=t3 -> must route to T3Runner
                {"v": 1, "ts": now - 50, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 20, "head": HEAD_2, "data": {"base": "main"}},
            ])
            current_state = {
                "open_prs": {(REPO_AT, 20): {"repo": REPO_AT, "number": 20, "state": "open", "head": HEAD_2, "base": "main", "draft": False, "ticket": None, "tickets": (), "labels": ()}},
                "open_issues": {(REPO_AT, 30): {"repo": REPO_AT, "number": 30, "state": "OPEN", "title": "AT-30 · Ready", "body": _ticket_body(), "labels": ("stage:todo", "type:standard", "priority:1")}},
                "unsettled_threads": {
                    "fake-dead-1": {"status": "interrupted", "title": "dead", "projectId": "mcp:proj-at", "updatedAt": now - 10000, "runner": "fake"},
                    "fake-live-1": {"status": "running", "title": "live", "projectId": "mcp:proj-at", "updatedAt": now - 5, "runner": "fake"},
                },
            }
            wants = [{"tool": "t3_thread_send", "kind": "send", "threadId": "fake-live-1", "clientRequestId": "send:ping:1", "brief": "status check"}]
            dec, own = Path(td) / "d.json", Path(td) / "o.json"
            runners = {"t3": t3_adapter.T3Runner(t3=fake_t3), "fake": fake}

            # Dry run writes nothing and never mutates fake runner
            dry = tick.run_tick(jfile, dry_run=True, now=now, wants=wants, models=models, config=TEST_CONFIG,
                                decisions_path=dec, owner_board_path=own, gh=lambda _: (0, "ok"), runners=runners,
                                current_state=current_state, loadavg=LOW_LOAD)
            self.assertEqual((fake.started, fake.sent, fake.stopped, dry.appended), ([], [], [], ()))

            # Live run exercises start, send, status, stop on fake runner AND gate launch on T3 runner
            res = tick.run_tick(jfile, dry_run=False, now=now, wants=wants, models=models, config=TEST_CONFIG,
                                decisions_path=dec, owner_board_path=own, gh=lambda _: (0, "ok"), runners=runners,
                                current_state=current_state, loadavg=LOW_LOAD)
            self.assertTrue(all(ar.ok for ar in res.results), [ar for ar in res.results if not ar.ok])
            self.assertEqual([j.attempt for j in fake.started], [f"ticket:{REPO_AT}#30:a1"])
            self.assertEqual(fake.sent, [("fake-live-1", "status check", "send:ping:1")])
            self.assertIn("fake-dead-1", fake.status_calls)
            self.assertEqual(fake.stopped, ["fake-dead-1"])
            self.assertTrue(any(tool == "t3_thread_launch" and args["clientRequestId"] == f"gate:{REPO_AT}#20:{HEAD_2}" for tool, args in t3_calls))

            # Verify job_ended rows reached the on-disk journal and parse with 0 unknowns
            reloaded = journal.read(jfile)
            self.assertEqual(reloaded.unknown, ())
            ended = [e for e in reloaded if e.event == "job_ended"]
            by_sess = {e.data.get("session"): e for e in ended}
            self.assertIn("fake-sess-1", by_sess)
            self.assertEqual(by_sess["fake-sess-1"].data["outcome"], "finished")
            self.assertEqual(by_sess["fake-sess-1"].data["runner"], "fake")
            self.assertEqual(by_sess["fake-sess-1"].data["final"], "done")
            self.assertIn("fake-dead-1", by_sess)
            self.assertEqual(by_sess["fake-dead-1"].data["outcome"], "stopped")
            jstate = journal.state(reloaded, now=now)
            self.assertEqual(jstate.runs[f"ticket:{REPO_AT}#30:a1"].status, "ended")
            self.assertEqual(jstate.runs[f"ticket:{REPO_AT}#30:a1"].outcome, "finished")

    def test_adapter_error_marks_job_failed_in_journal_and_tick_keeps_running(self) -> None:
        now = 1_796_650_000.0
        models = {
            "build": [{"id": "neon", "runner": "fake", "selection": {"instanceId": "antigravity", "model": "gemini-4-neon"}, "vendor": "google"}],
            "fix": [{"id": "neon", "runner": "fake", "selection": {"instanceId": "antigravity", "model": "gemini-4-neon"}, "vendor": "google"}],
            "review": [{"id": "opus-sub", "runner": "t3", "selection": {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}, "vendor": "anthropic"}],
            "panel": [{"id": "fable", "runner": "t3", "selection": {"instanceId": "claudeAgent", "model": "claude-fable-5-2"}, "vendor": "anthropic"}],
        }
        fake = FakeRunner(
            "fake",
            fail_start_attempts={f"ticket:{REPO_AT}#40:a1": runner.RunnerError("acp spawn refused: missing login")},
            fail_stop_ids={"fake-dead-err": runner.RunnerError("stop rpc timeout")},
        )
        t3_launched: list[str] = []

        def fake_t3(tool: str, args: dict) -> tuple[int, str]:
            if tool == "t3_thread_launch":
                t3_launched.append(args["clientRequestId"])
                return 0, json.dumps({"threadId": "thr-ok-gate"})
            return 0, json.dumps({"ok": True})

        with tempfile.TemporaryDirectory() as td:
            jfile = _write_jsonl(Path(td) / "events-2026-12.jsonl", [
                {"v": 1, "ts": now - 10000, "event": "launched", "actor": "tick", "attempt": f"ticket:{REPO_AT}#39:a1", "kind": "build",
                 "repo": REPO_AT, "ticket": 39, "thread": "fake-dead-err", "model": "gemini-4-neon", "data": {"runner": "fake"}},
                {"v": 1, "ts": now - 50, "event": "scope_checked", "actor": "lane", "repo": REPO_AT, "pr": 41, "head": HEAD_1, "data": {"base": "main"}},
            ])
            current_state = {
                "open_prs": {(REPO_AT, 41): {"repo": REPO_AT, "number": 41, "state": "open", "head": HEAD_1, "base": "main", "draft": False, "ticket": None, "tickets": (), "labels": ()}},
                "open_issues": {
                    (REPO_AT, 40): {"repo": REPO_AT, "number": 40, "state": "OPEN", "title": "AT-40 · Fails", "body": _ticket_body("- `src/a.py`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                    (REPO_AT, 42): {"repo": REPO_AT, "number": 42, "state": "OPEN", "title": "AT-42 · Succeeds", "body": _ticket_body("- `src/b.py`"), "labels": ("stage:todo", "type:standard", "priority:1")},
                },
                "unsettled_threads": {
                    "fake-dead-err": {"status": "interrupted", "title": "dead", "projectId": "mcp:proj-at", "updatedAt": now - 10000, "runner": "fake"},
                },
            }
            gh_calls: list[list[str]] = []
            res = tick.run_tick(
                jfile, dry_run=False, now=now, models=models, config=TEST_CONFIG,
                decisions_path=Path(td) / "d.json", owner_board_path=Path(td) / "o.json",
                gh=lambda argv: (gh_calls.append(list(argv)), (0, "ok"))[1],
                runners={"t3": t3_adapter.T3Runner(t3=fake_t3), "fake": fake},
                current_state=current_state, loadavg=LOW_LOAD,
            )
            self.assertEqual(sum(1 for ar in res.results if not ar.ok and not ar.skipped), 2)
            # Tick kept running: ticket #42 launched on fake AND gate #41 launched on t3!
            self.assertEqual([j.attempt for j in fake.started], [f"ticket:{REPO_AT}#40:a1", f"ticket:{REPO_AT}#42:a1"])
            self.assertEqual(t3_launched, [f"gate:{REPO_AT}#41:{HEAD_1}"])
            # Failed ticket #40 skipped gh_label; succeeded ticket #42 labeled!
            self.assertFalse(any(c[:3] == ["issue", "edit", "40"] for c in gh_calls))
            self.assertTrue(any(c[:3] == ["issue", "edit", "42"] for c in gh_calls))

            reloaded = journal.read(jfile)
            self.assertEqual(reloaded.unknown, ())
            self.assertFalse(any(e.event == "job_ended" and e.attempt == f"ticket:{REPO_AT}#40:a1" for e in reloaded))
            self.assertFalse(any(e.event == "job_ended" and e.thread == "fake-dead-err" for e in reloaded))
            launch_fails = [e for e in reloaded if e.event == "launch_failed"]
            self.assertTrue(any(e.attempt == f"ticket:{REPO_AT}#40:a1" and "acp spawn refused" in str(e.data.get("error")) for e in launch_fails), launch_fails)
            jstate = journal.state(reloaded, now=now)
            self.assertEqual(jstate.runs[f"ticket:{REPO_AT}#40:a1"].status, "failed")
            self.assertEqual(jstate.runs[f"ticket:{REPO_AT}#39:a1"].status, "running")

            # Unknown runner in models.json fails closed for that job and tick keeps running
            bad_models = {**models, "build": [{"id": "neon", "runner": "ghost", "selection": {"instanceId": "antigravity", "model": "gemini-4-neon"}, "vendor": "google"}]}
            res2 = tick.run_tick(
                jfile, dry_run=False, now=now + 5, models=bad_models, config=TEST_CONFIG,
                decisions_path=Path(td) / "d.json", owner_board_path=Path(td) / "o.json",
                gh=lambda _: (0, "ok"), runners={"t3": t3_adapter.T3Runner(t3=fake_t3)},
                current_state={
                    "open_prs": {},
                    "open_issues": {(REPO_AT, 43): {"repo": REPO_AT, "number": 43, "state": "OPEN", "title": "AT-43 · Ghost", "body": _ticket_body("- `src/c.py`"), "labels": ("stage:todo", "type:standard", "priority:1")}},
                    "unsettled_threads": {},
                },
                loadavg=LOW_LOAD,
            )
            self.assertFalse(any(e["event"] == "job_ended" for e in res2.appended))
            self.assertTrue(any(e["event"] == "launch_failed" and "unknown runner: ghost" in str(e["data"].get("error")) for e in res2.appended))

            # Runner list() failure during fetch_current fails closed with 0 actions
            bad_list = FakeRunner("fake", fail_list=runner.RunnerError("fake list down"))
            gql_ok = json.dumps({"data": {"r0": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "issues": {"pageInfo": {"hasNextPage": False}, "nodes": []}}}})
            res_err = tick.run_tick(
                jfile, dry_run=True, now=now + 10, models=models, config=TEST_CONFIG,
                decisions_path=Path(td) / "d.json", owner_board_path=Path(td) / "o.json",
                gh=lambda _: (0, gql_ok), runners={"fake": bad_list}, fetch_current=True, loadavg=LOW_LOAD,
            )
            self.assertEqual(res_err.actions, ())
            self.assertIn("fake list down", res_err.error or "")

    def test_t3_send_and_settle_failures_preserve_journal_parity(self) -> None:
        now = 1_796_650_000.0
        base_rows = [
            {
                "v": 1, "ts": now - 60, "event": "launched", "actor": "tick",
                "attempt": f"ticket:{REPO_AT}#5:a1", "kind": "build", "repo": REPO_AT,
                "ticket": 5, "thread": "T1", "model": "gpt-6-1", "data": {"runner": "t3"},
            },
        ]
        # (a) Failed t3_send on live builder thread T1 emits launch_failed only (no job_ended) and keeps builder running.
        send_req = launch.LaunchRequest(
            attempt=f"fix:{REPO_AT}#9:abc", tool="t3_thread_send", kind="fix", task_type=None,
            model_selection={"instanceId": "codex", "model": "gpt-6-1"}, workspace="work",
            workspace_reason="existing", workspace_strategy=None, brief="fix gate", title="Fix #9",
            project_id=None, repo=REPO_AT, ticket=9, pr=9, head=HEAD_1, thread_id="T1", runtime_mode="full-access",
        )
        send_action = tick._plan_runner_action(send_req, None, {}, runner_name="t3")
        send_appended: list[dict] = []
        send_res = tick._execute_action(
            send_action, now=now, jstate=journal.state(base_rows, now=now), route_state=route.fold([]),
            in_tick_prov=Counter(), failed_keys=set(), gh=lambda _: (0, "ok"),
            t3=lambda tool, args: (1, "thread busy"), sync_board=lambda *_: False, append_batch=send_appended.extend,
        )
        self.assertFalse(send_res.ok)
        self.assertTrue(any(e["event"] == "launch_failed" and e["attempt"] == f"fix:{REPO_AT}#9:abc" for e in send_appended), send_appended)
        self.assertFalse(any(e["event"] == "job_ended" for e in send_appended), send_appended)
        after_send = journal.state(base_rows + send_appended, now=now)
        self.assertEqual(after_send.runs[f"ticket:{REPO_AT}#5:a1"].status, "running")
        self.assertEqual(after_send.runs[f"ticket:{REPO_AT}#5:a1"].thread, "T1")
        self.assertEqual(after_send.runs[f"fix:{REPO_AT}#9:abc"].status, "failed")

        # (b) Failed t3_settle (t3_thread_organize exits 1) emits no job_ended and keeps run running.
        settle_action = tick.Action("t3_settle", "T1", "settle T1", MappingProxyType({"thread": "T1", "run_id": f"ticket:{REPO_AT}#5:a1", "events": ()}))
        settle_appended: list[dict] = []
        settle_res = tick._execute_action(
            settle_action, now=now, jstate=journal.state(base_rows, now=now), route_state=route.fold([]),
            in_tick_prov=Counter(), failed_keys=set(), gh=lambda _: (0, "ok"),
            t3=lambda tool, args: (0, json.dumps({"thread": {"status": "completed"}})) if tool == "t3_thread_read" else (1, "organize failed"),
            sync_board=lambda *_: False, append_batch=settle_appended.extend,
        )
        self.assertFalse(settle_res.ok)
        self.assertEqual(settle_res.events, ())
        self.assertEqual(settle_appended, [])
        after_settle = journal.state(base_rows + settle_appended, now=now)
        self.assertEqual(after_settle.runs[f"ticket:{REPO_AT}#5:a1"].status, "running")
        self.assertEqual(after_settle.runs[f"ticket:{REPO_AT}#5:a1"].thread, "T1")


    def test_gh_shim_refuses_mutations_under_gate_role_and_allows_reads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            calls_log = tmp / "calls.jsonl"
            real_gh = tmp / "real-gh"
            real_gh.write_text(
                f"#!{sys.executable}\n"
                "import json, pathlib, sys\n"
                f"with pathlib.Path({str(calls_log)!r}).open('a', encoding='utf-8') as fh:\n"
                "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n",
                encoding="utf-8",
            )
            real_gh.chmod(real_gh.stat().st_mode | stat.S_IXUSR)

            shim_gh = tmp / "gh"
            shim_gh.write_text(
                GH_SHIM_PATH.read_text(encoding="utf-8").replace("@REAL_GH@", str(real_gh)),
                encoding="utf-8",
            )
            shim_gh.chmod(shim_gh.stat().st_mode | stat.S_IXUSR)

            def run_shim(args: list[str], *, role: str | None) -> subprocess.CompletedProcess[str]:
                env = {k: v for k, v in os.environ.items() if k != "COORDINATOR_ROLE"}
                env["COORDINATOR_GH_VIA"] = "gateway"
                if role is not None:
                    env["COORDINATOR_ROLE"] = role
                return subprocess.run([str(shim_gh), *args], capture_output=True, text=True, env=env)

            injected = tmp / "injected"
            refused_cases = [
                ["pr", "merge", "123"],
                ["pr", "-R", "o/r", "merge", "123"],
                ["--repo", "o/r", "pr", "create", "--title", "x"],
                ["--hostname", "github.com", "pr", "review", "123", "--approve"],
                ["api", "-X", "POST", "repos/o/r/issues/1/comments"],
                ["api", "--method=PATCH", "repos/o/r/pulls/1"],
                ["api", "-f", "body=hi", "repos/o/r/issues/1/comments"],
                ["api", "-F", "body=hi", "repos/o/r/issues/1/comments"],
                ["api", "--raw-field", "body=hi", "repos/o/r/issues/1/comments"],
                ["api", "--input", "-", "repos/o/r/issues/1/comments"],
                ["issue", "comment", "10", "--body", f"$(touch {injected})"],
                ["issue", "edit", "10", "--add-label", "bug"],
                ["release", "create", "v1.0"],
                ["workflow", "run", "ci.yml"],
                ["gist", "create", "note.txt"],
                ["issue", "--title", "hi", "--body", "b", "create", "-R", "o/r"],
                ["pr", "--body", "x", "comment", "10"],
                ["pr", "--body", "x", "review", "123", "--approve"],
                ["pr", "--jq", ".", "merge", "123"],
            ]
            for argv in refused_cases:
                res = run_shim(argv, role="gate")
                self.assertNotEqual(res.returncode, 0, f"expected refusal for {argv}")
                self.assertIn("gh shim: refused under COORDINATOR_ROLE=gate:", res.stderr, f"missing stderr for {argv}")
            self.assertFalse(calls_log.exists(), "stub @REAL_GH@ must not be invoked on refused gate calls")
            self.assertFalse(injected.exists(), "untrusted args must not be shell-evaluated")

            allowed_cases = [
                ["pr", "view", "123"],
                ["pr", "diff", "123"],
                ["pr", "list"],
                ["pr", "checks", "123"],
                ["issue", "view", "10"],
                ["issue", "list"],
                ["api", "repos/o/r/pulls"],
                ["api", "-X", "GET", "repos/o/r/pulls"],
                ["api", "--method", "HEAD", "repos/o/r/pulls"],
                ["status"],
                ["auth", "status"],
                ["pr", "list", "--search", "create"],
                ["pr", "--repo=o/r", "list", "--search", "merge"],
            ]
            for argv in allowed_cases:
                res = run_shim(argv, role="gate")
                self.assertEqual(res.returncode, 0, f"expected allow for {argv}, stderr={res.stderr!r}")

            unset_res = run_shim(["pr", "merge", "123"], role=None)
            self.assertEqual(unset_res.returncode, 0, f"expected allow when COORDINATOR_ROLE unset, stderr={unset_res.stderr!r}")

            # Also verify without COORDINATOR_GH_VIA=gateway (default agent invocation)
            raw_env = {k: v for k, v in os.environ.items() if k not in ("COORDINATOR_ROLE", "COORDINATOR_GH_VIA")}
            raw_refuse = subprocess.run([str(shim_gh), "pr", "merge", "123"], capture_output=True, text=True, env={**raw_env, "COORDINATOR_ROLE": "gate"})
            self.assertNotEqual(raw_refuse.returncode, 0)
            self.assertIn("gh shim: refused under COORDINATOR_ROLE=gate:", raw_refuse.stderr)
            raw_allow = subprocess.run([str(shim_gh), "pr", "view", "123"], capture_output=True, text=True, env={**raw_env, "COORDINATOR_ROLE": "gate"})
            self.assertEqual(raw_allow.returncode, 0)

            recorded = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(recorded, [*allowed_cases, ["pr", "merge", "123"], ["pr", "view", "123"]])

    def test_acp_runners_registry_config_validates_runners_and_manifests(self) -> None:
        self.assertTrue(ACP_RUNNERS_PATH.is_file(), f"missing {ACP_RUNNERS_PATH}")
        data = json.loads(ACP_RUNNERS_PATH.read_text(encoding="utf-8"))
        runners = data.get("runners")
        self.assertIsInstance(runners, dict)
        self.assertEqual(set(runners.keys()), {"antigravity", "claude", "cursor", "codex"})

        agy = runners["antigravity"]
        self.assertEqual(agy["command"], "~/.local/opt/agy-acp/current/agy_acp_server.par")
        self.assertEqual(agy["env"]["ANTIGRAVITY_HARNESS_PATH"], "~/.local/opt/agy-acp/current/localharness_external")
        self.assertEqual(agy["mode"], "yolo")
        self.assertEqual(agy["default_model"], "gemini-4-neon-high")
        self.assertTrue(agy["enabled"])

        claude = runners["claude"]
        self.assertEqual(claude["command"], "claude-agent-acp")
        self.assertEqual(claude["mode"], "bypassPermissions")
        self.assertEqual(claude["default_model"], "opus")
        self.assertTrue(claude["enabled"])

        cursor = runners["cursor"]
        self.assertEqual(cursor["command"], "cursor-agent")
        self.assertEqual(cursor["args"], ["--force", "acp"])
        self.assertEqual(cursor["default_model"], "gemini-4-neon")
        self.assertTrue(cursor["enabled"])

        codex = runners["codex"]
        self.assertEqual(codex["command"], "codex-acp")
        self.assertEqual(codex["mode"], "agent-full-access")
        self.assertEqual(codex["default_model"], "gpt-6.2-sol[high]")
        self.assertFalse(codex["enabled"])
        self.assertIn("pool", str(codex.get("note", "")).lower())

        for name, cfg in runners.items():
            manifest = cfg.get("manifest")
            self.assertIsInstance(manifest, dict, name)
            self.assertIsInstance(manifest.get("workspace"), str, name)
            self.assertTrue(manifest["workspace"], name)
            self.assertIsInstance(manifest.get("follow_up"), bool, name)
            delivers = manifest.get("delivers")
            self.assertIsInstance(delivers, list, name)
            self.assertTrue(delivers, name)

if __name__ == "__main__":
    unittest.main()
