import fcntl
import json
import subprocess
from threading import Lock
import unittest
from unittest.mock import patch

from tests import test_judge_canary_proof as canary
from tests import test_runner_ticket as queue


class LaneWatchRunnerTest(unittest.TestCase):
    def setUp(self):
        self.queue = queue.RunnerTicketProof()
        self.addCleanup(self.queue.doCleanups)
        self.queue.setUp()
        self.canary = canary.JudgeCanaryProof()
        self.addCleanup(self.canary.doCleanups)
        self.canary.setUp()

    def test_flag_off_uses_legacy_transport(self):
        for config in ("{}", '{"RUNNER_PORT":false}', '{"RUNNER_PORT":"true"}', "{"):
            self.queue.config.write_text(config)
            self.canary.run_canary("checked=6 skipped=0 alarms=0")
        self.assertEqual(sum(tool == "t3_thread_read" for tool, _ in self.canary.calls), 24)
        self.assertEqual(self.queue.rows("job_ended"), [])

    def test_read_rejects_stale_run_then_records_each_completion_once(self):
        receipts, stale, lock = {}, {"1430"}, Lock()

        def provider(_, args, **kwargs):
            handle = args["threadId"]
            key = receipts[handle]
            return 0, json.dumps({
                "thread": {"threadId": handle, "clientRequestId": key, "status": "completed",
                           "latestRunId": "new-run" if handle in stale else f"run-{handle}"},
                "items": [{"type": "assistant_message", "runId": f"run-{handle}", "position": 1,
                           "text": f"VERDICT: {self.canary.known[int(handle)]}"}],
            })

        original = self.canary.transport

        def transport(command, *, input, **kwargs):
            if command[1:4] == ["runner", "read", "canary"]:
                with lock:
                    result = self.queue.cli(command, stdin=input.decode())
                if result.returncode:
                    raise subprocess.CalledProcessError(result.returncode, command)
                return result.stdout.encode()
            response = original(command, input=input, **kwargs)
            if command[2] == "t3_thread_launch":
                receipts[json.loads(response)["threadId"]] = json.loads(input)["clientRequestId"]
            return response

        with patch.object(self.canary, "transport", transport), patch.object(self.queue.q, "t3_call", provider):
            self.canary.run_canary("checked=5 skipped=1 alarms=0")
            self.assertEqual(len(self.queue.rows("job_ended")), 5)
            stale.clear()
            command = ["coordq", "runner", "read", "canary", "-"]
            seed = next(seed for seed in self.canary.seeds if seed["pr"] == 1430)
            request = dict(job_id=receipts["1430"], head=seed["head"], handle="1430", run="run-1430")
            bad = self.queue.cli(command, stdin=json.dumps({**request, "head": "main"}))
            self.assertIn("invalid canary completion identity", bad.stderr)
            with self.canary.journal.open("a") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                result = self.queue.cli(command, stdin=json.dumps(request))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("job_ended spooled", result.stderr)
            self.canary.run_canary("checked=6 skipped=0 alarms=0")
        data = {row["data"]["job_id"]: (row["head"], row["data"]["outcome"], row["data"]["final"])
                for row in self.queue.rows("job_ended")}
        self.assertEqual(len(self.queue.rows("job_ended")), 6)
        self.assertEqual(data, {receipts[str(seed["pr"])]: (seed["head"], "finished", seed["known"])
                                for seed in self.canary.seeds})
        self.assertFalse(any(tool == "t3_thread_read" for tool, _ in self.canary.calls))
