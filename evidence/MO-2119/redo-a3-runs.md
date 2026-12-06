# MO-2119 Attempt 3 (Redo) Empirical Proof Runs

Fixes the two open gate findings from PR #2147 (`7f0b659cfe556df013d2c3b4640ab94f1e665677`, comment `#issuecomment-7462836887`):
- **F1**: `_rollback_v2_handoff` no longer unloads a previously running `dev.coordinator.v2.tick` when a failed install changed no jobs; on a failed reinstall after `converge_jobs` ran, it restores backups and re-bootstraps or reloads `dev.coordinator.v2.tick` from the restored plist.
- **F2**: `retire_v2_legacy_jobs` preserves every completed `bootout` in `retired_records` even when `plist.unlink()` fails, catches `OSError` on `is_file()`/`read_bytes()` before unloading later jobs, and mutates a caller-provided `records` list in place so earlier retirement records survive any mid-loop exception; `_rollback_v2_handoff` skips rewriting an already-intact plist on disk so a read-only directory does not block re-bootstrapping the unloaded job.

## Red on `origin/main` (`7f0b659cfe556df013d2c3b4640ab94f1e665677`)

Reproducing the exact F1 and F2 failing tests from gate review `#issuecomment-7462836887`:

```
test_f1_rollback_before_job_changes (__main__.GateF1F2Baseline) ... FAIL
test_f2_unlink_failure_keeps_bootout_record (__main__.GateF1F2Baseline) ... FAIL

======================================================================
FAIL: test_f1_rollback_before_job_changes (__main__.GateF1F2Baseline)
----------------------------------------------------------------------
AssertionError: Expected 'run_status' to not have been called. Called 1 times.
Calls: [call(['launchctl', 'bootout', 'gui/501/dev.coordinator.v2.tick'])].

======================================================================
FAIL: test_f2_unlink_failure_keeps_bootout_record (__main__.GateF1F2Baseline)
----------------------------------------------------------------------
AssertionError: ('legacy', <Mock spec='Path' id='4433811104'>, b'original', True) not found in []

----------------------------------------------------------------------
Ran 2 tests in 0.003s

FAILED (failures=2)
```

## Green on head

1. Exact F1 & F2 gate repros:
```
test_f1_rollback_before_job_changes (__main__.GateF1F2Verify) ... ok
test_f2_unlink_failure_keeps_bootout_record (__main__.GateF1F2Verify) ... ok
Ran 2 tests in 0.003s — OK
```

2. Full cutover proof suite against live `~/.local/state/coordinator/journal/events-2026-12.jsonl`:
```
python3 -m unittest tests.test_v2_cutover_proof -v
```
Result: `Ran 19 tests in 13.989s` -> `OK` (includes 4 new append-only regression tests covering F1 and F2 with 0 deleted lines in `tests/test_v2_cutover_proof.py`).

3. Full cutover proof suite against repo fallback fixture:
```
V2_CUTOVER_JOURNAL=evidence/MO-2117/journal-2026-12-05-06.jsonl.gz python3 -m unittest tests.test_v2_cutover_proof -v
```
Result: `Ran 19 tests in 13.523s` -> `OK`.
