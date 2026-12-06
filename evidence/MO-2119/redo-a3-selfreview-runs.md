# MO-2119 Self-Review Hardening Empirical Proof Runs

Addresses all 5 MAJOR findings and 1 MINOR finding from the `gpt-6.2-astra` self-review of PR #2148 (merged at `13d753cddbe21b64531e8d17d7862a5cb04e26ae`):
1. **MAJOR (`install_coordinator.py` `retire_v2_legacy_jobs` / `_rollback_v2_handoff`)**: Record accepted legacy `bootout` before waiting on `job_released`; reconcile pending release during rollback and surface an unresolved timeout as `rollback incomplete`.
2. **MAJOR (`install_coordinator.py` `retire_v2_legacy_jobs` / `install_v2` / `_rollback_v2_handoff`)**: Refuse to bootout or replace a loaded legacy or v2 job whose plist is missing; surface missing plists as rollback errors instead of silently skipping restore.
3. **MAJOR (`install_coordinator.py` `converge_jobs` / `install_v2` / `_rollback_v2_handoff`)**: Track actual `launchctl` mutations inside `converge_jobs` (`enabled`, `loaded`, `reload_attempted`, `reloaded`) so rollback undoes only mutations this run performed and never unloads an externally loaded `dev.coordinator.v2.tick`.
4. **MAJOR (`install_coordinator.py` `_rollback_v2_handoff`)**: Wait for confirmed `job_released` on fresh-cutover v2 `bootout` before re-bootstrapping legacy jobs; on release timeout, skip legacy bootstrap (avoiding dual coordinators) and report `rollback incomplete`.
5. **MAJOR (`install_coordinator.py` `converge_jobs` / `_rollback_v2_handoff`)**: Restore the prior launchd `disabled` override when `--revive-disabled` enabled `dev.coordinator.v2.tick` before a later handoff/receipt failure.
6. **MINOR (`tests/test_v2_cutover_proof.py`)**: Capture bootstrapped plist payloads in the receipt-failure reinstall test and assert launchd's active `StartInterval` returned to `60`.

## Red on `origin/main` (`13d753cddbe21b64531e8d17d7862a5cb04e26ae`)

Executed in a clean detached worktree at `13d753cddbe21b64531e8d17d7862a5cb04e26ae`:

```
test_1_bootout_release_timeout_records_rollback (__main__.AstraRedBaseline) ... FAIL
test_2_missing_plist_rollback_reports_error (__main__.AstraRedBaseline) ... FAIL
test_3_revive_disabled_restored_on_receipt_failure (__main__.AstraRedBaseline) ... FAIL

AssertionError: False is not true : empty rollback records after accepted bootout timeout: []
AssertionError: False is not true : silent rollback skip: []
AssertionError: 'dev.coordinator.v2.tick' not found in set()

Ran 3 tests in 0.329s
FAILED (failures=3)
```

## Green on head

- `python3 -m unittest tests.test_v2_cutover_proof -v` (live `~/.local/state/coordinator/journal/events-2026-12.jsonl`): `Ran 20 tests in 15.273s` -> `OK` (`+162/-0` lines in `tests/test_v2_cutover_proof.py`, 0 deleted lines).
- `python3 -m unittest tests.test_install_coordinator -v`: `Ran 86 tests in 5.904s` -> `OK`.
