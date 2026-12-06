# MO-2119 Self-Review Hardening Empirical Proof Runs (PR #2150 Follow-Up)

Addresses both MAJOR findings from the `gpt-6.2-astra` self-review of PR #2150 (merged at `6458f1447`):

1. **MAJOR 1 (`install_coordinator.py` `_rollback_v2_handoff`)**: Tracks every legacy job bootstrapped during rollback, rechecks `dev.coordinator.v2.tick` immediately after each bootstrap (and before the next), and unloads already-restored legacy jobs if v2 appears mid-rollback, reporting the rollback conflict.
2. **MAJOR 2 (`install_coordinator.py` `_job_loaded_state`, `_rollback_v2_handoff`)**: Distinguishes loaded (`exit 0`), confirmed absent (`exit 113`), and indeterminate (`None` / any other exit code such as I/O error `5`). Legacy re-bootstrap requires confirmed absence (`False`); an indeterminate status query keeps legacy dispatchers unloaded and reports incomplete rollback.

## Red on `origin/main` (`6458f1447`)

Executed on unmodified `origin/main` (`6458f1447`):

```
test_1_mid_rollback_external_v2_unloads_restored_legacy (__main__.AstraSelfReviewRedBaseline) ... FAIL
test_2_indeterminate_v2_list_blocks_legacy_bootstrap (__main__.AstraSelfReviewRedBaseline) ... FAIL

AssertionError: Items in the first set but not the second:
'dev.coordinator.dispatch'

AssertionError: Items in the first set but not the second:
'dev.coordinator.lanes'
'dev.coordinator.dispatch'

Ran 2 tests in 0.010s
FAILED (failures=2)
```

## Green on head

- `python3 -m unittest tests.test_v2_cutover_proof.V2CutoverRollbackRegressionTests.test_f1_external_v2_tick_excludes_legacy_dispatcher_on_rollback -v`: passes all 5 cases including mid-rollback external v2 conflict unwinding and indeterminate `launchctl list` I/O error handling (`+46/-0` lines in `tests/test_v2_cutover_proof.py`, 0 deleted lines).
- Full `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-2119/check-proof.md` recorded on the clean code commit.
