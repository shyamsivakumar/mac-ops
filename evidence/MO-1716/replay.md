# Start refusal replay

The replay found **0 conflicts in 8 classifiable refusals**. The other **42 of 50** were unknown. The 95% Wilson interval for the classifiable refusals is **0.0% to 32.4%**. Five distinct blocker sets produced those eight results, so repeated attempts limit the interpretation of the interval. The observed full cohort could have had anywhere from **0% to 84%** conflicts once the unknowns are resolved. The evidence leaves the 10% design threshold undecided.

| Unit | Git conflict | Test conflict | Clear | Unknown |
| --- | ---: | ---: | ---: | ---: |
| Journal refusals | 0 | 0 | 8 | 42 |
| Distinct ticket/blocker pairs | 0 | 0 | 8 | 11 |

## Cohort and method

- The sample contains the latest 50 mac-ops `start_deferred` events before 2026-12-03 19:29:31 UTC. The first was at 15:40:05.080851 UTC and the last was at 19:29:30.510465 UTC. There were 28 file overlap refusals and 22 coupled-cell refusals.
- The journal records the `Overlap` path in `ticket start`. Direct `claims.Refused` errors are printed by the start path and have no structured record in this journal sample. The rate measures recorded overlap refusals.
- The first-parent history of main identifies landed PRs by their GitHub squash or merge suffix and associates tickets through explicit references. The replay uses the landed PR delta against its first parent. Each patch is applied alone to the parent of the earlier landing. Git then applies the refused patch on top of the blocker. An individual patch that cannot be reconstructed leaves the pair unknown.
- When Git combines the patches, the replay runs affected unittest modules against each patch alone and the combination. A trial with no matching module uses discovery. A combined test failure counts only after both individual controls pass. Historical tests run without network access, with writes confined to scratch space.
- Several entries for one blocker within a refusal count as one pair. If any blocker produces a conflict, the refusal counts as a conflict. A refusal clears when all its blockers clear. One event had four blockers.

## Replay and checks

```sh
python3 scripts/start_lock_replay.py . \
  --main dcc8a191676e2dd865db31d5d323cd77d7b782ad --until 1796326171 \
  ~/.local/state/coordinator/journal/events-2026-12.jsonl
```

The JSON metrics reported `attempts=50`, `unknown=42`, `none=8` and `rate=0.0`. The source checkout's Git status, including ignored files, and the source index SHA-256 matched before and after. The Wilson upper endpoint at zero observed conflicts is `1.96**2 / (8 + 1.96**2) = 0.3244`. The missing-outcome upper bound is `42 / 50 = 0.84`.

`python3 -m unittest tests.test_start_lock_replay` on main at `dcc8a191676e2dd865db31d5d323cd77d7b782ad` exited 1 with `ModuleNotFoundError: No module named 'tests.test_start_lock_replay'`. On the change, it ran one test with three fixture pairs and returned `OK`. The fixture uses real Git merges and Python unittest runs. The live replay exercises the macOS sandbox used for historical code.

The missing journal CLI probe exited 1 with `start-lock replay: journal or Git input unreadable`. A two-file probe with truncated JSON, a duplicate file, a duplicate blocker and a malformed blocker reported `{'none': 1, 'unknown': 1}`. A simulated Git subprocess timeout returned unknown. The live multi-blocker refusal cleared with four clear pairs.

## Pair results

A dash means the pinned main history supplied no unique landing. PR numbers and abbreviated landing commits identify the two deltas. Pair occurrences add to 53 because one refusal had four blockers.

| Refused issue | Blocker ref | Occurrences | Refused PR and commit | Blocker PR and commit | Result |
| ---: | ---: | ---: | --- | --- | --- |
| #1620 | #1697 | 8 | — | #1697 `0a7507088dd4` | Unknown, landing unavailable |
| #1640 | #1638 | 2 | #1726 `ed07d0d208f1` | #1724 `52ecc1ce1e65` | Clear |
| #1641 | #1638 | 2 | #1725 `977294e1744c` | #1724 `52ecc1ce1e65` | Clear |
| #1643 | #1638 | 2 | — | #1724 `52ecc1ce1e65` | Unknown, landing unavailable |
| #1648 | #1638 | 2 | — | #1724 `52ecc1ce1e65` | Unknown, landing unavailable |
| #1648 | #1655 | 1 | — | — | Unknown, landing unavailable |
| #1649 | #1745 | 8 | — | — | Unknown, landing unavailable |
| #1651 | #1638 | 1 | #1728 `b9f5988c9be0` | #1724 `52ecc1ce1e65` | Clear |
| #1654 | #1638 | 2 | — | #1724 `52ecc1ce1e65` | Unknown, landing unavailable |
| #1654 | #1655 | 1 | — | — | Unknown, landing unavailable |
| #1655 | #1638 | 2 | — | #1724 `52ecc1ce1e65` | Unknown, landing unavailable |
| #1657 | #1638 | 2 | #1756 `f1aee930e189` | #1724 `52ecc1ce1e65` | Unknown, isolated patch failed to apply |
| #1662 | #1636 | 1 | #1754 `e9e39c876def` | #1727 `cde6840809fb` | Clear |
| #1662 | #1638 | 2 | #1754 `e9e39c876def` | #1724 `52ecc1ce1e65` | Clear |
| #1662 | #1640 | 1 | #1754 `e9e39c876def` | #1726 `ed07d0d208f1` | Clear |
| #1662 | #1641 | 1 | #1754 `e9e39c876def` | #1725 `977294e1744c` | Clear |
| #1662 | #1651 | 1 | #1754 `e9e39c876def` | #1728 `b9f5988c9be0` | Clear |
| #1666 | #1638 | 2 | — | #1724 `52ecc1ce1e65` | Unknown, landing unavailable |
| #1666 | #1729 | 12 | — | — | Unknown, landing unavailable |
