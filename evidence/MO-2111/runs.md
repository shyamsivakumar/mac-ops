# MO-2111 (MO-2103) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`a091ec821f1ae348258ad2fcc8a64de790506e21`)

Command:
```
python3 -m unittest tests.test_v2_claims_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_claims_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_claims_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_claims_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2111-v2-claims`

Command:
```
python3 -m unittest -v tests.test_v2_claims_proof
```

Output (exit 0):
```
test_pure_stdlib_no_io_and_size_bounds (tests.test_v2_claims_proof.V2ClaimsConstraintsTests) ... ok
test_deadlock_freedom_tie_break_ticket_then_age (tests.test_v2_claims_proof.V2ClaimsPolicyTests) ... ok
test_mid_wait_state_changes_expiry_and_lease_learning (tests.test_v2_claims_proof.V2ClaimsPolicyTests) ... ok
test_multi_value_interleaved_repos_claims_and_requests (tests.test_v2_claims_proof.V2ClaimsPolicyTests) ... ok
test_path_matching_globs_functions_and_narrowing (tests.test_v2_claims_proof.V2ClaimsPolicyTests) ... ok
test_unknown_event_shapes_bad_input_and_partial_failure (tests.test_v2_claims_proof.V2ClaimsPolicyTests) ... ok
test_replay_2026_12_05_reproduces_refusals_and_no_concurrent_overlap (tests.test_v2_claims_proof.V2ClaimsReplayTests) ... ok
test_replay_36_mutual_wait_pairs_zero_mutual_waits (tests.test_v2_claims_proof.V2ClaimsReplayTests) ... ok

----------------------------------------------------------------------
Ran 8 tests in 15.578s

OK
```

## 3. Real Journal Replay Numbers

### A. 36 Mutual-Wait Pairs (7-day journal window ending 2026-12-06)
Sources: `~/.local/state/coordinator/journal/events-2026-11.jsonl` + `events-2026-12.jsonl`.
- **Recorded old-harness mutual-wait pairs**: **`36`**
- **Worst recorded mutual-wait pair**: `shyamsivakumar/alpha-agent` `#339 <-> #346` (`17.86 h` / `17.9 h`, overlapping `bot1/thala_v2_executor.js`)
- **v2 `claims.admit` replay (both arrival orders per pair)**:
  - Mutual waits: **`0 / 36`**
  - Winner (lower ticket number, then older request) starts at once: **`36 / 36`**
  - Loser defers on winner (no concurrent file overlap): **`36 / 36`**

### B. 2026-12-05 Replay (`events-2026-12.jsonl`)
Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`36,440` rows through end of UTC `2026-12-05`).
- **Unknown event shapes**: **`0`** across all `36,440` unfiltered rows
- **Claim refusals reproduced**: **`16 / 16` (`100.0%`)** matching both holding ticket and holding owner (`0` misses)
- **Concurrent file overlaps across recorded `acquire` events**: **`0 / 50`**
- **`pr_merged` dead-claim auto-releases matched in `state.expired`**: **`15 / 15` (`100.0%`)**
- **`claim_lease_learned` limits match latest 2026-12-05 event**: **`true`**
