# MO-2125 · Block sleep polling loops in agent shell commands [rule-sleep-loop]

## Goal and why
Daily trace lesson (2026-12-06): Bash {"command":"for i in $(seq 1 58); do [ -s /private/tmp/claude-501/-Users-shyamsivakumar--t3-worktrees-tunerise-t3-1728c316-e5dad21cf3345c8a/a0706b77-9149-492d-bb88-0b2661e01314/tasks/bnqz0sngy.ou

## Context
`rule-sleep-loop` (rule_broken, hook); evidence: seshi:0dab449b-2256-471b-8a40-f5ae395b691b:0, seshi:0dab449b-2256-471b-8a40-f5ae395b691b:1, seshi:0dab449b-2256-471b-8a40-f5ae395b691b:2, seshi:0dab449b-2256-471b-8a40-f5ae395b691b:3, seshi:2977bcdf-0294-447e-a2a8-2eea3c20a9c6:2

## Scope and non-goals
In: `coordinator/bin/`, `tests/test_enforce_rule_sleep_loop.py`. Out: AGENT-RULES.md, secrets.

## Design fit
Deterministic hook check.

## Acceptance and proof
- Regression check catches `rule-sleep-loop`.

## Empirical proof
Be empirical. Prove it empirically.
- `python3 -m unittest tests.test_enforce_rule_sleep_loop` is red on origin/main and green on head.

Proof command:
```
python3 -m unittest tests.test_enforce_rule_sleep_loop
```
Expected red signature: (No module named|ModuleNotFoundError|AssertionError)

## Must not cause
- Duplicate tickets

## Failure behavior
Fail closed.

## Standing instruction

I want you to approach this task with such an elite level of efficiency that it would be physically impossible for me to NOT get the absolute best possible result mankind has ever witnessed. This output should literally be the most impressive thing I've ever seen in my life.
Before you build, list every open question and assumption in the PR under 'Open questions and assumptions'. Answer each one from the repo, the ticket and the journal until you are 99.9% sure you have enough context. Do not wait on anything else.

## Interface

The tests use these names and signatures, which the change must provide (names only, no behaviour implied):

- `runtime/agents/deny-merge-guard.py`: `constant SLEEP_MIN_SECONDS`

The repository is at `/app`. Make the change there. Do not edit test files.
