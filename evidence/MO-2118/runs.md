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

## 2. Green on branch (`mo2118-v2-tick`)

Command:
```
python3 -m unittest -v tests.test_v2_tick_proof
```

Output (exit 0):
```
test_dry_run_writes_nothing (tests.test_v2_tick_proof.V2TickActionKindsAndIdempotencyTests) ... ok
test_every_action_kind_performed_and_journaled_once (tests.test_v2_tick_proof.V2TickActionKindsAndIdempotencyTests) ... ok
test_exact_axiomatic_tier_order (tests.test_v2_tick_proof.V2TickArchitectureTests) ... ok
test_no_other_v2_module_has_external_io_imports (tests.test_v2_tick_proof.V2TickArchitectureTests) ... ok
test_stdlib_only_and_no_old_harness_imports (tests.test_v2_tick_proof.V2TickArchitectureTests) ... ok
test_bad_input_unknown_shapes_unreadable_and_untrusted_targets (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_mid_wait_state_changes_head_move_rate_limit_and_external_merge (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_multi_value_journal_files_repos_prs_tickets_and_boards (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_partial_failure_isolates_errors_and_skips_dependent_label (tests.test_v2_tick_proof.V2TickFailurePathsTests) ... ok
test_live_journal_dry_run_under_10_seconds_and_zero_unknowns (tests.test_v2_tick_proof.V2TickRealJournalReplayTests) ... ok
test_replay_real_journal_days_compared_with_old_harness (tests.test_v2_tick_proof.V2TickRealJournalReplayTests) ... ok

----------------------------------------------------------------------
Ran 11 tests in 3.608s

OK
```

## 3. Live journal `--dry-run` benchmark

- Full live journal dir (`~/.local/state/coordinator/journal`, 81,392 events across 4 files):
  ```
  tick [DRY-RUN] elapsed=5.713s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
  actions=7578 appended=0 unknown=39 unreadable=0
  by_kind: board_sync=2, claim_release=41, gh_close=42, gh_comment=4, gh_label=358, gh_merge=20, journal_event=1497, t3_launch=440, t3_settle=5174
  ```
- Current-month live journal (`~/.local/state/coordinator/journal/events-2026-12.jsonl`, 41,876 events):
  ```
  tick [DRY-RUN] elapsed=2.898s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
  actions=1243 appended=0 unknown=0 unreadable=0
  by_kind: board_sync=2, claim_release=41, gh_close=39, gh_comment=4, gh_label=70, gh_merge=21, journal_event=263, t3_launch=100, t3_settle=703
  ```
- Real journal replay (2026-12-05..06): 10/10 PASS->merge agreement and 6/6 FAIL->fix agreement with the old harness.
