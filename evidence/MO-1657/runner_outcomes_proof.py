import asyncio
import fcntl
import json
import sqlite3
import threading
import time
from contextlib import closing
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
            self.assertEqual(event["job"], event["data"]["job_id"])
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

    def test_structured_rate_refusal_and_text_quota_reset(self):
        daily = "429 Ultra daily usage limit. Server requested 63718s retry delay (max: 60s)."
        limited = '{"error":{"code":"rate_limit_exceeded","message":"Too many requests"}}'
        gate = f"gate:example/repo#7:{'a' * 40}:limit:fixture"
        self.assertEqual(self.launch((1, limited)), (1, limited))
        self.assertEqual(self.launch((1, daily), {**self.args, "clientRequestId": gate}), (1, daily))
        rate, quota_event = self.fixture.rows("job_ended")
        self.assertEqual(rate["data"]["kind"], "rate_limit")
        self.assertIsNone(rate["data"]["reset"])
        self.assertTrue(quota_event["job"].startswith(gate.rsplit(":", 2)[0] + ":refused-"))
        self.assertAlmostEqual(quota_event["data"]["reset"] - quota_event["ts"], 63718, delta=1)
        print("Structured rate refusal and text reset recorded with canonical job keys")

    def test_short_spool_database_lock_keeps_refusal(self):
        spool = self.journal.with_name(self.journal.name + ".spool")
        with closing(sqlite3.connect(str(spool), check_same_thread=False)) as db:
            db.execute("CREATE TABLE pending (seq INTEGER PRIMARY KEY, line TEXT NOT NULL)")
            db.execute("BEGIN EXCLUSIVE")
            release = threading.Timer(0.25, db.rollback)
            release.start()
            try:
                self.assertEqual(self.launch(self.reply), self.reply)
            finally:
                release.join(timeout=2)
        self.assertEqual(len(self.fixture.rows("job_ended")), 1)
        print("1 refusal recorded after transient spool database lock")

    def test_late_usage_updates_typed_limit_without_poisoning_legacy_limit(self):
        now = time.time()
        self.assertEqual(self.launch(self.reply), self.reply)
        self.assertCountEqual([r["kind"] for r in self.sample()], ["limit", "reset"])
        usage = dict(job_id="fixture-usage", outcome="finished", provider=self.provider,
                     model="fixture", cost_usd=5, tokens=dict(input=13, output=2))
        with patch.object(self.q.journal.time, "time", return_value=now - 1):
            self.q.journal.emit("job_ended", "fixture", data=usage)
        self.q.journal.emit("provider_exhausted", "fixture", provider=self.provider)
        self.sample()
        self.assertEqual(quota.state(self.provider, self.path, now=now)["limit"], 5)
        self.fixture.config.write_text('{"RUNNER_PORT": false}')
        state = quota.state(self.provider, self.path, now=now)
        self.assertEqual((state["spend"], state["limit"]), (0, 0))
        print("Delayed simulation usage learned on; rolled back spend and legacy limit remain 0")
