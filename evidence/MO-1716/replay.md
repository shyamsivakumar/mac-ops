# Start refusal replay

**All 50 refusals were unknown.** No refusal supplied a classifiable outcome, so there is no conflict rate or 95% confidence interval to report.

The full cohort could contain **0.0% to 100.0%** conflicts given the unknowns. The bounds span the 10% threshold for part 5b.

PR #1770 reported 0 conflicts in 8 classifiable refusals. That estimate used test selection that could miss a failure in an unchanged module. The new fixture reproduces the false clear. Use the replay below for the refreshed cohort.

## Cohort and method

- The latest 50 mac-ops `start_deferred` events before 2026-12-04 10:43:39 UTC ran from `2026-12-03T16:29:33.107019+00:00` through `2026-12-04T10:42:34.087904+00:00`. They include 35 file overlaps and 15 coupled-cell refusals.
- The journal contains 60 ticket/blocker occurrences and 28 distinct pairs. Repeated attempts stay in the denominator. A refusal is a conflict if any blocker conflicts, and clears if every blocker clears.
- The sample measures overlap refusals recorded by `ticket start`. A direct `claims.Refused` error does not emit the structured row.
- The replay looks up merged deltas on the first-parent history of main. It applies each delta alone to the parent of the earlier landing, then applies the refused delta on the blocker. An unavailable landing or a patch that fails alone leaves the pair unknown.
- A Git conflict after both patches apply alone counts. For a clean Git combination, historical unittest discovery runs in the sandbox. A completed, passing combination clears. A completed failure counts as a conflict if both isolated patch controls pass. A subprocess timeout or failed control leaves the pair unknown.

| Refusal result | Count |
| --- | ---: |
| Conflict | 0 |
| Clear | 0 |
| Unknown | 50 |

| Pair result | Count |
| --- | ---: |
| unknown: Git or unittest timed out | 3 |
| unknown: individual patch does not apply | 4 |
| unknown: missing, ambiguous or shared landing | 21 |

## Replay and checks

```sh
python3 scripts/start_lock_replay.py . \
  --main d43809b5dbeb76650bf21f5e52b13cb719c68087 --until 1796381019 \
  ~/.local/state/coordinator/journal/events-2026-12.jsonl
```

The command returned `attempts=50`, `outcomes={'unknown': 50}` and `rate=null`. Source HEAD and index SHA-256 matched before and after. Status matched after excluding 99 ignored Ruff cache entries from the concurrent quick check. The sandbox fixture below also tested the write boundary.

`python3 -m unittest tests.test_start_lock_replay` with the updated fixture against main at `d43809b5dbeb76650bf21f5e52b13cb719c68087` returned `AssertionError: 'none' != 'conflict: unittest'` and missed a standard merge commit. The corrected implementation returned `Ran 2 tests` and `OK`. The fixture also checks textual conflicts, disjoint edits, a failed control, an absent landing, an isolated patch that cannot apply and a test timeout.

The live sandbox fixture wrote inside scratch and to `/dev/null`. It rejected a write outside scratch and a network bind. The missing-journal probe exited 1 with `start-lock replay: journal or Git input unreadable`. A two-file probe reported `2 refusals, 3 distinct pairs, 2 unknown` with duplicate file/ref inputs, truncated JSON and an exclusive cutoff.

## Pair results

| Refused ticket | Blocker ref | Occurrences | Refused landing | Blocker landing | Result |
| ---: | ---: | ---: | --- | --- | --- |
| #1620 | #1697 | 1 | Unavailable | #1697 `0a7507088dd4` | unknown: missing, ambiguous or shared landing |
| #1646 | #1734 | 2 | #1743 `1c63970bd788` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1646 | #1776 | 1 | #1743 `1c63970bd788` | #1776 `435a2932fe31` | unknown: individual patch does not apply |
| #1646 | #1798 | 1 | #1743 `1c63970bd788` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1646 | #1800 | 1 | #1743 `1c63970bd788` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1646 | #1802 | 1 | #1743 `1c63970bd788` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1648 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1649 | #1745 | 11 | #1796 `113bb27886be` | #1745 `61315e03165a` | unknown: Git or unittest timed out |
| #1654 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1655 | #1656 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1656 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1661 | #1660 | 3 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1620 | 1 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1628 | 1 | #1818 `548206c8417c` | #1817 `b0532757cf3b` | unknown: Git or unittest timed out |
| #1666 | #1655 | 1 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1708 | 1 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1729 | 12 | #1818 `548206c8417c` | #1729 `8789c940edd8` | unknown: individual patch does not apply |
| #1666 | #1741 | 2 | #1818 `548206c8417c` | Unavailable | unknown: missing, ambiguous or shared landing |
| #1666 | #1789 | 1 | #1818 `548206c8417c` | #1801 `fe936e5af05c` | unknown: individual patch does not apply |
| #1666 | #1792 | 2 | #1818 `548206c8417c` | #1804 `5e95504b0056` | unknown: individual patch does not apply |
| #1666 | #1817 | 2 | #1818 `548206c8417c` | #1817 `b0532757cf3b` | unknown: Git or unittest timed out |
| #1704 | #1620 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1708 | #1734 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1709 | #1800 | 5 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1752 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1752 | #1704 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1773 | #1741 | 2 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
| #1781 | #1655 | 1 | Unavailable | Unavailable | unknown: missing, ambiguous or shared landing |
