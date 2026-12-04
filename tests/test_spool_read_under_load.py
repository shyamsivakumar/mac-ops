from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from contextlib import closing
import fcntl
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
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
                with open(journal.journal_path(time.time()), "a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    self.assertEqual(runner.job_ended(job)["state"], "ended")
                self.assertEqual(list(journal.recent_rows()), [])

                spool = directory.with_suffix(".spool")
                connect = sqlite3.connect
                reader_timeout = Future()

                def inspect_reader(*args, **kwargs):
                    db = connect(*args, **kwargs)
                    if kwargs.get("uri"):
                        reader_timeout.set_result(db.execute("PRAGMA busy_timeout").fetchone()[0])
                    return db

                with closing(connect(spool, isolation_level=None)) as writer:
                    self.assertEqual(writer.execute("SELECT count(*) FROM pending").fetchone(), (1,))
                    writer.execute("BEGIN EXCLUSIVE")
                    with patch.object(sqlite3, "connect", side_effect=inspect_reader), ThreadPoolExecutor(1) as pool:
                        result = pool.submit(runner.job_ended, job)
                        try:
                            self.assertGreater(reader_timeout.result(timeout=10), 2600)
                            with self.assertRaises(TimeoutError):
                                result.result(timeout=2.6)
                        finally:
                            writer.execute("ROLLBACK")
                        self.assertEqual(result.result(timeout=10)["state"], "ended")
                    self.assertEqual(writer.execute("SELECT count(*) FROM pending").fetchone(), (1,))

                retry = Runner()
                retry.jobs[job] = runner.jobs[job]
                self.assertEqual(retry.job_ended(job)["state"], "ended")
                journal.emit("spool_fixture_flush", "test")
                rows = [row for row in journal.recent_rows() if row["event"] == "job_ended"]
                self.assertEqual([row["data"]["job_id"] for row in rows], [job])
                spool.write_text("unreadable")
                self.assertIsNone(retry.job_ended(job))


if __name__ == "__main__":
    unittest.main()
