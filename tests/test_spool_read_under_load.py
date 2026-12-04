from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from coordinator.bin import journal
from coordinator.bin.runner import Runner


class SpoolReadUnderLoad(unittest.TestCase):
    def test_exclusive_writer_delays_read_without_losing_or_duplicating_completion(self):
        with TemporaryDirectory() as root:
            directory, config = Path(root, "journal"), Path(root, "tickets.json")
            directory.mkdir()
            config.write_text('{"RUNNER_PORT": true}')
            with patch.dict("os.environ", COORD_JOURNAL_DIR=str(directory), COORD_INBOX_HOOK="off",
                            COORDQ_TICKETS_CONFIG=str(config)):
                runner = Runner()
                head = "a" * 40
                job = f"gate:owner/repo#7:{head}:first"
                finished = Future()
                finished.set_result(("VERDICT: PASS", {"outcome": "completed"}))
                runner.jobs[job] = (None, head, finished)
                pinned = Event()
                with closing(sqlite3.connect(directory.with_suffix(".spool"), isolation_level=None)) as writer:
                    writer.execute("CREATE TABLE pending (seq INTEGER PRIMARY KEY, line TEXT NOT NULL)")
                    writer.execute("BEGIN EXCLUSIVE")
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        def complete():
                            pinned.set()
                            return runner.job_ended(job)

                        result = pool.submit(complete)
                        try:
                            self.assertTrue(pinned.wait(5))
                            with self.assertRaises(TimeoutError):
                                result.result(timeout=2.6)
                        finally:
                            writer.execute("ROLLBACK")
                        self.assertEqual(result.result(timeout=5)["state"], "ended")

                retry = Runner()
                retry.jobs[job] = runner.jobs[job]
                self.assertEqual(retry.job_ended(job)["state"], "ended")
                rows = [row for row in journal.recent_rows() if row["event"] == "job_ended"]
                self.assertEqual([row["data"]["job_id"] for row in rows], [job])
                directory.with_suffix(".spool").write_text("unreadable")
                self.assertIsNone(retry.job_ended(job))


if __name__ == "__main__":
    unittest.main()
