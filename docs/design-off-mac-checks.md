# Design: Place Heavy Scheduled Checks Off the Primary Mac (`MO-1389` / `#1192`)

Status: **Design spec only** (0 runtime code lines, 0 code files). Implementation waits for independent design critiques from two other model families, Shyam's approval, and Shyam's sign-off under `loop/tick.md` §4b for any schedule or LaunchAgent changes.

## 1. Goal & Problem Statement

Heavy scheduled checks (repo fast-checks, `scripts/check.sh` runs, gate verification passes, and future nightly reviews) currently execute on the primary Mac alongside live Coordinator sessions, short ticks, `coordq` dispatch, the decisions board, and parallel builder worktrees. Under parallel load, the primary Mac has hit load averages around 45 and dropped offline.

This spec defines a first-cut placement layer that offloads heavy scheduled checks and check-heavy gate runs onto the existing `m1` box (`ssh m1` / `shyams-m1`, documented in `docs/m1-ci-box.md`) while keeping the Coordinator, short ticks (`dev.coordinator.tick`), `coordq` dispatch (`dev.coordinator.dispatch`), lane orchestration (`dev.coordinator.lanes`), and the decisions board local on the primary Mac.

## 2. Hard Invariants & Non-Goals

- **Zero GitHub Actions or Woodpecker workflows**: all checks remain agent/CLI checks invoked over SSH on `m1` (Woodpecker was retired in MO-183).
- **Zero paid cloud spend or new hardware**: first cut uses only the existing `m1` box. Any paid cloud session (e.g., `claude --cloud`) or new machine requires Shyam's explicit spend approval.
- **Zero unattended full-access worker default**: never introduce `bypassPermissions` or `danger-full-access`.
- **Scope exclusions**: zero touch to Ascend, `cairn`, or `strata`; slot cap remains at **6**.
- **Zero live changes in this ticket**: no edits to LaunchAgents, `coordq`, `lane_driver.py`, or `heavy`.

## 3. Placement Architecture (`m1` First)

### 3.1 What Stays Local vs. What Moves to `m1`

| Workload | Placement | Why |
|---|---|---|
| Interactive Coordinator (`t56`), Herdr UI, `decisions.json` | **Primary Mac (local)** | Low-latency human interaction and single-writer local state (`~/.coordinator/`). |
| `dev.coordinator.tick`, `dev.coordinator.dispatch`, `dev.coordinator.lanes`, `dev.coordinator.gatekeep`, `dev.coordinator.turncap` | **Primary Mac (local)** | Lightweight control plane; owns queue locks and T3 thread state. |
| Heavy repo checks (`mac_ops_fast_check.py`, `scripts/check.sh`, `overnight selftest.py` full suite) | **`m1` (off-Mac via SSH)** | CPU/memory spikes cause primary Mac load >45; read-only checkout + commit SHA checkout is stateless. |
| Heavy scheduled reviews (e.g., `#1200` nightly `main` review if approved) | **`m1` (off-Mac via SSH)** | Long read/test loops isolated from primary Mac interactive work. |

### 3.2 Routing Criteria

A placement helper (`placement_target(job_kind, repo, env)`) selects `m1` only when **all** conditions hold:
1. `COORD_OFFMAC_CHECKS=1` is explicitly enabled in config/env (default `0` until Shyam approves rollout and watch window passes).
2. `job_kind` is in the heavy allowlist: `{"repo-check", "gate-check", "nightly-review"}` (never control-plane jobs, never Ascend/`cairn`/`strata`).
3. `m1` health probe passes (see §3.3).

### 3.3 Health Check & Capacity Guard on `m1`

Before routing a heavy job to `m1`, run a single bounded probe (`ssh -o BatchMode=yes -o ConnectTimeout=5 m1 ...`, 10s total timeout):
1. **Reachability**: SSH exits 0 without interactive auth.
2. **Disk headroom**: free space on `/` or `/System/Volumes/Data` >= 15 GiB (aligned with `docs/m1-ci-box.md` alert floor; note `docs/m1-ci-box.md` records `m1` needed cleanup to stay above 15–25% free).
3. **Load guard**: `m1` 1-minute load average below configurable cap (default `8.0` for M1 8-core).
4. **Tooling & repo mirror**: verify target bare mirror/worktree root exists under `~/Code/.ci-mirrors/<repo>`, `git fetch origin <sha>` succeeds, and every runner tool required by the target repo's check profile (`python3`, `git`, `ruff`/`uvx`, `java` + `tla2tools.jar` for `mac-ops`, `amp` where required) is executable on the configured `PATH`.

### 3.4 Execution Contract on `m1`

1. Primary Mac pushes or verifies `<sha>` is reachable on `origin` (or streams a `git bundle` over SSH if checking an unpublished branch — avoiding any write to `main`).
2. `m1` checks out `<sha>` into a detached ephemeral worktree under `/tmp/coord-check-<repo>-<shortsha>-<pid>`, runs the exact repo check command under `timeout 900` with isolated `HOME`/`TMPDIR`, and writes structured JSON + trimmed proof text to stdout.
3. `m1` removes the ephemeral worktree in a `finally` trap; primary Mac receives exit code + proof text and records `evidence/<KEY>-<n>/check-proof.md` or gate status locally (single writer stays on primary Mac).
4. Concurrency on `m1` is capped by a remote `flock` / `heavy`-style lockfile (`/tmp/m1-heavy.lock`, max 1 heavy check at a time initially) so `m1` itself cannot thrash.

## 4. Failure & Fallback Behavior

Every placement outcome — remote pass/fail, fallback to local `heavy`, or deferral — records **exactly one** structured journal row (`kind: "offmac_check"`, fields: `job_id`, `repo`, `sha`, `target`, `outcome`, `reason`, `elapsed_s`) via `coordinator/bin/journal.py` at final completion (never duplicate rows for probe failure + fallback).

| Failure Mode | Behavior |
|---|---|
| `m1` SSH unreachable / timeout (>10s) | Mark `m1` unhealthy in a 5-minute local TTL cache (`~/.coordinator/m1-health.json`), fall back to local serialized `heavy` execution if primary Mac 1m load < local threshold (else defer to next pass — never crash or drop the job), and emit **exactly one** journal row recording `target: "local_fallback"` or `target: "deferred"` with `reason: "m1_unreachable"`. |
| `m1` disk < 15 GiB or load >= cap | Refuse remote placement, fall back to local `heavy` (if primary Mac load permits) or defer with an `m1-degraded` info note, and emit **exactly one** journal row with `reason: "m1_low_disk"` or `"m1_high_load"`. |
| Missing runner tool / dependency on `m1` (e.g., `python3`, `java`, `tla2tools.jar`, `ruff`/`uvx`, `amp`, or repo mirror absent) | Probe returns `status: "missing_tool"` naming the absent binary/artifact and caches the missing-tool reason for 5 minutes (no partial remote run). Immediately fall back to local serialized `heavy` execution when primary Mac 1m load < local threshold, or defer when local `heavy` is busy/overloaded; emit **exactly one** journal row (`target: "local_fallback"` or `"deferred"`, `reason: "missing_tool:<name>"`). |
| Mid-run SSH disconnect | Exit non-zero (`OFFMAC_TRANSPORT_ERROR`), never report PASS, clean stale remote worktrees older than 2 hours on next probe, retry once locally or next pass, and emit **exactly one** journal row for the final outcome. |
| Bad input (unknown repo, non-hex SHA, excluded repo like Ascend/`cairn`/`strata`) | Fail closed with exit code 2 before SSH invocation; never run arbitrary shell strings on `m1`. |
| Multi-job contention | Remote lock serializes heavy jobs on `m1` (`WAITING: m1 heavy busy`, matching local `heavy` contract) so two heavy runs never collide. |

## 5. Implementation Slices (`<=150` Runtime Lines / `<=3` Code Files Each)

1. **Slice 1 — Health Probe & Placement Helper** (~90 lines, 2 files: `coordinator/bin/offmac.py`, `tests/test_offmac.py` -> or existing test file per repo rule):
   - Pure placement decision (`placement_target`), `m1` SSH probe parser (including runner-tool presence checks), 5-minute TTL cache, fail-closed validation, unit tests for unreachable/low-disk/high-load/missing-tool/excluded-repo cases.
   - Zero live schedule changes; feature flag `COORD_OFFMAC_CHECKS=0` by default.
2. **Slice 2 — Remote Check Runner (`offmac run`)** (~120 lines, 2 files: `coordinator/bin/offmac.py`, `coordinator/bin/heavy` or caller):
   - Ephemeral detached worktree execution on `m1` with `flock` serialization, `timeout 900`, proof capture, and local `heavy` fallback on `m1` unavailability or missing runner tools (recording exactly one journal row per run).
   - **Dry-run isolation contract (`offmac run --dry-run`)**: forces read-only execution by redirecting `COORD_QUEUE_PATH`, `COORD_BOARD_PATH`, and `COORD_JOURNAL_PATH` to an ephemeral `mkdtemp` scratch directory, skipping all `coordq` / board / journal writes on live paths, and printing the placement + proof diff to stdout. Slice 2 proof MUST snapshot `sha256` and `mtime` before and after `--dry-run` for the live queue (`~/.coordinator/queue/queue.json`), live board (`~/Code/coordinator/decisions.json`), and live journal (`~/.coordinator/journal.jsonl`) and assert all three are byte-identical / untouched.
3. **Slice 3 — Gatekeep / Scheduled Check Opt-In + 24h Watch** (~60 lines, 2 files: `coordinator/bin/coordq`, `coordinator/launchd/...`):
   - Wire `COORD_OFFMAC_CHECKS=1` into one low-risk repo check first (`mac-ops` or `strategy-replay-workbench`), with a 24-hour `loop/watch-*.md` window and stop rules (rollback = flip `COORD_OFFMAC_CHECKS=0`).

## 6. Approvals Required Before Any Build Starts

1. Independent design critiques from two other model families on this spec.
2. Shyam's approval to proceed with `m1`-first slices (and confirm `m1` disk headroom per `docs/m1-ci-box.md`).
3. Shyam's approval under `loop/tick.md` §4b before Slice 3 touches any live LaunchAgent plist or scheduled check placement.
4. Explicit separate approval from Shyam before any paid cloud runner or new hardware is ever considered.
