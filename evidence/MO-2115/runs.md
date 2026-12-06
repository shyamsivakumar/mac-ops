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

## 2. Green run on branch `mo2115-v2-ask` (after self-review fixes)

Command:
```
python3 -m unittest -v tests.test_v2_ask_proof
```

Output (exit 0):
```
test_stdlib_only_and_zero_io (tests.test_v2_ask_proof.V2AskConstraintsTests) ... ok
test_bad_inputs_unknown_shapes_and_partial_failure (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_dedup_once_per_decision_and_board_routing (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_mid_wait_state_changes_deadline_precedence_and_edge_lifecycle (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_multi_value_repos_and_journal_state_contract (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_replay_2026_12_02_and_2026_12_03_collapses_old_duplicates (tests.test_v2_ask_proof.V2AskReplayRealJournalTests) ... ok
test_replay_2026_12_05_and_cumulative_reconciled_with_legacy (tests.test_v2_ask_proof.V2AskReplayRealJournalTests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 1.812s

OK
```

## 3. Real Journal Replay (`events-2026-12.jsonl`)

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`40,111+` rows parsed with `0` unknown shapes).

### Single-day `2026-12-05` (`[2026-12-05T00:00:00Z, 2026-12-06T00:00:00Z)`, excluding unisolated selftest leak `05:18:45Z..05:19:10Z`)

- Reconstructed legacy board + queue union: **`28`** open items -> **100% (`28 / 28`, `0` unexplained)** reconciled against `ask.cards`:
  - **`21`** matched directly into `ask.cards`'s **`11`** canonical open cards (`10` duplicate per-PR cards collapsed, `0` invented cards without legacy raises):
    - `decisions` board (`6` cards): `partial:shyamsivakumar/alpha-agent#{726,740,749,762}`, `partial:shyamsivakumar/tunerise#166`, `round-cap:shyamsivakumar/alpha-agent#759`
    - `owner` board (`5` cards): `partial:shyamsivakumar/mac-ops#1911` (`prs=(1922, 1924)`), `partial:shyamsivakumar/mac-ops#1912` (`prs=(1930, 1934)`), `merged-unreviewed:shyamsivakumar/mac-ops#1911` (`prs=(1916, 1919, 1923)`), `merged-unreviewed:shyamsivakumar/mac-ops#1912` (`prs=(1917, 1928, 1929, 1931, 1932, 1933, 1935)`), `merged-unreviewed:shyamsivakumar/mac-ops#1914` (`prs=(1921,)`)
  - **`5`** withdrawn as `moot_ticket_closed` (`partial-mac-ops-1910-1925`, `lane-merged-unreviewed-MO-{1915,1918,1926}` when `#1910` closed at `21:49:33Z`; `lane-merged-unreviewed-MO-1920` when `#1913` closed at `23:47:19Z`)
  - **`2`** operational/info alarms excluded (`harness-watchdog-stale`, `learner-fast-speed`)

### Cumulative `2026-12-01`..`2026-12-05` (`ts < 2026-12-06T00:00:00Z`, `36,326` real rows)

- Reconstructed legacy board + queue union: **`266`** open items -> **100% (`266 / 266`, `0` unexplained)** reconciled against `ask.cards`:
  - **`56`** matched directly into `ask.cards` open cards
  - **`13`** operational/info alarms excluded
  - **`24`** (`12` `close-check-*` + `lane-close-failed-*` pairs) suppressed at raise as `already_moot_ticket_closed`
  - **`173`** withdrawn (`63` `expired`, `58` `moot_merged`, `51` `moot_ticket_closed`, `1` `healed`)
- Additional domain-derived cards (`123`: `109` historical `mac-ops` `path=harness` merges lacking legacy `ticket_closed` + `14` historical `round_cap` PRs closed unmerged without legacy `pr_closed`) reflect the documented legacy-harness missing-closure-event gap (`#2109` / PR `#2123`).

### Multi-day Comparison (`2026-12-01`..`2026-12-05`)

| UTC Day | Events | Old raw raises (`alarm`/`queued`/`cli`) | v2 open (`decisions` / `owner`) | Withdrawn | Deduped | Unknown |
| --- | ---: | --- | --- | ---: | ---: | ---: |
| `2026-12-01` | 4,884 | 154 / 0 / 0 | 25 (25 / 0) | 62 | 70 | 0 |
| `2026-12-02` | 9,780 | 158 / 63 / 0 | 120 (16 / 104) | 136 | 170 | 0 |
| `2026-12-03` | 9,495 | 110 / 117 / 0 | 45 (8 / 37) | 53 | 163 | 0 |
| `2026-12-04` | 8,208 | 70 / 25 / 8 | 24 (6 / 18) | 22 | 91 | 0 |
| `2026-12-05` (real) | 3,957 | 44 / 15 / 5 | 11 (6 / 5) | 13 | 44 | 0 |
