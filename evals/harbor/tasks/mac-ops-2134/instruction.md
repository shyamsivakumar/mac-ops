# MO-2098 · Harness v2 slice A2: land decision from the journal

## Goal and why
Spec: ~/Code/coordinator/harness-rebuild-2026-12-06.md (harness rebuild, 90% smaller, journal as the only state, one module per FR). New tree `coordinator/v2/`, built beside the old one; it acts on nothing (reads the journal, writes nothing outside its own output). Slice A2, FR6 land a PASS head and close its ticket: coordinator/v2/land.py, a pure function. decide(events, repo, pr) returns merge, close, hold or wait with the reason, using gate.verdict, partial PRs (Partial: yes keeps the ticket open), merge only on the reviewed head, and the loose-merge rule (a FAIL merge re-queues the ticket with its findings; a ticket that cannot start is closed with its findings moved to a templated redo). At most 150 lines, no I/O.

## Context
coordinator/v2/gate.py (slice A1), journal kinds merged, merge_intent, merge_hold, ticket_opened, round_cap; today's logic in coordinator/overnight/lane_merge.py and ~/.local/state/harness-loop/tk/drive.py, for reference only.

## Scope and non-goals
In:
- `coordinator/v2/land.py`
- `tests/test_v2_land_replay_proof.py`
- `evidence/MO-2098/check-proof.md`

Out:
- any change to the old harness (coordinator/bin, coordinator/overnight)
- any GitHub write, launch or merge: v2 only decides
- AGENT-RULES.md, secrets

## Design fit
Extends the owner named in scope; no parallel path. No new rules in AGENT-RULES.md.

## Acceptance and proof
- No vacuous merges: decide() never returns merge for a head whose gate flagged a zero-witness proof (0 matched cases, 0 replayed records, 0 tests executed, or an empty sample), whatever the verdict line says. Tested with a recorded gate reply whose finding says the proof had zero witnesses (hold) and one that only lists "zero witnesses" under `Failure paths checked:` (no hold): a mention is not a finding. Replaying the journal found no real zero-witness merge to date (check of 2026-12-06).
- Replaying 2026-12-05, land.decide matches what the old harness did (merged, closed, held) for >= 99% of PRs; mismatches listed with class.

## Empirical proof
Be empirical. Prove it empirically.
- Be empirical: prove it empirically. `python3 -m unittest tests.test_v2_land_replay_proof` is red on origin/main and green on head; the agreement count and mismatch list for 2026-12-05.

Proof command:
```
python3 -m unittest tests.test_v2_land_replay_proof
```
Expected red signature: (No module named|ModuleNotFoundError|AttributeError|AssertionError|ImportError)

## Must not cause
- Any write outside coordinator/v2 or evidence

## Failure behavior
An event it cannot place is reported, not acted on.

## Provides
1. coordinator/v2/land.py decide(events, repo, pr) returns merge, close, hold or wait with a reason from journal events alone.

## Standing instruction

I want you to approach this task with such an elite level of efficiency that it would be physically impossible for me to NOT get the absolute best possible result mankind has ever witnessed. This output should literally be the most impressive thing I've ever seen in my life.
Before you build, list every open question and assumption in the PR under 'Open questions and assumptions'. Answer each one from the repo, the ticket and the journal until you are 99.9% sure you have enough context. Do not wait on anything else.

The repository is at `/app`. Make the change there. Do not edit test files.
