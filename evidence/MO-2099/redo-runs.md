# MO-2099 (MO-2097) Empirical Proof Runs

## 1. Original red baseline on `589f16892e9ecff697a23a88e3e5faaf9d08b3c2` (prior attempt)

Command:
```
python3 -m unittest tests.test_v2_gate_replay_proof
```

Output (exit 1):
```
ModuleNotFoundError: No module named 'tests.test_v2_gate_replay_proof'
```

## 2. Redo red baseline on `origin/main` (`a091ec821f1ae348258ad2fcc8a64de790506e21`) for F1 & F2

Running Astra's F2 failing test (`FixVendorTest.test_fix_author_vendor`), bare-verdict refusal check (`gate_verdict` with only `data={"verdict": "FAIL"}`), and blocking `gate_finding` check against `origin/main`'s `coordinator/v2/gate.py` failed with `AssertionError` (exit 1):
```
test_bare_verdict_label_not_echoed (__main__.RedBaselineTests) ... FAIL
test_blocking_gate_finding_yields_fail (__main__.RedBaselineTests) ... FAIL
test_fix_author_vendor (__main__.RedBaselineTests) ... FAIL

AssertionError: 'FAIL' != 'none'
AssertionError: 'none' != 'FAIL'
AssertionError: Tuples differ: () != ('same_vendor',)

Ran 3 tests in 0.001s
FAILED (failures=3)
```

## 3. Green run on branch `mo2099-v2-gate-redo`

Command:
```
python3 -m unittest -v tests.test_v2_gate_replay_proof
```

Output (exit 0):
```
test_size_and_stdlib_only_constraints (tests.test_v2_gate_replay_proof.V2GateConstraintsTests) ... ok
test_bare_verdict_not_echoed_and_gate_finding_evidence (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_base_pinning_branch_and_sha (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_fix_and_continue_author_vendor_independence (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_full_reply_no_truncation_and_fenced_spoof_rejected (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_mid_wait_state_changes_and_split (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_minor_only_pass_and_conflict_split (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_multi_value_interleaved_heads_and_repos (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_reviewer_independence_by_thread_and_vendor (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_unknown_event_shapes_bad_input_and_partial_failure (tests.test_v2_gate_replay_proof.V2GatePolicyTests) ... ok
test_replay_2026_12_05_meets_99_percent_agreement (tests.test_v2_gate_replay_proof.V2GateReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 11 tests in 2.986s

OK
```

Also verified under isolated temp `HOME=/tmp/v2-gate-empty-home`: `Ran 11 tests in 2.772s OK`.

## 4. 2026-12-05 Non-Circular Replay Agreement & Mismatch List

Sources (all opened strictly read-only):
- Journal: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (UTC date `2026-12-05`: `4,071` rows).
- Independent raw reviewer transcripts: `~/.t3/userdata/statev2.sqlite` (`79` T3 threads) + `~/Code/coordinator/queue/orb-projects.json` (`2` runner threads `runner:515c2bb8...`, `runner:b434df81...`).

### A. Independent raw-transcript replay (ZERO `gate_verdict` and ZERO `gate_finding` rows in input)

All `gate_verdict` and `gate_finding` rows are stripped from the input stream (`input_verdict_rows = 0`, `input_finding_rows = 0`). For every launched gate thread (`event="launched", kind="gate"`), the raw assistant reply, reviewer model, and worktree `baseRef` are read independently from `statev2.sqlite` / `orb-projects.json` and emitted as v2 `gate` events with no `verdict` key. Ground truth is the old harness's recorded `gate_verdict` outcome for the `81` launched production `(repo, pr, head)` keys (`32 PASS`, `49 FAIL`).

- **Launched production `(repo, pr, head)` gate outcomes**: **`81 / 81` (`100.00%`)** agreement (`81 / 81` transcripts found; `0` mismatches; `0` unknown event shapes).
- **Base-SHA-pinned replay** (`base=recorded_base_sha`, checked against worktree `baseRef` from `statev2.sqlite`): **`61 / 61` (`100.00%`)**.
- **Mid-flight `running` prefix check** (stream prefix up to `launched` before the `gate` reply): **`81 / 81` (`100.00%`)**.

### B. Journal-only stripped-verdict replay (ZERO `data["verdict"]` labels in input)

All `gate_verdict` rows without reply lines (all `49` FAIL rows) are dropped, and `data["verdict"]` is removed from every remaining `gate_verdict` row (`stripped_verdict_labels = 0`). FAIL outcomes come strictly from `gate_finding` events; PASS outcomes come strictly from `parse_reply(data["lines"], head)`. In addition, `coordinator/v2/gate.py` structurally ignores bare `data["verdict"]` labels when reply text is absent.

- **Launched production `(repo, pr, head)` gate outcomes**: **`81 / 81` (`100.00%`)** agreement (`0` mismatches; `0` unknown shapes).
- **Base-pinned replay** (`base=recorded_base`): **`81 / 81` (`100.00%`)**.
- **Multi-day sanity check (`2026-12-03` .. `2026-12-06`)**:
  - `2026-12-03`: independent `115/115` (`100.00%`), journal-stripped `115/115` (`100.00%`)
  - `2026-12-04`: independent `175/177` (`98.87%`, 176/177 transcripts), journal-stripped `177/177` (`100.00%`). Both independent disagreements classified:
    - `digitized/Concerning#128` (`d4d5cfc44aa40958f43bd0324891026cc8f1a839`): old `FAIL`, v2 `none` (`missing_transcript` — `runner:3799e60b...` in `orb-projects.json` has no cached `gateReport`; explains the 1 missing transcript; journal-stripped replay matches `FAIL` via `gate_finding`).
    - `shyamsivakumar/mac-ops#1811` (`ae29b12fe42ca3f58edba014ce82a853af9c7f06`): old `FAIL`, v2 `SPLIT` (`second_gate_disagreement` — two launched gate threads reviewed the same head: `mcp:launch:48687a29...` emitted `FAIL` and `mcp:launch:6c8d12f2...` emitted `PASS`, while the old harness only recorded the first `FAIL`; not caused by a missing transcript).
  - `2026-12-05`: independent `81/81` (`100.00%`, `ambiguous_transcripts=0`, `unexplained_unlaunched=0`), journal-stripped `81/81` (`100.00%`)
  - `2026-12-06`: independent `86/86` (`100.00%`), journal-stripped `86/86` (`100.00%`)

### C. Unfiltered `gate_verdict` population on 2026-12-05 (including leaked selftest fixtures)

Between `2026-12-05T05:18:47.755Z` and `2026-12-05T05:19:05.989Z` (`18.23s`), an unisolated `coordinator/overnight/selftest.py` run wrote `37` synthetic `gate_verdict` rows (`32` unique keys, ZERO `launched` events, dummy `thread="gate"`, dummy heads `a*40..d*40`, synthetic PR numbers `20..51`) directly into `events-2026-12.jsonl`. Including those `32` unlaunched synthetic keys gives `108 / 113` (`95.58%`) under stripped-verdict journal replay, with all `5` mismatches listed and classified below:

| Repo | PR | Head | Old last | v2 verdict | Class | Reason |
| --- | --- | --- | --- | --- | --- | --- |
| `shyamsivakumar/mac-ops` | 20 | `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` | `PASS` | `FAIL` | `leaked_selftest_fixture` | Unlaunched `thread="gate"` emitted `gate_finding` (`finding\nVERDICT: FAIL`) then 3x stub `PASS` (`lines="VERDICT: PASS"`, missing `CHECK: PASS <head>` and `PROVIDES: PASS <head>`); v2 rejects incomplete PASS and keeps `FAIL`. |
| `shyamsivakumar/mac-ops` | 20 | `dddddddddddddddddddddddddddddddddddddddd` | `PASS` | `FAIL` | `leaked_selftest_fixture` | Unlaunched `thread="gate"` emitted `gate_finding` (`finding\nVERDICT: FAIL`) then stub `PASS` (`lines="VERDICT: PASS"`, missing `CHECK: PASS <head>` and `PROVIDES: PASS <head>`); v2 rejects incomplete PASS and keeps `FAIL`. |
| `shyamsivakumar/mac-ops` | 42 | `cccccccccccccccccccccccccccccccccccccccc` | `FAIL` | `none` | `leaked_selftest_fixture` | Unlaunched `thread="gate"` emitted unparsed `gate_finding` with no `VERDICT:` line (`CHECK: PASS c*40\nOpen critical or major findings: none`); without echoing bare `data["verdict"]`, v2 refuses to guess a verdict and returns `none`. |
| `shyamsivakumar/mac-ops` | 43 | `cccccccccccccccccccccccccccccccccccccccc` | `FAIL` | `SPLIT` | `leaked_selftest_fixture` | Unlaunched `thread="gate"` emitted unparsed `gate_finding` with contradicting `CHECK: PASS c*40` and `CHECK: FAIL c*40`; without echoing bare `data["verdict"]`, `parse_reply` detects `CONFLICT` and returns `SPLIT`. |
| `shyamsivakumar/strategy-replay-workbench` | 20 | `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` | `PASS` | `none` | `leaked_selftest_fixture` | Unlaunched `thread="gate"` emitted 2x stub `PASS` (`lines="VERDICT: PASS"`, missing `CHECK: PASS <head>` and `PROVIDES: PASS <head>`); v2 rejects incomplete PASS and returns `none`. |
