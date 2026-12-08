# MO-2181 runs

Base `f95de90c9` (origin/main). Code commit `09359a57c`.

## Cause

The only evidence row on #2181, `seshi:16802895-444d-44cb-b477-21311424f820:0`, has role `tool_result`.
It is replay output showing the old `production: refused unconsumed_text` beside `replay: enqueued close`.
The incident scan in `learner.py` skipped `tool`, `toolCall` and `tool_call` only.
The product bug was alpha-agent#719, fixed by alpha-agent#722.

## Red on origin/main

`python3 -m unittest tests.test_enforce_enqueue_bug_pattas` with the new test file over an export of origin/main:

```
FAIL: test_tool_output_is_not_an_incident_report (role='tool_result')
AssertionError: 'enqueue-bug-pattas' unexpectedly found in ['enqueue-bug-pattas']
FAIL: test_tool_output_is_not_an_incident_report (role='toolResult')
AssertionError: 'enqueue-bug-pattas' unexpectedly found in ['enqueue-bug-pattas']
Ran 2 tests in 0.005s
FAILED (failures=2)
```

## Green on the branch

```
Ran 2 tests
OK
```

## Real 2026-12-06 traces, incident lessons from `learner.daily_lessons`

| Lesson | origin/main | branch | Role of its evidence rows |
| --- | --- | --- | --- |
| `enqueue-bug-pattas` | 1 row | none | `tool_result` |
| `stale-busy-markers` (#2180) | 4 rows | none | all `tool_result` |

`python3 coordinator/evals/hillclimb/daily3.py learn --day 2026-12-06 --dry-run` exits 0 and names no Pattas incident.

## Fast check on `09359a57c`

`heavy python3 scripts/mac_ops_fast_check.py --quick`

```
passed  ruff F,B 43 findings, all in the baseline
passed  tests: tests/test_core_status_learner_a_proof.py
passed  tests: tests/test_daily_trace_learner.py
passed  tests: tests/test_enforce_enqueue_bug_pattas.py
passed  tests: tests/test_policy_gym_proof.py
fast-check quick: passed in 16s; not a proof run
```
