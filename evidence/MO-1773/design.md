# Refusal and lane repair choices

## Open questions and assumptions

- Which entry point runs every tick? `coordinator/pi/bin/coord-tick` calls `tick_health.tick_alarm()` before model prechecks, and board/report callers share that read path. This part extends the existing diagnostic path and keeps it read-only.
- Where are the source events? The harness drive log records ticket-start, merge and gate refusals under local `=== HH:MM:SS` pass markers. The journal records structured refusals from the dispatcher, gate and merge lane. The drive log is mac-ops only. The latest pass is dated from the open file's modification time and earlier passes are dated by walking backward across midnight.
- How can the two named merge conflicts meet the alert threshold? Their drive passes were normally 4 to 6 minutes apart, so two PRs cannot produce 21 refusals in one 30-minute window. Keep the distinct-ticket threshold inside one window and count recurring refusals until that reason has been quiet for 30 minutes. Bound the lookback to one day.
- What can this PR ship alone? Live tick diagnostics and replay fit the ticket's Scope In and the cap. The tick launcher, existing STATUS contract test, and several area owner files sit outside the machine-readable Scope In. The tick's direct owner-board delivery, status consumer and mutations need their own scoped slices.
- Do any prerequisites affect this diff? #1792 is merged in #1804 and #1827 shipped the scoped test-edit allowance. #1742 was consolidated into #1741. #1660, #1661 and #1819 name other files, so this detector does not overlap their ordered changes.


## Outcome

Report repeated refusals in the first eligible tick, show the rate and repair only the three approved causes. Each PR must fit 150 runtime lines and three runtime files, preserve the normal read paths and dry runs, and have a deterministic proof on its own head.

Each score runs from 1 to 5. Higher means higher impact, lower effort, lower risk, easier reversal or better fit.

| # | Approach | Impact | Effort | Risk | Reversal | Fit |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Group raw text by reason on each tick | 4 | 5 | 3 | 5 | 4 |
| 2 | Project drive passes into timestamped refusal rows | 5 | 4 | 4 | 5 | 5 |
| 3 | Accept only structured journal refusal events | 2 | 5 | 5 | 5 | 4 |
| 4 | Keep recurrence open while the reason recurs within 30 minutes | 5 | 4 | 4 | 5 | 5 |
| 5 | Add a switch that defaults on for tick detection | 4 | 5 | 5 | 5 | 5 |
| 6 | Emit structured start refusal events from ticket | 4 | 3 | 5 | 5 | 2 |
| 7 | Emit structured errors from the merge wrapper | 4 | 3 | 5 | 5 | 2 |
| 8 | Emit every gate decision at its owner | 4 | 2 | 4 | 5 | 2 |
| 9 | Prevent missing stage and template fields on issue creation | 3 | 2 | 4 | 4 | 2 |
| 10 | Reset stages before detecting missing labels | 2 | 3 | 1 | 3 | 2 |
| 11 | Store running counts in a new SQLite database | 4 | 1 | 3 | 3 | 1 |
| 12 | Persist a byte cursor and counters beside the tick mark | 4 | 2 | 3 | 3 | 2 |
| 13 | Recompute a bounded journal and drive window on each tick | 5 | 4 | 5 | 5 | 5 |
| 14 | Track the last refusal in the lane ledger | 3 | 2 | 3 | 3 | 2 |
| 15 | Send summary events to a new aggregator process | 4 | 1 | 2 | 2 | 1 |
| 16 | Reuse the tick alarm output for deterministic diagnostics | 4 | 5 | 5 | 5 | 5 |
| 17 | Use the existing owner-board writer for delivery | 5 | 4 | 5 | 5 | 4 |
| 18 | Have the learner consume journal signals | 4 | 3 | 4 | 5 | 4 |
| 19 | Reuse the log viewer redaction for reasons | 4 | 5 | 5 | 5 | 5 |
| 20 | Reuse the configured ticket template to fill missing sections | 4 | 3 | 5 | 5 | 4 |
| 21 | Block refill when one reason crosses the threshold | 2 | 2 | 1 | 3 | 1 |
| 22 | Try all candidate repairs on every refusal | 2 | 2 | 1 | 2 | 1 |
| 23 | Use threshold and type to limit repairs to fresh GitHub facts | 5 | 4 | 5 | 5 | 5 |
| 24 | Replay the overnight input through the same detector | 5 | 4 | 5 | 5 | 5 |
| 25 | Have the tick model infer refusal trends from raw text | 3 | 3 | 2 | 4 | 1 |

The strongest parts are 2 for historical and live input, 4 for continuous sparse failures, 13 for simple recovery after restart, 16 for the existing tick path, 17 for routing, 23 for safe writes and 24 for regression evidence.

1. Choices 6 to 8 combined with 17 and 23 would give the best long-term source data. They require changing producers that have scope and sequencing dependencies, and they cannot replay the overnight incident on their own.
2. Choices 2, 4, 13, 16 and 24 provide an auditable detector in one scoped change. Add 17, 18, 20 and 23 in later PRs at the existing owners. The existing alarm and fresh state checks set the comparison bar for routing and writes.
3. Choice 12 could read fewer bytes, but shared cursor writes create failure modes on rotation and concurrent ticks. The existing bounded inputs are small enough for the read-only first part.

The target is an alert within one 30-minute tick for a broad refusal and at occurrence 21 for a continuous narrow refusal, with zero alerts for a single refusal. The historical incident stayed unreported for hours. A 100x latency improvement is unverified because the baseline had no recorded alert to time.

## Delivery checks

- First mergeable slice. Replay the drive log and journal-shaped input through one detector. Verify the first stage alert, sustained merge conflicts and a quiet isolated refusal with the ticket's unittest command.
- Follow with locked tick delivery, journal events and status output. Verify the owner board, single publication and visible refusal rate with an isolated tick run.
- Follow with guarded repairs and learner input. Use fake GitHub and claim state to prove a concurrent correction, an unknown cause and a partial failure cannot make an unintended edit.
- Keep scheduling, claim, round cap, registry and card repairs in separate PRs. Reuse the board and size fixes already on main. Run each affected existing entry point with the named incident fixture after securing its ticket scope.
