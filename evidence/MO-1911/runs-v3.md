# Proof runs for MO-1638 (#1911) — v3 (real `ticket open` filing witness & even-sized median)

## Red baseline on `origin/main` (`ada4e0e05efa252bff14caad110be7f93e0fd429`)

1. Real `daily3.file_lessons` -> `coordinator/bin/ticket open` invocation (gate F1):
```
F1_RED: {'filed': [], 'errors': ["ticket-open(enqueue-bug-pattas): refused: the Empirical proof section must say `Be empirical. Prove it empirically.`\nCommand '[.../coordinator/bin/ticket', 'open', ...]' returned non-zero exit status 2."]}
```

2. Even-sized miss-to-fix median on two resolved incidents taking 10 min and 30 min (gate F3):
```
F3_RED: - Miss-to-fix time: 30.0 min (n=2)
```
(Expected `20.0 min (n=2)`.)

3. Ordinary `mac-ops` merge attribution (gate F2, minor — kept under `Left for later`):
```
F2_RED: - Merged PRs: shyamsivakumar/mac-ops#1804, shyamsivakumar/alpha-agent#716
```
(Not changed in this PR because committed fixture `evidence/MO-1911/causal-cases.json` case `wasted_run_dedup_paired_relay_and_enforced_truncation` pins 12 `shyamsivakumar/mac-ops` `merged` rows with `data: {}` to `(+2 more)`, `ticket size` refuses editing existing `evidence/` files other than `check-proof.md`, and standing rules forbid weakening existing tests or fixtures.)

## Green run on branch `mo1911-filing-receipt-and-metrics`

Command:
```
/usr/bin/python3 -m unittest -v tests.test_daily_trace_learner
```

Output (exit 0):
```
test_2026_12_04_replay_yields_all_seed_lessons_and_four_trends (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_causal_edge_cases_overflow_and_bad_input (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_committed_2026_12_04_v3_replay_receipt_witnesses_filing (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_correction_is_not_an_incident (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_daily3_collects_files_once_handles_unreadable_partial_fail_dry_run_and_off_switch (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_even_sized_miss_to_fix_median (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_real_ticket_open_end_to_end_retry_dedup_and_failure_paths (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok

Ran 7 tests in 5.779s

OK
```

## Reproducible 2026-12-04 full-day replay through real `coordinator/bin/ticket open`

Command:
```
/usr/bin/python3 evidence/MO-1911/replay-2026-12-04-v3.py
```

Output (exit 0):
```
replayed=50201 lessons=33 enforceable=17 filed_pass1=17 filed_retry=0 created_via_ticket_open=17 unreadable=0
```

- Every one of the 17 enforceable lessons passed through `daily3.run_daily_learner(..., opener=None)` -> real `coordinator/bin/ticket open` subprocess (isolated local `origin/main` + temp `gh` shim + temp `TICKET_CACHE` + temp `COORD_JOURNAL_DIR`; zero live GitHub issues created).
- Every ticket body passed all 14 template sections, `Be empirical. Prove it empirically.`, unique `tests.test_enforce_<slug>` proof module (including distinct hashed slugs for long `review-over-3` IDs), label validation, and `proof_run.run("red", ...)` on `origin/main` (`"proof": "red"`).
- Pass 2 retry against the same ledger filed `0` duplicates (`filed_retry=0`).
- Committed artifacts:
  - `evidence/MO-1911/morning-report-2026-12-04-v3.md`
  - `evidence/MO-1911/filing-receipt-2026-12-04.jsonl`
  - `evidence/MO-1911/replay-2026-12-04-v3.py`
