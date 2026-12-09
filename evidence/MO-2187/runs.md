# MO-2187 / MO-2126 Empirical Runs

## 1. Red run on `origin/main` (`596c9eee41ceda2b3f9ee9f11b50255452d0e33f`)

Command:
```sh
python3 -m unittest tests.test_enforce_rule_heavy_wrapper
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_enforce_rule_heavy_wrapper (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_enforce_rule_heavy_wrapper
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_enforce_rule_heavy_wrapper'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

With `tests/test_enforce_rule_heavy_wrapper.py` present against unpatched `origin/main` (`596c9eee4`):
- `KeyError: 'heavy_wrapper'` on `SPEC["families"]["heavy_wrapper"]["mode"]`
- `AssertionError: unexpectedly None` on direct `xcodebuild`, `run-m1-e2e`, `scripts/mac_ops_fast_check.py`, `ssh m1 'xcodebuild ...'`, `ssh m1 'python3 scripts/mac_ops_fast_check.py --quick'`, `exec` tool cases, and pi guard cases (`Ran 5 tests in 0.456s`, `FAILED (failures=21, errors=1)`).

## 2. Green run on `mo2187-rule-heavy-wrapper`

Command:
```sh
python3 -m unittest -v tests.test_enforce_rule_heavy_wrapper
```

Output (exit 0):
```text
test_allows_heavy_wrapped_and_readonly_ps_grep_commands (tests.test_enforce_rule_heavy_wrapper.HeavyWrapperGuardProofTests) ... ok
test_denies_unwrapped_commands_locally_and_over_ssh (tests.test_enforce_rule_heavy_wrapper.HeavyWrapperGuardProofTests) ... ok
test_pi_guard_enforces_heavy_wrapper_when_bun_present (tests.test_enforce_rule_heavy_wrapper.HeavyWrapperGuardProofTests) ... ok
test_preserves_ios_allowed_here_behavior (tests.test_enforce_rule_heavy_wrapper.HeavyWrapperGuardProofTests) ... ok
test_spec_and_hook_register_heavy_wrapper_family (tests.test_enforce_rule_heavy_wrapper.HeavyWrapperGuardProofTests) ... ok

----------------------------------------------------------------------
Ran 5 tests in 0.630s

OK
```

Also verified all sibling deny-guard suites (`python3 -m unittest -v tests.test_enforce_rule_heavy_wrapper tests.test_deny_ios_on_m4_proof tests.test_enforce_rule_sleep_loop tests.test_enforce_rule_gh_pr_cli tests.test_install_deny_rules`): `Ran 30 tests in 15.787s`, `OK`.
