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
test_mid_wait_state_changes_and_reused_thread_resend (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_minor_only_and_partial_finding_reconciled_with_reply (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_multi_value_interleaved_prs_heads_and_repos (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_owned_recut_split_and_repo_access_blocks (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_round_cap_waiver_extension_and_interrupted_findings_not_counted (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_send_fix_brief_skips_minors_and_accepts_all_input_shapes (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_unknown_event_shapes_unhashable_fields_and_head_protection (tests.test_v2_fix_proof.V2FixPolicyTests) ... ok
test_replay_2026_12_05_non_circular_agreement_and_lifecycle (tests.test_v2_fix_proof.V2FixReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 9 tests in 1.483s

OK
```

## 3. Strictly Non-Circular 2026-12-05 Journal Replay Agreement & Differences

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`4,071` UTC 2026-12-05 rows; `39,747` full-month rows scanned with `0` unknown shapes; `49` real failed heads excluding `31` leaked selftest fixture heads with `thread="gate"`).

To guarantee zero circularity, the replay cuts each PR's input stream **strictly at `gate_verdict`** (never feeding any post-verdict `round_cap`, `fix_skipped_owned`, `gate_cap_waived`, `fix_sent`, or `merged` receipt into `fix.decide`), and with `strip_receipts=True` strips **all** prior `round_cap` and `fix_skipped_owned` receipts across the PR's entire history so round counts are derived solely from distinct completed failed heads and fix sends:

- **Zero-receipt replay with `build="here"` on `shyamsivakumar/mac-ops` (matching `tickets.json`)**: **`48 / 49` (`97.96%`)** completely independent agreement (`7` non-empty findings briefs verified for blocking finding text and path; `0` unknown event shapes).
- **Automated-fix repos (`shyamsivakumar/alpha-agent`) strictly pre-receipt**: **`12 / 13` (`92.31%`)** purely from pre-verdict journal events (`13 / 13` when `gate:keep-fixing` label is passed on `pr`).
- **Pure journal without repo `build="here"` config (strictly pre-verdict cut)**: **`30 / 49` (`61.22%`)** (`18` `mac-ops` heads lacked a pre-verdict `fix_skipped_owned` event because `build="here"` lives in `tickets.json`, plus the `1` `alpha-agent#731@2fc16dac` post-verdict waiver).
- **Real mid-wait dropped-retry lifecycle (`alpha-agent#761@c59a9687`)**: `send-fix` (`failed_gate`) -> `wait` (`fix_in_flight`) after `fix_sent` `#21207` -> `send-fix` (`dropped_retry`) after `dropped` `#21207` -> `wait` (`fix_in_flight`) after retry `fix_sent` `#21208`.

### Differences in zero-receipt replay (1 / 49)

| Repo | PR | Head | Old harness | v2 pre-verdict | Class | Reason |
| --- | --- | --- | --- | --- | --- | --- |
| `shyamsivakumar/alpha-agent` | 731 | `2fc16dac8f2064d1cc2be87696a42a1e2dc4e780` | `send-fix` | `give-up` (`round_cap`, rounds=10) | `waiver_logged_after_verdict` | PR `#731` carried GitHub label `gate:keep-fixing`, but the old harness emitted `gate_cap_waived` on `2fc16dac` immediately *after* `gate_verdict` (`21:34:37`); passing `labels=[{"name": "gate:keep-fixing"}]` on `pr` (or including the waiver) returns `send-fix` (`round_cap_waived`). |
