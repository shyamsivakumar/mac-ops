# Spool completion under SQLite contention

On `047e5f52c2e63ccce279255adf902a6a1c1a3547`, I added only the new test to a
disposable checkout and ran `python3 -m unittest tests.test_spool_read_under_load`.
The old reader configured a two-second SQLite busy timeout. The result was
`AssertionError: 2000 not greater than 2600`.

On the fix, `python3 -m unittest tests.test_spool_read_under_load tests.test_runner_port_shadow_gate`
reported `Ran 4 tests in 2.721s` and `OK`. The fixture uses the real journal
writer to spool a completion, then starts an exclusive SQLite transaction.
It reads the timeout from the reader's connection before measuring the
blocked read. This catches the old setting even if the worker reaches
SQLite late. The reader leaves one pending row after the writer releases
the lock. A second runner finds the same completion, and flushing the
spool produces one durable row. An invalid spool returns `None`.

To repeat the stress check, run the same idempotence test 50 times while
one child process keeps a CPU core busy:

```bash
python3 - <<'STRESS'
import subprocess
import unittest
from tests.test_runner_port_shadow_gate import ShadowGateTest

with subprocess.Popen(["/usr/bin/yes"], stdout=subprocess.DEVNULL) as load:
    try:
        suite = unittest.TestSuite(
            ShadowGateTest("test_spooled_completion_is_idempotent_across_ports")
            for _ in range(50)
        )
        result = unittest.TextTestRunner(verbosity=0).run(suite)
        assert load.poll() is None
    finally:
        load.terminate()
    print(f"CPU stress: {result.testsRun} runs, {len(result.failures)} failures, {len(result.errors)} errors")
    assert result.testsRun == 50 and result.wasSuccessful()
STRESS
```

Result: `CPU stress: 50 runs, 0 failures, 0 errors`.
