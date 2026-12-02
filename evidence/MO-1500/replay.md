# MO-1500 replay: cron tick vs event-rule wake-ups

Window: last 3 days of journal rows (n=15854, span_hours=71.9, now_ts=1796197149).

## Wake-ups

| Rule | Count |
| --- | ---: |
| Cron tick wakes (30 min cadence) | 144 |
| Continue-like launch nudges | 122 |
| Coordinator/model wakes before (cron + continues) | 266 |
| Cron ticks with no actionable decision (empty) | 7 |
| Event-rule code decisions (any non-nothing) | 1075 |
| Event-rule model wakes (`next` or `stuck`) | 436 |
| via_tick rows | 83 |

Wasted wake-ups before: **7** empty cron ticks (plus **122** continue nudges the event rule replaces).
Wasted wake-ups after: **0** (`--once` prints nothing and wakes no model when the window is idle).

## Decision mix (event rule)

- `blocked_on_shyam`: 137
- `done`: 502
- `next`: 436

## Median minutes from finished work to the next action

Median (all pairs): **0.00** minutes (n=16).
No pairs longer than 3 seconds.

## Method

Cron wakes assume one coordinator wake every 30 minutes across the window. A tick is empty when `next_steps` on that bucket returns only `nothing`.
Event-rule model wakes count timestamp flushes where `next_steps` returns `next` or `stuck` (`done` / `blocked_on_shyam` stay in code and do not wake a builder).
Finished work is `merged` / `ticket_closed` / `attempt_ended`; the next action is `launched` / `fix_sent` / `ticket_started` / `attempt_started` / `gate_queued` on the same subject.
