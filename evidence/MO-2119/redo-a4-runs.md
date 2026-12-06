# MO-2119 Redo (a4) Empirical Proof Runs

Addresses the open Major finding F1 from PR #2149's gate review (`e51b75e3d89283a7349fb7662022ae2ddf5ba3f8`) and both Major findings from the `gpt-6.2-astra` self-review of PR #2150:

1. **Gate F1 (`install_coordinator.py` `_rollback_v2_handoff`)**: Settles `backups` and `reload_attempted`/`reloaded` v2 restoration before legacy re-bootstrap and verifies `dev.coordinator.v2.tick` is absent before re-bootstrapping any retired legacy job. External v2 tick survives, retired legacy dispatchers stay unloaded, and incomplete restoration is reported.
2. **Self-review MAJOR 1 (`install_coordinator.py` `_rollback_v2_handoff`)**: Tracks every legacy job bootstrapped during rollback, rechecks `dev.coordinator.v2.tick` immediately after each bootstrap (and before the next), and unloads any already-restored legacy jobs if v2 appears mid-rollback, reporting the rollback conflict.
3. **Self-review MAJOR 2 (`install_coordinator.py` `_job_loaded_state`, `_rollback_v2_handoff`)**: Distinguishes loaded (`exit 0`), confirmed absent (`exit 113`), and indeterminate (`None` / any other exit code such as I/O error `5`). Legacy re-bootstrap requires confirmed absence (`False`); an indeterminate query keeps legacy jobs unloaded and reports incomplete rollback.

## Red on `origin/main` (`e51b75e3d89283a7349fb7662022ae2ddf5ba3f8`)

Exact gate F1 failing test executed on unmodified `origin/main`:

```
test_external_tick_excludes_legacy_dispatcher (__main__.ExternalTickRollback) ... FAIL

======================================================================
FAIL: test_external_tick_excludes_legacy_dispatcher (__main__.ExternalTickRollback)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "<string>", line 15, in test_external_tick_excludes_legacy_dispatcher
AssertionError: Items in the first set but not the second:
'dev.coordinator.dispatch'

----------------------------------------------------------------------
Ran 1 test in 0.002s

FAILED (failures=1)
```

## Green on head

- Exact gate F1 test (`ExternalTickRollback.test_external_tick_excludes_legacy_dispatcher`): `Ran 1 test in 0.002s` -> `OK`.
- `python3 -m unittest tests.test_v2_cutover_proof tests.test_install_coordinator`: `Ran 107 tests in 22.366s` -> `OK` (`+123/-0` lines in `tests/test_v2_cutover_proof.py`, 0 deleted lines, covering F1 direct/e2e/reload/mid-rollback conflict/indeterminate status query).
- Full `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-2119/check-proof.md` recorded on the clean code commit.
