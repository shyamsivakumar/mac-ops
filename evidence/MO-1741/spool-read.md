# Spool completion under SQLite contention

On `047e5f52c2e63ccce279255adf902a6a1c1a3547`, I added only the new test to a
disposable checkout and ran `python3 -m unittest tests.test_spool_read_under_load`.
The old reader returned before the writer released its lock. The result was
`Ran 1 test in 2.175s` and `AssertionError: TimeoutError not raised`.

On the fix, `python3 -m unittest tests.test_spool_read_under_load tests.test_runner_port_shadow_gate`
reported `Ran 4 tests in 2.783s` and `OK`. The fixture holds an exclusive
transaction for at least 2.6 seconds, releases it, then checks that a second
runner reads the same completion and the journal contains one row. The fixture
also replaces the spool with unreadable data and confirms the caller gets
`None`.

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
