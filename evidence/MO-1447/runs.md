# MO-1447 Proof Runs (Red then Green)

Proof command:
```
python3 -m unittest tests.test_coordinator_picks_model_proof
```

## Red on origin/main (`5e64d071`)

Command: `python3 -m unittest tests.test_coordinator_picks_model_proof`
Exit code: `1`
Expected red signature `(explicit|expir|test_coordinator_picks_model_proof)`: matched

```
E
======================================================================
ERROR: test_coordinator_picks_model_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_coordinator_picks_model_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_coordinator_picks_model_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Green on branch `mo1447-coordinator-picks-model`

Command: `python3 -m unittest tests.test_coordinator_picks_model_proof -v`
Exit code: `0`

```
test_block_failed_provider_sets_expiry_and_reason (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_blocked_explicit_model_refused_with_reason_and_unblocked_on_expiry (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_corrupt_block_store_fails_closed_and_leaves_file_alone (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_explicit_model_kept_for_all_task_types_and_guards_held (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_manual_block_defaults_to_6h_and_partial_expiry_keeps_active (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_modelless_fix_and_check_reuse_pr_builder_model_and_fallback_when_blocked (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok

----------------------------------------------------------------------
test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok

----------------------------------------------------------------------
Ran 7 tests in 0.284s

OK
```
