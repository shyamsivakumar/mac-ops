# MO-2109 (MO-2101) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`a091ec821f1ae348258ad2fcc8a64de790506e21`)

Command:
```
python3 -m unittest tests.test_v2_journal_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_journal_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_journal_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_journal_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2109-v2-journal` (after self-review fixes)

Command:
```
python3 -m unittest -v tests.test_v2_journal_proof
```

Output (exit 0):
```
test_stdlib_only_and_no_write_io (tests.test_v2_journal_proof.V2JournalConstraintsTests) ... ok
test_bad_inputs_unknown_shapes_and_partial_failure (tests.test_v2_journal_proof.V2JournalFR1AndStateTests) ... ok
test_fr1_record_merge_dedup_and_validation (tests.test_v2_journal_proof.V2JournalFR1AndStateTests) ... ok
test_mid_wait_state_changes_all_views (tests.test_v2_journal_proof.V2JournalFR1AndStateTests) ... ok
test_multi_file_directory_chronological_sort_and_window (tests.test_v2_journal_proof.V2JournalFR1AndStateTests) ... ok
test_pr_head_update_invalidates_gate_and_ignores_stale_verdict (tests.test_v2_journal_proof.V2JournalFR1AndStateTests) ... ok
test_run_coalescing_late_attempt_and_requeued_decision (tests.test_v2_journal_proof.V2JournalFR1AndStateTests) ... ok
test_typed_event_mapping_and_gate_interop (tests.test_v2_journal_proof.V2JournalFR1AndStateTests) ... ok
test_replay_2026_12_05_matches_github_and_old_harness (tests.test_v2_journal_proof.V2JournalReplayRealTests) ... ok

----------------------------------------------------------------------
Ran 9 tests in 2.183s

OK
```

## 3. 2026-12-05 Journal Replay vs GitHub & Old Harness

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`4,071` rows on UTC `2026-12-05`; `79,148` rows across all 4 journal files parsed in `0.98s` with `0` unknown shapes and `0` unreadable lines).

### Merged PRs on `2026-12-05` (exact count, IDs, and 40-char head SHAs vs GitHub)

| Repo | GitHub merged count | `journal.state` real merged count | Exact ID + 40-char SHA match |
| --- | ---: | ---: | --- |
| `shyamsivakumar/mac-ops` | 40 | 40 | 40 / 40 (`#1886..#1936`, 40/40 SHAs exact) |
| `shyamsivakumar/alpha-agent` | 6 | 6 | 6 / 6 (`#731, #751, #754, #756, #761, #763`, 6/6 SHAs exact) |
| `shyamsivakumar/sams-llm-wiki` | 2 | 2 | 2 / 2 (`#368, #369`, 2/2 SHAs exact) |
| `shyamsivakumar/tunerise` | 1 | 1 | 1 / 1 (`#167`, 1/1 SHA exact) |
| **Total real merges** | **49** | **49** | **49 / 49 (100% IDs and 40-char SHAs)** |

Plus `2` synthetic selftest rows (`mac-ops#30, #37`, dummy `head='c'*40`) leaked into `events-2026-12.jsonl` during an unisolated test window (`05:18:47Z..05:19:05Z`), bringing raw `merged_prs` to `51` (exact match with old `core_status.summarize()["merges"] == 51`).

### Complete Open PRs & Historical Closure-Event Gap on `2026-12-05`

- **Single-day `2026-12-05` `open_prs`**: `6` real `mac-ops` PRs (`#1887, #1894, #1895, #1896, #1898, #1901`) + `22` leaked synthetic selftest PRs (`0` historical `canary_verdict` PRs). All `6` real `mac-ops` PRs were closed unmerged on GitHub on `2026-12-05` without the old harness ever emitting a `pr_closed` event.
- **Cumulative `2026-12-01..2026-12-05` `open_prs` (`alpha-agent`)**: `41` entries = all `8 / 8` GitHub-open `alpha-agent` PRs at EOD `2026-12-05` (`#729, #732, #746, #747, #748, #752, #755, #759` — 5/8 matching final GitHub `headRefOid` bit-for-bit, 3/8 `#732, #746, #752` having later unlogged pushes before closing on `2026-12-06`) + `33` older `alpha-agent` PRs closed unmerged without legacy `pr_closed` events.
- **Historical acceptance gap**: The legacy harness never emitted `pr_closed` for closed-unmerged PRs (and `tunerise#169` had `0` journal rows on `2026-12-05`). `coordinator/v2/journal.py` supports `pr_closed` cleanly so `tick.py` can record unmerged closures going forward; exact open-PR parity against GitHub on historical pre-v2 logs is bounded by those missing legacy `pr_closed` events.

### Complete Ticket Stages on `2026-12-05` (all 13 / 13 tickets in journal)

- **Closed matching GitHub CLOSED (`4 / 4`)**: `mac-ops#1910`, `mac-ops#1913`, `alpha-agent#738`, `alpha-agent#739` (`stage == "closed"`).
- **Open matching GitHub OPEN (`7 / 7`)**: `mac-ops#1911` (`todo`), `mac-ops#1914` (`started`), `alpha-agent#726` (`todo`), `alpha-agent#740` (`todo`), `alpha-agent#749` (`todo`), `alpha-agent#762` (`todo`), `tunerise#166` (`todo`).
- **Legacy unlogged manual close (`1`)**: `mac-ops#1912` (`started` in journal; closed manually outside `ticket close` at `23:25:52Z` without a `ticket_closed` row, keeping GitHub label `stage:started`).
- **Leaked selftest fixture (`1`)**: `mac-ops#10` (`todo`).

### Multi-day comparison vs old `core_status.summarize()` (`2026-12-02`..`2026-12-05`)

| UTC Day | Events | Unknown | Merges (v2 / old) | At gate (v2 / old) | Round cap (v2 / old) | Stalled (v2 / old) | Notes |
| --- | ---: | ---: | --- | --- | --- | --- | --- |
| `2026-12-02` | 9,780 | 0 | 246 / 246 | 2 / 2 | 6 / 6 | 0 / 4 | Old bug: `core_status.ATTEMPT_ENDS` omitted `issue_already_closed` on `mac-ops#1446,#1478,#1506,#1508` |
| `2026-12-03` | 9,495 | 0 | 111 / 111 | 1 / 2 | 1 / 1 | 0 / 0 | Old bug: `core_status` kept `mac-ops#1686` `at_gate` on superseded head `33138cc1` after newer head `1ff51206` received `FAIL` |
| `2026-12-04` | 8,208 | 0 | 106 / 106 | 1 / 1 | 7 / 7 | 1 / 1 | 100% match |
| `2026-12-05` | 4,071 | 0 | 51 / 51 | 0 / 0 | 18 / 18 | 0 / 0 | 100% match (and live claims `0 / 0`) |
