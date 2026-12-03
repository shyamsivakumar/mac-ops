import errno
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tests.test_journal import load_journal


class JournalSpoolTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        scratch = enter(tempfile.TemporaryDirectory())
        self.config = Path(scratch, "tickets.json")
        self.journal = load_journal()
        self.spool = Path(scratch, "journal.spool")
        self.err = enter(redirect_stderr(StringIO()))
        enter(patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(self.config),
                              COORD_JOURNAL_DIR=str(Path(scratch, "journal")), COORD_INBOX_HOOK="on"))
        self.inbox = enter(patch.object(self.journal, "_record_inbox"))
        enter(patch.object(self.journal, "installation_receipt", return_value={}))
        self.now = enter(patch.object(self.journal.time, "time", return_value=1767225599))
        self.config.write_text('{"RUNNER_PORT": true}')

    def job(self, job_id):
        return self.journal.emit("job_ended", "fixture", job_id=job_id, outcome="finished")

    def test_replays_in_order_after_partial_write_and_month_rollover(self):
        with patch.object(os, "write", side_effect=OSError(errno.ENOSPC, "fixture")):
            old = [self.job(job) for job in ("a", "b")]
        self.assertTrue(all(row.pop("spooled") for row in old))
        self.inbox.assert_not_called()
        self.now.return_value += 1
        real_write = os.write

        def short_write(fd, line):
            return real_write(fd, line[:12] if json.loads(line)["data"]["job_id"] == "b" else line)

        with patch.object(os, "write", short_write):
            third = self.job("c")
        self.assertTrue(third.pop("spooled"))
        self.assertEqual(list(self.journal.recent_rows()), old[:1])
        fresh = self.journal.emit("merged", "fixture", repo="owner/repo", pr=7)
        self.assertEqual(list(self.journal.recent_rows()), [*old, third, fresh])
        self.assertEqual([call.args[0] for call in self.inbox.call_args_list], [*old, third, fresh])

    def test_legacy_merge_failure_is_not_acknowledged(self):
        with patch.object(os, "write", side_effect=OSError("fixture")):
            self.assertIsNone(self.journal.emit("merged", "fixture", repo="owner/repo", pr=7))
        self.assertIn("merged not written", self.err.getvalue())

    def test_off_missing_and_bad_config_keep_legacy_failure(self):
        for config in ('{"RUNNER_PORT": false}', '{}', '{', '{"RUNNER_PORT": 1}'):
            with self.subTest(config=config), patch.object(os, "write", side_effect=OSError("fixture")):
                self.config.write_text(config)
                self.assertIsNone(self.job("off"))
        self.config.unlink()
        with patch.object(os, "write", side_effect=OSError("fixture")):
            self.assertIsNone(self.job("missing"))
        self.assertFalse(self.spool.exists())
        self.assertIn("job_ended not written", self.err.getvalue())
        healthy = self.job("healthy")
        self.assertEqual(list(self.journal.recent_rows()), [healthy])
        self.assertNotIn("spooled", healthy)
