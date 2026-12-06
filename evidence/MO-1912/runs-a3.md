# MO-1912 Proof Runs (Scheduled Drain & Post-Self-Review Hardening)

## 1. Red baseline on `origin/main` (`a5b89f29a3a89e894aa31bd01c2ad4d53fac45cd`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_lane_refuses_unverified_or_non_main_merge_and_isolates_subprocess_errors ... ERROR (AttributeError: module 'auto_release' has no attribute '_load_state')
test_lane_two_merges_4m_apart_drain_once_on_second_merge_commit_with_no_third_callback ... FAIL (AssertionError: 0 != 1)
test_pre_deploy_health_reread_and_transient_preflight_bounded_retries ... FAIL (AssertionError: ('rollback_failed', '0000...0000', False) != ('rolled_back', 'cccc...cccc', True))
test_start_confirm_durable_rollover_standalone_rollback_failed_and_per_dest_dedup ... FAIL (AssertionError: ('passed', None) != ('failed', 'start_journal_failed'))
... (18 existing tests ok)
Ran 22 tests in 0.044s
FAILED (failures=3, errors=1)
```

## 2. Green on head (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_lane_refuses_unverified_or_non_main_merge_and_isolates_subprocess_errors (tests.test_auto_release_pipeline.AutoReleaseDrainAndHardeningTests) ... ok
test_lane_two_merges_4m_apart_drain_once_on_second_merge_commit_with_no_third_callback (tests.test_auto_release_pipeline.AutoReleaseDrainAndHardeningTests) ... ok
test_pre_deploy_health_reread_and_transient_preflight_bounded_retries (tests.test_auto_release_pipeline.AutoReleaseDrainAndHardeningTests) ... ok
test_start_confirm_durable_rollover_standalone_rollback_failed_and_per_dest_dedup (tests.test_auto_release_pipeline.AutoReleaseDrainAndHardeningTests) ... ok
... (all 18 existing tests untouched and ok)
Ran 22 tests in 0.054s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=150.3m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 150.3m |
```

## 4. Registry and dependency checks

- `python3 scripts/part_map_check.py`: `part map: 15 parts, 81 files, 0 unowned, callers match the graph`
- `python3 scripts/design_matrix.py`: `import 3 -> 2 coordinator/overnight/lane_merge.py -> coordinator/bin/auto_release.py` (0 new violations)
