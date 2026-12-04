# Compound admission refusals

## Red and green

With the new cases and the runtime at `460cab57825051247b6fff9435a51e9ce76d19e2`, `python3 -m unittest tests.test_learner_tick` reported `Ran 12 tests` and `FAILED (failures=7)`. It credited tickets #1, #2 and #3 when only #2 had one open dependency and no other condition. The cases also caught an approval disappearing from the receipt and false recommendations from malformed, unreadable and closed inputs.

With the fix, `python3 -m unittest tests.test_learner_tick tests.test_learner_levers tests.test_learner_deep` reported `Ran 16 tests` and `OK`. One genuine dependency can produce a recommendation after two observations. Repeated references to that dependency count once, and independent approvals remain visible. A fresh refusal with only the dependency becomes eligible after the approval clears.

`python3 evidence/MO-1709/check-compound-waits.py` ran the scheduled tick with the default learner flag and a temporary drive log, journal and board. It printed:

```text
Fast-track blocking ticket shyamsivakumar/mac-ops#9 could free shyamsivakumar/mac-ops#43. Expected 1 fewer idle builders while tickets are blocked
One observation left the board empty. A new approval withdrew the card with two idle builders.
```

`python3 evidence/MO-1709/check-tick-receipt.py` printed `Unknown wait survives one unreadable row. Idle is 4 (6 minus 2).` It also printed `A failed journal append returns a learner alarm.`

## Recorded journal replay

`TZ=Europe/Istanbul python3 evidence/MO-1709/lever-replay.py` produced the same December 3 results before and after the fix. It observed the #1620 dependency and whole-cell waits at 12:00, recommended #1650 at 13:00 and 13:30, and first observed the runner.py file claim at 14:30. It reported zero unreadable journal rows. [Per-tick readings](runs.md)

## Automatic actions

The read on December 4 covered 24 hours and found five learner tick receipts, zero action receipts and zero rollback receipts. `python3 -m unittest tests.test_learner_self_fix` reported `ModuleNotFoundError: No module named 'tests.test_learner_self_fix'`.

`python3 evidence/MO-1709/claim-rollback-probe.py` reproduced an overlap after undo. The claim owner needs conflict-checked scope changes. The queue owners need checked priority changes and an undo for a changed or already-dispatched item. Waiting-ticket function scope also needs a verified update in the ticket owner. Those owner files fall outside #1709's scope. [Action replay limits](../MO-1738/replay.md)
