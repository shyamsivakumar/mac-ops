# Start refusal replay

All **50 recorded refusals remain unknown**. A conflict rate and its 95% confidence interval cannot be estimated with zero classifiable refusals. The bounds for the full cohort are **0% to 100%** once the unknowns are resolved. The evidence leaves the 10% design threshold undecided.

The merged PR ran only changed tests for eight pairs and reported eight clear refusals. Astra reproduced a false clear when a passing smoke test suppressed an unchanged test that failed on the combination. The corrected checkout uses discovery for every combined tree. The selected-test estimate and its interval describe the earlier run only.

## Cohort and method

- The sample contains the latest 50 mac-ops `start_deferred` events before 2026-12-03 19:29:31 UTC. The first was at 15:40:05.080851 UTC and the last was at 19:29:30.510465 UTC. There were 28 file overlap refusals and 22 coupled-cell refusals.
- The journal records the `Overlap` path in `ticket start`. Direct `claims.Refused` errors are printed by the start path and have no structured record in this journal sample. The rate measures recorded overlap refusals.
- The first-parent history of main identifies landed PRs by their GitHub squash suffix or standard merge subject and associates tickets through explicit references. The replay uses the landed PR delta against its first parent. Each patch is applied alone to the parent of the earlier landing. Git then applies the refused patch on top of the blocker. An individual patch that cannot be reconstructed leaves the pair unknown.
- When Git combines the patches, the replay runs historical unittest discovery, including unchanged tests. A combined failure counts as a conflict only if both individual controls pass. A failed control leaves the pair unknown. Tests run without network access, with writes confined to scratch space.
- Several entries for one blocker within a refusal count as one pair. If any blocker produces a conflict, the refusal counts as a conflict. A refusal clears when all its blockers clear. One event had four blockers.

## Replay and checks

The sequential command for the same sample is:

```sh
python3 scripts/start_lock_replay.py . \
  --main f582e4930f6d7d8081734499961bf4d38abcda1c --until 1796326171 \
  ~/.local/state/coordinator/journal/events-2026-12.jsonl
```

The initial measurement used four temporary clones against main at `dcc8a191676e2dd865db31d5d323cd77d7b782ad`. After PR #1729 landed, two pairs were rechecked against `8789c940edd8e564edd640ab38b601e894b58dc2`. After PRs #1731 and #1745 landed, five pairs were rechecked against `f582e4930f6d7d8081734499961bf4d38abcda1c`. Fourteen pairs retained both landing identities and their prior results. The source HEAD, worktree status and index hash matched before and after the refresh.

The #1654/#1655 combined tree ran 1,863 tests and exited 1. The #1654-only control ran 1,862 tests and also exited 1, so the replay recorded the pair as unknown.

The refreshed result was `{"attempts": 50, "main": "f582e4930f6d7d8081734499961bf4d38abcda1c", "outcomes": {"unknown": 50}, "rate": null}`.

| Pair outcome | Distinct pairs |
| --- | ---: |
| unknown: individual patch does not apply | 4 |
| unknown: missing, ambiguous or shared landing | 6 |
| unknown: unittest control failed | 9 |

The added smoke fixture reproduced `'none' != 'conflict: unittest'` on merged PR head `3c76503779e377a988a662a249decb80693a2254`. On the corrected checkout, `python3 -m unittest tests.test_start_lock_replay` ran one test with three fixture pairs and returned `OK`. On main before the original PR, the command exited 1 with `ModuleNotFoundError: No module named 'tests.test_start_lock_replay'`. A first-parent lookup also resolved standard merge PR #1070 and ticket #1034 to `3a269d85176be8f7c1f536d76d224fd669719924`.

The original exact-head CLI run matched the source checkout status and index hashes before and after replay. The corrected runner changes the reference for the historical base inside the temporary clone. The malformed-journal probe skipped a truncated record, deduplicated repeated inputs and retained an unknown pair for a malformed blocker. The missing file probe exited 1 with one diagnostic. An injected Git timeout returned unknown.

## Pair results

A dash means the pinned main history supplied no unique landing. One refusal had four blockers, so pair occurrences add to 53.

| Refused issue | Blocker ref | Occurrences | Refused PR and commit | Blocker PR and commit | Result |
| ---: | ---: | ---: | --- | --- | --- |
| #1620 | #1697 | 8 | — | #1697 `0a7507088dd4` | unknown: missing, ambiguous or shared landing |
| #1640 | #1638 | 2 | #1726 `ed07d0d208f1` | #1724 `52ecc1ce1e65` | unknown: unittest control failed |
| #1641 | #1638 | 2 | #1725 `977294e1744c` | #1724 `52ecc1ce1e65` | unknown: unittest control failed |
| #1643 | #1638 | 2 | #1729 `8789c940edd8` | #1724 `52ecc1ce1e65` | unknown: individual patch does not apply |
| #1648 | #1638 | 2 | — | #1724 `52ecc1ce1e65` | unknown: missing, ambiguous or shared landing |
| #1648 | #1655 | 1 | — | #1731 `f582e4930f6d` | unknown: missing, ambiguous or shared landing |
| #1649 | #1745 | 8 | — | #1745 `61315e03165a` | unknown: missing, ambiguous or shared landing |
| #1651 | #1638 | 1 | #1728 `b9f5988c9be0` | #1724 `52ecc1ce1e65` | unknown: unittest control failed |
| #1654 | #1638 | 2 | #1745 `61315e03165a` | #1724 `52ecc1ce1e65` | unknown: individual patch does not apply |
| #1654 | #1655 | 1 | #1745 `61315e03165a` | #1731 `f582e4930f6d` | unknown: unittest control failed |
| #1655 | #1638 | 2 | #1731 `f582e4930f6d` | #1724 `52ecc1ce1e65` | unknown: individual patch does not apply |
| #1657 | #1638 | 2 | #1756 `f1aee930e189` | #1724 `52ecc1ce1e65` | unknown: individual patch does not apply |
| #1662 | #1636 | 1 | #1754 `e9e39c876def` | #1727 `cde6840809fb` | unknown: unittest control failed |
| #1662 | #1638 | 2 | #1754 `e9e39c876def` | #1724 `52ecc1ce1e65` | unknown: unittest control failed |
| #1662 | #1640 | 1 | #1754 `e9e39c876def` | #1726 `ed07d0d208f1` | unknown: unittest control failed |
| #1662 | #1641 | 1 | #1754 `e9e39c876def` | #1725 `977294e1744c` | unknown: unittest control failed |
| #1662 | #1651 | 1 | #1754 `e9e39c876def` | #1728 `b9f5988c9be0` | unknown: unittest control failed |
| #1666 | #1638 | 2 | — | #1724 `52ecc1ce1e65` | unknown: missing, ambiguous or shared landing |
| #1666 | #1729 | 12 | — | #1729 `8789c940edd8` | unknown: missing, ambiguous or shared landing |
