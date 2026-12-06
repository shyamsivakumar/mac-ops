# MO-2099 (MO-2097) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`589f16892e9ecff697a23a88e3e5faaf9d08b3c2`)

Command:
```
python3 -m unittest tests.test_v2_gate_replay_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_gate_replay_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_gate_replay_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_gate_replay_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2099-v2-gate-verdict`

Command:
```
python3 -m unittest -v tests.test_v2_gate_replay_proof
```

Output (exit 0):
```
test_size_and_stdlib_only_constraints (tests.test_v2_gate_replay_proof.V2GateConstraintsTests) ... ok
test_base_pinning_branch_and_sha (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_full_reply_no_truncation_and_fenced_spoof_rejected (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_mid_wait_state_changes_and_split (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_minor_only_pass_and_conflict_split (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_multi_value_interleaved_heads_and_repos (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_reviewer_independence_by_thread_and_vendor (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_unknown_event_shapes_bad_input_and_partial_failure (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_replay_2026_12_05_meets_99_percent_agreement (tests.test_v2_gate_replay_proof.V2GateReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 9 tests in 1.855s

OK
```

## 3. 2026-12-05 Journal Replay Agreement & Mismatch List

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (UTC date `2026-12-05`: `4,071` journal rows).

- **Real production `(repo, pr, head)` gate outcomes**: **`81 / 81` (`100.00%`)** agreement (32 PASS, 49 FAIL; `0` mismatches; `0` unknown event shapes).
- **Base-pinned replay on all real outcomes** (`base=recorded_base`): **`81 / 81` (`100.00%`)**.
- **Mid-flight `running` prefix check** (replaying journal prefix up to `launched` before verdict): **`81 / 81` (`100.00%`)**.
- **Multi-day real production sanity check (`2026-12-03` .. `2026-12-06`)**: `354 / 354` (`100.00%`: 115/115 on 12-03, 177/177 on 12-04, 81/81 on 12-05, 81/81 on 12-06).

### Raw unfiltered `gate_verdict` rows (including leaked selftest fixtures)

Between `2026-12-05T05:18:47Z` and `2026-12-05T05:19:05Z` (`18.2s`), an unisolated test run wrote `37` synthetic `gate_verdict` rows (`32` unique keys) with `thread="gate"` and dummy heads `a*40..d*40` directly into `events-2026-12.jsonl`. Including those `32` synthetic keys gives `110 / 113` (`97.35%`), with all `3` mismatches listed below:

| Repo | PR | Head | Old last | v2 verdict | Class | Reason |
| --- | --- | --- | --- | --- | --- | --- |
| `shyamsivakumar/mac-ops` | 20 | `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` | `PASS` | `FAIL` | `leaked_selftest_fixture` | `thread="gate"` emitted `FAIL` then 3x stub `PASS` (`lines="VERDICT: PASS"` missing `CHECK: PASS <head>` and `PROVIDES: PASS <head>`); v2 rejects incomplete PASS and keeps `FAIL`. |
| `shyamsivakumar/mac-ops` | 20 | `dddddddddddddddddddddddddddddddddddddddd` | `PASS` | `FAIL` | `leaked_selftest_fixture` | `thread="gate"` emitted `FAIL` then stub `PASS` (`lines="VERDICT: PASS"` missing `CHECK: PASS <head>` and `PROVIDES: PASS <head>`); v2 rejects incomplete PASS and keeps `FAIL`. |
| `shyamsivakumar/strategy-replay-workbench` | 20 | `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` | `PASS` | `none` | `leaked_selftest_fixture` | `thread="gate"` emitted 2x stub `PASS` (`lines="VERDICT: PASS"` missing `CHECK: PASS <head>` and `PROVIDES: PASS <head>`); v2 rejects incomplete PASS and returns `none`. |
