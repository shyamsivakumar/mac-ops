import asyncio
import fcntl
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from coordinator.bin import journal
from coordinator.bin.runner import Runner


def fake(name):
    reply = asyncio.Future()

    return SimpleNamespace(name=name, run=lambda head, prompt: reply,
                           send=lambda task, prompt: reply.set_result((prompt, {"outcome": "completed"})))


class ShadowGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_two_backends_wait_send_stop_and_retry_completion(self):
        with tempfile.TemporaryDirectory() as path, patch.dict("os.environ", COORD_JOURNAL_DIR=path, COORD_INBOX_HOOK="off"):
            port = Runner()
            key = dict(repo="owner/repo", pr=7, head="a" * 40, prompt="review")
            first, second = fake("first"), fake("second")
            a = port.start(first, **key)
            b = port.start(second, **key)
            self.assertEqual(a, "gate:owner/repo#7:" + "a" * 40 + ":first")
            self.assertEqual(port.start(first, **key), a)
            self.assertEqual((await port.read(a, wait=0))["state"], "running")
            with self.assertRaises(ValueError):
                port.start(second, **{**key, "head": "branch"})
            with patch.object(journal, "emit", return_value=None):
                port.send(a, "VERDICT: PASS")
                with self.assertRaisesRegex(OSError, "not journaled"):
                    await port.read(a, wait=1)
            self.assertEqual((await port.read(a))["final"], "VERDICT: PASS")
            port.stop(b)
            self.assertEqual((await port.read(b, wait=1))["evidence"]["outcome"], "stopped")
            self.assertCountEqual([row["data"]["job_id"] for row in journal.recent_rows()], [a, b])


    async def test_contended_completion_delivers_without_read(self):
        with tempfile.TemporaryDirectory() as path, patch.dict("os.environ", COORD_JOURNAL_DIR=path, COORD_INBOX_HOOK="off"):
            runner, adapter = Runner(), fake("first")
            key = dict(repo="owner/repo", pr=7, head="a" * 40, prompt="review")
            with patch.dict("os.environ", COORD_INBOX_HOOK="on"), self.assertRaisesRegex(ValueError, "isolated"):
                runner.start(adapter, **key)
            acknowledged = asyncio.Event()
            loop, emit = asyncio.get_running_loop(), journal.emit

            def acknowledge(*args, **kwargs):
                result = emit(*args, **kwargs)
                loop.call_soon_threadsafe(acknowledged.set)
                return result

            with patch.object(journal, "emit", side_effect=acknowledge):
                with Path(path, "shadow.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    job = runner.start(adapter, **key)
                    runner.send(job, "VERDICT: PASS")
                    await runner.jobs[job][2]
                    self.assertFalse(acknowledged.is_set())
                await asyncio.wait_for(acknowledged.wait(), 1)
            self.assertEqual([row["data"]["job_id"] for row in journal.recent_rows()], [job])

    async def test_spooled_completion_is_idempotent_across_ports(self):
        with tempfile.TemporaryDirectory() as root:
            path, config = Path(root, "journal"), Path(root, "tickets.json")
            path.mkdir()
            config.write_text('{"RUNNER_PORT": true}')
            with patch.dict("os.environ", COORD_JOURNAL_DIR=str(path), COORD_INBOX_HOOK="off",
                            COORDQ_TICKETS_CONFIG=str(config)):
                key = dict(repo="owner/repo", pr=7, head="a" * 40, prompt="review")
                with open(journal.journal_path(time.time()), "a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    for _ in range(2):
                        runner = Runner()
                        job = runner.start(fake("first"), **key)
                        runner.send(job, "VERDICT: PASS")
                        await runner.jobs[job][2]
                        self.assertEqual((await runner.read(job))["state"], "ended")
                    self.assertEqual(list(journal.recent_rows()), [])
                journal.emit("shadow_fixture_flush", "test")
                rows = [row for row in journal.recent_rows() if row["event"] == "job_ended"]
                self.assertEqual([row["data"]["job_id"] for row in rows], [job])
