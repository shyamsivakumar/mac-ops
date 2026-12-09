# MO-2148 / #2229 Empirical Runs (deny-merge-guard companion PR)

Companion PR to #2230 (split to keep each PR within ~150 changed code lines).

## 1. Red run on `origin/main` (`9b1fd0397`)

Command:
```sh
/usr/bin/python3 -m unittest -v tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests.test_claude_guard_switch_file_allows_ios_but_still_denies_force_push
```

Output (exit 1):
```text
test_claude_guard_switch_file_allows_ios_but_still_denies_force_push (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... FAIL

======================================================================
FAIL: test_claude_guard_switch_file_allows_ios_but_still_denies_force_push (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) (switch=True, cmd='xcrun simctl boot X')
...
AssertionError: {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'mac-ops deny rules (#530): [ios_on_m4] iOS simulators, builds and e2e runs belong on the M1, not this host; route them to the M1 instead (denied even with approval)'} is not None
...
Ran 1 test in 0.009s

FAILED (failures=3)
```

## 2. Green run on branch `mo2229-deny-guard-ios-switch`

Command:
```sh
/usr/bin/python3 -m unittest -v tests.test_deny_ios_on_m4_proof
```

Output (exit 0):
```text
test_claude_guard_allows_ios_commands_and_mcp_on_m1 (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_claude_guard_allows_macos_builds_and_simulator_reads_on_m4 (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_claude_guard_denies_ios_commands_and_mcp_on_m4 (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_claude_guard_denies_when_chip_cannot_be_read (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_claude_guard_switch_file_allows_ios_but_still_denies_force_push (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_spec_and_hook_register_ios_on_m4_family_and_mcp_matcher (tests.test_deny_ios_on_m4_proof.IosOnM4ClaudeGuardProofTests) ... ok
test_pi_guard_denies_on_m4_and_unreadable_chip_allows_on_m1_and_allows_macos (tests.test_deny_ios_on_m4_proof.IosOnM4PiGuardProofTests) ... ok
test_pi_guard_real_sysctl_matches_host_and_fails_closed_without_hook (tests.test_deny_ios_on_m4_proof.IosOnM4PiGuardProofTests) ... ok

----------------------------------------------------------------------
Ran 8 tests in 2.613s

OK
```
