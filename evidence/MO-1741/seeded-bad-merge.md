# Seeded bad merge evidence

Command: `python3 -m unittest tests.test_post_merge_heal`

The command exited 1 on `origin/main` at
`1c63970bd7880ba3ba3e2835639054cc73ee7960` with
`ModuleNotFoundError: No module named 'tests.test_post_merge_heal'`.

The same test module run in a detached worktree at that commit also
exited 1. All four cases raised
`AttributeError: module 'tick_health' has no attribute 'merge_health_tick'`.

The command passed on the detector branch.

```text
Ran 4 tests in 0.233s
OK
test-base ff277aec360b3846329254caf2a872d27e891ac4: selftest PASS -> FAIL, regression on tick 1
```

The fixture creates a local `test-base` branch and a `seed-failure` branch in
a temporary Git repo. The fixture selftest exits 0 on the first parent and 1
after the merge. The detector reports the exact merge SHA on the first
observation. The last tick before the merge reports `not-due`, so the
detector uses the last measured selftest for the same first parent.

The suite also exercises all five signals, checks that the first two distinct
tick receipts bound the decision, and leaves steady, idle, recovered, or
unrelated observations alone. It reads an actual `merge_health_unreadable` row
from a temporary journal and checks all four unavailable signals in the row.

The single Astra review found two defects in `f20c3104e01bdc6bd667e8e0dd9f1bd0ad96569b`.
With the trigger added to each fixture, the unreadable activity test failed
with `First has 0, Second has 1` for `gate_runs` and `builder_starts`. The
seeded branch test failed with `Lists differ: []` after an intervening
`not-due` sample. Both fixtures pass on the fix.

The seeded experiment proves detection. Scheduled activation, a revert PR,
reinstall, and the `auto_revert` receipt are unverified and remain in the next
cut. See #1739 for the separate watchdog's test-branch evidence.
