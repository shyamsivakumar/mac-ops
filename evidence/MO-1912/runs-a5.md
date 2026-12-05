# MO-1912 Proof Runs (Self-Review Hardening: Dry-Run Config, Durable Journal Fsync, Explicit Reconcile)

## 1. Red baseline on `origin/main` (`98f6b3acaf35399d390e22a4f35b453323e42bb7`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_self_review_dry_run_config_error_and_empty_merges_flag ... FAIL (AssertionError: 0 != 1)
test_self_review_durable_start_short_write_and_fsync_failure_block_deploy ... FAIL (AssertionError: ('passed', None) != ('failed', 'start_journal_failed'))
test_self_review_reconcile_pre_deploy_kill_terminal_append_failure_and_clock_step ... ERROR (AttributeError: module 'auto_release' has no attribute '_emit_durable')
... (25 existing tests ok)
Ran 28 tests in 0.065s
FAILED (failures=2, errors=1)
```

## 2. Green on branch (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_self_review_dry_run_config_error_and_empty_merges_flag (tests.test_auto_release_pipeline.AutoReleaseDrainRetryDryAndSingleOwnerTests) ... ok
test_self_review_durable_start_short_write_and_fsync_failure_block_deploy (tests.test_auto_release_pipeline.AutoReleaseDrainRetryDryAndSingleOwnerTests) ... ok
test_self_review_reconcile_pre_deploy_kill_terminal_append_failure_and_clock_step (tests.test_auto_release_pipeline.AutoReleaseDrainRetryDryAndSingleOwnerTests) ... ok
... (all 25 existing tests untouched and ok)
Ran 28 tests in 0.072s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=175.6m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 175.6m |
```
