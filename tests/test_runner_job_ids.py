import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from coordinator.bin import journal
from coordinator.bin.runner import Runner
from coordinator.bin.t3_runner import T3Runner

HEAD = "a" * 40
GATE = f"gate:owner/repo#7:{HEAD}"
TICKET = "ticket:owner/repo#8:a1"


class RunnerJobIdsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        path = root / "journal"
        path.mkdir()
        self.config = root / "tickets.json"
        self.config.write_text('{"RUNNER_PORT": true}')
        stack.enter_context(patch.dict(os.environ, COORD_JOURNAL_DIR=str(path), COORD_INBOX_HOOK="off",
                                       COORDQ_TICKETS_CONFIG=str(self.config)))
        self.port = Runner()

    def adapter(self, name):
        return SimpleNamespace(name=name, run=Mock(return_value=asyncio.Future()))

    def start(self, adapter, key):
        return self.port.start(adapter, head=HEAD, prompt="work", request_id=key)

    def completions(self):
        return [row for row in journal.recent_rows() if row["event"] == "job_ended"]

    async def test_distinct_keys_and_mid_wait_completion(self):
        first, second, builder = (self.adapter(name) for name in ("first", "second", "builder"))
        a, b, c = self.start(first, GATE), self.start(second, GATE), self.start(builder, TICKET)
        self.assertEqual((a, b, c), (f"{GATE}:runner:first", f"{GATE}:runner:second", f"{TICKET}:runner:builder"))
        self.config.write_text('{"RUNNER_PORT": false}')
        self.assertEqual(self.port.start(first, repo="owner/repo", pr=7, head=HEAD, prompt="work"), a)
        self.config.write_text('{"RUNNER_PORT": true}')
        self.assertEqual(self.start(builder, TICKET), c)
        with self.assertRaisesRegex(ValueError, "different head"):
            self.port.start(builder, head="b" * 40, prompt="work", request_id=TICKET)
        builder.run.assert_called_once_with(HEAD, "work")
        self.assertEqual([self.port.backend_of(job) for job in (a, b, c, "native-handle")],
                         [first, second, builder, None])
        self.assertIs(self.port.jobs[c][2], builder.run.return_value)
        waiting = asyncio.create_task(self.port.read(c, wait=1))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        self.config.write_text('{"RUNNER_PORT": false}')
        builder.run.return_value.set_result(("built", {"outcome": "finished", "thread": "native-handle"}))
        first.run.return_value.set_result(("checked", {"outcome": "finished"}))
        self.port.stop(b)
        await asyncio.gather(waiting, *(self.port.read(job, wait=1) for job in (a, b, c)))
        rows = self.completions()
        self.assertCountEqual([(row["job"], row["head"], row["data"]["outcome"]) for row in rows],
                              [(a, HEAD, "finished"), (b, HEAD, "stopped"), (c, HEAD, "finished")])
        self.assertEqual([row["job"] for row in rows], [row["data"]["job_id"] for row in rows])
        self.assertNotIn("native-handle", json.dumps(rows))

    async def test_partial_write_replays_keyed_completion_once(self):
        adapter = self.adapter("first")
        job = self.start(adapter, GATE)
        write = os.write
        with patch.object(os, "write", side_effect=lambda fd, data: write(fd, data[:12])):
            adapter.run.return_value.set_result(("checked", {"outcome": "finished"}))
            await asyncio.gather(self.port.read(job, wait=1), self.port.read(job, wait=1))
        self.assertEqual(self.completions(), [])
        journal.emit("fixture_flush", "test")
        self.assertEqual([row["job"] for row in self.completions()], [job])

    def test_bad_keys_are_refused_before_launch(self):
        adapter = SimpleNamespace(name="first", run=Mock())
        for key in ("native-handle", 3, f"{GATE}:runner:first", GATE.replace(HEAD, "b" * 40), "ticket:owner/repo#8:a0"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "invalid runner request"):
                self.start(adapter, key)
        adapter.run.assert_not_called()
        for key in ("native-handle", TICKET, f"{GATE}:main", f"{GATE}:a2"):
            row = journal.emit("job_ended", "coordq", job_id=key, outcome="finished")
            self.assertEqual((row.get("job"), row["data"]["job_id"]), (None, key))

    def test_backend_of_returns_adapter_without_name(self):
        adapter = T3Runner("fixture", {}, included_only=True)
        with patch.object(adapter, "_call", return_value={"threadId": "native-handle"}):
            job = adapter.start(GATE, head=HEAD, branch="shadow", prompt="work")
        self.assertIs(adapter.backend_of(job), adapter)

    async def test_flag_off_keeps_legacy_rows(self):
        self.config.write_text('{"RUNNER_PORT": false}')
        adapter = self.adapter("first")
        with self.assertRaisesRegex(ValueError, "requires RUNNER_PORT"):
            self.start(adapter, TICKET)
        adapter.run.assert_not_called()
        job = self.port.start(adapter, repo="owner/repo", pr=7, head=HEAD, prompt="work")
        self.assertEqual(job, f"{GATE}:first")
        adapter.run.return_value.set_result(("checked", {"outcome": "finished", "thread": "legacy-handle"}))
        self.assertEqual((await self.port.read(job, wait=1))["state"], "ended")
        row, = self.completions()
        self.assertNotIn("job", row)
        self.assertEqual(row["thread"], "legacy-handle")
