# MO-1912 Proof Runs (Self-Review Hardening: Report Lock, Attempt Preservation, Unverified Isolation, Rollover, Strict Receipts)

## 1. Red baseline on `origin/main` (`c9c48e891b7b97a6288f250a07862a686116a682`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_attempt_report_preservation_unverified_isolation_rollover_and_literal_bool_receipts (tests.test_auto_release_pipeline.AutoReleaseReportHardeningSelfReviewTests) ... FAIL
test_lock_release_before_reporting_separate_report_lock_and_incremental_dm_receipt (tests.test_auto_release_pipeline.AutoReleaseReportHardeningSelfReviewTests) ... FAIL
... (35 existing tests ok)
AssertionError: 0 != 1
AssertionError: Lists differ: [False] != [True]
Ran 37 tests in 0.145s
FAILED (failures=2)
```

## 2. Green on branch (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_attempt_report_preservation_unverified_isolation_rollover_and_literal_bool_receipts (tests.test_auto_release_pipeline.AutoReleaseReportHardeningSelfReviewTests) ... ok
test_lock_release_before_reporting_separate_report_lock_and_incremental_dm_receipt (tests.test_auto_release_pipeline.AutoReleaseReportHardeningSelfReviewTests) ... ok
... (all 35 existing tests untouched and ok)
Ran 37 tests in 0.158s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=229.2m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 229.2m |
```
