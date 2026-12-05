# Fast core hardening proof runs (Refs #1913)

Follow-up hardening addressing every Major and Minor finding from the `gpt-6.2-astra` cross-model self-review of PR #1936 (`eb7169ef87ccda1bab14d88434b7cbf78ae320a0`, merged on `origin/main` at `6344025d5cc90fc794203820ac90e3ec8539baf6`).

## Findings reproduced on `origin/main` (`6344025d5cc90fc794203820ac90e3ec8539baf6`)

1. **Major 1 (rollback recursion)**: `MAC_OPS_FAST_CORE=0` fallback ran the full check without setting `MAC_OPS_FAST_CHECK_CORE=1` in child environments, allowing `test_real_cli_core_finishes_under_120s_skips_heavy_and_fails_without_uvx` to re-launch `--core` with `MAC_OPS_FAST_CORE=0`.
2. **Major 2 (unenforced 2-minute wall-clock ceiling)**: `check_ruff` and `check_mypy` used 300 s subprocess timeouts with no shared deadline from CLI entry; a 121 s delayed Ruff probe exited 0 after 122.8 s.
3. **Major 3 (core missed tests of dynamic loaders)**: single-file changes to `scripts/mac_ops_fast_check.py`, `evidence/MO-1913/fast_core_proof.py`, or `coordinator/bin/worktree_pool.py` produced `tests=[]` because `imports()` ignored repo-relative `.py` string literals used by `runpy.run_path` / `spec_from_file_location`.
4. **Minor 1 (shared shard state)**: concurrent `--core` test shards shared one isolation root, queue dir, and journal dir.
5. **Minor 2 (conflicting CLI modes)**: `--core --lane-selection` exited 0 after running lane selection, and `--core --write-ruff-baseline` wrote the baseline file instead of exiting 2.

## Green runs on branch `mo1913-fast-core-hardening`

### Regression + existing fast-check suites
```
/usr/bin/python3 -m unittest -v tests.test_worktree_pool.FastCoreHardeningTests tests.test_fast_check_quick tests.case_check_proof
# Ran 38 tests in 6.906s — OK (exit 0)
```
Covers:
- Delayed `uvx` wrapper spawning `sleep 30`: terminated at the 1.0 s test budget, exit fail, `ruff F,B` timed out, zero leaked shell or sleep child PIDs; pre-expired 125 s deadline fails before launching any worker.
- Single-file planner selection for `scripts/mac_ops_fast_check.py`, `evidence/MO-1913/fast_core_proof.py`, `evidence/MO-1913/fast_core_hardening_proof.py`, and `coordinator/bin/worktree_pool.py` each include `tests/test_worktree_pool.py`.
- `MAC_OPS_FAST_CORE=0` fallback sets `MAC_OPS_FAST_CHECK_CORE=1` in both `entry_env` and `env`, propagates both pass and fail exit codes, and preserves all `evidence/**/check-proof.md` bytes.
- Two concurrent shards receive distinct `COORDINATOR_TEST_ISOLATION_DIR`, `COORDQ_DIR`, `COORD_JOURNAL_DIR`, and `COORDINATOR_GH_REFUSALS` roots, and clean them up afterward.
- `--core --lane-selection`, `--core --write-ruff-baseline`, `--core --quick`, and `--core --proof evidence/tmp.md` all exit 2 with no writes.

### Live `--core` run on `mac-ops` (8 affected suites, 93 tests in 4 isolated shards)
```
/usr/bin/python3 scripts/mac_ops_fast_check.py --core
fast-check: base=6344025d5cc90fc794203820ac90e3ec8539baf6
fast-check: changed=['evidence/MO-1913/fast_core_hardening_proof.py', 'scripts/mac_ops_fast_check.py', 'tests/test_worktree_pool.py']
fast-check: Python syntax=['evidence/MO-1913/fast_core_hardening_proof.py', 'scripts/mac_ops_fast_check.py', 'tests/test_worktree_pool.py']; shell syntax=[]; tests=['tests/test_close_check.py', 'tests/test_coordq_capacity.py', 'tests/test_fast_check_quick.py', 'tests/test_lane_watch_runner.py', 'tests/test_merge_watch.py', 'tests/test_runner_ticket.py', 'tests/test_ticket_text_blockers.py', 'tests/test_worktree_pool.py']
fast-check core: passed     0.6s ruff F,B 66 findings, all in the baseline
fast-check core: passed     1.3s mypy 1 modules, no issues
fast-check core: passed     0.4s finding rules 
fast-check core: passed     0.2s lane selection 
fast-check core: passed     0.5s heavy help 
fast-check core: passed     0.0s python syntax: evidence/MO-1913/fast_core_hardening_proof.py 
fast-check core: passed     0.0s python syntax: scripts/mac_ops_fast_check.py 
fast-check core: passed     0.0s python syntax: tests/test_worktree_pool.py 
fast-check core: passed    28.8s tests shard 1/4 24 tests passed
fast-check core: passed    18.5s tests shard 2/4 18 tests passed
fast-check core: passed    19.5s tests shard 3/4 21 tests passed
fast-check core: passed    31.1s tests shard 4/4 30 tests passed
fast-check core: passed in 33.2s; not a full proof run
```

Wall time comparison (measured on `Shyams-M4.local`, `/usr/bin/python3` 3.9.6):
- `--core` with 8 affected suites (93 tests across 4 isolated parallel shards): **33.2 s** (enforced `<= 120 s` wall-clock budget)
- Full pre-merge check (`scripts/mac_ops_fast_check.py --proof evidence/MO-1913/check-proof.md`): **76 s** on PR #1936 (`eb7169ef8`), refreshed on this PR's head in `evidence/MO-1913/check-proof.md`.
