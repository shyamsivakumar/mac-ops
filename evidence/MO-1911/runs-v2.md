# Proof runs for MO-1638 (#1911)

## Red baseline on `origin/main` (`03a4fb64f` / `2a69bd5ee`)

1. Original red baseline on `2a69bd5ee` (before PR #1916):
```
/usr/bin/python3 -m unittest tests.test_daily_trace_learner
ModuleNotFoundError: No module named 'tests.test_daily_trace_learner'
FAILED (errors=1)
```

2. Red baseline on `origin/main` (`03a4fb64f`) for gate findings F1 and F2 (verified in a detached worktree):
```
AssertionError: ... Incidents found: Shyam=1 vs checks=0 ... (expected Shyam=0 vs checks=0)
AttributeError: module 'daily3' has no attribute 'run_daily_learner'
```

## Green run on branch `mo1911-complete-daily3`

Command:
```
/usr/bin/python3 -m unittest -v tests.test_daily_trace_learner tests.test_session_traces
```

Output (exit 0):
```
test_2026_12_04_replay_yields_all_seed_lessons_and_four_trends (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_causal_edge_cases_overflow_and_bad_input (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_correction_is_not_an_incident (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
test_daily3_collects_files_once_handles_unreadable_partial_fail_dry_run_and_off_switch (tests.test_daily_trace_learner.DailyTraceLearnerTests) ... ok
...
Ran 14 tests in 2.179s

OK
```

## Reproducible 2026-12-04 full-day replay

Command (read-only against local host trace stores; writes `evidence/MO-1911/morning-report-2026-12-04-v2.md` and `evidence/MO-1911/traces-2026-12-04-v2.jsonl`):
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
- Full report committed at `evidence/MO-1911/morning-report-2026-12-04-v2.md`.
- Causal edge-case suite (12 Astra findings) committed at `evidence/MO-1911/causal-cases.json` and exercised by `tests/test_daily_trace_learner.py`.
