# Automatic learner action evidence

The December 3, 2026 replay from 12:00 to 19:30 Europe/Istanbul records 14 idle builder slots across the six measured half-hour intervals with blocked work. The other ten intervals lack capacity samples. [Recorded replay](../MO-1709/runs.md)

The live apply and rollback comparison is UNVERIFIED. The current queue CLI exposes enqueue and drop. Dispatch owns queue position and board intake order. Ticket scope is read from the issue body. A safe update needs an owner operation that takes an exact current target and produces an undo that can be checked when applied.

`python3 evidence/MO-1709/claim-rollback-probe.py` uses a temporary journal and returns:

```text
The current rollback API restored runner.py while another live claim held runner.py::two.
```

A worker can obtain a newly disjoint function claim after a whole-file claim is narrowed. The current handover accepted the expected rows, then restored the broader claim across that worker. Restoring a claim requires conflict validation under the claim lock or a reservation of the original scope for the whole trial.

The overnight comparison remains UNVERIFIED pending reversible owner operations and a lane rollout.
