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

## 2. Green run on branch `work-2227` (`mo2188-enforce-wasted-runs`)

Command:
```sh
python3 -m unittest -v tests.test_enforce_wasted_runs
```

Output (exit 0):
```text
test_early_end_loop_refuses_resend_allows_fresh_launch (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_partial_merged_stacked_prs_and_superseded_reaps_not_capped (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_run_reaped_clears_ghost_open_attempts_slot (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_start_and_tick_park_on_three_wasted_runs (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok
test_ticket_unparked_and_fresh_override_attempts_cap (tests.test_enforce_wasted_runs.EnforceWastedRunsTests) ... ok

----------------------------------------------------------------------
Ran 5 tests in 0.007s

OK
```

Proof suites:
```sh
python3 -m unittest -v tests.test_enforce_wasted_runs tests.test_v2_start_proof tests.test_v2_launch_proof
```
Result: `Ran 26 tests in 2.883s — OK` (exit 0).
