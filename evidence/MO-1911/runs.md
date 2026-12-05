# Proof runs for MO-1638 (#1911)

## Red baseline on `origin/main` (`2a69bd5ee8067243a66958a306baed3b5a951844`)

Command:
```
/usr/bin/python3 -m unittest tests.test_daily_trace_learner
```

Output (exit 1):
```
E
======================================================================
ERROR: test_daily_trace_learner (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_daily_trace_learner
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_daily_trace_learner'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Green run on branch `mo1911-daily-trace-learner`

Command:
```
/usr/bin/python3 -m unittest -v tests.test_daily_trace_learner
```

Output (exit 0):
```
test_2026_12_04_replay_yields_all_seed_lessons_and_four_trends (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_failure_paths_bad_input_state_change_and_multi_value (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok

----------------------------------------------------------------------
Ran 2 tests in 0.005s

OK
```

## Real 2026-12-04 full-day replay

Replayed 49,672 rows from `~/.local/state/coordinator/journal/events-2026-12.jsonl`, the coordinator Pi session, 213 Seshi sessions updated on 2026-12-04, and `~/Code/coordinator/loop/decisions.md`:

- Lessons extracted: 32 (unreadable sources: 0)
- Seed incidents found:
  - `enqueue-bug-pattas` (`caught_by=shyam`, `enforcement=test`, 8 evidence rows)
  - `partial-pr-closes-issue` (`caught_by=check`, `enforcement=coordq_refusal`, 6 evidence rows)
  - `stale-busy-markers` (`caught_by=check`, `enforcement=coordq_refusal`, 6 evidence rows)
  - `lane-merged-held-pr` (`caught_by=check`, `enforcement=gate_rule`, 3 evidence rows)
  - `gate-cache-deadlock` (`caught_by=check`, `enforcement=test`, 1 evidence row)
  - `review-over-3:shyamsivakumar/alpha-agent#715` (`rounds=11`, `enforcement=gate_rule`, 9 evidence rows)
- Trend numbers:
  - Incidents found: `Shyam=17 vs checks=15`
  - Miss-to-fix time: `134.8 min`
  - Review rounds per PR: `1.84`
  - Wasted runs: `34`
- Full report committed at `evidence/MO-1911/morning-report-2026-12-04.md`.
