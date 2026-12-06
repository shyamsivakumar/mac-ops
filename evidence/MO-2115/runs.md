# MO-2115 (MO-2106) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`0304adf145de7dcb7ae675873d29810e46fa4eaf`)

Command:
```
python3 -m unittest tests.test_v2_ask_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_ask_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_ask_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_ask_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2115-v2-ask`

Command:
```
python3 -m unittest -v tests.test_v2_ask_proof
```

Output (exit 0):
```
test_stdlib_only_and_zero_io (tests.test_v2_ask_proof.V2AskConstraintsTests) ... ok
test_bad_inputs_unknown_shapes_and_partial_failure (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_dedup_once_per_decision_and_board_routing (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_mid_wait_state_changes_answered_expired_and_moot (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_multi_value_repos_and_journal_state_interop (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_replay_2026_12_02_and_2026_12_03_collapses_old_duplicates (tests.test_v2_ask_proof.V2AskReplayRealJournalTests) ... ok
test_replay_2026_12_05_real_decisions_and_no_duplicates (tests.test_v2_ask_proof.V2AskReplayRealJournalTests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 0.834s

OK
```

## 3. Real Journal Replay (`events-2026-12.jsonl`)

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`40,111` rows parsed with `0` unknown shapes).

### 2026-12-05 Real Decisions vs Old Harness (excluding unisolated selftest window `05:18:45Z..05:19:10Z`)

- **Open Shyam (`decisions.json`) cards at EOD `2026-12-05` (`6` cards, `0` duplicates, `0` operational noise)**:
  - `partial:shyamsivakumar/alpha-agent#726` (PR `#731`)
  - `partial:shyamsivakumar/alpha-agent#740` (PR `#756`)
  - `partial:shyamsivakumar/alpha-agent#749` (PR `#761`)
  - `partial:shyamsivakumar/alpha-agent#762` (PR `#763`)
  - `partial:shyamsivakumar/tunerise#166` (PR `#167`)
  - `round-cap:shyamsivakumar/alpha-agent#759` (legacy `design-note-shyamsivakumar-alpha-agent-759`)
- **Open Owner (`mac-ops-owner.json`) cards at EOD `2026-12-05` (`5` cards; collapsed `10` duplicate per-PR cards and withdrew `5` moot cards)**:
  - `partial:shyamsivakumar/mac-ops#1911` (`prs=(1922, 1924)` -> 1 card instead of 2 duplicates)
  - `partial:shyamsivakumar/mac-ops#1912` (`prs=(1930, 1934)` -> 1 card instead of 2 duplicates)
  - `merged-unreviewed:shyamsivakumar/mac-ops#1911` (`prs=(1916, 1919, 1923)` -> 1 card instead of 3 duplicates)
  - `merged-unreviewed:shyamsivakumar/mac-ops#1912` (`prs=(1917, 1928, 1929, 1931, 1932, 1933, 1935)` -> 1 card instead of 7 duplicates)
  - `merged-unreviewed:shyamsivakumar/mac-ops#1914` (`prs=(1921,)`)
- **Withdrawn before EOD `2026-12-05` (`13` decisions)**:
  - `partial:shyamsivakumar/mac-ops#1910` (`moot_ticket_closed` at `21:49:33Z`; old harness leaked it)
  - `merged-unreviewed:shyamsivakumar/mac-ops#1910` (`moot_ticket_closed` at `21:49:33Z`; old harness queued 3 separate cards)
  - `merged-unreviewed:shyamsivakumar/mac-ops#1913` (`moot_ticket_closed` at `23:47:19Z`)
  - `round-cap:shyamsivakumar/alpha-agent#731`, `#756` (waived & merged), `#751` (`moot_gate_pass`)
  - `round-cap:shyamsivakumar/mac-ops#1887`, `#1895`, `#1896`, `#1898` (`healed`)
- **Operational/non-decision alarms excluded**: `factory-overnight-stall` (7x), `factory-zero-merge` (3x), `factory-watchdog` (2x), `tick-dead` (4x), `harness-watchdog-stale`, `learner-fast-speed` (4x + 4 `board_cli` duplicates, `kind: info`), `herdr-build-MO-*` (3x), `proof-MO-*` (3x).

### Multi-day Comparison (`2026-12-01`..`2026-12-05`)

| UTC Day | Events | Old raw raises (`alarm`/`queued`/`cli`) | v2 open (`decisions` / `owner`) | Withdrawn | Deduped | Unknown |
| --- | ---: | --- | --- | ---: | ---: | ---: |
| `2026-12-01` | 4,884 | 154 / 0 / 0 | 25 (25 / 0) | 62 | 70 | 0 |
| `2026-12-02` | 9,780 | 158 / 63 / 0 | 120 (16 / 104) | 136 | 170 | 0 |
| `2026-12-03` | 9,495 | 110 / 117 / 0 | 45 (8 / 37) | 53 | 163 | 0 |
| `2026-12-04` | 8,208 | 70 / 25 / 8 | 24 (6 / 18) | 22 | 91 | 0 |
| `2026-12-05` (real) | 3,957 | 44 / 15 / 5 | 11 (6 / 5) | 13 | 44 | 0 |
