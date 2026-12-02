# Dead-run settlement proof

The December 2 lanes log contained 68 copies of `DEAD …97d0d35b…: coordinator needed, open PR head cannot be compared` in the Istanbul session timezone. The same incident contained 71 copies in the December 1 Pacific log, between the 12:44 and 19:12 cycles. The count filters the exact warning and assigns each match the preceding shift cycle timestamp.

## Regression

`python3 -m unittest tests.test_dead_run_settles_proof` ran with the same fixture on detached `origin/main` at `c24999ff43792cd64ddc8f8de79b5ba06d5363f5` and on the fix.

- Main exited 1 with `Ran 16 tests` and `FAILED (failures=13, errors=3)`. The three-pass case printed the `DEAD` line on the second and third passes, a closed PR still returned `#20: waiting for gatekeep to gate head aaaaaaaa` from a stale open list, and both alarm cards stayed on the board after recovery.
- The fix exited 0 with `Ran 16 tests` and `OK`. Three passes produced one warning, one owner card and one journal raise. The closed and merged cases settled the builder. The 24-hour test kept the thread while a second comparable PR was open and settled it once the second PR merged.
- The fixtures exercise the production lane recovery, per-PR action, gate-round withdrawal, and overnight stall writer. They use temporary board and journal files and simulate GitHub and T3 responses.

The same fixture covers the fixes from the builder review. It checks an empty T3 settlement response, a second PR visible only in the detailed thread, an unread PR whose expiry has not started, and a gate PASS that still needs human merge approval. When the board cannot publish before closure, the independent journal report is retained.
