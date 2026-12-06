# MO-1912 Proof Runs (Drain Retry, Dry-Run Drain, Single Recovery Owner)

## 1. Red baseline on `origin/main` (`7cba418bc58d4922c66f32764bd38f5bcefdaaeb`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_f1_final_batch_retries_transient_preflight_and_caps_attempts ... FAIL (AssertionError: 1 != 2)
test_f2_cli_drain_dry_run_is_side_effect_free_and_rejects_conflicting_flags ... FAIL (AssertionError: True is not false)
test_f3_journal_is_single_recovery_owner_across_rollover_and_pre_deploy_interruption ... FAIL (AssertionError: 'unrecovered' unexpectedly found in {'unrecovered': {'aaaa...aaaa': ...}})
... (22 existing tests ok)
Ran 25 tests in 0.067s
FAILED (failures=3)
```

## 2. Green on branch (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_f1_final_batch_retries_transient_preflight_and_caps_attempts (tests.test_auto_release_pipeline.AutoReleaseDrainRetryDryAndSingleOwnerTests) ... ok
test_f2_cli_drain_dry_run_is_side_effect_free_and_rejects_conflicting_flags (tests.test_auto_release_pipeline.AutoReleaseDrainRetryDryAndSingleOwnerTests) ... ok
test_f3_journal_is_single_recovery_owner_across_rollover_and_pre_deploy_interruption (tests.test_auto_release_pipeline.AutoReleaseDrainRetryDryAndSingleOwnerTests) ... ok
... (all 22 existing tests untouched and ok)
Ran 25 tests in 0.063s

OK
```

## 3. Verbatim gate reproducers from PR #1929

- `Retry.test_final_batch_retries`: `ok` (`run.call_count == 2`)
- `DryDrain.test_no_live_drain`: `ok` (`drain_due` called with `dry_run=True`)

## 4. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=175.6m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 175.6m |
```

## 5. Registry and dependency checks

- `python3 scripts/part_map_check.py`: `part map: 15 parts, 81 files, 0 unowned, callers match the graph`
- `python3 scripts/design_matrix.py`: `34 violations` (0 new violations)
