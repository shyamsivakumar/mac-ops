# MO-1708 recovery proof

PR #1776 landed at `435a2932fe31dedde01062b2f3a76c5f4e0ebc92`. The follow-up starts from `11480e246273d8c1eee3cfe905fc4601e549f5ce` and changes the supervisor pass and the wait graph's claim snapshot.

## Before and after

| Command | Baseline | With the fixes |
| --- | --- | --- |
| `python3 -m evidence.MO-1708.recovery_proof` | `FAILED (failures=1, errors=2)`. A stable manual claim prevented the release of #1. A `SubprocessError` escaped the supervisor on a readable journal, and an `AttributeError` escaped on a missing journal. | `Ran 4 tests`, `OK`. A stable manual claim allowed the cycle release and stayed held. A concurrent handover stopped the release. The wait graph error left recovery and background work running. A missing journal still stopped the pass. |
| `python3 -m unittest tests.test_wait_graph_deadlock` | `Ran 16 tests`, `OK`. The original proof is already on main. | `Ran 16 tests`, `OK`. The original three-ticket cycle, acyclic graph, rollback, source failures, and claim races still pass. |

## Live journal

| UTC window | Journal rows | Supervisor events | `wait_cycle_broken` | `claim` with reason `wait_cycle` | `wait_source_unreadable` |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-12-02 23:10:44 to 2026-12-03 23:10:44 | 9295 | 140 | 0 | 0 | 0 |

The installation receipt named `11480e246273d8c1eee3cfe905fc4601e549f5ce` at 23:09:18 UTC. The installed module and supervisor hook were present. The original graph entered main at 21:14:15 UTC, so 24 hours of ticks running the graph are UNVERIFIED. The live event count is for the trailing journal window. It measures recorded cycle breaks.

```sh
PYTHONPATH=coordinator/bin python3 - <<'PY'
from datetime import datetime
from history_store import query

end = datetime.fromisoformat("2026-12-03T23:10:44+00:00").timestamp()
print(query("""
    SELECT COUNT(*),
           COUNT(CASE WHEN actor = 'supervisor' THEN 1 END),
           COUNT(CASE WHEN event = 'wait_cycle_broken' THEN 1 END),
           COUNT(CASE WHEN event = 'claim' AND json_extract(data, '$.reason') = 'wait_cycle' THEN 1 END),
           COUNT(CASE WHEN event = 'wait_source_unreadable' THEN 1 END)
      FROM journal
     WHERE ts BETWEEN ? AND ?
""", (end - 86400, end), config={"historyStore": "off"}))
PY
```
