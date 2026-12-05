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
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/unittest/loader.py", line 154, in loadTestsFromName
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
test_causal_edge_cases_overflow_and_bad_input (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok

----------------------------------------------------------------------
Ran 2 tests in 0.006s

OK
```

## Reproducible 2026-12-04 full-day replay

Command (read-only against local host trace stores; writes `evidence/MO-1911/morning-report-2026-12-04.md` and `evidence/MO-1911/traces-2026-12-04.jsonl`):
```
/usr/bin/python3 evidence/MO-1911/replay-2026-12-04.py
```

Input manifest (49,830 total rows, 0 unreadable sources):
- `~/.local/state/coordinator/journal/events-2026-12.jsonl` (full December file so Dec 3 open holds/waits/partials carry into 2026-12-04)
- `~/.pi/agent-coordinator/sessions/--Users-shyamsivakumar-Code-coordinator--/2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl` (2026-12-04 message rows)
- `~/.local/share/seshi/store/owners/*/sessions/*/metadata.json` + `trace.*.json.gz` (213 sessions updated on 2026-12-04, preserving `role="tool_call"` for command-rule checks)
- `~/Code/coordinator/loop/decisions.md` (2026-12-04 entries)

Output summary (`replayed=49830 lessons=33 fixture_rows=68 unreadable=0`):
- Seed incidents found:
  - `enqueue-bug-pattas` (`caught_by=shyam`, `enforcement=test`, 7 evidence rows)
  - `stale-busy-markers` (`caught_by=unknown`, `enforcement=coordq_refusal`, 6 evidence rows)
  - `gate-cache-deadlock` (`caught_by=check`, `enforcement=test`, 1 evidence row)
  - `lane-merged-held-pr` (`caught_by=unknown`, `enforcement=gate_rule`, 1 evidence row — `#713` only; approved `#712` excluded)
  - `partial-pr-closes-issue` (`caught_by=check`, `enforcement=coordq_refusal`, 1 evidence row)
  - `review-over-3:shyamsivakumar/alpha-agent#715` (`caught_by=check`, `rounds=14`, `enforcement=gate_rule`, 23 evidence rows)
- Trend numbers:
  - Incidents found: `Shyam=1 vs checks=9 (unknown=2)`
  - Miss-to-fix time: `85.2 min (n=5)`
  - Review rounds per PR: `1.91`
  - Wasted runs: `18` (deduplicated by run/attempt identity)
- Full report committed at `evidence/MO-1911/morning-report-2026-12-04.md`.
- Causal edge-case suite (12 Astra findings) committed at `evidence/MO-1911/causal-cases.json` and exercised by `tests/test_daily_trace_learner.py`.
