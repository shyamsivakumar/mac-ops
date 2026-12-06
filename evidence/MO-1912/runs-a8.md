# MO-1912 Proof Runs (Decouple Reconcile Terminal Outcome from Report Delivery)

## 1. Red baseline on `origin/main` (`69c6fb93fe333b7383cc7d827f02ed7fc7779710`)

Command: `python3 -m unittest tests.test_auto_release_pipeline -v`

```text
test_f1_verified_head_is_terminal_despite_report_outage_and_next_release_unblocked (tests.test_auto_release_pipeline.AutoReleaseReportOutageDecouplingTests) ... FAIL
test_report_retry_edge_paths_multi_head_rollback_stage_dry_run_lock_and_journal_fail (tests.test_auto_release_pipeline.AutoReleaseReportOutageDecouplingTests) ... FAIL
... (33 existing tests ok)
AssertionError: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' unexpectedly found in {'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa': '0000000000000000000000000000000000000000'}
Ran 35 tests in 0.124s
FAILED (failures=2)
```

## 2. Green on branch (sandboxed, network denied)

Command: `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' /bin/sh -c 'python3 -m unittest tests.test_auto_release_pipeline -v'`

```text
test_f1_verified_head_is_terminal_despite_report_outage_and_next_release_unblocked (tests.test_auto_release_pipeline.AutoReleaseReportOutageDecouplingTests) ... ok
test_report_retry_edge_paths_multi_head_rollback_stage_dry_run_lock_and_journal_fail (tests.test_auto_release_pipeline.AutoReleaseReportOutageDecouplingTests) ... ok
... (all 33 existing tests untouched and ok)
Ran 35 tests in 0.131s

OK
```

## 3. Dry run on recorded merge pair (`evidence/MO-1912/merges-sample.json`)

Command: `python3 coordinator/bin/auto_release.py --merges evidence/MO-1912/merges-sample.json --dry-run --previous-sha 3a6cb7ca8c34b97e334efd57cb265709fd53c83f`

```text
alpha-agent auto-release PASSED head=45a07cd1 prs=#761,#763 failed=none rollback=none miss_to_fix=217.7m
| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |
| --- | --- | --- | --- | --- | --- |
| `45a07cd1` | #761, #763 | passed | - | none | 217.7m |
```
