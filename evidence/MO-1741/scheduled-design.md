# Scheduled merge healing

A scheduled tick must collect five observations against the installed commit, diagnose a regression within two ticks, and name the merge that caused it. An unreadable observation cannot trigger a revert. The revert must use the existing exact-inverse PR operation. The role of the watchdog stays outside this checkout.

## Options

Scores from 1 to 5 are design judgments. Higher means more impact, less effort, less risk, easier rollback, and better fit, in that order.

| # | Option | Impact | Effort | Risk | Rollback | Fit |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Put the whole check in the tick entry point | 4 | 4 | 2 | 4 | 3 |
| 2 | Call the check under the existing scheduled tick lock | 5 | 5 | 5 | 5 | 5 |
| 3 | Treat each failed observation as proof against the latest merge | 3 | 5 | 1 | 4 | 1 |
| 4 | Run another watcher under its own schedule | 3 | 2 | 2 | 3 | 1 |
| 5 | Run the check only after the model returns | 2 | 5 | 3 | 5 | 3 |
| 6 | Ask the installer to record each merge heartbeat | 3 | 3 | 3 | 4 | 3 |
| 7 | Use the installation receipt to identify the code being observed | 5 | 5 | 5 | 5 | 5 |
| 8 | Use the current GitHub main ref as the identity of running code | 3 | 4 | 2 | 5 | 2 |
| 9 | Use only the external watchdog | 2 | 5 | 4 | 5 | 1 |
| 10 | Wait for the next hourly selftest receipt | 3 | 5 | 3 | 5 | 2 |
| 11 | Keep two samples and a baseline on disk | 5 | 4 | 4 | 5 | 5 |
| 12 | Keep the window only in existing journal rows | 2 | 4 | 2 | 5 | 2 |
| 13 | Add a database for observations | 3 | 2 | 3 | 2 | 2 |
| 14 | Keep long-lived samples in the process | 1 | 4 | 2 | 4 | 1 |
| 15 | Record all prior observations in append-only state | 4 | 2 | 3 | 3 | 3 |
| 16 | Reuse the post-merge detector and the exact-inverse PR operation | 5 | 5 | 5 | 5 | 5 |
| 17 | Reuse first-parent replay for a named selftest failure | 5 | 4 | 5 | 5 | 5 |
| 18 | Use a clean checkout to rerun every suite on every tick | 4 | 1 | 2 | 4 | 2 |
| 19 | Use only gate receipts for regression signals | 2 | 4 | 3 | 5 | 2 |
| 20 | Use the existing board route for uncertain attribution | 4 | 5 | 5 | 5 | 5 |
| 21 | Invert a merge locally and test each runtime signal in a replica | 5 | 1 | 4 | 3 | 3 |
| 22 | Require independent activity systems to agree before assigning fault | 4 | 2 | 5 | 4 | 3 |
| 23 | Pin the observed main commit at the revert boundary | 5 | 4 | 5 | 5 | 5 |
| 24 | Run old and new tick code in production side by side | 3 | 1 | 1 | 2 | 1 |
| 25 | Persist the last green tree outside this repository and recover from it | 3 | 1 | 3 | 2 | 1 |

## Decision

Options 2, 7, and 11 cover scheduling, revision identity, and survival across process exits. Options 16 and 17 preserve the one revert path and verify the older culprit when several changes land between observations. Options 20 and 23 cover uncertain input and a new merge during diagnosis.

A minimal combination of 2, 7, 11, and 16 would start and record observations, but it could assign fault to the newest merge. A replica of the live coordinator would improve causal isolation for load and capacity, but it would add another runtime and require dependencies beyond this ticket. The selected combination replays the failing case and pins that observation before a revert. It uses the board when the observations do not identify a merge.

There is no measured 100x gain. Main has no scheduled caller at the baseline. The pass condition is an isolated scheduled tick that selects the right merge and reverts through the normal PR boundary within two observations. A healthy or unreadable observation must cause zero revert calls.

## Delivery order

1. Wire the scheduled caller and prove correct attribution against an isolated Git history. Preserve the existing detector proof and cover the flag, unreadable input, and a moving head.
2. Keep the existing evidence overlay from #1764. Follow with separate PRs for the spool, learner rule, and merge recovery.
3. Use the incident logs to reproduce the gate and supervisor failures. The open #1661 owns overlapping queue changes first. Ticket scope must include the supervisor owner before its change can pass preflight.
