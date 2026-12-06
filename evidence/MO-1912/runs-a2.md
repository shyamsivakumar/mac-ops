# MO-1912 Attempt 2 Proof Runs (F1, F2, and `lane_merge::after_merge` wiring)

## 1. Red baseline on `origin/main` (`cf24ffeaecacea63304f1deedfdd1a5b0459390b`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_after_merge_skips_non_main_landed_base_and_ignores_blocked_or_skipped (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... FAIL
test_f1_two_retries_remain_blocked_and_report_once (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... FAIL
test_f2_stale_previous_sha_uses_observed_serving_sha_and_blocks_invalid_serving (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... FAIL
test_lane_merge_after_merge_wires_alpha_agent_and_skips_other_repos (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... FAIL
test_live_mode_uses_health_url_env_and_fails_closed_when_unset (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... FAIL
... (13 existing AutoReleasePipelineTests ok)
Ran 18 tests in 0.071s
FAILED (failures=5)
```

Key red assertions on `origin/main`:
- F1 (`test_f1_two_retries_remain_blocked_and_report_once`): `AssertionError: None != 'blocked_unrecovered'` (second retry passed unrecovered check after first retry wrote `event='auto_release'`).
- F2 (`test_f2_stale_previous_sha_uses_observed_serving_sha_and_blocks_invalid_serving`): `AssertionError: ('rollback_failed', 'canary', False, 'bbbb...bbbb') != ('rolled_back', 'canary', True, 'cccc...cccc')` (stale `previous_sha` overrode observed `sourceSha`).
- `lane_merge::after_merge`: `AssertionError: Lists differ: [] != [('shyamsivakumar/alpha-agent', 761, ...)]`.

## 2. Green on branch (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_after_merge_skips_non_main_landed_base_and_ignores_blocked_or_skipped (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... ok
test_f1_two_retries_remain_blocked_and_report_once (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... ok
test_f2_stale_previous_sha_uses_observed_serving_sha_and_blocks_invalid_serving (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... ok
test_lane_merge_after_merge_wires_alpha_agent_and_skips_other_repos (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... ok
test_live_mode_uses_health_url_env_and_fails_closed_when_unset (tests.test_auto_release_pipeline.AutoReleaseHardeningAndWiringTests) ... ok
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
Ran 18 tests in 0.045s

OK
```

## 3. Verbatim gate F1 & F2 reproducer tests

- `Recovery.test_two_retries_remain_blocked` ... `ok`
- `Rollback.test_stale_previous_sha` ... `ok`
- `Ran 2 tests in 0.002s` / `OK`

## 4. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=150.3m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 150.3m |
```

## 5. Registry and dependency checks

- `python3 scripts/part_map_check.py`: `part map: 15 parts, 81 files, 0 unowned, callers match the graph`
- `python3 scripts/design_matrix.py`: `import 3 -> 2 coordinator/overnight/lane_merge.py -> coordinator/bin/auto_release.py` (0 new violations)
