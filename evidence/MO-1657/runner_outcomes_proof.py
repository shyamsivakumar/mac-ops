import asyncio
import fcntl
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from coordinator.bin import quota, runner
from tests import test_runner_ticket


class RunnerOutcomeProof(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.q = self.fixture.q
        self.path = self.fixture.path / "quota.jsonl"
        self.journal = self.fixture.path / "journal"
        self.journal.mkdir(exist_ok=True)
        self.job, _, self.args = self.fixture.build(head="a" * 40)
        self.provider = ":".join(self.args["modelSelection"][key] for key in ("instanceId", "model"))
        self.reply = (1, json.dumps({"status": 429, "error": "quota exhausted",
                                    "headers": {"Retry-After": "60"}}))

    def launch(self, reply, args=None):
        with patch.object(self.q, "t3_call", return_value=reply):
            port = self.q.live_runner(self.q.t3_call)
            return self.q.call("t3_thread_launch", args or self.args, runner=port)

    def sample(self):
        quota.sample(pi_root=self.fixture.path / "empty", path=self.path, journal_dir=self.journal)
        return [row for row in quota.read_rows(self.path)[0] if row["kind"] != "cursor"]

    def test_flag_off_uses_legacy_dispatch_and_ignores_runner_evidence(self):
        self.fixture.config.write_text('{"RUNNER_PORT": false}')
        self.assertEqual(self.launch(self.reply), self.reply)
        self.assertEqual(self.fixture.rows("job_ended"), [])
        self.q.journal.emit("job_ended", "fixture", data=dict(job_id=self.job, outcome="refused",
                            kind="quota_or_billing", provider=self.provider))
        self.assertEqual(self.sample(), [])
        self.q.journal.emit("provider_exhausted", "fixture", provider=self.provider)
        self.assertEqual([row["kind"] for row in self.sample()], ["limit"])

    def test_adapter_records_distinct_routes_and_skips_malformed_non_refusals(self):
        for reply in ((1, "transport connection reset"), (1, '{"status":400,"error":"quota exhausted"}')):
            self.assertEqual(self.launch(reply), reply)
        self.assertEqual(self.fixture.rows("job_ended"), [])
        for model in ("fixture", "fixture", "other"):
            args = {**self.args, "modelSelection": {**self.args["modelSelection"], "model": model}}
            self.assertEqual(self.launch(self.reply, args), self.reply)
        events = self.fixture.rows("job_ended")
        self.assertEqual(len(events), 2)
        self.assertEqual({row["model"] for row in events}, {"fixture", "other"})
        for event in events:
            self.assertEqual(event["head"], "a" * 40)
            self.assertEqual(event["data"]["request"], self.job)
            self.assertEqual(event["data"]["kind"], "quota_or_billing")
            self.assertGreater(event["data"]["reset"], event["ts"])
        rows = self.sample()
        self.assertCountEqual([row["kind"] for row in rows], ["limit", "limit", "reset", "reset"])
        self.assertEqual(self.sample(), rows)
        self.fixture.config.write_text('{"RUNNER_PORT": false}')
        self.assertEqual(self.sample(), [])
        self.fixture.config.write_text('{"RUNNER_PORT": true}')
        self.assertEqual(self.sample(), rows)
        print("2 distinct refused routes, 2 durable receipts, 0 lost or duplicated")

    def test_spooled_refusal_survives_retries(self):
        with open(self.q.journal.journal_path(time.time()), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.launch(self.reply), self.reply)
            self.assertEqual(self.launch(self.reply), self.reply)
            self.assertEqual(self.sample(), [])
            self.path.write_text(json.dumps(dict(kind="cursor", files={}, journal_ts=time.time() + 10)) + "\n")
        self.q.journal.emit("fixture_replay", "fixture")
        self.assertEqual(len(self.fixture.rows("job_ended")), 1)
        self.assertCountEqual([row["kind"] for row in self.sample()], ["limit", "reset"])
        print("1 spooled refusal replayed once and learned by quota")

    async def test_completion_after_wait_preserves_usage(self):
        port = runner.Runner()
        done = asyncio.get_running_loop().create_future()
        backend = SimpleNamespace(name="fixture", run=lambda *_: done)
        head = "a" * 40
        job = port.start(backend, repo="example/repo", pr=7, head=head, prompt="fixture")
        self.assertEqual((await port.read(job, wait=0.001))["state"], "running")
        self.assertEqual(self.sample(), [])
        evidence = dict(outcome="completed", provider=self.provider, model="fixture", cost_usd=0,
                        tokens=dict(input=13, output=2, cacheRead=3))
        done.set_result(("VERDICT: PASS", evidence))
        self.assertEqual((await port.read(job))["evidence"], evidence)
        events = self.fixture.rows("job_ended")
        self.assertEqual(len(events), 1)
        self.q.journal.emit("fixture_replay", "fixture")
        self.assertEqual([(row["kind"], row["spend"], row["input"], row["output"], row["cacheRead"])
                          for row in self.sample()], [("usage", 0, 13, 2, 3)])
        self.assertEqual(len(self.sample()), 1)
