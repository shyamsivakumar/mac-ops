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
Ran 4 tests in 0.207s
OK
test-base 746be0de2e35da9020fc6741f43024997d83e299: selftest PASS -> FAIL, regression on tick 1
```

The fixture creates a local `test-base` branch and a `seed-failure` branch in
a temporary Git repo. The fixture selftest exits 0 on the first parent and 1
after the merge. The detector reports the exact merge SHA on the first
observation and verifies the baseline against the first parent.

The suite also exercises all five signals, checks that the first two distinct
tick receipts bound the decision, and leaves steady, idle, recovered, or
unrelated observations alone. It reads an actual `merge_health_unreadable` row
from a temporary journal and checks all four unavailable signals in the row.

The seeded experiment proves detection. Scheduled activation, a revert PR,
reinstall, and the `auto_revert` receipt are unverified and remain in the next
cut. See #1739 for the separate watchdog's test-branch evidence.
