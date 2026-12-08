# MO-2127 · Reduce wasted harness runs (20 on 2026-12-06) [wasted-runs]

## Goal and why
Daily trace lesson (2026-12-06): 20 wasted runs on 2026-12-06

## Context
`wasted-runs` (wasted_run, coordq_refusal); evidence: events-2026-12.jsonl:36472, events-2026-12.jsonl:36554, events-2026-12.jsonl:36824, events-2026-12.jsonl:36862, events-2026-12.jsonl:36916

## Scope and non-goals
In: `coordinator/bin/`, `tests/test_enforce_wasted_runs.py`. Out: AGENT-RULES.md, secrets.

## Design fit
Deterministic coordq_refusal check.

## Acceptance and proof
- Regression check catches `wasted-runs`.

## Empirical proof
Be empirical. Prove it empirically.
- `python3 -m unittest tests.test_enforce_wasted_runs` is red on origin/main and green on head.

Proof command:
```
python3 -m unittest tests.test_enforce_wasted_runs
```
Expected red signature: (No module named|ModuleNotFoundError|AssertionError)

## Must not cause
- Duplicate tickets

## Failure behavior
Fail closed.

## Standing instruction

I want you to approach this task with such an elite level of efficiency that it would be physically impossible for me to NOT get the absolute best possible result mankind has ever witnessed. This output should literally be the most impressive thing I've ever seen in my life.
Before you build, list every open question and assumption in the PR under 'Open questions and assumptions'. Answer each one from the repo, the ticket and the journal until you are 99.9% sure you have enough context. Do not wait on anything else.

The repository is at `/app`. Make the change there. Do not edit test files.
