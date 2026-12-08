# MO-2122 / #2183 Empirical Runs

## 1. Red run on `origin/main` (`6b3e5a8d5`)

Command:
```sh
python3 -m unittest tests.test_enforce_review_over_3_shyamsivakumar_mac_ops_50
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_enforce_review_over_3_shyamsivakumar_mac_ops_50 (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_enforce_review_over_3_shyamsivakumar_mac_ops_50
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_enforce_review_over_3_shyamsivakumar_mac_ops_50'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2183-enforce-gate-round-cap`

Command:
```sh
python3 -m unittest -v tests.test_enforce_review_over_3_shyamsivakumar_mac_ops_50
```

Output (exit 0):
```text
test_escalation_hard_cap_blocks_sixth_round_for_mac_ops_50 (tests.test_enforce_review_over_3_shyamsivakumar_mac_ops_50.EnforceReviewOver3MacOps50Tests) ... ok
test_gate_rule_stops_at_three_without_escalation_for_mac_ops_50 (tests.test_enforce_review_over_3_shyamsivakumar_mac_ops_50.EnforceReviewOver3MacOps50Tests) ... ok
test_learner_catches_review_over_3_mac_ops_50 (tests.test_enforce_review_over_3_shyamsivakumar_mac_ops_50.EnforceReviewOver3MacOps50Tests) ... ok

----------------------------------------------------------------------
Ran 3 tests in 0.181s

OK
```

## 3. CI (`--quick`)

Command:
```sh
python3 scripts/mac_ops_fast_check.py --quick
```

Result: passed (syntax, ruff F/B baseline, touched-file tests including `tests.test_enforce_review_over_3_shyamsivakumar_mac_ops_50` and `tests.test_daily_trace_learner`).
