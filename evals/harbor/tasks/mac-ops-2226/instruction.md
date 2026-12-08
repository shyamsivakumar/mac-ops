# MO-2124 · Block gh pr/run CLI when PR MCP tools are active [rule-gh-pr-cli]

## Goal and why

## Context
`rule-gh-pr-cli` (rule_broken, hook); evidence: seshi:01a248b9-be27-7200-adc7-c75843a34688:0, seshi:01a248c3-e004-7b10-bc64-f56c7e891ba1:3, seshi:01a248cf-e489-7283-b2aa-aafa5a248d68:3, seshi:01a248cf-e489-7283-b2aa-aafa5a248d68:5, seshi:01a248d0-e41c-7d40-826c-5c85e5c61769:3

## Scope and non-goals
In: `coordinator/bin/`, `tests/test_enforce_rule_gh_pr_cli.py`. Out: AGENT-RULES.md, secrets.

## Design fit
Deterministic hook check.

## Acceptance and proof
- Regression check catches `rule-gh-pr-cli`.

## Empirical proof
Be empirical. Prove it empirically.
- `python3 -m unittest tests.test_enforce_rule_gh_pr_cli` is red on origin/main and green on head.

Proof command:
```
python3 -m unittest tests.test_enforce_rule_gh_pr_cli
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

- new file `tests/case_enforce_rule_gh_pr_cli_proof.py`
- `tests/case_enforce_rule_gh_pr_cli_proof.py`: `class EnforceRuleGhPrCliTest`

The repository is at `/app`. Make the change there. Do not edit test files.
