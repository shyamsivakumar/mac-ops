# MO-1479 held-out replay

The gym fits one sample per healthy development run and command class. Each sample is the longest observed gap for that class in the run. The limit in seconds is the next integer above the larger of the nearest-rank p99 plus 20% and the longest development sample. A class needs gaps from at least 100 healthy development runs. The existing incumbent thresholds apply where a class has no learned value.

## Recorded run history

Replay used `~/Code/artifacts/self-healing-harness/cap-raw.tgz` (SHA-256 `20f2ca4c8c082ab4b62f2341d60e20260c1030584e9fbd634da03d8827dbc02d`) with the gym's default split at `2026-11-25T21:00:00Z`. The archive has four item columns. For this run, a read-only SQLite projection from local T3 added a fifth column with allowlisted command prefixes. It joined `orchestration_v2_projection_turn_items` to archive `command_execution` items on run ID, status and update timestamp. The projection normalized shell, timeout and heavy wrappers and returned only matching prefix constants. A missing or ambiguous join left the fifth column absent. The input kept the archive run and cap timestamps and excluded the same ticket keys as the gym.

The projection matched 30,177 Git items, 15,909 GitHub CLI items, 298 full-check items, 126 unittest items and 26 build items. The 4,599 development runs supplied 4,115 healthy runs with model gaps, 1,272 with Git gaps, 717 with GitHub CLI gaps, 94 with full-check gaps, 47 with unittest gaps and 9 with build gaps. Full check, unittest and build use the incumbent on this sample.

Run the comparison with a copy of the policy and history so the original files stay intact. The gym accepts a directory with `runs.csv`, `items.csv` and `caps.log`.

```sh
replay=/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mo1479-replay-hm92e4fs
scratch=$(mktemp -d)
git show e45f5822:policy/turn_cap.json > "$scratch/turn_cap.json"
git show e45f5822:policy/history.jsonl > "$scratch/history.jsonl"
python3 coordinator/bin/policy_gym.py --learn --gate --data "$replay" \
  --incumbent "$scratch/turn_cap.json" --history "$scratch/history.jsonl" \
  --trigger "MO-1479 learned silence limits"
tail -n 1 "$scratch/history.jsonl"
```

The projected `items.csv` has SHA-256 `e4adab2fa22a1d74355cdeb743aa91e5941519f42d7fbeb571e56715641b3c09`.

| Held-out metric | Incumbent 10/50/135 min | Learned |
| --- | ---: | ---: |
| Healthy runs killed, required 0 of 1,383 | 0 | 0 |
| Median detected terminal hang, minutes from last activity | 10.00 | 12.47 |
| Terminal hangs detected out of 55 observed stalls | 13 | 12 |
| Total replay hours lost | 14.443 | 14.390 |

The replay calls a noncompleted run with at least two minutes of terminal silence a stall. The median includes detections during the observed stall window. Undetected stalls stay in the count. The learned policy lost fewer hours overall and detected one fewer terminal stall. This comparison applies to the archived replay.

```text
replay: dev=4599 held=1610 restart=4.1 min
learned limits (seconds): {"gh": 341, "git": 604, "model_turn": 748} -> ACCEPT
{"id": "turn_cap-2", "trigger": "MO-1479 learned silence limits", "expected_outcome": "zero healthy cuts and fewer held-out hours lost", "before_metric": 14.443, "after_metric": 14.39, "version": 2, "rollback_id": "turn_cap-1", "accepted": true, "learned": {"model_turn": 748, "gh": 341, "git": 604}}
```

## Proof on base and branch

`python3 -m unittest tests.test_learned_limits_learn_proof`

- On `origin/main` at `e45f5822ead277730233826b9136a1213c64581e`, exit 1. `ModuleNotFoundError: No module named 'tests.test_learned_limits_learn_proof'`.
- On this branch, exit 0. `Ran 4 tests`, `OK`.

| Failure path | Fixture |
| --- | --- |
| Activity switches from model to tool during a wait | `test_accepts_multiple_kinds_and_leaves_sparse_kind_on_incumbent` replays a full check after model activity and checks both hang medians. |
| Missing input or insufficient healthy runs | `test_insufficient_history_and_missing_data_fail_closed` checks exit 1 and unchanged policy. |
| History cannot be written | `test_history_write_failure_preserves_policy` supplies a directory as the history path and checks unchanged policy and no leftover staged file. |
| Multiple classes, including a sparse class | `test_accepts_multiple_kinds_and_leaves_sparse_kind_on_incumbent` checks the five learned values and the GitHub CLI hang at the 50-minute incumbent. |
| A faster candidate would cut a healthy run | `test_rejects_cutting_a_healthy_command_at_run_end` checks a rejection row and unchanged policy even when hours lost improve. |
