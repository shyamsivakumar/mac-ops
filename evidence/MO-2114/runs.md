# MO-2114 (MO-2105) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`0304adf145de7dcb7ae675873d29810e46fa4eaf`)

Command:
```
python3 -m unittest tests.test_v2_reap_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_reap_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_reap_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_reap_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2114-v2-reap` (after cross-vendor self-review fixes)

### Full run (sanitized fixture + live December journal)
```
$ python3 -m unittest -v tests.test_v2_reap_proof
test_pure_stdlib_only_and_zero_io (tests.test_v2_reap_proof.V2ReapConstraintsTests) ... ok
test_bad_inputs_overflow_missing_status_and_view_roundtrip (tests.test_v2_reap_proof.V2ReapPolicyAndSafetyTests) ... ok
test_dead_attempt_never_frees_newer_attempts_claim_raw_and_views (tests.test_v2_reap_proof.V2ReapPolicyAndSafetyTests) ... ok
test_distinct_attempts_on_reused_thread_stay_separate (tests.test_v2_reap_proof.V2ReapPolicyAndSafetyTests) ... ok
test_head_progression_short_sha_reopen_round_cap_and_chronology (tests.test_v2_reap_proof.V2ReapPolicyAndSafetyTests) ... ok
test_merged_vs_partial_merged_interval_and_legacy_owner_pr (tests.test_v2_reap_proof.V2ReapPolicyAndSafetyTests) ... ok
test_no_progress_verified_learned_timeout_and_deduped_loop_counts (tests.test_v2_reap_proof.V2ReapPolicyAndSafetyTests) ... ok
test_partial_append_run_reaped_and_old_attempt_reap_generation (tests.test_v2_reap_proof.V2ReapPolicyAndSafetyTests) ... ok
test_optional_full_private_december_journal_replay (tests.test_v2_reap_proof.V2ReapReplayTests) ... ok
test_sanitized_2026_12_05_fixture_replay_exact_timing_sets_and_sensitivity (tests.test_v2_reap_proof.V2ReapReplayTests) ... ok

Ran 10 tests in 6.168s
OK
```

### Clean checkout / isolated HOME run (uses committed `evidence/MO-2114/replay-fixture-2026-12-05.jsonl`)
```
$ HOME=/tmp/mo2114-empty-home python3 -m unittest -v tests.test_v2_reap_proof
Ran 10 tests in 1.120s
OK (skipped=1)
```

## 3. 2026-12-05 Journal Replay vs Old Harness

Fixtures:
- Committed sanitized replay fixture: [evidence/MO-2114/replay-fixture-2026-12-05.jsonl](evidence/MO-2114/replay-fixture-2026-12-05.jsonl) (`794` sanitized rows, `0` unknown shapes, zero host paths).
- Full live December journal: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`40,029` rows parsed with `0` unknown shapes; `4,071` rows on UTC `2026-12-05`).

| Category | Run / Claims on 2026-12-05 | Old harness action & time (UTC) | `reap.dead` action & time (UTC) | Match |
| --- | --- | --- | --- | --- |
| Turn-cap / No-progress (1/2) | `tnr:tf2` (launched `07:46:26`) | `turn_cap.py` cap hit `09:42Z`; `coordq` interrupted `10:53:05` | `no_progress` / `backstop_timeout` at `10:02Z` (`> 8100s`) | Within 21m of cap hit, 51m before coordq |
| Turn-cap / No-progress (2/2) | `fix:shyamsivakumar/alpha-agent#763:ae3687a1...` (launched `07:44:28`) | `turn_cap.py` cap hit `09:42Z`; `coordq` interrupted `10:53:05` | `superseded`/`head_moved` at `08:19Z` (+5m after new head `81212280`); `no_progress`/`backstop_timeout` at `10:00Z` | Early superseded + exact backstop |
| Finished without PR (1/2) | `ticket:shyamsivakumar/mac-ops#1913:a1` (ended `20:27:14`, no PR) | `attempt_ended(failed, "idle after one nudge: fresh relaunch")` at `20:33:52` | `finished_no_pr` / `finished_without_pr` + claim `8ff83554` (`run_reaped`) at `20:34:37` | +45s vs old harness |
| Finished without PR (2/2) | `ticket:shyamsivakumar/mac-ops#1911:a3` (ended `21:23:14`, partial PR #1924 merged `21:24:33`) | `attempt_ended(failed, "idle after one nudge: fresh relaunch")` at `21:35:56` | `finished_no_pr` / `finished_without_pr` at `21:32Z` | -4.0m vs old harness |
| Retry / drop loops (4/4) | `alpha-agent#761` (`c59a9687` AND `111422bb`), `#756` (`2defa9ad`), `#731` (`6ab5d881`) | Retried 5-16x and dropped 5-12x per head | `looping` / `retry_loop` (`action="park"`) verified per exact head SHA (`06:10Z`, `07:03Z`, `20:44Z`, `20:58Z`) | 4 / 4 caught |
| Claim release: `pr_merged` | All 2026-12-05 `pr_merged` claim releases | `15` releases (4 within `<10s` of `merged`, incl. `pr=1925` 1s before `partial_merged`) | `11 / 15` at exact old timestamp + `4 / 15` after `PARTIAL_MERGE_GRACE=10s` (`15 / 15` total, eliminating the `partial_merged` race) | 15 / 15 |
| Claim release: `thread_completed` | All 2026-12-05 `thread_completed` claim releases | `15` releases | `15 / 15` (`100%`) matched as `thread_completed` | 15 / 15 |
| Claim release: `lease_expired` | All 2026-12-01..05 `lease_expired` claim releases | `24` releases | `24 / 24` (`100%`) matched as `lease_expired` | 24 / 24 |
| False-positive check | All 164 normally-completed 2026-12-05 runs | Completed cleanly | `0 / 164` falsely flagged as `no_progress`, `looping`, or `finished_no_pr` | 0 / 164 FP |
| Fixed-point & sensitivity | EOD + `plan.events` (with identical `stall_ticks`); disabling `BACKSTOP_SECONDS` / `LOOP_FAILURE_CAP` | N/A | `0` runs, `0` claims on second pass; disabling rules fails assertions | Verified |
