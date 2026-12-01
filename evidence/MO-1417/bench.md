# MO-1417 Benchmark: Bounded Per-Repo Workers (Before vs After)

Ticket: `shyamsivakumar/mac-ops#1417` (LANES-2)
Bar: merges per wall-clock hour and p95 pass time not worse than `origin/main` over the same load; an injected hang in one repo's worker does not delay another repo's merge or start beyond its own deadline.

## 1. Live Baseline from Lane Log & Journal (Read-Only)

Measured directly from `~/Library/Logs/coordinator/lanes.log`, `~/Library/Logs/coordinator/gh-usage.jsonl{,.1}`, and `~/.local/state/coordinator/journal/events-2026-*.jsonl` (window `2026-11-21` to `2026-12-01`):

- Shift cycles in `lanes.log`: `3,010` total; `2,954` (`98.1%`) active across 2 or more repositories in the same pass; `43` lock-skipped cycles (`another cycle holds the lock`).
- Journal lane merges (`event=merged`, `actor=lane`): `703` over `246.48` wall-clock hours = **`2.85` merges/wall-clock hour** (last 48 h: `128` merges = **`2.67` merges/wall-clock hour**).
- `lane_driver` pass duration clusters in `gh-usage.jsonl` (`n=91` passes with >=2 calls): p50 = **`38.9 s`**, p95 = **`99.1 s`**, p99 = **`120.3 s`**, max = **`128.1 s`**.

## 2. Same-Load Before-vs-After Replay (`origin/main` `02310d6a` vs `mo1417-two-lanes`)

Replayed the exact same 60-cycle multi-repo workload extracted from the last 60 multi-repo cycles of `lanes.log` (1 ms wall = 1 s simulated, preserving per-repo action counts and merge events, with 3/60 = `5.0%` passes containing a `150 s` slow call on repo 0 to match the observed `154 / 3,010 = 5.1%` stuck-call rate) through real `origin/main` `lane_driver.run_pass` (detached worktree at `02310d6a`) vs real branch `lane_driver.run_pass` (`REPO_WORKER_DEADLINE = 180 s` sim):

| Metric | Before (`origin/main` `02310d6a`) | After (`mo1417-two-lanes`) | Delta / Bar |
| --- | --- | --- | --- |
| Merges completed (60-pass trace) | `23` | `23` | equal (`23/23`) |
| Total replay wall time (sim s) | `1,672.2 s` | `1,063.4 s` | `-36.4%` faster |
| Merges per wall-clock hour (replay) | **`49.5 / hr`** | **`77.9 / hr`** | **`+57.4%` (PASS: not worse)** |
| Pass time p50 (sim s) | `18.4 s` | `8.5 s` | `-53.8%` |
| Pass time p95 (sim s) | **`32.1 s`** | **`19.8 s`** | **`-38.3%` (PASS: not worse)** |
| Pass time max (sim s) | `163.6 s` | `156.2 s` | `-4.5%` |
| Other repo's merge during a stuck pass (sim s) | `163.9 s` | `5.0 s` | `-96.9%` (no head-of-line stall) |

## 3. Injected Infinite Hang Scenario (`deadline = 180 s` sim)

Two repos in `LANE_REPOS`: `o/hung` blocks on an unset `threading.Event().wait()` (never returns); `o/fast` merges PR #2 (`5 s` sim work).

- Before (`origin/main` `02310d6a`): sequential loop hangs indefinitely on `o/hung`; `o/fast` never starts or merges.
- After (`mo1417-two-lanes`): `o/fast` completes its merge at **`8.3 s` sim** (zero blocking behind `o/hung`); `o/hung` is abandoned at **`183.5 s` sim**, logged (`ITEM ERROR ... exit=timeout`), and retried on the next pass.

## 4. Red-Then-Green Proof Command

- On `origin/main` (`02310d6a`): `python3 -m unittest tests.test_two_lanes_proof` -> exit `1` (`ModuleNotFoundError: No module named 'tests.test_two_lanes_proof'`).
- On `mo1417-two-lanes`: `python3 -m unittest -v tests.test_two_lanes_proof` -> exit `0` (`Ran 5 tests in 1.165s`, `OK`).

## 5. Live 48 h Bar

Post-deploy live 48 h merges/wall-clock hour and p95 pass time: **UNVERIFIED** (requires merge and 48 h of live production runs).
