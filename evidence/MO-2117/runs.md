# Empirical proof runs for MO-2108 / #2117 (`coordinator/v2/start.py`, FR10)

## Baseline RED run on `origin/main` (`0304adf145de7dcb7ae675873d29810e46fa4eaf`)

Note: baseline red check is identical on `e7cc4ecb48704547e6beabf5304e7a3b3ade5e25` (missing-module check matching ticket's expected red signature `(No module named|ModuleNotFoundError|AttributeError|AssertionError|ImportError)`).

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

## GREEN run on branch `mo2117-v2-start`

```text
$ python3 -m unittest -v tests.test_v2_start_proof
test_stdlib_only_and_zero_io (tests.test_v2_start_proof.V2StartConstraintsTests) ... ok
test_failure_path_bad_input_and_unknown_event_shapes (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_failure_path_mid_wait_state_change (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_failure_path_multi_value_interleaved_stream (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_failure_path_partial_failure (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_liveness_dedupe_and_park_once_after_three_passes (tests.test_v2_start_proof.V2StartLivenessAndFailurePathsTests) ... ok
test_replay_2026_12_05_and_2026_12_06_starts_and_31_loose_merged_parked_once (tests.test_v2_start_proof.V2StartReplayTests) ... ok
test_blockers_approval_and_single_blocker_stacking (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_claim_overlap_narrowing_expiry_batch_and_hot_files (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_labels_hold_closed_and_key_rules (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_load_slots_paused_active_and_attempt_cap (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_pull_guard_open_merged_partial_docs_only_restart_and_loose (tests.test_v2_start_proof.V2StartRulesTests) ... ok
test_template_completeness_canonical_headings_and_labels (tests.test_v2_start_proof.V2StartRulesTests) ... ok

----------------------------------------------------------------------
Ran 13 tests in 9.378s

OK
```

## Replay summary (`~/.local/state/coordinator/journal/events-2026-12.jsonl`)

- Full December journal rows scanned: `40,266` (`unknown_shapes: 0`)
- `2026-12-05` strictly pre-start `ticket_started` replay: `14/16` raw (`14/14` = `100.0%` valid starts; only 2 differences are `#1912` attempts `a5`/`a6`, classified `old_bug_loose_requeue_loop` past `MAX_LOOSE_REQUEUES = 3` — the exact bug fixed in `drive.py:205`)
- `2026-12-06` strictly pre-start `ticket_started` replay: `20/21` raw (`20/20` = `100.0%` journal-complete starts; only 1 difference is `#2094` attempt `a3`, classified `old_harness_unlogged_restart_comment` after `#2102` merged without a journaled restart event)
- `2026-12-06` liveness replay (all `32` FAIL-merged missing-type tickets, including all `31` Stage-2 loose-merged tickets `#1992..#2087` plus `#1964`, across 15 consecutive passes):
  - Old harness (`~/.local/state/harness-loop/drive.log`): `709` repeated `refused: missing type label` refusals (`708` across the 31 Stage-2 tickets + `1` on `#1964`), `0` parked
  - `coordinator/v2/start.py`: `32` total `start_refused` logs (1 per ticket, logged on pass 1 only), `32` total `ParkAction`s (1 per ticket, parked on pass 3 with `stage:parked` label and comment naming `"missing type label"`), `0` events/retries on pass 2 and passes `4..15` (`pass_events: {1: 32, 2: 0, 3: 32, 4..15: 0}`)
