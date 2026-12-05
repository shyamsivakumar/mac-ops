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
test_after_merge_coalesces_journal_merges_and_flushes_once (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_bad_inputs_and_forbidden_railway_variable_commands_rejected (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_daily_miss_to_fix_metric (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_dry_run_runs_all_stages_in_order_prints_dm_and_313_table_and_writes_nothing (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_failing_canary_rolls_back_without_variable_changes (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_failing_gate_stops_before_deploy (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_failing_watch_and_partial_rollback_and_report_failures (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_mid_wait_state_changes_abort_before_deploy (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_off_switch_flag_disables_release (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_send_dm_posts_to_owner_id_without_mentions_and_never_leaks_token (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok
test_two_merges_4m_apart_make_one_batch_on_latest_head_and_later_merge_splits (evidence.MO-1912.auto_release_proof.AutoReleasePipelineTests) ... ok

----------------------------------------------------------------------
Ran 11 tests in 0.008s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=12.0m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 12.0m |
```
