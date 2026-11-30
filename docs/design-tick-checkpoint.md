# Design: Checkpoint a Coordinator Tick on 600s SIGTERM for Clean Resume (`MO-1391` / `#1194`)

Status: **Design spec only** (0 runtime code lines, 0 code files). Implementation waits for independent design review and Shyam's sign-off under `loop/tick.md` §4b before modifying live `coord-tick` or `loop/tick.md`.

## 1. Goal & Problem Statement

`dev.coordinator.tick` (`coordinator/launchd/dev.coordinator.tick.plist`) runs `coord-tick` every 30 minutes on `morph/morph-dsv41flash` with a hard 600-second wall-clock limit: `coord-tick` sends `SIGTERM` to its process group at 600 seconds and follows with `SIGKILL` (exit 124). `loop/tick.md` instructs the tick to write a `loop/ticks.log` summary line if wall time passes 7 minutes, but that log line is human prose rather than machine-readable resume state. When a tick times out mid-investigation, everything it already checked and learned is lost, and the next tick starts over from zero.

This spec adds a structured, atomically written checkpoint on `SIGTERM` (and proactively at the 7-minute soft wrap) so the next tick resumes cleanly without repeating completed checks or losing partial findings.

## 2. Hard Invariants & Non-Goals

- **Preserve the 600-second hard cap**: do *not* raise the 600s tick kill limit.
- **Preserve the 7-minute soft wrap in `loop/tick.md`**: the 7-minute wrap stays intact and becomes the graceful checkpoint trigger before `SIGTERM`.
- **Do not touch `turn_cap` for builder turns**: builder 20-minute turn caps (`coordinator/overnight/turn_cap.py`) are out of scope.
- **Zero unverified third-party claims**: this design relies strictly on observed `mac-ops` / `coordinator` files (`dev.coordinator.tick.plist`, `loop/tick.md`, `loop/ticks.log`).
- **Zero runtime code changes, zero GitHub Actions/Woodpecker, zero Ascend/`cairn`/`strata` touches, slot cap stays at 6**.

## 3. Checkpoint File Location & Schema

### 3.1 Path & Locking

- Path: `~/Code/coordinator/loop/tick-checkpoint.json` (or `$COORD_TICK_CHECKPOINT` in isolated tests so proofs never touch live state).
- Single writer: `coord-tick` already holds its exclusive tick lock, preventing overlapping ticks from racing on the checkpoint file.

### 3.2 JSON Schema (`version: 1`)

```json
{
  "version": 1,
  "tick_id": "2026-11-30T22:30:00Z-pid12345",
  "created_at": "2026-11-30T22:39:45Z",
  "reason": "sigterm_600s",
  "elapsed_secs": 585,
  "completed_steps": ["read_state", "jobs_alive", "check_counts"],
  "learned": [
    {"repo": "shyamsivakumar/mac-ops", "fact": "lanes.log advanced 2m ago; 1 open PR #1337 in gate"}
  ],
  "remaining": [
    {"item": "check_stuck_threads", "context": "3 threads unread after cursor c_91"}
  ],
  "counts_snapshot": {"open_total": 14, "merged_today": 18},
  "actions_already_taken": ["labeled mac-ops#1299"]
}
```
Size cap: **<= 16 KiB** (max 30 `learned` entries, max 20 `remaining` entries, strings truncated cleanly with `"...[truncated]"` only if over cap) so resuming never bloats the next tick's prompt context.

## 4. Atomic Write Path on `SIGTERM` (and 7-Minute Wrap)

### 4.1 Grace Window Before `SIGKILL`

Currently `coord-tick` kills the child process group at 600s. The checkpoint design uses a 2-stage shutdown inside the 600s budget with **distinct completion vs. checkpoint-saved outcomes**:
1. **Clean completion (`exit 0`, no new checkpoint written by this `tick_id`)**: all steps finished; `coord-tick` removes any prior consumed `tick-checkpoint.json` so the next tick starts fresh.
2. **At `t = 420s` (7 minutes — existing `loop/tick.md` soft wrap, `exit 75` / `TICK_CHECKPOINT_SAVED`)**: tick atomically writes `tick-checkpoint.json` stamped with the current `tick_id` and `reason: "soft_wrap_420s"`, appends its `loop/ticks.log` line, and exits with dedicated code **`75`** (`EX_TEMPFAIL` / `TICK_CHECKPOINT_SAVED`, logged as healthy wrap rather than an error). `coord-tick` **preserves** any checkpoint whose `tick_id` matches the current run or on exit `75` / `124` — it ONLY deletes `tick-checkpoint.json` on `exit 0` when the file was NOT written/updated by the current `tick_id`.
3. **At `t = 585s` (`SIGTERM` warning, 15 seconds before the 600s `SIGKILL` ceiling)**:
   - `coord-tick` sends `SIGTERM` to the tick runner wrapper.
   - The signal handler sets a `shutting_down` flag, stops issuing new subprocess/model calls, flushes any partial progress collected by the wrapper (stdout/stderr summary, completed checklist steps, partial tool log tail, elapsed seconds, `tick_id`, `reason: "sigterm_600s"`) to `tick-checkpoint.json.<pid>.tmp` in the same directory, calls `fsync`, and atomically renames via `os.replace(tmp, checkpoint_path)`.
   - Exits cleanly within <= 5 seconds (`exit 124` preserved for telemetry/logging consistency; wrapper preserves the saved checkpoint for next-tick resume).
4. **At `t = 600s`**: if the process failed to exit after `SIGTERM`, `coord-tick` still sends `SIGKILL` as the unbreakable hard ceiling.

## 5. Next-Tick Resume & Staleness Guard

When the next tick starts (`coord-tick`):
1. Read `tick-checkpoint.json` if present.
2. **Validation & staleness guard**:
   - Require valid JSON dict with `version == 1` and parseable ISO-8601 `created_at`.
   - **TTL = 45 minutes** (1.5x the 30-minute `StartInterval` in `dev.coordinator.tick.plist`): if `now - created_at > 2700s`, archive/discard it as stale (`tick-checkpoint: stale (age=...), ignoring`), unlink it, and start a fresh tick.
   - Never resume from a checkpoint with `created_at` in the future (>60s clock skew -> treat as invalid and discard).
3. **Resume injection**:
   - Prepend a compact `## Resuming from prior tick checkpoint (<tick_id>, age=<N>m)` block to the tick prompt listing `completed_steps`, `learned`, `actions_already_taken` (so the tick never repeats an already-sent message or label edit), and `remaining` (prioritized first after the mandatory jobs-alive check).
   - **Safety invariant**: `jobs_alive` and `coordq status` are *always* re-checked live on resume (cached health from 30 minutes ago is never trusted blindly).
4. **Cleanup on clean completion only**:
   - Delete `tick-checkpoint.json` **only** when the tick exits `0` AND did not write a new checkpoint for the current `tick_id`. If the tick wrapped early (`exit 75`, `reason: "soft_wrap_420s"`) or hit the 585s warning (`exit 124`, `reason: "sigterm_600s"`), preserve `tick-checkpoint.json` intact for the next tick to resume.

## 6. Failure Paths & Edge Cases

| Failure Mode | Behavior |
|---|---|
| `SIGTERM` arrives mid-write | Temporary file `tick-checkpoint.json.<pid>.tmp` is never renamed until `flush + fsync` succeeds; old checkpoint (if any) remains intact and uncorrupted. |
| Corrupted / non-JSON / wrong-version checkpoint file | Log `tick-checkpoint: malformed, discarding`, unlink bad file, run a normal full tick (never crash `coord-tick`). |
| Disk full / `OSError` on checkpoint write | Log one-line stderr warning, remove partial `.tmp` file if created, still exit cleanly before `SIGKILL`. |
| Repeated timeouts across consecutive ticks (looping on one stuck item) | Track `consecutive_resumes` counter in checkpoint (max **2**); on the 3rd consecutive timeout, clear checkpoint, emit `ALERT: tick timed out 3x on <remaining[0]>`, and escalate instead of looping forever. |

## 7. Implementation Slices (`<=150` Runtime Lines / `<=3` Code Files Each)

1. **Slice 1 — Checkpoint Module & Atomic I/O** (~100 lines, 2 files: `coordinator/bin/tick_checkpoint.py`, existing `tests/test_tick_health.py` or `tests/test_prompt_paths.py`):
   - `write_checkpoint_atomic()`, `load_valid_checkpoint(max_age_secs=2700)`, `clear_checkpoint()`, size capping, `consecutive_resumes` cap, unit tests for valid/stale/corrupt/oversized/mid-write cases.
2. **Slice 2 — `coord-tick` 585s `SIGTERM` Trap & Resume Injection** (~85 lines, 2 files: `coord-tick` source in `mac-ops`, existing test file):
   - 585s `SIGTERM` + 600s `SIGKILL` two-stage watchdog, signal-safe checkpoint flush, resume-block injection into tick prompt, preserving checkpoint on `exit 75` (soft wrap) / `exit 124` (`SIGTERM`) / current-`tick_id` write and deleting only on clean `exit 0` completion without a new checkpoint.
3. **Slice 3 — `loop/tick.md` Soft-Wrap Integration + 24h Watch** (~15 lines, 1 doc + watch window):
   - Document 7-minute voluntary checkpoint write (`exit 75`) in `loop/tick.md`, preserve 600s cap, run 24h watch (`loop/watch-*.md`).

## 8. Approvals Required Before Build

1. Independent design review on this spec.
2. Shyam's approval under `loop/tick.md` §4b before modifying live `coord-tick` or `loop/tick.md`.
