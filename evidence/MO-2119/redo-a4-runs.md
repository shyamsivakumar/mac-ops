# MO-2119 Redo (a4) Empirical Proof Runs

Addresses the open Major finding F1 from PR #2149's gate review (`e51b75e3d89283a7349fb7662022ae2ddf5ba3f8`):
- **F1 (`install_coordinator.py` `_rollback_v2_handoff`)**: When `dev.coordinator.v2.tick` is already loaded externally (so `"loaded"` is not in `v2_mutations`) or restored during a failed reload rollback, `_rollback_v2_handoff` now settles `backups` and `reload_attempted`/`reloaded` v2 restoration before legacy re-bootstrap and checks live `job_loaded(V2_TICK_JOB)` before re-bootstrapping any retired legacy job. External v2 tick survives, retired legacy dispatchers stay unloaded, and incomplete legacy restoration is reported in rollback errors.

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
- `python3 -m unittest tests.test_v2_cutover_proof -v`: `Ran 21 tests in 16.096s` -> `OK` (`+77/-0` lines in `tests/test_v2_cutover_proof.py`, 0 deleted lines).
- `python3 -m unittest tests.test_v2_cutover_proof tests.test_install_coordinator`: `Ran 106 tests in 22.620s` -> `OK` (before adding test #21) and covered in full `mac_ops_fast_check.py` receipt.
