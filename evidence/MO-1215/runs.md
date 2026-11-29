# Proof runs for #1215

Proof command:

```
python3 -m unittest tests.test_hourly_selftest_reason
```

## Before: origin/main

```
ModuleNotFoundError: No module named 'tests.test_hourly_selftest_reason'
```

## Before: unpatched hourly_selftest.py with new test

```
AssertionError: 120 != 240
KeyError: 'reason'
Ran 4 tests in 0.009s
FAILED (failures=1, errors=3)
```

## After: branch head

```
test_failing_fixture_name_recorded_in_state_and_card (tests.test_hourly_selftest_reason.HourlySelftestReasonTests) ... ok
test_missing_fixture_names_recorded_when_exit_zero (tests.test_hourly_selftest_reason.HourlySelftestReasonTests) ... ok
test_stderr_tail_and_timeout_exception_recorded (tests.test_hourly_selftest_reason.HourlySelftestReasonTests) ... ok
test_timeout_is_240_and_pass_has_no_reason (tests.test_hourly_selftest_reason.HourlySelftestReasonTests) ... ok
Ran 4 tests in 0.006s
OK
```
