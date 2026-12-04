# Start refusal replay

**All 50 refusals were unknown.** The replay supplied no classifiable outcomes, so a rate and 95% confidence interval cannot be estimated.

The full cohort could contain **0.0% to 100.0%** conflicts given the unknowns. The bounds span the 10% threshold for part 5b.

## Cohort and method

- The latest 50 mac-ops `start_deferred` events before 2026-12-04 11:20:05 UTC ran from `2026-12-03T16:40:52.184859+00:00` through `2026-12-04T10:45:44.215715+00:00`. They include 35 file overlaps and 15 coupled-cell refusals.
- The sample contains 60 ticket/blocker occurrences and 26 distinct pairs. Repeated attempts stay in the denominator. A refusal counts as a conflict if any blocker conflicts, and clears if every blocker clears.
- The journal records overlap refusals from `ticket start`. Direct `claims.Refused` errors lack a structured overlap row.
- Each landing is a first-parent main commit. The replay applies the landed deltas alone to the parent of the earlier landing, then applies the refused delta on the blocker. An unavailable landing or a patch that fails alone leaves the pair unknown.
- The clone runs full unittest discovery and its historical overnight selftest entry point, when present, under the same sandbox. Scratch `origin/main` points to the trial base for tests that compare against it. A test failure counts as a conflict when both separate controls pass. An incomplete suite or a failed control leaves the pair unknown.

| Refusal result | Count |
| --- | ---: |
| Conflict | 0 |
| Clear | 0 |
| Unknown | 50 |

| Pair result | Count |
| --- | ---: |
| unknown: Git or test timed out | 3 |
| unknown: individual patch does not apply | 5 |
| unknown: missing, ambiguous or shared landing | 18 |

## Replay and checks

```sh
python3 scripts/start_lock_replay.py "$history_checkout" \
  --main 22df69719214681b2b534b69147d8115ee8334b8 --until 1796383205 \
  ~/.local/state/coordinator/journal/events-2026-12.jsonl
```

The command returned `attempts=50`, `outcomes={'unknown': 50}` and `rate=null`. The source checkout's HEAD, status including ignored files, and index hash matched before and after.

With the updated fixture on main at `22df69719214681b2b534b69147d8115ee8334b8`, `python3 -m unittest tests.test_start_lock_replay` failed with `AssertionError: 'none' != 'conflict: overnight selftest'`. The same command passed on the correction with `Ran 2 tests` and `OK`. A second run of the same fixtures with the real macOS sandbox enabled also passed. Fixtures cover the text and unittest conflicts, a disjoint pair, each kind of failed control, missing landings, a timeout, a malformed selftest report, and a missing historical runner.

A sandboxed diagnostic of the actual historical overnight command at `b688f19e4730451707fcffeafec7e651572a0be1` returned exit 1 with 37 passed and one failed fixture. It exercised the selftest output contract on a baseline tree. The diagnostic stands outside the pair totals.

The missing-journal probe exited 1 with `start-lock replay: journal or Git input unreadable`. PR #1770's original 0/8 estimate used selected tests and was withdrawn. PR #1832 replayed a separate 50-refusal sample using unittest discovery and reported all unknown.

## Pair results

| Refused ticket | Blocker ref | Occurrences | Refused landing | Blocker landing | Result |
| ---: | ---: | ---: | --- | --- | --- |
| #1646 | #1734 | 2 | #1743 `1c63970bd788` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1646 | #1776 | 1 | #1743 `1c63970bd788` | #1776 `435a2932fe31` | unknown: individual patch does not apply |
| #1646 | #1798 | 1 | #1743 `1c63970bd788` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1646 | #1800 | 1 | #1743 `1c63970bd788` | #1800 `22df69719214` | unknown: individual patch does not apply |
| #1646 | #1802 | 1 | #1743 `1c63970bd788` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1649 | #1745 | 11 | #1796 `113bb27886be` | #1745 `61315e03165a` | unknown: Git or test timed out |
| #1654 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1655 | #1656 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1656 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1661 | #1660 | 3 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1620 | 1 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1628 | 1 | #1818 `548206c8417c` | #1817 `b0532757cf3b` | unknown: Git or test timed out |
| #1666 | #1655 | 1 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1708 | 1 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1729 | 12 | #1818 `548206c8417c` | #1729 `8789c940edd8` | unknown: individual patch does not apply |
| #1666 | #1741 | 2 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1789 | 1 | #1818 `548206c8417c` | #1801 `fe936e5af05c` | unknown: individual patch does not apply |
| #1666 | #1792 | 2 | #1818 `548206c8417c` | #1804 `5e95504b0056` | unknown: individual patch does not apply |
| #1666 | #1817 | 2 | #1818 `548206c8417c` | #1817 `b0532757cf3b` | unknown: Git or test timed out |
| #1704 | #1620 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1708 | #1734 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1709 | #1800 | 6 | Unavailable | #1800 `22df69719214` | unknown: missing, ambiguous or shared landing |
| #1752 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1752 | #1704 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1773 | #1741 | 3 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1781 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
