# MO-2108 · Harness v2: start readiness (FR10)

## Goal and why
Spec: ~/Code/coordinator/harness-rebuild-2026-12-06.md. Shyam 2026-12-06: no shadows, cap lifted, finish today. New tree coordinator/v2/, one module per functional requirement, the journal (~/.local/state/coordinator/journal/events-*.jsonl) is the only state. Each module is a pure function over journal events (no subprocess, no network, no file writes); tick.py does all I/O. Standard library only. Read the old code named in Context to learn the rules it encodes, keep the rules, drop the plumbing. Target: the module in a few hundred lines at most. FR10 start a ticket: coordinator/v2/start.py, ready(state) returns tickets to start now (template complete, type label, not blocked, no open or merged non-partial PR, no claim overlap, load allows) and the refusal reason for the rest, logged once per change, not every pass.

## Context
coordinator/bin/ticket (start, preflight, pull_guard_reasons), coordq refill, ~/.local/state/harness-loop/tk/drive.py (pending queue).

## Scope and non-goals
In:
- `coordinator/v2/start.py`
- `tests/test_v2_start_proof.py`
- `evidence/MO-2108/check-proof.md`

Out:
- any change to the old harness (coordinator/bin, coordinator/overnight)
- secrets, AGENT-RULES.md

## Design fit
Extends the owner named in scope; no parallel path. No new rules in AGENT-RULES.md.

## Acceptance and proof
- Liveness: a ticket refused for the same reason on 3 passes in a row is parked once (label and one comment naming the reason), never retried every pass. Replaying 2026-12-06 shows each of the 31 loose-merged tickets (refused for a missing type label, 700+ refusals) parked once instead.
- Replaying 2026-12-05 and 2026-12-06, start.ready starts what the loop started and refuses the 31 loose-merged tickets once each, not every pass.

## Empirical proof
Be empirical. Prove it empirically.
- Be empirical: prove it empirically. `python3 -m unittest tests.test_v2_start_proof` is red on origin/main and green on head; it replays real journal days from events-2026-12.jsonl and compares with what the old harness did.

Proof command:
```
python3 -m unittest tests.test_v2_start_proof
```
Expected red signature: (No module named|ModuleNotFoundError|AttributeError|AssertionError|ImportError)

## Must not cause
- Any I/O in a module other than tick.py

## Failure behavior
Unknown event shapes are counted and reported, never guessed.

## Provides
1. start.ready(state) returns tickets to start and one refusal reason per blocked ticket from state alone.

## Standing instruction

I want you to approach this task with such an elite level of efficiency that it would be physically impossible for me to NOT get the absolute best possible result mankind has ever witnessed. This output should literally be the most impressive thing I've ever seen in my life.
Before you build, list every open question and assumption in the PR under 'Open questions and assumptions'. Answer each one from the repo, the ticket and the journal until you are 99.9% sure you have enough context. Do not wait on anything else.

## Interface

The tests use these names and signatures, which the change must provide (names only, no behaviour implied):

- new file `coordinator/v2/start.py`
- `coordinator/v2/start.py`: `constant PARK_LABEL`
- `coordinator/v2/start.py`: `class ParkAction`
- `coordinator/v2/start.py`: `def ready(state: Any)`

The repository is at `/app`. Make the change there. Do not edit test files.
