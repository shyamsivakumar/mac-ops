# MO-1912 Proof Runs (Delayed Rollback Intent, Railway Schema, Watch Floor, Kill Switch, Reporting)

## 1. Red baseline on `origin/main` (`196760db6ae69dfc98052cab5fed86375de511df`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_delayed_rollback_restoration_is_terminal_and_never_redeployed ... FAIL (AssertionError: False is not true)
test_railway_schema_validation_toctou_and_atomic_lock_and_watch_minimum ... FAIL (AssertionError: 0 != 1)
test_verify_kill_switch_verified_manual_rollback_and_per_destination_reporting ... ERROR (TypeError: reconcile() got an unexpected keyword argument 'is_enabled')
... (30 existing tests ok)
Ran 33 tests in 0.116s
FAILED (failures=2, errors=1)
```

## 2. Green on branch (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_delayed_rollback_restoration_is_terminal_and_never_redeployed (tests.test_auto_release_pipeline.AutoReleaseReconcileHardeningTests) ... ok
test_railway_schema_validation_toctou_and_atomic_lock_and_watch_minimum (tests.test_auto_release_pipeline.AutoReleaseReconcileHardeningTests) ... ok
test_verify_kill_switch_verified_manual_rollback_and_per_destination_reporting (tests.test_auto_release_pipeline.AutoReleaseReconcileHardeningTests) ... ok
... (all 30 existing tests untouched and ok)
Ran 33 tests in 0.128s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=207.6m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 207.6m |
```
