# Journal spool self-review regression

`python3 -m unittest tests.test_journal_no_silent_drop` on reviewed head `a2c2f68918fc6c5fa35ca1b517ef66905d9f1327` exited 0 with `Ran 3 tests` and `OK`.

The held-lock probe below failed on that head with `AssertionError: (True, None, ['seed'])`. A separate probe using the original inbox module returned `None` and wrote no rows when the spool path was a directory and the primary was healthy. The fix passed both cases.

```bash
timeout 300 python3 - <<'PY'
from concurrent.futures import ThreadPoolExecutor
import fcntl
from pathlib import Path
import sqlite3
import threading

from tests.test_journal_no_silent_drop import JournalSpoolTest

fixture = JournalSpoolTest()
fixture.setUp()
try:
    fixture.job("seed")
    with ThreadPoolExecutor() as pool, open(str(fixture.spool) + ".lock", "a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        conn = sqlite3.connect(fixture.spool)
        conn.execute("BEGIN IMMEDIATE")
        started = threading.Event()
        finished = threading.Event()

        def emit():
            started.set()
            try:
                return fixture.job("concurrent")
            finally:
                finished.set()

        job = pool.submit(emit)
        try:
            assert started.wait(2)
            legacy = pool.submit(fixture.journal.emit, "merged", "fixture", repo="owner/repo", pr=7)
            assert legacy.result(timeout=1)["event"] == "merged"
            ended_while_locked = finished.wait(2.25)
        finally:
            conn.close()
            fcntl.flock(owner, fcntl.LOCK_UN)
        result = job.result(timeout=5)
    rows = [row["data"]["job_id"] for row in fixture.journal.recent_rows() if row["event"] == "job_ended"]
    assert not ended_while_locked and result is not None and rows == ["seed", "concurrent"], (ended_while_locked, result, rows)
    print("spool held over two seconds: legacy merge completed, both job rows persisted")
finally:
    fixture.doCleanups()

fixture = JournalSpoolTest()
fixture.setUp()
try:
    fixture.spool.mkdir()
    result = fixture.job("direct")
    assert result is not None and not result.get("spooled"), result
    assert list(fixture.journal.recent_rows()) == [result]
    print("spool unavailable, primary writable: one direct job row persisted")
finally:
    fixture.doCleanups()
PY
```

```text
spool held over two seconds: legacy merge completed, both job rows persisted
spool unavailable, primary writable: one direct job row persisted
```
