# Empirical proof runs for MO-2108 / #2117 (`coordinator/v2/start.py`, FR10)

## Baseline RED run on `origin/main` (`0304adf145de7dcb7ae675873d29810e46fa4eaf`)

Note: baseline missing-module red check is identical on `e7cc4ecb48704547e6beabf5304e7a3b3ade5e25` and matches the ticket's expected red signature `(No module named|ModuleNotFoundError|AttributeError|AssertionError|ImportError)`.

```text
$ python3 -m unittest tests.test_v2_start_proof
E
======================================================================
ERROR: test_v2_start_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_start_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_start_proof'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
EXIT:1
```

## GREEN run on branch `mo2117-v2-start` (after fixing all 10 Major + 1 Minor Astra self-review findings)

```text
$ python3 -m unittest -v tests.test_v2_start_proof
test_stdlib_only_and_zero_io (tests.test_v2_start_proof.V2StartConstraintsTests) ... ok
test_failure_path_bad_input_unreadable_history_and_unknown_event_shapes (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_failure_path_mid_wait_state_change (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_failure_path_multi_value_interleaved_stream (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_failure_path_partial_failure (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_liveness_dedupe_adjacent_streak_gap_reset_and_unrelated_update (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_replay_2026_12_05_and_2026_12_06_full_pool_and_chronological_parking (tests.test_v2_start_proof.V2StartReplayTests) ... ok
test_blockers_approval_stacking_and_unresolved_refs (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_claim_overlap_narrowing_learned_lease_batch_and_hot_files (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_delayed_attempt1_end_caps_zero_bool_and_state_runs (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_labels_hold_closed_key_and_non_ascii_priority (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_pull_guard_case_normalization_partial_docs_restart_and_loose (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_template_completeness_evidence_and_ticket_opened_body (tests.test_v2_start_proof.V2StartRulesTests) ... ok

----------------------------------------------------------------------
Ran 13 tests in 7.507s

OK
```

## Replay summary (committed deterministic snapshot `evidence/MO-2117/journal-2026-12-05-06.jsonl.gz`)

- Recorded verbatim journal snapshot (`2026-12-05T00:00:00Z` through `2026-12-06T14:10:00Z` from `events-2026-12.jsonl`): `7,644` rows (`unknown_shapes: 0`, zero live journal or GitHub reads)
- `2026-12-05` full-candidate-pool pre-start replay (pool up to `6` tickets): `14/16` raw (`14/14` = `100.0%` valid starts; `0` false missing-type starts; exact refusal reasons asserted for `#1912 a5` -> `"already merged via #1932; close the issue"` and `#1912 a6` -> `"already merged via #1933; close the issue"`, classified `old_bug_loose_requeue_loop` past `MAX_LOOSE_REQUEUES = 3`).
- `2026-12-06` full-candidate-pool pre-start replay (pool up to `87` competing tickets): `20/21` raw (`20/20` = `100.0%` journal-complete starts; `0` false missing-type starts; exact refusal reason asserted for `#2094 a3` -> `"already merged via #2102; close the issue"`, classified `old_harness_unlogged_restart_comment`).
- `2026-12-06` chronological pass-by-pass liveness replay over `94` real journal pass boundaries (`03:00Z..14:00Z`, all `31` Stage-2 loose-merged missing-type tickets `#1992..#2087` plus `#1964` = `32` total):
  - Old harness (`~/.local/state/harness-loop/drive.log`): `709` repeated `refused: missing type label` refusals (`708` across the 31 Stage-2 tickets + `1` on `#1964`), `0` parked.
  - `coordinator/v2/start.py`: `refused_once: 32/32` (`1` `start_refused` log per ticket), `parked_once: 32/32`, `parked_on_3rd_pass: 32/32` (`park_pass - first_refusal_pass == 2`, `stage:parked` label + comment naming `"missing type label"`), `post_park_events_total: 0`.
