# MO-2127 / #2188 Empirical Runs

## 1. Red run on `origin/main` (`ae7c6ad33`)

Command:
```sh
python3 -m unittest tests.test_enforce_wasted_runs
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_enforce_wasted_runs (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_enforce_wasted_runs
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_enforce_wasted_runs'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2188-enforce-wasted-runs`

Command:
```sh
python3 -m unittest -v tests.test_enforce_wasted_runs
```

Output (exit 0):
```text
test_concurrent_ticket_build_refused_prevents_supersession (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_dead_thread_and_run_reaped_refuse_resend_and_free_slot (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_early_end_loop_refuses_resend_from_2026_12_06_evidence (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_tick_blocks_fourth_wasted_build_and_unblocks_on_unpark (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_wasted_runs_cap_refuses_fourth_attempt_and_unblocks_cleanly (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok

----------------------------------------------------------------------
Ran 5 tests in 0.006s

OK
```

No-network sandbox check:
```sh
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' python3 -m unittest -v tests.test_enforce_wasted_runs
```
Result: `Ran 5 tests in 0.005s — OK` (exit 0).
