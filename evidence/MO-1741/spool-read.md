# Spool completion under SQLite contention

At baseline `a3fdb8e60`, a real local exclusive SQLite transaction caused
`Runner._records` to return `database is locked` after 2.16 seconds. With
the new test overlaid onto that baseline, the test ran for 2.184 seconds
and failed with `AssertionError: TimeoutError not raised`: the reader
had returned before the writer released its lock.

On the fix, `python3 -m unittest tests.test_spool_read_under_load tests.test_runner_port_shadow_gate`
ran 4 tests and returned `OK`. The fixture holds an exclusive transaction
past the previous read timeout, releases it, then checks that a second
runner finds the same completion and the journal contains one row. It
also replaces the spool with unreadable data and confirms the caller gets
`None`.

A single `/usr/bin/yes` process supplied CPU load while a unittest suite
ran `ShadowGateTest.test_spooled_completion_is_idempotent_across_ports`
50 times in the same Python process. It reported
`CPU stress: 50 runs, 0 failures, 0 errors`.
