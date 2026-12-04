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

## Scheduled caller and revert

The scheduled cases in `tests/test_post_merge_heal.py` run the regular
`coord-tick` entry point with its real lock and a quiet tick. A disposable
Git history has a green revision, a failing merge, and a later unrelated
change. The fixture runs the named selftest against the installed revision
and replays it in the same sandbox as live attribution. The GitHub fake
creates and merges a pinned revert PR against a local bare remote, and
the installer stub writes a marker to the disposable checkout.

```
$ python3 -m unittest tests.test_post_merge_heal tests.test_tick_health
Ran 14 tests
OK
quiet tick 1: reverted older culprit through a PR, retained the later change, reinstalled and wrote auto_revert
```

The fixture inspects the actual Git push arguments and requires a non-forced
push to the named revert branch. Losing the merge reply produces one merge
request and one `auto_revert` row after the second tick. Moving main after
the observation stops the revert before PR creation. A healthy revision
with a transient selftest failure raises an owner card and makes no GitHub
calls. Two unreadable selftests produce one unreadable row. The configured
off switch and a manual tick leave the state file absent.

## Historical control

Under a no-network sandbox, the historical command
`python3 -m unittest tests.test_alarm_heal_proof.AlarmHealProofTest.test_unreadable_board_keeps_behavior_and_logs`
returned the following results.

| First-parent revision | Result |
| --- | --- |
| `57e86686` before #1788 | exit 0 |
| `2b7d42281` #1788 | exit 1, `AssertionError: Lists differ` |
| `11480e246` #1790 rollback | exit 0 |
| `bc7006576` #1795 re-land | exit 1, `AssertionError: Lists differ` |
| `113bb2788` later main | exit 1, `AssertionError: Lists differ` |
| `1a18cd750` #1799 fix | exit 0 |

The archived unit test reproduces the failure at the #1795 re-land after
the last pass at #1790. The runtime watcher replays named overnight
selftests. The unit-test replay does not claim that live overnight output
contained this failure. Under ticket preflight, the fixture uses the
parent's no-network sandbox because macOS refuses a nested sandbox.

## Journal probe replay

The scheduled fixture now includes a good journal writer, a bad revision
that drops writes, and an unrelated later revision. The tick runs the
same probe in separate sandboxed checkouts. The older bad revision and
the last healthy revision show a durable write failure and a durable
write respectively. The local GitHub fixture keeps the unrelated later
change and records one `auto_revert` row for `journal_writes` on the first tick.

With only the new tests overlaid onto `047e5f52`, the scheduled seeded
case failed with `AssertionError: 0 != 1`. It expected one revert receipt
and read no rows. On the fix, `python3 scripts/mac_ops_fast_check.py --quick`
ran `tests.test_post_merge_heal` with 17 cases and returned `OK`.
The healthy control drops probes with a missing or mismatched installed
revision. Without passing that revision and recreating the installation
receipt, the replay tried to revert the healthy commit. The fixture failed
at `Unexpected gh command` before a PR could be opened. With the pinned
probe, both journal cases passed. A host write failure that passes the
historical probe raises one owner card and makes no GitHub calls.
