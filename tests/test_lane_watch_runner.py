import fcntl
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests import test_judge_canary_proof as canary


class LaneWatchRunnerTest(unittest.TestCase):
    def setUp(self):
        self.canary = canary.JudgeCanaryProof()
        self.addCleanup(self.canary.doCleanups)
        self.canary.setUp()
        self.config = self.canary.root / "tickets.json"
        self.config.write_text('{"RUNNER_PORT":true}')
        self.provider = self.canary.root / "provider"
        self.provider.write_text("#!/usr/bin/python3\nimport json, pathlib, sys\n"
                                 "print(pathlib.Path(__file__).with_name(json.load(sys.stdin)['threadId']).read_text())\n")
        self.provider.chmod(0o700)
        config = patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(self.config))
        config.start()
        self.addCleanup(config.stop)

    def read(self, request):
        return subprocess.run([sys.executable, str(canary.ROOT / "coordinator/bin/coordq"), "runner", "read", "canary", "-"],
                              input=json.dumps(request), capture_output=True, text=True, timeout=15,
                              env={**os.environ, "COORDQ_DIR": str(self.canary.root),
                                   "COORDQ_T3MCP": str(self.provider), "ORB_DISPATCH": "0"})

    def test_flag_off_uses_legacy_transport(self):
        for config in ("{}", '{"RUNNER_PORT":false}', '{"RUNNER_PORT":"true"}', "{"):
            self.config.write_text(config)
            self.canary.run_canary("checked=6 skipped=0 alarms=0")
        self.assertEqual(sum(tool == "t3_thread_read" for tool, _ in self.canary.calls), 24)
        self.assertEqual(self.canary.events("job_ended"), [])

    def test_read_rejects_stale_run_then_records_each_completion_once(self):
        receipts, stale = {}, {"1430"}
        original = self.canary.transport

        def transport(command, *, input, **kwargs):
            args = json.loads(input)
            if command[1:4] == ["runner", "read", "canary"]:
                result = self.read(args)
                if args["handle"] in stale:
                    self.assertIn("canary completion unavailable (ValueError)", result.stderr)
                    raise subprocess.CalledProcessError(result.returncode, command)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.encode()
            response = original(command, input=input, **kwargs)
            if command[2] == "t3_thread_launch":
                handle = json.loads(response)["threadId"]
                receipts[handle] = args["clientRequestId"]
                self.write_reply(handle, receipts[handle], stale)
            return response

        with patch.object(self.canary, "transport", transport):
            self.canary.run_canary("checked=5 skipped=1 alarms=0")
            self.assertEqual(len(self.canary.events("job_ended")), 5)
            stale.clear()
            self.write_reply("1430", receipts["1430"], stale)
            seed = next(seed for seed in self.canary.seeds if seed["pr"] == 1430)
            request = dict(job_id=receipts["1430"], head=seed["head"], handle="1430", run="run-1430")
            self.assertIn("invalid canary completion identity", self.read({**request, "head": "main"}).stderr)
            with self.canary.journal.open("a") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                result = self.read(request)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("job_ended spooled", result.stderr)
            self.canary.run_canary("checked=6 skipped=0 alarms=0")
        rows = self.canary.events("job_ended")
        self.assertEqual(len(rows), 6)
        self.assertCountEqual([(row["data"]["job_id"], row["head"], row["data"]["outcome"], row["data"]["final"])
                               for row in rows],
                              [(receipts[str(seed["pr"])], seed["head"], "finished", seed["known"])
                               for seed in self.canary.seeds])
        self.assertFalse(any(tool == "t3_thread_read" for tool, _ in self.canary.calls))

    def write_reply(self, handle, key, stale):
        (self.canary.root / handle).write_text(json.dumps({
            "thread": {"threadId": handle, "clientRequestId": key, "status": "completed",
                       "latestRunId": "new-run" if handle in stale else f"run-{handle}"},
            "items": [{"type": "assistant_message", "runId": f"run-{handle}", "position": 1,
                       "text": f"VERDICT: {self.canary.known[int(handle)]}"}],
        }))
