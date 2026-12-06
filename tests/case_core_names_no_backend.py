from argparse import Namespace
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from scripts.design_matrix import DIRS, ROOT, git
from tests.test_gatekeep_backstop_reviewer import load_coordq

ADAPTERS = ("amp_runner.py", "cli_runner.py", "orb_dispatch.py")
BACKEND = re.compile(
    r"(?<![A-Za-z0-9])(?:t3|amp)(?:_\w+)?\b|\b(?:t3|amp|cli)runner\b"
    r"|['\"]cli(?::[^'\"\s]*)?['\"]|\bCOORD_CLI_BUILD_HOME\b"
    r"|t3mcp|\bthreadId\b|(?-i:\bORB_DISPATCH\b)|['\"]T-|\bcli_runner\b"
    r"|\bcodex(?:\s+|['\"]\s*,\s*['\"])exec\b|\b(?:claude|pi)(?:\s+|['\"]\s*,\s*['\"])-p\b",
    re.IGNORECASE,
)
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")


def added_backend_names(root):
    base = git(root, "merge-base", "origin/main", "HEAD").decode().strip()
    diff = git(root, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
               "--no-prefix", "--no-relative", "--text", "--unified=0", "--inter-hunk-context=0", base,
               "--", *DIRS, ":(exclude,glob,icase)**/*.md",
               *(f":(exclude)coordinator/bin/{name}" for name in ADAPTERS))
    sites = []
    path, number = "", 0
    for line in diff.decode(errors="replace").split("\n"):
        if line.startswith("diff --git "):
            number = 0
        elif not number and line.startswith("+++ "):
            path = line[4:].removesuffix("\t")
        elif hunk := HUNK.match(line):
            number = int(hunk[1])
        elif number and line.startswith(("+", " ")):
            if line.startswith("+") and (match := BACKEND.search(line[1:])):
                sites.append(f"{path}:{number}: {match[0]}")
            number += 1
    return sites


class CoreNamesTests(unittest.TestCase):
    def test_core_files_add_no_backend_names(self):
        self.assertEqual(added_backend_names(ROOT), [])

    def test_rejects_new_sites_even_when_the_old_total_does_not_grow(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            git(root, "init", "-q")
            core = root / "coordinator/bin/coordq"
            core.parent.mkdir(parents=True)
            core.write_text('read = "t3_thread_read"\n')
            git(root, "add", ".")
            git(root, "-c", "user.email=fixture@example.com", "-c", "user.name=Fixture",
                "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
            with self.assertRaises(subprocess.CalledProcessError):
                added_backend_names(root)
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")

            for name in ADAPTERS:
                core.with_name(name).write_text('read = "t3_thread_read"\n')
            core.with_name("README.MD").write_text("Run T3 through the CLI.\n")
            git(root, "add", ".")
            self.assertEqual(added_backend_names(root), [])

            retired = core.with_name("t3_runner.py")
            retired.write_text('read = "t3_thread_read"\n')
            git(root, "add", str(retired))
            self.assertEqual(added_backend_names(root), ["coordinator/bin/t3_runner.py:1: t3_thread_read"])
            git(root, "rm", "-qf", str(retired))

            core.write_text('read = "t3_thread_send"\n')
            self.assertEqual(added_backend_names(root), ["coordinator/bin/coordq:1: t3_thread_send"])

            core.write_text('read = "t3_thread_read"\n')
            new_file = root / "coordinator/overnight/new core.py"
            new_file.parent.mkdir()
            new_file.write_text('backend = "cli"\nuse = is_amp_thread(handle)\n'
                                'runner = T3Runner(config)\nlocal = CliRunner(config)\n'
                                'fallback = "amp"\ndispatch = ["codex", "exec"]\n'
                                'selection = "cli:codex"\nif selection.startswith("cli:"):\n'
                                '    env["COORD_CLI_BUILD_HOME"]\n')
            git(root, "add", ".")
            self.assertEqual(added_backend_names(root), [
                'coordinator/overnight/new core.py:1: "cli"',
                "coordinator/overnight/new core.py:2: amp_thread",
                "coordinator/overnight/new core.py:3: T3Runner",
                "coordinator/overnight/new core.py:4: CliRunner",
                "coordinator/overnight/new core.py:5: amp",
                'coordinator/overnight/new core.py:6: codex", "exec',
                'coordinator/overnight/new core.py:7: "cli:codex"',
                'coordinator/overnight/new core.py:8: "cli:"',
                "coordinator/overnight/new core.py:9: COORD_CLI_BUILD_HOME",
            ])

    def test_status_reads_keep_the_same_results_with_the_flag_off(self):
        with tempfile.TemporaryDirectory() as scratch:
            config = Path(scratch) / "tickets.json"
            q = load_coordq()
            from orb_dispatch import LiveRunner

            reply = {"thread": {"status": "running"},
                     "recentRuns": [{"runId": "old", "status": "completed"}]}
            with patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(config)), \
                 patch.object(q, "_read_transport", return_value=(0, json.dumps(reply))), \
                 patch.object(q.orb_bridge, "read_thread", return_value=reply) as special, \
                 patch.object(LiveRunner, "read", autospec=True, side_effect=LiveRunner.read) as read:
                for enabled in (False, True):
                    with self.subTest(enabled=enabled):
                        config.write_text(json.dumps({"RUNNER_PORT": enabled}))
                        read.reset_mock()
                        self.assertEqual(q.thread_status("local"), "running")
                        self.assertEqual(q.thread_status("local", 2, run_id="old"), "completed")
                        self.assertEqual(q.thread_status("T-job", 2, run_id="old"), "completed")
                        special.assert_called_with("T-job", timeout=2)
                        self.assertEqual(read.call_count, 3)

    def test_prereview_uses_the_runner_when_the_state_changes(self):
        q = load_coordq()
        repo, head = "shyamsivakumar/mac-ops", "a" * 40
        key = f"prereview:{repo}#2:{head}"
        event = {"paths": ["coordinator/bin/coordq"], "head": head}
        queue = {"prereviewHeads": {key: {"at": q.time.time()}}}
        runner = Mock()
        runner.read.side_effect = [
            (0, '{"thread":{"status":"running"}}'),
            (0, '{"thread":{"status":"completed"}}'),
            (1, "unreadable"),
            (0, "malformed"),
        ]
        with patch.object(q, "load", return_value=queue), \
             patch.object(q, "load_receipts", return_value={key: "prereview"}), \
             patch.object(q, "LiveRunner", return_value=runner), \
             patch.object(q, "prereview_skip", return_value=True) as skip:
            self.assertEqual([q.prereview_gate({}, repo, "2", event, f"gate:{repo}#2:{head}", True)
                              for _ in range(4)], [False, True, True, True])
        self.assertEqual(runner.read.call_args_list, [call("prereview", limit=1)] * 4)
        self.assertEqual(skip.call_args_list, [
            call(key, "the pre-review thread could not be read", True),
            call(key, "the pre-review thread read was not valid JSON", True),
        ])


class RunnerEvidenceReadsTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, COORDQ_DIR=str(self.root),
                                      COORD_JOURNAL_DIR=str(self.root / "journal"), COORD_INBOX_HOOK="off"))
        self.q = load_coordq()
        self.runner = stack.enter_context(patch.object(self.q, "LiveRunner")).return_value
        stack.enter_context(patch.object(self.q, "call", side_effect=AssertionError("runner read bypassed")))
        stack.enter_context(patch.object(self.q.orb_bridge, "is_amp_thread", return_value=False))

    def test_dead_gate_requires_a_readable_report(self):
        key = f"gate:o/r#2:{'a' * 40}"
        report = {"thread": {"status": "completed"}}
        cases = [
            ((0, json.dumps(report)), ("gate", report)),
            ((1, '{"code":"thread_not_found"}'), (self.q.GATE_THREAD_MISSING, "gate")),
            ((1, "unavailable"), None),
            ((0, "{"), None),
            ((0, "null"), None),
        ]
        with patch.object(self.q, "load_receipts", return_value={key: "gate"}):
            for reply, expected in cases:
                with self.subTest(reply=reply):
                    self.runner.read.return_value = reply
                    self.assertEqual(self.q.read_dead_gate({}, key), expected)
        self.assertEqual(self.runner.read.call_args_list, [call("gate", maxCharsPerItem=20000)] * len(cases))

    def test_builder_lookup_lists_threads_through_the_runner(self):
        threads = [
            {"title": "MO-2 · build", "threadId": "old", "createdAt": "2026-12-01"},
            {"title": "MO-2 · build", "threadId": "new", "createdAt": "2026-12-02"},
            {"title": "MO-2 · review", "threadId": "review", "createdAt": "2026-12-03"},
        ]
        self.runner.read.side_effect = [(0, json.dumps({"threads": threads})), (0, '{"threads":[]}'),
                                        (1, "unavailable")]
        self.assertEqual(self.q.builder_thread_for_key("MO-2"), "new")
        self.assertIsNone(self.q.builder_thread_for_key("MO-2"))
        with self.assertRaisesRegex(RuntimeError, "cannot list the threads"):
            self.q.builder_thread_for_key("MO-2")
        self.assertEqual(self.runner.read.call_args_list,
                         [call(allProjects=True, titleContains="MO-2 ·", limit=100)] * 3)

    def test_builder_evidence_reads_a_named_handle_through_the_runner(self):
        thread = {"model": "fixture"}
        runs = [{"runId": "original"}]
        self.runner.read.return_value = (0, json.dumps({"thread": thread, "recentRuns": runs}))
        self.assertEqual(self.q.read_builder_thread("builder"), (thread, runs))
        self.runner.read.assert_called_once_with("builder", limit=1, runLimit=5)

    def test_builder_evidence_refuses_a_missing_handle_before_reading(self):
        self.runner.read.return_value = (0, '{"threads":[]}')
        with self.assertRaisesRegex(RuntimeError, "cannot read builder run"):
            self.q.read_builder_thread(None)
        self.runner.read.assert_not_called()

    def test_canary_completion_reads_the_handle_through_the_runner(self):
        key, head = f"canary:2026-12-04:PASS:{'b' * 64}", "a" * 40
        reply = {"thread": {"threadId": "h", "latestRunId": "r", "status": "completed"},
                 "items": [{"type": "assistant_message", "runId": "r", "position": 1, "text": "VERDICT: PASS"}]}
        self.runner.read.return_value = (0, json.dumps(reply))
        with patch.object(self.q, "t3_call", side_effect=AssertionError("runner read bypassed")), \
             patch.object(self.q, "record_runner_completion", return_value=True):
            result = self.q.read_runner_canary({"job_id": key, "head": head, "handle": "h", "run": "r"})
        self.assertEqual((result["state"], result["final"]), ("ended", "PASS"))
        self.runner.read.assert_called_once_with("h", view="messages", runLimit=1, beforePosition=2**53 - 1,
                                                 limit=20, maxCharsPerItem=20000, timeout=10)

    def test_explicit_fix_reads_gate_before_queuing(self):
        head = "a" * 40
        gate_key = f"gate:o/r#2:{head}"
        fix_key = f"fix:o/r#2:{head}"
        receipts = self.root / "dispatch-receipts.json"
        pr = {"state": "open", "head": {"sha": head}}
        host_reply = SimpleNamespace(returncode=0, stdout=json.dumps(pr))
        failed_gate = {"items": [{"type": "assistant_message", "text": "finding\nVERDICT: FAIL"}]}
        job = {"workspaceStrategy": {"type": "worktree"}}
        with patch.object(self.q.gh_gateway, "run", return_value=host_reply), \
             patch.object(self.q, "_fresh_fix_args", return_value=(job, "fix")) as prepare, \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            receipts.write_text("{}")
            with self.assertRaises(SystemExit):
                self.q.cmd_fix(Namespace(ref="o/r#2"))
            self.runner.read.assert_not_called()
            receipts.write_text(json.dumps({gate_key: "gate"}))
            for reply in [(1, "unavailable"), (0, "{")]:
                with self.subTest(reply=reply):
                    self.runner.read.return_value = reply
                    with self.assertRaises(SystemExit):
                        self.q.cmd_fix(Namespace(ref="o/r#2"))
            prepare.assert_not_called()
            self.assertEqual(self.q.load()["items"], [])
            self.runner.read.return_value = (0, json.dumps(failed_gate))
            self.q.cmd_fix(Namespace(ref="o/r#2"))
        self.assertEqual(self.runner.read.call_args_list, [call("gate", maxCharsPerItem=20000)] * 3)
        queue = self.q.load()
        self.assertEqual([item["args"] for item in queue["items"]], [job])
        self.assertEqual(queue["fixedHeads"], {fix_key: queue["items"][0]["id"]})

    def test_lane_list_and_probe_reads_go_through_the_runner(self):
        done = {"thread": {"latestRunId": "r", "settled": False},
                "recentRuns": [{"runId": "r", "status": "completed"}],
                "items": [{"type": "assistant_message", "text": "ok"}]}
        listed = {"threads": [{"threadId": "t1", "title": "MO-9 · build", "clientRequestId": "ticket:o/r#9:a1"}]}
        self.runner.read.side_effect = [(0, json.dumps(listed)), (0, json.dumps(done))]
        with patch.object(self.q, "t3_call", side_effect=AssertionError("runner read bypassed")):
            self.assertEqual(self.q.live_lane_repositories({"repos": {"o/r": {"key": "MO"}}}), {"o/r#9"})
            self.assertEqual(self.q.probe_reply("probe", self.q.time.monotonic() + 5), ("completed", "ok"))
        self.assertEqual(self.runner.read.call_args_list[0],
                         call(allProjects=True, limit=100, statuses=self.q.LANE_STATUSES, includeSubagents=False))
        self.assertEqual(self.runner.read.call_args_list[1][0], ("probe",))
        self.assertEqual({k: v for k, v in self.runner.read.call_args_list[1][1].items() if k != "timeout"},
                         {"limit": 20, "runLimit": 5})

    def test_selftest_send_and_refill_fake_runner_reads(self):
        text = (Path(__file__).resolve().parents[1] / "tests/overnight_selftest_proof.py").read_text(encoding="utf-8")
        self.assertIn("def runner_reads(read):", text)
        for name in ("def send_integrity():", "def stale_started_refill():"):
            body = text.split(name, 1)[1].split("\ndef ", 1)[0]
            self.assertIn("runner_reads(", body)
            self.assertNotIn('patch.object(lane, "t3"', body)

    def test_selftest_start_routing_and_stall_reply_through_the_runner(self):
        text = (Path(__file__).resolve().parents[1] / "tests/overnight_selftest_proof.py").read_text(encoding="utf-8")
        self.assertIn("def runner_reply(reply):", text)
        for name in ("def start_routing():", "def stall():"):
            body = text.split(name, 1)[1].split("\ndef ", 1)[0]
            self.assertIn("runner_reply(", body)
            self.assertIsNone(re.search(r'patch\.object\(lane, "t\d", return_value=', body))
