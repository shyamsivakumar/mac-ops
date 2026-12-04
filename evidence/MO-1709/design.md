# Learner design choices

A scheduled tick must explain which tickets are blocked and how many builder slots are idle. It must give Shyam one specific recommendation after two consecutive observations. An automatic action needs an exact target, a reversible operation, a journal receipt and a two-tick outcome. It cannot change permissions, merge or push, spend money, or operate on Ascend repositories.

## Open questions and assumptions

- Which work already landed? PR #1800 owns the deep queries and its 24-hour scoring. PR #1843 registered the learner in the design matrix. Neither landed fast queries. The unmerged swarm branch is design input. Its time window, treatment of multiple overlaps and coupling to the refusal alarm need independent checks.
- What counts as a builder slot? Journal `slots` rows include reviewers and other threads. Use the existing drive observation of builder limit and live builders. A missing observation leaves idle capacity unknown. An extra queue count would measure a different population.
- What counts as a waiting ticket? Use the latest refusal in the tick's observation window. A subsequent start or terminal event clears the wait. Multiple claims in one structured refusal remain visible. Log evidence and structured journal evidence remain identifiable by source.
- Who writes receipts? The scheduled `coord-tick` already calls `tick_health.tick_alarm`. Other callers inspect health from overnight or queue status. Keep those calls read-only for learner work. The existing environment flag convention supports `COORD_LEARNER=off`. Install and live execution belong to the lane.
- What time does the replay cover? The prior branch's receipt uses December 3, 2026 local time for 12:00 to 19:30. Use explicit Europe/Istanbul timestamps to reproduce that window, and list any unobserved capacity.
- Can the prior plan tickets proceed first? #1660 is closed. #1661 and #1819 touch queue and runner internals. Keep the observation and status work in the exact #1709 scope. Verify whether an existing owner API can support each reversible action before changing any live state.

## Options and scores

Each row scores impact, ease, safety, reversibility and fit from 1 to 5.

| # | Option | Impact | Ease | Safety | Reversible | Fit |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Parse refusal strings directly in the tick alarm | 4 | 5 | 3 | 5 | 4 |
| 2 | Fold structured overlaps and typed dispatch input in the existing learner | 5 | 4 | 5 | 5 | 5 |
| 3 | Count current waits from the latest row keyed by ticket | 4 | 5 | 4 | 5 | 5 |
| 4 | Reuse the measured builder limit and live count from drive | 5 | 5 | 4 | 5 | 5 |
| 5 | Mark a tick boundary in each receipt and deduplicate writes | 5 | 4 | 5 | 5 | 5 |
| 6 | Add structured fields to every refusal producer | 5 | 2 | 4 | 4 | 2 |
| 7 | Put the builder limit and live count on every dispatch event | 5 | 2 | 4 | 4 | 2 |
| 8 | Replace claim refusals with a universal wait state event | 5 | 1 | 3 | 3 | 1 |
| 9 | Remove the whole-cell rule as part of the learner | 3 | 1 | 1 | 2 | 1 |
| 10 | Have the board attach readiness timestamps to every ticket | 3 | 2 | 4 | 4 | 2 |
| 11 | Use SQLite as an additional wait state store | 4 | 2 | 3 | 3 | 1 |
| 12 | Query history through the existing backend for the bounded window | 4 | 3 | 4 | 5 | 4 |
| 13 | Store numbered finding records in the current journal | 5 | 5 | 5 | 5 | 5 |
| 14 | Build per-repo wait graphs and rank central blockers | 4 | 2 | 3 | 5 | 3 |
| 15 | Keep temporary operation state in the journal | 5 | 3 | 4 | 5 | 5 |
| 16 | Reuse the existing dispatch and drive text parsers | 5 | 5 | 4 | 5 | 5 |
| 17 | Infer live builders from the generic slots event | 2 | 5 | 2 | 5 | 2 |
| 18 | Reuse the current claim board for conditional changes | 4 | 3 | 3 | 4 | 4 |
| 19 | Reuse queue owner operations for priority and rollback | 5 | 3 | 5 | 5 | 5 |
| 20 | Expose status only through the existing CLI and notification | 4 | 4 | 5 | 5 | 5 |
| 21 | Predict changes from actual subsequent ticket starts | 5 | 4 | 5 | 5 | 5 |
| 22 | Apply proposed fixes in a simulated scheduler | 3 | 1 | 4 | 5 | 2 |
| 23 | Run an independent daemon and consume state continuously | 5 | 1 | 2 | 1 | 1 |
| 24 | Replace dispatch with an allocator that owns all wait state | 5 | 1 | 1 | 1 | 1 |
| 25 | Use disjoint function scopes verified at an immutable branch head | 4 | 2 | 3 | 4 | 4 |

## Selection and check

Options 2, 4, 5, 13, 16, 19 and 21 have the best combination of coverage and scope. The first five give a reproducible snapshot with a single reader and a single wire format. Option 21 checks recommendations against observed work. Option 19 gives each write to the owner of the state.

A journal-only variant with a new producer would eventually give better inputs, but would change dispatch before the earlier queue tickets land. An independent simulator can test rollback with controlled fixtures. It cannot establish that a real queue mutation saves time. The selected design uses observed builder samples, dated receipts and repeatable replay. It needs a queue operation that supports a conditional update and rollback before any live action is eligible.

The build order is observation, recommendation, then reversible action. The externally checkable criteria are the exact-head proof command, repo fast-check, a replay showing observed capacity and waits, and actual overnight receipts for any live benefit. There is no measured 100x speed-up. The baseline has zero learner tick receipts, so a ratio against that count would be undefined.
