# Revert operation proof

`python3 -m unittest tests.test_merge_watch` ran against
`11480e246273d8c1eee3cfe905fc4601e549f5ce` in a detached worktree with
the new test module and its evidence fixture copied in. It exited 1.

```text
AttributeError: module 'merge_watch' has no attribute 'revert_merge'
FAILED (failures=1, errors=5)
```

The same command on the change exited 0.

```text
Ran 6 tests
OK
test-base: tick 1 detected the older bad SHA, PR #8 restored selftest, one auto_revert receipt
```

The fixture makes a bad two-parent merge and a later unrelated two-parent
merge on a local test branch. It executes the seeded selftest at the first
parent and the bad merge, passes the receipts to the real detector, and
calls the revert operation with the SHA returned on the first tick. The
operation uses a real local Git remote, a fake GitHub PR service, a fixture
installer, and a temporary journal. It checks that the later merge is
preserved, the actual push is a non-force push to the revert branch, and
the receipt includes the exact original and revert SHAs.

The suite also rejects a moved PR head, invalid input, and an off-target
branch. It resumes a revert after a lost merge reply and verifies that only
one merge call and one success receipt were made. The existing
`tests.test_post_merge_heal` suite covers the five signals, steady merges,
and unreadable input. Launchd activation, historical selftest replay in
the live tick, live GitHub actions, and the production install are
unverified.
