# MO-1450 / MO-1476 Timings and Root-Cause Analysis

## Summary of empirical findings

1. **Real-log diagnosis (`~/Library/Logs/coordinator/lanes.log`, `~/Code/coordinator/queue/dispatch.log`, `~/Code/coordinator/queue/gatekeep.log`, `~/.local/state/coordinator/journal/events-2026-12.jsonl`):**
   - `lanes.log` line 107743 recorded `ITEM ERROR repo=shyamsivakumar/alpha-agent item=638 command='/Users/shyamsivakumar/.local/bin/coordq start ...' exit=-15 output=''` right after `#18990` was enqueued at `2026-12-02 01:16:34.835`.
   - `gatekeep.log` reported multi-tens-of-seconds `queue=` times:
     - `2026-12-02 02:33:23 gatekeep timing: total=239.7s pr_list=3.2s pr_reads=56.8s scope=25.9s proof=63.9s queue=55.4s other=34.4s`
     - `2026-12-02 05:24:02 gatekeep timing: total=98.8s pr_list=2.3s pr_reads=53.2s scope=0.4s proof=1.4s queue=33.1s other=8.3s`
     - `2026-12-02 05:28:16 gatekeep timing: total=74.3s pr_list=2.2s pr_reads=38.0s scope=0.3s proof=1.2s queue=26.1s other=6.6s`
   - `dispatch.log` recorded **1,039** `lock held by another run, skipping` entries (**58** on `2026-12-02` alone between `00:00` and `05:35`).

2. **Before measurement — profiling `queue.lock` hold time on `origin/main` (`83d6dee7` / `7a7c2d31`):**
   - Instrumenting `coordq.Lock.__enter__` / `__exit__` on a live `coordq gatekeep --dry-run` (`total=59.77s`, `pr_list=1.8s`, `pr_reads=40.3s`, `scope=0.0s`, `proof=4.1s`) showed `cmd_gatekeep` acquired `queue.lock` 3 times with **max hold = 0.0136 s** (`0.0105s`, `0.0136s`, `0.0084s`; sum `0.0325s`).
   - `gatekeep`'s GitHub/PR/scope/proof reads already ran outside `queue.lock` (only `journal.assigned_arm(..., gate=True)` at `cmd_gatekeep` line 4585 and `recut`'s `cmd_start` call sat inside `queue.lock`).
   - Instead, `timed("queue")` wrapped `with timed("queue"), model_list.blocked_lock(), Lock(True):`, so `queue=26.1s–55.4s` measured **wait time** blocked behind `queue.lock` (which also caused live `gatekeep` to hold `blocked_lock()` while blocked on `queue.lock`).
   - Correlating `events-2026-12.jsonl` and `dispatch.log` proved **what actually held `queue.lock` for tens of seconds**: `cmd_start` and `cmd_dispatch` both held `queue.lock` across the entire `drain()` loop (`live()`, `active_thread_ids()`, `reconcile_reservations()` T3 status RPCs, `rebalance_launch_args()` / `orb_project()`, and sequential `call("t3_thread_launch", ...)` / `orb.launch()` calls):
     - `2026-12-02 05:27:31.540` – `05:27:55.660`: consecutive `cmd_start -> drain()` calls (`#19381` then `#19382`) held `queue.lock` for **24.2 s** straight (`#19382` alone held `queue.lock` for **14.85 s** while launching), blocking `cmd_dispatch` (`05:27:33 lock held by another run, skipping`) and blocking `gatekeep` (`queue=26.1s`; `gate_queued #19383` fired `78 ms` after `#19382` released `queue.lock`).
     - `2026-12-02 02:32:21` – `02:32:43`: `drain()` held `queue.lock` across 5 sequential launches (`#19090`–`#19087`, `22+ s`), contributing directly to the `02:33:23` pass's `queue=55.4s`.

## Fix implemented (`coordinator/bin/coordq`)

- Serialize `drain()` passes on a dedicated `drain.lock` (`cmd_dispatch` and `cmd_start` both take non-blocking `Lock(False, "drain.lock")`), leaving `queue.lock` solely for fast local read-modify-write transitions of `queue.json`.
- Release `queue.lock` in `drain()` around slow T3/Orb calls (`live()`, `active_thread_ids()`, `launch_statuses()`, `rebalance_launch_args()`/`read_rules()`, and each `call(...)` launch step), reloading fresh `queue = load()` and re-validating `item` under `queue.lock` before every `save(queue)`.
- Release `queue.lock` in `cmd_start` immediately after persisting the enqueued item, attempt non-blocking `Lock(False, "drain.lock")` with a bounded `START_DRAIN_BUDGET` (`15s` default, via `COORDQ_START_DRAIN_BUDGET`) so a `coordq start` never blocks behind another `drain()` or spends >150 s draining a large backlog.
- Move `journal.assigned_arm(..., gate=True)` before `with timed("queue"), model_list.blocked_lock(), Lock(True):` in `cmd_gatekeep`.

## Before vs. After measurements

| Measurement | Before (`origin/main`, `83d6dee7`) | After (HEAD) |
|---|---|---|
| `coordq gatekeep --dry-run` `queue.lock` max hold (real run) | `0.0136 s` (3 acquisitions, sum `0.0325 s`, `total=59.77 s`) | `0.0129 s` (1 acquisition, sum `0.0129 s`, `total=59.91 s`; note `queue=12.3s` wait was against the still-installed unpatched LaunchAgent holding `blocked_lock` while waiting on old `drain()`) |
| `coordq start` during slow `drain()` launch (`tests.test_coordq_start_not_blocked_proof`) | Blocked on `queue.lock` until slow launch finished (>3 s timeout FAIL; in production 15–55+ s) | Completed in `< 0.1 s` (`Ran 5 tests in 0.109s OK`) |
| `coordq start` during slow `gatekeep` PR read + `journal.assigned_arm` | `journal.assigned_arm(..., gate=True)` ran inside `queue.lock` (FAIL) | `cmd_start` completed in `< 0.1 s`; `journal.assigned_arm` ran outside `queue.lock` (PASS) |
| `queue.lock` held during `drain()` `call()` / `live()` | Held for full duration of all T3/Orb reads and launches (`14.85–24.2 s` observed in live journal) | Released around all T3/Orb reads and launches; held only for local JSON read-modify-write (`~10–15 ms`) |

## Red-then-green empirical proof

### Red on detached `origin/main` (`6bd30a1d`)

Command:
```
python3 -m unittest -v tests.test_coordq_start_not_blocked_proof
```
Trimmed output (`ORIGIN_MAIN_EXIT=1`):
```
test_cli_start_completes_under_10s_with_free_drain_lock_and_slow_pending_launch ... ERROR
  subprocess.TimeoutExpired: Command '[.../coordq', 'start', ...]' timed out after 10 seconds
test_concurrent_gatekeep_passes_queue_same_gate_once ... ok
test_every_save_holds_queue_lock_and_no_lost_concurrent_start ... FAIL
  AssertionError: False is not true : second coordq start blocked on queue.lock while drain() was in call()
test_failure_paths_drop_mid_wait_bad_read_partial_failure_multi_value ... FAIL
  AssertionError: Lists differ: [('t3_thread_send', {'threadId': 't-drop', 'message': 'drop me'}, None)] != [] : dropped item must not be launched after mid-wait drop
test_multi_step_sync_drain_stops_before_second_step_when_budget_expires ... FAIL
test_self_review_regressions_reserved_drop_budget_and_dropped_start_output ... FAIL
  AssertionError: SystemExit not raised
test_start_not_blocked_behind_slow_drain_launch ... FAIL
  AssertionError: True is not false : coordq start blocked on queue.lock while drain() ran a slow launch
test_start_not_blocked_behind_slow_gatekeep_reads_and_arm_lookup ... FAIL
  AssertionError: Lists differ: [True] != [False] : journal.assigned_arm ran while queue.lock was held

Ran 8 tests in ~19s
FAILED (7 failing/timed-out cases)
```

### Green on HEAD

Command:
```
python3 -m unittest -v tests.test_coordq_start_not_blocked_proof
```
Output (`exit 0`):
```
test_cli_start_completes_under_10s_with_free_drain_lock_and_slow_pending_launch ... ok
test_concurrent_gatekeep_passes_queue_same_gate_once ... ok
test_every_save_holds_queue_lock_and_no_lost_concurrent_start ... ok
test_failure_paths_drop_mid_wait_bad_read_partial_failure_multi_value ... ok
test_multi_step_sync_drain_stops_before_second_step_when_budget_expires ... ok
test_self_review_regressions_reserved_drop_budget_and_dropped_start_output ... ok
test_start_not_blocked_behind_slow_drain_launch ... ok
test_start_not_blocked_behind_slow_gatekeep_reads_and_arm_lookup ... ok

Ran 8 tests in 0.988s
OK
```
