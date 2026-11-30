# MO-1288 / #1014 · P8 Route by Pass Rate per Quota

- **Code change**: `coordinator/bin/scorecard` (`125` lines, 1 runtime file; live `coordinator/models.json` untouched)
- **Tests**: `tests/test_scorecard_policy.py` (`3/3` OK, existing test file; no new test file)
- **Lint**: `ruff check coordinator/bin/scorecard tests/test_scorecard_policy.py` -> `All checks passed!`

## Verbatim Fixture Replay Proof

### 1. One clear win holds order (`proposed_written: False`) + unmeasured fields marked `UNVERIFIED`

```text
card_type   model            runs   pass_rate    $/correct   pass/quota  status
rca         router              1       50.0%   UNVERIFIED   UNVERIFIED  LEADER (wins=0)
standard    cursor              1       70.0%      $0.2500       0.7000  1_WIN_HOLD (wins=1)
standard    router              1       60.0%      $0.4000       0.3000  LEADER (wins=0)
decision: HOLD_ORDER (no challenger beat leader on >= 2 runs)

proposed_written: False
```

### 2. Two clear wins propose reorder (`proposed_written: True`, live `models.json` untouched)

```text
card_type   model            runs   pass_rate    $/correct   pass/quota  status
rca         router              2       50.0%   UNVERIFIED   UNVERIFIED  LEADER (wins=0)
standard    cursor              2       71.0%      $0.2450       0.7100  PROPOSE_REORDER (wins=2)
standard    router              2       61.0%      $0.3900       0.3050  LEADER (wins=0)
decision: PROPOSE_REORDER standard: router -> cursor (2/2 clear wins)

proposed_written: True
```

### 3. Unit Tests

```text
$ python3 -m unittest tests/test_scorecard_policy.py -v
test_one_win_holds_two_wins_proposes_reorder ... ok
test_unmeasured_fields_marked_unverified ... ok
test_legacy_policy_reaches_replay ... ok
Ran 3 tests in 0.162s - OK
```
