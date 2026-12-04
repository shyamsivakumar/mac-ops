# MO-1709 runs

## Red on origin/main (e0c0dcb84)

Command, from a detached worktree of origin/main with the proof test copied in:
`PYTHONPATH=. /usr/bin/python3 evidence/MO-1709/test_learner_tick.py`

```
    NOW = 1_800_000_000 - 1_800_000_000 % learner.TICK + learner.TICK
AttributeError: module 'coordinator.bin.learner' has no attribute 'TICK'
```

## Green on head

Command: `PYTHONPATH=. /usr/bin/python3 evidence/MO-1709/test_learner_tick.py`

```
Ran 8 tests in 0.001s

OK
```

## Replay of the live journal

Command: `/usr/bin/python3 evidence/MO-1709/replay.py`

### 2026-12-03 12:00-19:30 local (journal + drive.log + dispatch.log)

journal rows 4309, unreadable 0

| tick | waiting | by reason | idle (max - live) |
| --- | --- | --- | --- |
| 12-03 12:30 | 39 | coupled_cell 3, dependency 33, unknown 3 | 2 (6 - 4) |
| 12-03 13:00 | 40 | coupled_cell 8, dependency 30, unknown 2 | 1 (6 - 5) |
| 12-03 13:30 | 38 | coupled_cell 7, dependency 29, function_claim 1, unknown 1 | 2 (6 - 4) |
| 12-03 14:00 | 41 | coupled_cell 8, dependency 29, file_claim 1, function_claim 1, review_queue 1, unknown 1 | unknown |
| 12-03 14:30 | 39 | coupled_cell 10, dependency 24, file_claim 2, review_queue 1, unknown 2 | 4 (6 - 2) |
| 12-03 15:00 | 37 | coupled_cell 17, dependency 16, file_claim 1, function_claim 1, unknown 2 | unknown |
| 12-03 15:30 | 39 | coupled_cell 20, dependency 12, file_claim 3, function_claim 1, unknown 3 | 4 (6 - 2) |
| 12-03 16:00 | 37 | coupled_cell 17, dependency 12, file_claim 3, function_claim 2, unknown 3 | unknown |
| 12-03 16:30 | 33 | coupled_cell 18, dependency 12, unknown 3 | unknown |
| 12-03 17:00 | 32 | coupled_cell 15, dependency 15, file_claim 1, unknown 1 | unknown |
| 12-03 17:30 | 30 | coupled_cell 13, dependency 15, file_claim 2 | unknown |
| 12-03 18:00 | 31 | coupled_cell 14, dependency 15, file_claim 1, review_queue 1 | unknown |
| 12-03 18:30 | 29 | coupled_cell 11, dependency 15, file_claim 2, review_queue 1 | unknown |
| 12-03 19:00 | 22 | dependency 14, file_claim 6, function_claim 1, review_queue 1 | unknown |
| 12-03 19:30 | 31 | dependency 12, file_claim 6, function_claim 1, review_queue 1, unknown 11 | 1 (6 - 5) |

### 2026-12-04 12:00-now local (journal + drive.log + dispatch.log)

journal rows 777, unreadable 0

| tick | waiting | by reason | idle (max - live) |
| --- | --- | --- | --- |
| 12-04 12:30 | 0 | none | unknown |
| 12-04 13:00 | 0 | none | 6 (6 - 0) |
| 12-04 13:30 | 0 | none | 6 (6 - 0) |
| 12-04 14:00 | 5 | dependency 1, file_claim 1, function_claim 2, review_queue 1 | 2 (6 - 4) |
| 12-04 14:30 | 6 | dependency 1, file_claim 1, function_claim 2, review_queue 2 | 3 (6 - 3) |

### Detail at the last boundary

- idle_capacity []: Start 3 more builders (evidence ['drive.log:1796383561:0'])
- wait ['shyamsivakumar/alpha-agent#713']: Clear review_queue wait: #20744 (evidence ['events-2026-12.jsonl:26852'])
- wait ['shyamsivakumar/mac-ops#1704']: Clear function_claim wait: coordinator/bin/coordq cmd_gatekeep shyamsivakumar/mac-ops#1751 (evidence ['drive.log:1796382701:2'])
- wait ['shyamsivakumar/mac-ops#1709']: Clear file_claim wait: coordinator/bin/status_line.py shyamsivakumar/mac-ops#1773 (evidence ['drive.log:1796382701:1'])
- wait ['shyamsivakumar/mac-ops#1715']: Clear review_queue wait: #1800 (evidence ['drive.log:1796382701:0'])
- wait ['shyamsivakumar/mac-ops#1741']: Clear function_claim wait: coordinator/bin/gh_gateway.py below_floor,priority (evidence ['drive.log:1796382701:3'])
- wait ['shyamsivakumar/mac-ops#1819']: Clear dependency wait: shyamsivakumar/mac-ops#1660 (evidence ['drive.log:1796382701:4'])
