# Scheduled heal review fixes

The builder review of #1850 reproduced three failures on
`672e79ec1173b4652fcc866aa301eb0758ab7f6e`. The lane merged that revision
as `c1ab2c562` before the builder could push corrections to the open PR.

- A gate and a builder queued between two observations could appear idle
  during the second observation. Use recent enqueue and terminal events
  to carry unresolved demand through the two-tick window. A dropped builder
  clears only its own demand.
- A revert merged on tick two could lose its response. Save the attributed
  SHA and observed revision before calling GitHub. Reconcile the existing
  revert on the next tick, after the detection window, to finish installation
  and write the receipt.
- An intermediate unreadable selftest could mask the last green result.
  Compare a named failure with the retained green result and require the
  existing first-parent replay to reproduce it before authorizing the revert.
- An incomplete journal can still establish that an observed gate finished
  or builder started. Unseen activity stays unreadable while the journal
  is incomplete.

The scheduled regression cases run at the entry point, with a disposable
Git remote and the existing fake GitHub boundary.

```sh
python3 -m unittest tests.test_post_merge_heal tests.test_tick_health
```
