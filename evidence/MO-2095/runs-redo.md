# MO-2095 Gate Redo Proof Runs (F1 & F2)

## Red on `origin/main` (`0304adf14`)

Command (detached worktree at `origin/main`, run through `~/.local/bin/heavy`):
```
~/.local/bin/heavy /usr/bin/python3 -c "<MigrationReader + RollbackReader from gate F1/F2>"
```

Output (exit 1):
```
test_existing_reader (__main__.MigrationReader) ... FAIL
test_reader_survives_rollback (__main__.RollbackReader) ... FAIL

======================================================================
FAIL: test_existing_reader (__main__.MigrationReader)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "<string>", line 19, in test_existing_reader
AssertionError: 1 != 2

======================================================================
FAIL: test_reader_survives_rollback (__main__.RollbackReader)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "<string>", line 36, in test_reader_survives_rollback
AssertionError: False is not true

----------------------------------------------------------------------
Ran 2 tests in 0.190s

FAILED (failures=2)
```

## Green on branch `mo2095-atomic-install-redo`

### 1. Gate F1 & F2 reproducer tests

Output (exit 0):
```
test_existing_reader (__main__.MigrationReader) ... ok
test_reader_survives_rollback (__main__.RollbackReader) ... ok

----------------------------------------------------------------------
Ran 2 tests in 0.205s

OK
```

### 2. Ticket proof command

Command:
```
~/.local/bin/heavy /usr/bin/python3 -m unittest -v tests.test_install_atomic
```

Output (exit 0):
```
test_concurrent_reader_never_sees_mixed_revisions (tests.test_install_atomic.TestAtomicInstall) ... ok
test_failed_staging_noop_rollback_bad_link_and_flag_off (tests.test_install_atomic.TestAtomicInstall) ... ok
test_migration_reader_consistent_and_completes_on_second_install (tests.test_install_atomic.TestAtomicInstall) ... ok
test_migration_rollback_and_flag_roundtrip (tests.test_install_atomic.TestAtomicInstall) ... ok
test_rollback_keeps_live_release_and_cleans_unexposed_release (tests.test_install_atomic.TestAtomicInstall) ... ok

----------------------------------------------------------------------
Ran 5 tests in 1.334s

OK
```

### 3. Existing installer regression suite

Command:
```
~/.local/bin/heavy /usr/bin/python3 -m unittest tests.case_install_coordinator
```

Output (exit 0):
```
Ran 86 tests in 10.225s
OK
```
