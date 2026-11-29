# MO-1238 runs

Ticket: mac-ops#1238 — the lane tolerates a failed repository read.

## Proof command

`python3 -m unittest tests.test_lane_snapshot_tolerance` — exit 0, 2 tests.

Before the change the module did not exist (`No module named`), which is the
expected red signature in the ticket.

## Replay: a 504 for one repository, the rest of the pass goes on

`python3 coordinator/overnight/overnight selftest` → `PASS stale-board`
(exit 0). The case (`coordinator/overnight/selftest.py`, `stale_board`) runs
five repositories through real `board_snapshot` calls, then the pass's merge
step:

- `shyamsivakumar/mac-ops` is read once, then answers 504: it keeps that read,
  marked `stale: true`;
- `shyamsivakumar/scrapers` hangs until the read times out
  (`subprocess.TimeoutExpired`), `shyamsivakumar/catalouge` answers a JSON
  `null` where its issue list belongs and `shyamsivakumar/recoup` answers a
  `null` where its open pull request list belongs: none of the three has a
  previous entry, so none gets one and no empty list is read as "nothing open";
- `shyamsivakumar/tunerise` is refreshed with its open pull request;
- the refresh after two failed refreshes in a row sleeps
  `READ_BACKOFF_SECONDS` once and logs one `SNAPSHOT backoff` line; the pass's
  own later reads do not wait again;
- the merge step still runs for the repository that was read, and the stale
  repository's pull request, whose own `gh pr view` says CLOSED, lands nothing;
- that pull request's own read answering `null`, or timing out, is a
  `skip #20` line, not an exception and not a merge.

## Failure paths

| Path | Proof |
| --- | --- |
| Mid-wait state change: a pull request closed between the cached read and the merge | `test_a_stale_pull_request_is_read_on_its_own_before_anything_is_done_to_it`, and `stale-board`'s CLOSED pull request (nothing lands) |
| Bad input: a reply of the wrong shape, and a pull request reply that is not an object | `stale-board`: `catalouge` answers `null` for its issue list, `recoup` answers `null` for its pull request list, and the stale pull request's own `gh pr view` answers `null`, each as a skip or a skipped repository |
| Stalled dependency: a read that times out | `stale-board`: `scrapers` raises `subprocess.TimeoutExpired`, and the stale pull request's own read times out, each as a skip |
| Partial failure: one repository of two fails | `test_a_failed_read_keeps_the_last_good_entry_as_stale_and_reads_the_rest` |
| Multi-value input: several repositories, some failing | `stale-board`: five repositories, three failing, one stale, one read |

## Check

`python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1238/check-proof.md`
through `heavy`: passed. The proof file is committed with the change.
