# MO-1912 Proof Runs

## 1. Red baseline on `origin/main` (`2a69bd5ee8067243a66958a306baed3b5a951844`)

Command: `python3 -m unittest tests.test_auto_release_pipeline`

```text
E
======================================================================
ERROR: test_auto_release_pipeline (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_auto_release_pipeline
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_auto_release_pipeline'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green on branch

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_after_merge_drains_oldest_mature_batch_before_queueing_newer_batch (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_cli_advances_previous_sha_across_batches_and_fails_on_report_error (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_daily_miss_to_fix_metric_groups_by_utc_release_day (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_dry_run_runs_all_stages_in_order_prints_dm_and_313_table_and_writes_nothing (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_failing_canary_rolls_back_and_verifies_restored_sha (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_failing_gate_stops_before_deploy (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_failing_watch_and_partial_rollback_and_report_errors_persisted (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_live_checkout_preflight_fails_closed_when_repo_missing (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_live_preflight_blocks_live_true_and_watch_verifies_sha (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_lock_and_unrecovered_start_block_concurrent_or_crashed_deploys (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_mid_wait_state_changes_and_bad_inputs_and_corrupt_config_fail_closed (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_send_dm_handles_valid_and_malformed_json_responses (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_two_merges_4m_apart_make_one_batch_on_latest_head_and_later_merge_splits (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok

----------------------------------------------------------------------
Ran 13 tests in 0.096s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=75.7m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 75.7m |
```
