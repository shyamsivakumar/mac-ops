# MO-2129 / #2193 Empirical Runs

## 1. Red run on `origin/main` (`f95de90c9`)

Command:
```sh
python3 -m unittest tests.test_deny_ios_on_m4_proof
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_deny_ios_on_m4_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_deny_ios_on_m4_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_deny_ios_on_m4_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2193-deny-ios-on-m4`

Command:
```sh
python3 -m unittest -v tests.test_deny_ios_on_m4_proof
```

Output (exit 0):
```text
test_claude_guard_allows_ios_commands_and_mcp_on_m1 (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_claude_guard_allows_macos_builds_and_simulator_reads_on_m4 (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_claude_guard_denies_ios_commands_and_mcp_on_m4 (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_claude_guard_denies_when_chip_cannot_be_read (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_spec_and_hook_register_ios_on_m4_family_and_mcp_matcher (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_pi_guard_denies_on_m4_and_unreadable_chip_allows_on_m1_and_allows_macos (tests.test_deny_ios_on_m4_proof.IosOnM4PiGuardProofTests) ... ok
test_pi_guard_real_sysctl_matches_host_and_fails_closed_without_hook (tests.test_deny_ios_on_m4_proof.IosOnM4PiGuardProofTests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 4.250s

OK
```

No-network sandbox check:
```sh
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' python3 -m unittest tests.test_deny_ios_on_m4_proof
```
Result: `Ran 7 tests in 3.984s — OK` (exit 0).
