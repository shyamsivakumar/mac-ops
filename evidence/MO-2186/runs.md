# MO-2125 / #2186 Empirical Runs

## 1. Red run on `origin/main` (`985e48ad7`)

Command:
```sh
python3 -m unittest tests.test_enforce_rule_sleep_loop
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_enforce_rule_sleep_loop (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_enforce_rule_sleep_loop
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_enforce_rule_sleep_loop'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2186-rule-sleep-loop`

Command:
```sh
python3 -m unittest -v tests.test_enforce_rule_sleep_loop
```

Output (exit 0):
```text
test_allows_brief_sleep_and_prose (tests.test_enforce_rule_sleep_loop.SleepLoopGuardProofTests) ... ok
test_decide_matches_learner_threshold (tests.test_enforce_rule_sleep_loop.SleepLoopGuardProofTests) ... ok
test_denies_sleep_polling_loops_and_long_sleeps (tests.test_enforce_rule_sleep_loop.SleepLoopGuardProofTests) ... ok
test_spec_and_hook_register_sleep_loop_family (tests.test_enforce_rule_sleep_loop.SleepLoopGuardProofTests) ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.016s

OK
```

## 3. Fast check

Command:
```sh
python3 scripts/mac_ops_fast_check.py --quick
```

Result: passed (see check-proof.md).
