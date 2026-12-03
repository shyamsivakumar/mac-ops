import fcntl
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from coordinator.bin import journal
from coordinator.bin.t3_runner import T3Runner

HEAD = "a" * 40
JOB = "gate:owner/repo#7:" + HEAD
THREAD = "native-thread-7"


class T3AdapterTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.config = self.path / "tickets.json"
        env = patch.dict("os.environ", COORD_JOURNAL_DIR=temp.name, COORD_INBOX_HOOK="off",
                         COORDQ_TICKETS_CONFIG=str(self.config), COORDQ_T3MCP="test-t3mcp")
        env.start()
        self.addCleanup(env.stop)
        self.config.write_text('{"RUNNER_PORT": true}')
        self.responses = {}
        self.calls = []
        transport = patch("coordinator.bin.t3_runner.subprocess.run", side_effect=self.call)
        transport.start()
        self.addCleanup(transport.stop)
        self.model = {"instanceId": "codexSubscription", "model": "fixture"}
        self.adapter = T3Runner("fixture-project", self.model, included_only=True)

    def call(self, command, *, input, capture_output, text, timeout):
        tool, args = command[2].removeprefix("t3_thread_"), json.loads(input)
        self.assertEqual(command, ["test-t3mcp", "call", "t3_thread_" + tool, "-"])
        self.assertTrue(capture_output and text and timeout > 0)
        self.calls.append((tool, args))
        response = self.responses[tool].pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, subprocess.CompletedProcess):
            return response
        return subprocess.CompletedProcess(command, 0, json.dumps(response), "")

    def start(self, job=JOB, native=THREAD, run="initial"):
        self.responses.setdefault("launch", []).append({"thread": {"threadId": native}, "runId": run})
        return self.adapter.start(job, head=HEAD, branch="shadow", prompt="review")

    def snapshot(self, status, *, native=THREAD, run="initial", active=None, pending=0):
        return {"thread": {"threadId": native, "status": status, "latestRunId": run,
                           "activeRunId": active, "pendingRequestCount": pending},
                "items": [{"type": "assistant_message", "runId": run, "text": "final " + run},
                          {"type": "assistant_message", "runId": "stale", "text": "stale final"}]}

    def rows(self):
        return [row for row in journal.recent_rows() if row["event"] == "job_ended"]

    async def test_flag_off_preserves_legacy_write_and_starts_no_thread(self):
        for contents in (None, "{}", '{"RUNNER_PORT": false}', '{"RUNNER_PORT": "true"}', "{"):
            with self.subTest(contents=contents):
                if contents is None:
                    self.config.unlink()
                else:
                    self.config.write_text(contents)
                with self.assertRaisesRegex(ValueError, "RUNNER_PORT"):
                    self.start()
        self.assertEqual(self.calls, [])
        journal.emit("job_ended", "legacy", job_id=JOB, head=HEAD, outcome="finished")
        self.assertEqual([row["actor"] for row in self.rows()], ["legacy"])
        self.assertFalse(self.path.with_name(self.path.name + ".spool").exists())

    async def test_normalized_commands_and_state_change_between_list_and_read(self):
        self.assertEqual(self.start(), JOB)
        self.assertEqual(self.calls[0], ("launch", {
            "projectId": "fixture-project", "title": JOB, "message": "review", "clientRequestId": JOB,
            "modelSelection": self.model, "workspaceStrategy": {
                "type": "worktree", "baseRef": HEAD, "branch": "shadow", "startFromOrigin": False}}))
        self.assertEqual(self.adapter.start(JOB, head=HEAD, branch="shadow", prompt="review"), JOB)
        self.responses["send"] = [{"delivery": "queued", "runId": "follow-up"}]
        self.responses["interrupt"] = [{}]
        self.assertTrue(self.adapter.send(JOB, "one more thing"))
        self.assertEqual(self.calls[-1], ("send", {"threadId": THREAD, "message": "one more thing", "mode": "queue"}))
        self.responses["list"] = [{"threads": [{"threadId": THREAD}], "nextCursor": None}]
        self.responses["read"] = [self.snapshot("completed", pending=1), self.snapshot("waiting", active="follow-up"),
                                  self.snapshot("interrupted", run="follow-up")]
        self.assertIsNone(self.adapter.job_ended(JOB))
        self.assertEqual(await self.adapter.read(JOB), dict(state="running", final=None, head=HEAD, evidence={}))
        self.assertTrue(self.adapter.stop(JOB))
        self.assertEqual(self.calls[-1], ("interrupt", {"threadId": THREAD, "stop": True}))
        self.assertEqual(self.rows(), [])
        self.assertEqual(await self.adapter.read(JOB), dict(state="ended", final="final follow-up", head=HEAD,
                                                             evidence={"outcome": "stopped"}))
        self.assertEqual(self.adapter.job_ended(JOB)["evidence"], {"outcome": "stopped"})
        self.assertEqual([row["data"]["job_id"] for row in self.rows()], [JOB])

    async def test_bad_input_and_incomplete_reply_do_not_end_a_job(self):
        with self.assertRaisesRegex(ValueError, "immutable head"):
            self.adapter.start(JOB, head="main", branch="shadow", prompt="review")
        with self.assertRaisesRegex(ValueError, "included subscription"):
            T3Runner("fixture-project", self.model).start(JOB, head=HEAD, branch="shadow", prompt="review")
        self.assertEqual(self.calls, [])
        self.start()
        self.responses["list"] = [{"threads": [], "nextCursor": 0}]
        with self.assertRaisesRegex(ValueError, "did not advance"):
            self.adapter.job_ended(JOB)
        self.responses["read"] = [subprocess.CompletedProcess("", 0, "[]", ""),
                                  subprocess.TimeoutExpired("test-t3mcp", 15),
                                  subprocess.CompletedProcess("", 1, "", "fixture error"),
                                  self.snapshot("completed", native="someone-else")]
        for error in (ValueError, subprocess.TimeoutExpired, OSError, ValueError):
            with self.subTest(error=error), self.assertRaises(error):
                await self.adapter.read(JOB)
        self.assertEqual(self.rows(), [])

    async def test_failed_write_is_retried_using_the_observed_completion(self):
        self.start()
        self.responses["list"] = [{"threads": [{"threadId": THREAD}], "nextCursor": None}]
        self.responses["read"] = [self.snapshot("failed")]
        with patch.object(journal, "emit", return_value=None):
            with self.assertRaisesRegex(OSError, "completion was not journaled"):
                self.adapter.job_ended(JOB)
        self.config.write_text('{"RUNNER_PORT": false}')
        self.assertEqual(self.adapter.job_ended(JOB)["evidence"]["outcome"], "failed")
        self.assertEqual(self.adapter.job_ended(JOB), await self.adapter.read(JOB))
        self.assertEqual([row["data"]["job_id"] for row in self.rows()], [JOB])
        self.assertEqual([tool for tool, _ in self.calls], ["launch", "list", "read"])

    async def test_multiple_pages_and_jobs_survive_journal_contention_without_duplicates(self):
        job_b, thread_b = "ticket:owner/repo#8:a1", "native-thread-8"
        self.start()
        self.start(job_b, thread_b)
        self.responses["list"] = [{"threads": [{"threadId": thread_b}], "nextCursor": 2},
                                  {"threads": [{"threadId": THREAD}], "nextCursor": None},
                                  {"threads": [{"threadId": thread_b}]}]
        self.responses["read"] = [self.snapshot("completed"), self.snapshot("failed", native=thread_b)]
        with open(journal.journal_path(time.time()), "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            a = self.adapter.job_ended(JOB)
            b = self.adapter.job_ended(job_b)
            self.assertEqual(a, await self.adapter.read(JOB))
            self.assertEqual(b, await self.adapter.read(job_b))
            self.assertEqual(self.rows(), [])
        self.assertEqual([args["cursor"] for tool, args in self.calls if tool == "list"], [0, 2, 0])
        journal.emit("test_flush", "test")
        self.assertCountEqual([(row["data"]["job_id"], row["head"], row["data"]["outcome"])
                               for row in self.rows()], [(JOB, HEAD, "finished"), (job_b, HEAD, "failed")])
        self.assertEqual({row["data"]["final"] for row in self.rows()}, {"final initial"})
        self.assertNotIn("native-thread", json.dumps([a, b, self.rows()]))
