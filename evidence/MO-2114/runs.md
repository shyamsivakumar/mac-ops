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

## 2. Green run on branch `mo2114-v2-reap`

Command:
```
python3 -m unittest -v tests.test_v2_reap_proof
```

Output (exit 0):
```
test_pure_stdlib_only_and_zero_io (tests.test_v2_reap_proof.V2ReapConstraintsTests) ... ok
test_bad_inputs_unknown_shapes_and_partial_failure (tests.test_v2_reap_proof.V2ReapPolicyTests) ... ok
test_looping_retry_round_cap_relaunch_cap_stall_and_early_end (tests.test_v2_reap_proof.V2ReapPolicyTests) ... ok
test_mid_wait_state_changes_partial_merge_and_journal_views (tests.test_v2_reap_proof.V2ReapPolicyTests) ... ok
test_multi_value_interleaved_repos_prs_and_claims (tests.test_v2_reap_proof.V2ReapPolicyTests) ... ok
test_no_progress_turn_cap_silence_backstop_pause_and_exemptions (tests.test_v2_reap_proof.V2ReapPolicyTests) ... ok
test_replay_2026_12_05_flags_old_harness_releases_and_claims (tests.test_v2_reap_proof.V2ReapReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 4.092s

OK
```

## 3. 2026-12-05 Journal Replay vs Old Harness

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`40,029` December rows parsed with `0` unknown shapes; `4,071` rows on UTC `2026-12-05`).

| Category | Run / Claims on 2026-12-05 | Old harness action & time (UTC) | `reap.dead` action & time (UTC) | Match |
| --- | --- | --- | --- | --- |
| Turn-cap / No-progress (1/2) | `tnr:tf2` (launched `07:46:26`) | `turn_cap.py` cap hit `09:42Z`; `coordq` interrupted `10:53:05` | `no_progress` / `backstop_timeout` at `10:01:26` (`> 8100s`) | Exact window (+19m from cap hit, -52m from coordq) |
| Turn-cap / No-progress (2/2) | `fix:shyamsivakumar/alpha-agent#763:ae3687a1...` (launched `07:44:28`) | `turn_cap.py` cap hit `09:42Z`; `coordq` interrupted `10:53:05` | `superseded`/`head_moved` at `08:18:15` (+5m after new head `81212280`); `no_progress`/`backstop_timeout` at `09:59:28` | Caught early + exact backstop |
| Finished without PR (1/2) | `ticket:shyamsivakumar/mac-ops#1913:a1` (ended `20:27:14`, no PR) | `attempt_ended(failed, "idle after one nudge: fresh relaunch")` at `20:33:52` | `finished_no_pr` / `finished_without_pr` + claim `8ff83554` (`run_reaped`) at `20:34:37` | +45s vs old harness |
| Finished without PR (2/2) | `ticket:shyamsivakumar/mac-ops#1911:a3` (ended `21:23:14`, partial PR #1924 merged `21:24:33`) | `attempt_ended(failed, "idle after one nudge: fresh relaunch")` at `21:35:56` | `finished_no_pr` / `finished_without_pr` at `21:31:56` | -4.0m vs old harness |
| Retry / drop loops (4/4) | `alpha-agent#761` (`c59a9687`, `111422bb`), `#756` (`2defa9ad`), `#731` (`6ab5d881`) | Retried 5-16x and dropped 5-12x per head | `looping` / `retry_loop` (`action="park"`) on 3rd failure (`06:10Z`, `07:03Z`, `20:44Z`, `20:58Z`) | 4 / 4 caught |
| Claim release: `pr_merged` | All 2026-12-05 `pr_merged` claim releases | `15` releases | `15 / 15` (`100%`) matched as `pr_merged` | 15 / 15 |
| Claim release: `thread_completed` | All 2026-12-05 `thread_completed` claim releases | `15` releases | `15 / 15` (`100%`) matched as `thread_completed` | 15 / 15 |
| Claim release: `lease_expired` | All 2026-12-01..05 `lease_expired` claim releases | `24` releases | `24 / 24` (`100%`) matched as `lease_expired` | 24 / 24 |
| False-positive check | All 164 normally-completed 2026-12-05 runs | Completed cleanly | `0 / 164` falsely cut as `no_progress` | 0 / 164 FP |
| Fixed-point convergence | EOD 2026-12-05 + `plan.events` re-fed to `reap.dead` | N/A | `0` runs, `0` claims on second pass | Converges in 1 pass |
