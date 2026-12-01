# MO-1416 Alarm Heal & Raise-Once 14-Day Journal Replay

## Pass bar
- Repeated raises of one open incident after applying the new `coordinator/overnight/alarms.py` rule: **0** (`bar: 0 after`).
- Every distinct new incident (first raise or raise after heal/withdrawal) still pages once (`0` dropped real incidents).
- Every in-window withdrawal heals the open alarm and journals `alarm_withdrawn` with `healed=True, reason="healed"`.

## Replay method
Read all `alarm_raised` and `alarm_withdrawn` rows from the last 14 days of `~/.local/state/coordinator/journal/events-2026-*.jsonl` (sorted by `ts`, window `2026-11-21T16:07:42Z .. 2026-12-01T23:21:01Z`, 1,852 rows total; 1,764 on live boards `decisions.json` and `mac-ops-owner.json`).

Replay every row through `coordinator/overnight/alarms.py` (`alarms.alarm_event` and `alarms.change_board`), assigning a distinct `cause` (`pass-<idx>`) on every raise to simulate the real-world cause/title drift (e.g. changing stalled-item lists, waiting-repo lists, failing-job sets, or PR heads) that caused `alarm_shape(held) != alarm_shape(item)` on `origin/main` to emit duplicate `alarm_raised` rows for already-open alarms.

## Before vs After

### Live boards (`decisions.json` + `mac-ops-owner.json`)

| Metric | Before (`origin/main` journal) | After (`alarms.py` on head) | Bar |
|---|---:|---:|---|
| Total `alarm_raised` | 1,224 | 813 | — |
| Distinct open-incident raises preserved | 813 | 813 | 100% preserved |
| **Repeated raises of one open incident** | **411** | **0** | **0** (PASS) |
| Repeated raises of one open incident within 10 min | 97 | 0 | 0 (PASS) |
| In-window heals (`alarm_withdrawn`, `healed=True`) | 495 (plus 45 pre-window) | 495 | 100% of in-window |

### All journal rows (including scratch-board test rows recorded in journal)

| Metric | Before (`origin/main` journal) | After (`alarms.py` on head) | Bar |
|---|---:|---:|---|
| Total `alarm_raised` | 1,296 | 881 | — |
| Distinct open-incident raises preserved | 881 | 881 | 100% preserved |
| **Repeated raises of one open incident** | **415** | **0** | **0** (PASS) |
| Repeated raises of one open incident within 10 min | 101 | 0 | 0 (PASS) |
| In-window heals (`alarm_withdrawn`, `healed=True`) | 509 (plus 47 pre-window) | 509 | 100% of in-window |

## Top 10 alarms by repeated raises while open (before -> after)

| Alarm ID | Raises before -> after | Repeated while open before -> after |
|---|---:|---:|
| `factory-watchdog` | 117 -> 29 | 88 -> 0 |
| `factory-overnight-stall` | 51 -> 10 | 41 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-1867` | 31 -> 1 | 30 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2230` | 17 -> 1 | 16 -> 0 |
| `overnight-selftest` | 38 -> 24 | 14 -> 0 |
| `factory-zero-merge` | 45 -> 34 | 11 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2234` | 11 -> 1 | 10 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-1709` | 9 -> 1 | 8 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2240` | 8 -> 1 | 7 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2317` | 8 -> 1 | 7 -> 0 |

## Reproducible command and output

```
Window: 2026-11-21T16:07:42Z .. 2026-12-01T23:21:01Z (1852 rows)
ALL BOARDS BEFORE: raises=1296 withdrawals=556 repeated_open=415 repeated_10m_open=101 distinct_incidents=881
ALL BOARDS AFTER:  raises=881 withdrawals=509 repeated_open=0 repeated_10m_open=0 distinct_incidents=881 healed_marked=509
LIVE BOARDS BEFORE: raises=1224 withdrawals=540 repeated_open=411 repeated_10m_open=97 distinct_incidents=813
LIVE BOARDS AFTER:  raises=813 withdrawals=495 repeated_open=0 repeated_10m_open=0 distinct_incidents=813
```

Note on withdrawals delta (540 -> 495 on live boards): all 45 dropped withdrawals in the replay were withdrawals of alarms opened before the journal start (`2026-11-21T16:07:42Z`), which were absent from the empty initial replay board state (`unmatched pre-window withdrawals: 45, duplicate consecutive withdrawals: 0`).
