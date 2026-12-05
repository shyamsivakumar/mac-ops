# Fast core proof runs for MO-1640 (#1913)

## Red baseline on `origin/main` (`a7425833089d7e45f9d8181392f665b5d2470b08`)

Command:
```
/usr/bin/python3 scripts/mac_ops_fast_check.py --core
```

Output (exit 2):
```
usage: mac_ops_fast_check.py [-h] [--plan] [--quick] [--lane-selection]
                             [--proof PROOF] [--write-ruff-baseline]
mac_ops_fast_check.py: error: unrecognized arguments: --core
```

Command (`--help` contract from gate finding F1):
```
/usr/bin/python3 scripts/mac_ops_fast_check.py --help
```

Output (exit 0, `--core` absent):
```
usage: mac_ops_fast_check.py [-h] [--plan] [--quick] [--lane-selection]
                             [--proof PROOF] [--write-ruff-baseline]
```

## Green run on branch `mo1913-fast-core`

Command:
```
/usr/bin/python3 scripts/mac_ops_fast_check.py --core
```

Output (with `scripts/mac_ops_fast_check.py` only changed, `tests=[]`):
```
fast-check: base=a7425833089d7e45f9d8181392f665b5d2470b08
fast-check: changed=['scripts/mac_ops_fast_check.py']
fast-check: Python syntax=['scripts/mac_ops_fast_check.py']; shell syntax=[]; tests=[]
fast-check core: passed     0.3s ruff F,B 66 findings, all in the baseline
fast-check core: passed     1.6s mypy 1 modules, no issues
fast-check core: passed     0.0s finding rules 
fast-check core: passed     0.1s lane selection 
fast-check core: passed     0.2s heavy help 
fast-check core: passed     0.0s python syntax: scripts/mac_ops_fast_check.py 
fast-check core: passed in 1.7s; not a full proof run
```

Output (with `tests/test_worktree_pool.py` affected, running sharded `tests.test_worktree_pool`):
```
fast-check: base=a7425833089d7e45f9d8181392f665b5d2470b08
fast-check: changed=['evidence/MO-1913/fast-core-runs.md', 'evidence/MO-1913/fast_core_proof.py', 'scripts/mac_ops_fast_check.py', 'tests/test_worktree_pool.py']
fast-check: Python syntax=['evidence/MO-1913/fast_core_proof.py', 'scripts/mac_ops_fast_check.py', 'tests/test_worktree_pool.py']; shell syntax=[]; tests=['tests/test_worktree_pool.py']
fast-check core: passed     0.2s ruff F,B 66 findings, all in the baseline
fast-check core: passed     0.9s mypy 1 modules, no issues
fast-check core: passed     0.1s finding rules 
fast-check core: passed     0.1s lane selection 
fast-check core: passed     0.2s heavy help 
fast-check core: passed     0.0s python syntax: evidence/MO-1913/fast_core_proof.py 
fast-check core: passed     0.0s python syntax: scripts/mac_ops_fast_check.py 
fast-check core: passed     0.0s python syntax: tests/test_worktree_pool.py 
fast-check core: passed    12.0s tests shard 1/1 18 tests passed
fast-check core: passed in 12.1s; not a full proof run
```

## Empirical timing summary (core vs full check)

Measured on `Shyams-M4.local` (`/usr/bin/python3` 3.9.6):
- `python3 scripts/mac_ops_fast_check.py --core` (no affected tests): **1.7 s** (under 120 s target; skips `test isolation`, `installed selftest`, and `TLC heavy queue model`)
- `python3 scripts/mac_ops_fast_check.py --core` (with affected `tests/test_worktree_pool.py`, 18 tests): **12.1 s** (under 120 s target)
- Full pre-merge `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1913/check-proof.md`: recorded in `evidence/MO-1913/check-proof.md` (~57 s)
- Warm worktree pool `worktree_pool.take(repo)`: **0.110 s** (`mac-ops`) / **0.116 s** (Python venv repo), recorded in `evidence/MO-1913/runs.md` (under 5 s target)
