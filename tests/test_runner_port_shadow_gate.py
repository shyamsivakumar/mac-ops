import asyncio
import tempfile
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
