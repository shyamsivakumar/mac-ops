# MO-2107 · Harness v2: model routing (FR9)

## Goal and why
Spec: ~/Code/coordinator/harness-rebuild-2026-12-06.md. Shyam 2026-12-06: no shadows, cap lifted, finish today. New tree coordinator/v2/, one module per functional requirement, the journal (~/.local/state/coordinator/journal/events-*.jsonl) is the only state. Each module is a pure function over journal events (no subprocess, no network, no file writes); tick.py does all I/O. Standard library only. Read the old code named in Context to learn the rules it encodes, keep the rules, drop the plumbing. Target: the module in a few hundred lines at most. FR9 pick a model and track provider limits: coordinator/v2/route.py, pick(state, task) returns a model from coordinator/models.json for a task type using learned limits from refusal events; no hard caps, never drops a task.

## Context
coordinator/bin/models.py, quota.py, route.py if present, providers-blocked.json, route_observed and provider_probe_failed events.

## Scope and non-goals
In:
- `coordinator/v2/route.py`
- `tests/test_v2_route_proof.py`
- `evidence/MO-2107/check-proof.md`

Out:
- any change to the old harness (coordinator/bin, coordinator/overnight)
- secrets, AGENT-RULES.md

## Design fit
Extends the owner named in scope; no parallel path. No new rules in AGENT-RULES.md.

## Acceptance and proof
- Replaying 2026-12-05, every task the old harness routed gets a model, and none goes to a provider that was refusing at that time.

## Empirical proof
Be empirical. Prove it empirically.
- Be empirical: prove it empirically. `python3 -m unittest tests.test_v2_route_proof` is red on origin/main and green on head; it replays real journal days from events-2026-12.jsonl and compares with what the old harness did.

Proof command:
```
python3 -m unittest tests.test_v2_route_proof
```
Expected red signature: (No module named|ModuleNotFoundError|AttributeError|AssertionError|ImportError)

## Must not cause
- Any I/O in a module other than tick.py

## Failure behavior
Unknown event shapes are counted and reported, never guessed.

## Provides
1. route.pick(state, task) returns a model for a task from state alone, re-routing past learned limits.

## Standing instruction

I want you to approach this task with such an elite level of efficiency that it would be physically impossible for me to NOT get the absolute best possible result mankind has ever witnessed. This output should literally be the most impressive thing I've ever seen in my life.
Before you build, list every open question and assumption in the PR under 'Open questions and assumptions'. Answer each one from the repo, the ticket and the journal until you are 99.9% sure you have enough context. Do not wait on anything else.

The repository is at `/app`. Make the change there. Do not edit test files.
