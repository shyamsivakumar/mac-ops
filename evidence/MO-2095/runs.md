# MO-2095 (MO-2093) Proof Runs

## Red on `origin/main` (`589f16892e9ecff697a23a88e3e5faaf9d08b3c2` / `fb82d9407`)

### 1. Ticket proof command on `origin/main`

Command:
```
~/.local/bin/heavy /usr/bin/python3 -m unittest tests.test_install_atomic
```

Output (exit 1):
```
ERROR: test_install_atomic (unittest.loader._FailedTest)
ImportError: Failed to import test module: test_install_atomic
ModuleNotFoundError: No module named 'tests.test_install_atomic'
Ran 1 test in 0.000s
FAILED (errors=1)
```

### 2. Concurrent-reader mixed-revision reproduction on `origin/main` (`fb82d9407`)

Command (detached worktree at `origin/main` with `tests/test_install_atomic.py`):
```
~/.local/bin/heavy /usr/bin/python3 -m unittest -v tests.test_install_atomic.TestAtomicInstall.test_concurrent_reader_never_sees_mixed_revisions
```

Output (exit 1):
```
test_concurrent_reader_never_sees_mixed_revisions (tests.test_install_atomic.TestAtomicInstall) ... FAIL
AssertionError: Lists differ: [(1, 2), (3, 4)] != []
Ran 1 test in 0.140s
FAILED (failures=1)
```

## Green on branch `mo2095-atomic-install`

Command:
```
~/.local/bin/heavy /usr/bin/python3 -m unittest -v tests.test_install_atomic
```

Output (exit 0):
```
test_concurrent_reader_never_sees_mixed_revisions (tests.test_install_atomic.TestAtomicInstall) ... ok
test_failed_staging_noop_rollback_bad_link_and_flag_off (tests.test_install_atomic.TestAtomicInstall) ... ok
Ran 2 tests in 0.351s
OK
```
