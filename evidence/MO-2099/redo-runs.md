# MO-2099 Redo Empirical Proof Runs (Non-Circular Replay + Gate & Self-Review Fixes)

Fixes open gate findings F1 & F2 from loose-merged PR #2120 (`a091ec821`) plus all 8 self-review majors and 2 minors from `astra-sub`.

## 1. Red baseline on `origin/main` (`a091ec821`) with updated proof test

Command (detached worktree at `origin/main` with updated `tests/test_v2_gate_replay_proof.py`):
```
python3 -m unittest tests.test_v2_gate_replay_proof
```

Output (exit 1):
```
.F..FF.FEF
ERROR: test_unknown_event_shapes_unhashable_and_partial_failure ... TypeError: unhashable type: 'list'
FAIL: test_base_pinning_branch_sha_and_four_arg_retarget ... ('PASS', ()) != ('none', ('base_unpinned',))
FAIL: test_mid_wait_state_changes_malformed_and_stale_end ... 'PASS' != 'running'
FAIL: test_minor_only_pass_gate_finding_and_conflict_split ... 'none' != 'FAIL'
FAIL: test_reviewer_independence_identity_and_fix_vendor ... ('PASS', ()) != ('none', ('missing_reviewer_identity',))
FAIL: test_replay_2026_12_05_meets_99_percent_agreement ... AssertionError: 0.3950617283950617 not greater than or equal to 0.99
Ran 10 tests in 1.743s
FAILED (failures=5, errors=1)
```

## 2. Green run on branch `mo2099-v2-gate-fix`

Command:
```
python3 -m unittest -v tests.test_v2_gate_replay_proof
```

Output (exit 0):
```
test_size_and_stdlib_only_constraints (tests.test_v2_gate_replay_proof.V2GateConstraintsTests) ... ok
test_base_pinning_branch_sha_and_four_arg_retarget (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_full_reply_no_truncation_and_fenced_spoof_rejected (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_leak_classifier_never_excludes_real_thread_named_gate (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_mid_wait_state_changes_malformed_and_stale_end (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_minor_only_pass_gate_finding_and_conflict_split (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_multi_value_interleaved_heads_and_repos (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_reviewer_independence_identity_and_fix_vendor (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_unknown_event_shapes_unhashable_and_partial_failure (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_replay_2026_12_05_meets_99_percent_agreement (tests.test_v2_gate_replay_proof.V2GateReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 10 tests in 1.968s

OK
```

## 3. Non-Circular 2026-12-05 Journal Replay Summary

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (UTC `2026-12-05`: `4,071` raw rows -> `3,991` independent evidence rows).
- **Non-circular input**: ALL `80` `gate_verdict` FAIL rows are dropped completely (all `49` real FAILs derived purely from `gate_finding` + lifecycle events); ALL `38` `gate_verdict` PASS rows have `data["verdict"]` stripped and are passed as `event="gate"` with reply `lines` only (all `32` real PASSes derived purely by parsing `CHECK: PASS <head>` / `PROVIDES: PASS <head>` / `VERDICT: PASS` + verifying base-pinning and independent thread/vendor).
- **Real production `(repo, pr, head)` outcomes**: **`81 / 81` (`100.00%`)** (`0` mismatches; `0` unknown event shapes under full `_KNOWN_EVENTS` coverage).
- **Base-pinned real PASS witnesses**: **`32 / 32` (`100.00%`)** (`base_pinned_total = 32 > 0`).
- **Mid-flight `running` prefix witnesses**: **`81 / 81` (`100.00%`)** (`mid_running_total = 81 > 0`).
- **Multi-day real production sanity check (`2026-12-03` .. `2026-12-06`)**: **`454 / 454` (`100.00%`)** (`115/115` on 12-03, `177/177` on 12-04, `81/81` on 12-05, `81/81` on 12-06; correcting the `354` typo in `runs.md`).
- **Raw unfiltered cohort (including 32 leaked selftest fixtures matching all 5 leak predicates)**: **`110 / 113` (`97.35%`)**, all 3 mismatches classified as `leaked_selftest_fixture`.
