# MO-2098 / #2100 Proof Runs

Proof command: `python3 -m unittest tests.test_v2_land_replay_proof`

## Red on `origin/main` (`a091ec821f1ae348258ad2fcc8a64de790506e21`)

```text
$ python3 -m unittest tests.test_v2_land_replay_proof
E
======================================================================
ERROR: test_v2_land_replay_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_land_replay_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_land_replay_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Green on branch `mo2100-v2-land-decide`

```text
$ python3 -m unittest -v tests.test_v2_land_replay_proof
test_size_and_no_io_constraints (tests.test_v2_land_replay_proof.V2LandConstraintsTests) ... ok
test_loose_merge_requeue_cannot_start_and_cap_redo (tests.test_v2_land_replay_proof.V2LandPolicyTests) ... ok
test_merge_only_on_reviewed_head_and_base_pinning (tests.test_v2_land_replay_proof.V2LandPolicyTests) ... ok
test_mid_wait_state_changes_intent_hold_round_cap_and_split (tests.test_v2_land_replay_proof.V2LandPolicyTests) ... ok
test_multi_value_interleaved_prs_heads_and_repos (tests.test_v2_land_replay_proof.V2LandPolicyTests) ... ok
test_partial_pr_keeps_ticket_open_and_full_pass_closes (tests.test_v2_land_replay_proof.V2LandPolicyTests) ... ok
test_unplaceable_events_bad_input_and_partial_failure (tests.test_v2_land_replay_proof.V2LandPolicyTests) ... ok
test_replay_2026_12_05_meets_99_percent_agreement (tests.test_v2_land_replay_proof.V2LandReplay20261205Tests) ... ok
test_dec_2026_journal_has_no_real_zero_witness_merge (tests.test_v2_land_replay_proof.V2LandZeroWitnessTests) ... ok
test_failure_paths_checked_mention_is_not_a_finding (tests.test_v2_land_replay_proof.V2LandZeroWitnessTests) ... ok
test_zero_witness_finding_holds_whatever_verdict_says (tests.test_v2_land_replay_proof.V2LandZeroWitnessTests) ... ok

----------------------------------------------------------------------
Ran 11 tests in 1.679s

OK
```

## 2026-12-05 Replay Agreement and Mismatches (non-circular pre-action prefixes)

Source journal: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`4,071` UTC `2026-12-05` rows; `0` unknown event shapes).

- **Real PRs with a journaled gate verdict (pre-merge prefix strictly before `merge_intent`/`merged`)**: **49 / 49 (100.00%)** (`32` PASS merges, `11` loose FAIL merges on ticketed `mac-ops` PRs, `4` `round_cap` holds, `2` non-loose FAIL waits).
- **Ticket-close PRs (pre-close prefix strictly before `ticket_closed`)**: **4 / 4 (100.00%)** (`alpha-agent#751, #754`, `mac-ops#1927, #1936`).
- **Intermediate FAIL heads on non-loose repos (`alpha-agent`)**: **13 / 13 (100.00%)** (0 premature merges).
- **Mid-flight gate running prefixes**: **53 / 53 (100.00%)** (`wait`).
- **All real harness-touched PRs (including 4 `path=harness` merges with no journaled `gate_verdict`)**: **49 / 53 (92.45%)**; all 4 mismatches classified as `old_bug_unlogged_harness_verdict` (`drive.py` read the gate thread directly and merged without journaling `gate_verdict`):
  1. `shyamsivakumar/mac-ops#1923`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
  2. `shyamsivakumar/mac-ops#1926`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
  3. `shyamsivakumar/mac-ops#1931`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
  4. `shyamsivakumar/mac-ops#1935`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
- **Zero-witness merge audit across Dec 2026 through 2026-12-06**: **662 / 662** merged heads checked, **0** zero-witness holds.
