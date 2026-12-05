# MO-1913 empirical runs

## Red run on `origin/main` (`2a69bd5ee8067243a66958a306baed3b5a951844`)

Command: `python3 -m unittest tests.test_worktree_pool`

```
E
======================================================================
ERROR: test_worktree_pool (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_worktree_pool
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_worktree_pool'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Green run on branch `mo1913-worktree-pool-fast-core`

Command: `python3 -m unittest tests.test_worktree_pool -v`

```
test_fast_core_and_cli (tests.test_worktree_pool.WorktreePoolTests) ... ok
test_pool_lifecycle_refresh_stale_fallback_and_errors (tests.test_worktree_pool.WorktreePoolTests) ... ok

----------------------------------------------------------------------
Ran 2 tests in 2.649s

OK
```

## Time to ready worktree (before vs after)

Measured on `mac-ops` checkout (`origin/main` `2a69bd5ee806`):

- Before (cold fresh fallback, `source=fresh`, `reason=pool_empty`): `0.2793s`
- After (warm pooled worktree, `source=pool`): `0.1365s` (`2.0x` faster, `< 5s` target; skips dependency install when warm)

## Fast core check wall time

Command: `python3 scripts/mac_ops_fast_check.py --core`

```
fast-check core: passed     0.3s ruff F,B 66 findings, all in the baseline
fast-check core: passed     1.1s mypy 1 modules, no issues
fast-check core: passed     0.2s finding rules
fast-check core: passed     0.2s lane selection
fast-check core: passed     0.3s heavy help
fast-check core: passed     0.0s python syntax: coordinator/bin/worktree_pool.py
fast-check core: passed     0.0s python syntax: scripts/mac_ops_fast_check.py
fast-check core: passed     0.0s python syntax: tests/test_worktree_pool.py
fast-check core: passed     3.0s tests: tests/test_worktree_pool.py
fast-check core: passed in 3s; not a proof run
```

Wall time: `3s` (`< 2 minutes` target).
