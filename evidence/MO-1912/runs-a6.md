# MO-1912 Proof Runs (Gate F1 & F2: Reconcile Deployment Evidence and Completion Verification)

## 1. Red baseline on `origin/main` (`98501c53c546ca6422e72de9dd5161e68b46223c`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_f1_cli_reconcile_requires_deployment_evidence_and_rejects_active_or_unknown ... FAIL (AssertionError: 0 != 1)
test_f2_serving_before_canary_not_completion_and_verify_completes_or_rolls_back ... FAIL (AssertionError: None != 'reconcile_unverified')
... (28 existing tests ok)
Ran 30 tests in 0.087s
FAILED (failures=2)
```

## 2. Green on branch (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_f1_cli_reconcile_requires_deployment_evidence_and_rejects_active_or_unknown (tests.test_auto_release_pipeline.AutoReleaseReconcileSafetyTests) ... ok
test_f2_serving_before_canary_not_completion_and_verify_completes_or_rolls_back (tests.test_auto_release_pipeline.AutoReleaseReconcileSafetyTests) ... ok
... (all 28 existing tests untouched and ok)
Ran 30 tests in 0.124s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=196.8m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 196.8m |
```
