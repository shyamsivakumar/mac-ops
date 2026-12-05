# Proof runs for MO-1640 (#1913)

## Red baseline on `origin/main` (`03a4fb64f29ff3620048193165a3441e306993f4`)

Command:
```
/usr/bin/python3 -m unittest tests.test_worktree_pool
```

Output (exit 1):
```
E
======================================================================
ERROR: test_worktree_pool (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_worktree_pool
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_worktree_pool'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Green run on branch `mo1913-warm-worktree-pool`

Command:
```
/usr/bin/python3 -m unittest -v tests.test_worktree_pool
```

Output (exit 0):
```
test_bad_inputs_rejected_without_burning_warm_slot (<run_path>.WorktreePoolTests) ... ok
test_claimed_checkout_protected_from_refresh_and_symlink_pool_rejected (<run_path>.WorktreePoolTests) ... ok
test_deps_validation_cleanliness_orphan_reconcile_and_branch_retry (<run_path>.WorktreePoolTests) ... ok
test_empty_pool_and_flag_off_fallback_to_fresh (<run_path>.WorktreePoolTests) ... ok
test_main_move_refreshes_pool_and_never_hands_out_stale (<run_path>.WorktreePoolTests) ... ok
test_mid_wait_state_change_during_refresh_dirty_slot_and_concurrent_take (<run_path>.WorktreePoolTests) ... ok
test_multi_repo_isolation_multi_slot_pool_and_custom_dest (<run_path>.WorktreePoolTests) ... ok
test_partial_failure_cleanup_and_corrupt_metadata_isolation (<run_path>.WorktreePoolTests) ... ok
test_real_venv_entrypoint_executes_for_pool_and_custom_dest (<run_path>.WorktreePoolTests) ... ok
test_ref_advance_while_blocked_on_lock_never_hands_out_stale (<run_path>.WorktreePoolTests) ... ok
test_warm_take_at_origin_main_with_deps_under_5s (<run_path>.WorktreePoolTests) ... ok

----------------------------------------------------------------------
Ran 11 tests in 11.129s

OK
```

## Empirical timing benchmark (before vs after)

Measured on this host (`Shyams-M4.local`, `/usr/bin/python3` 3.9.6):

- Real `mac-ops` checkout (no lockfile):
  - Cold fresh worktree (`source=fresh`): **0.201 s**
  - Warm pool `worktree_pool.take(repo)` (`source=pool`): **0.110 s** (**1.8x faster**, well under the 5 s target)
- Repo with real Python venv setup (`python3 -m venv .venv`):
  - Cold fresh worktree (`source=fresh`): **1.767 s**
  - Warm pool `worktree_pool.take(repo)` (`source=pool`): **0.116 s** (**15.2x faster**, well under the 5 s target)
