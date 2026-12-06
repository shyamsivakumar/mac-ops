# MO-2113 (MO-2104 / FR5) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`a091ec821f1ae348258ad2fcc8a64de790506e21`)

Command:
```
python3 -m unittest tests.test_v2_fix_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_fix_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_fix_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_fix_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2113-v2-fix`

Command:
```
python3 -m unittest tests.test_v2_fix_proof -v
```

Output (exit 0):
```
test_pure_stdlib_only_no_io (tests.test_v2_fix_proof.V2FixConstraintsTests) ... ok
test_mid_wait_state_changes_full_lifecycle (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_minor_only_and_no_open_findings_rules (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_multi_value_interleaved_prs_heads_and_repos (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_owned_recut_split_and_repo_access_blocks (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_round_cap_waiver_and_extension (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_send_fix_brief_skips_minors_and_accepts_all_input_shapes (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_unknown_event_shapes_bad_input_and_partial_failure (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_replay_2026_12_05_agreement_and_lifecycle (tests.test_v2_fix_proof.V2FixReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 9 tests in 3.155s

OK
```

## 3. 2026-12-05 Journal Replay Agreement & Differences

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`4,071` rows on UTC `2026-12-05`, replayed with cumulative PR history up to each failed head's decision point; excluding `31` leaked selftest fixture heads with `thread="gate"`).

- **Automated-fix repos (`shyamsivakumar/alpha-agent`)**: **`13 / 13` (`100.00%`)** exact agreement (`4` `failed_gate` sends, `4` `round_cap_waived` sends, `5` `round_cap` give-ups; `0` mismatches; `0` unknown event shapes).
- **Pure journal replay across all repos (no external `tickets.json`)**: **`46 / 49` (`93.88%`)** agreement (`29` `owned_by_live_builder` waits, `9` `round_cap` give-ups, `8` `send-fix` sends; `0` unknown event shapes).
- **With `build="here"` on `shyamsivakumar/mac-ops` (matching `tickets.json`)**: **`49 / 49` (`100.00%`)** exact agreement (`8` non-empty findings briefs verified; `0` unknown event shapes).
- **Real mid-wait lifecycle witness (`alpha-agent#761@c59a9687`)**: `send-fix` (`failed_gate`) -> `wait` (`fix_in_flight`) after `fix_sent` `#21207` -> `send-fix` (`dropped_retry`) after `dropped` `#21207` -> `wait` (`fix_in_flight`) after retry `fix_sent` `#21208`.

### Differences in pure-journal replay (3 / 49)

| Repo | PR | Head | Old harness | Pure v2 | Class | Reason |
| --- | --- | --- | --- | --- | --- | --- |
| `shyamsivakumar/mac-ops` | 1918 | `bffaa9d6d4984d2c4509dd608f154d701e2512f5` | `wait` (merged on FAIL) | `send-fix` (`failed_gate`) | `build_here_loose_merge` | `mac-ops` has `build: "here"` in `tickets.json` and loose-merged on FAIL 2m later without emitting `fix_skipped_owned`; passing `build="here"` on `pr` (or reading after `merged`) returns `wait`. |
| `shyamsivakumar/mac-ops` | 1919 | `e4ea3fcfcc1e319cebfa655f83772884bde2f6ce` | `wait` (merged on FAIL) | `send-fix` (`failed_gate`) | `build_here_loose_merge` | Same as `#1918`: `build: "here"` + loose-merge on FAIL 5m later. |
| `shyamsivakumar/mac-ops` | 1920 | `14d1271fe945148f8d7a0f5107041068248327f4` | `wait` (merged on FAIL) | `send-fix` (`failed_gate`) | `build_here_loose_merge` | Same as `#1918`: `build: "here"` + loose-merge on FAIL 2m later. |
