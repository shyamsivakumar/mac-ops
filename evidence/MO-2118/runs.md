# MO-2109 (#2118) Proof Runs

## 1. Red on `origin/main` (`64a16370a939ff33872f6dbb964aced5f10f0b1e`)

Command (run in a detached `git worktree add --detach` checkout of `origin/main`):
```
python3 -m unittest tests.test_v2_tick_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_tick_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_tick_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_tick_proof'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 1b. Red against `origin/main` (`1a594b02c95b483b515fd95de94dbb8e7964cd65`) for self-review + F1 fixes

Running the updated `tests/test_v2_tick_proof.py` in a detached worktree of `origin/main` (`1a594b02c`):
```
ERROR: test_dry_run_writes_nothing_including_no_lock_file (tests.test_v2_tick_proof.V2TickActionKindsAndIdempotencyTests)
ERROR: test_transitive_pr_index_matches_full_gate_reducer (tests.test_v2_tick_proof.V2TickFailurePathsTests)
ERROR: test_replay_complete_real_journal_prefixes_compared_with_old_harness (tests.test_v2_tick_proof.V2TickRealJournalReplayTests)
FAIL: test_every_action_kind_performed_and_journaled_once (tests.test_v2_tick_proof.V2TickActionKindsAndIdempotencyTests)
FAIL: test_bad_input_live_window_rejection_unknowns_malformed_board_and_untrusted_targets (tests.test_v2_tick_proof.V2TickFailurePathsTests)
FAIL: test_merge_confirmation_merge_queue_base_moved_and_stale_intent_reconciliation (tests.test_v2_tick_proof.V2TickFailurePathsTests)
FAIL: test_multi_value_journal_files_one_shot_generator_and_boards (tests.test_v2_tick_proof.V2TickFailurePathsTests)
FAIL: test_partial_failure_missing_thread_id_park_label_failure_and_cli_nonzero (tests.test_v2_tick_proof.V2TickFailurePathsTests)
Ran 14 tests in 3.435s
FAILED (failures=5, errors=3)
```

## 2. Green on branch (`mo2118-v2-tick-fixes`, after self-review + F1 fixes)

Command:
```
python3 -m unittest -v tests.test_v2_tick_proof
```

Output (exit 0):
```
test_dry_run_writes_nothing_including_no_lock_file (tests.test_v2_tick_proof.V2TickActionKindsAndIdempotencyTests) ... ok
test_every_action_kind_performed_and_journaled_once (tests.test_v2_tick_proof.V2TickActionKindsAndIdempotencyTests) ... ok
test_exact_axiomatic_tier_order_via_instrumented_reducers (tests.test_v2_tick_proof.V2TickArchitectureTests) ... ok
test_no_other_v2_module_has_write_or_external_io (tests.test_v2_tick_proof.V2TickArchitectureTests) ... ok
test_stdlib_only_and_no_old_harness_imports (tests.test_v2_tick_proof.V2TickArchitectureTests) ... ok
test_bad_input_live_window_rejection_unknowns_malformed_board_and_untrusted_targets (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_merge_confirmation_merge_queue_base_moved_and_stale_intent_reconciliation (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_mid_wait_state_changes_head_move_rate_limit_and_external_merge (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_multi_value_journal_files_one_shot_generator_and_boards (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_partial_failure_missing_thread_id_park_label_failure_and_cli_nonzero (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_transitive_pr_index_matches_full_gate_reducer (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_zero_witness_finding_blocks_both_merge_and_close (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_live_journal_dry_run_under_10_seconds_and_zero_unknowns (tests.test_v2_tick_proof.V2TickRealJournalReplayTests) ... ok
test_replay_complete_real_journal_prefixes_compared_with_old_harness (tests.test_v2_tick_proof.V2TickRealJournalReplayTests) ... ok

----------------------------------------------------------------------
Ran 14 tests in 6.895s

OK
```

## 3. Live journal `--dry-run` benchmark (post self-review fixes)

- Full live journal dir (`~/.local/state/coordinator/journal`, 81,392+ events across 4 files):
  ```
  tick [DRY-RUN] elapsed=5.621s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
  actions=7579 failed=0 appended=0 unknown=39 unreadable=0
  by_kind: board_sync=2, claim_release=42, gh_close=42, gh_comment=4, gh_label=358, gh_merge=20, journal_event=1497, t3_launch=440, t3_settle=5174
  ```
- Current-month live journal (`~/.local/state/coordinator/journal/events-2026-12.jsonl`, 41,876+ events):
  ```
  tick [DRY-RUN] elapsed=2.890s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
  actions=1244 failed=0 appended=0 unknown=0 unreadable=0
  by_kind: board_sync=2, claim_release=42, gh_close=39, gh_comment=4, gh_label=70, gh_merge=21, journal_event=263, t3_launch=100, t3_settle=703
  ```
- Complete unfiltered prefix replay on real 2026-12-05..06 journal days: 6/6 PASS->merge agreement and 5/5 FAIL->fix agreement with the old harness, plus 15/15 open PRs matching full-stream `gate`/`fix`/`land` decisions verbatim.
