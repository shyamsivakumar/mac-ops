# Design: Stop 24x7 Shift Starts When Quota or Machine Load Is High (`MO-1390` / `#1193`)

Status: **Design spec only** (0 runtime code lines, 0 code files). Implementation waits for Shyam's approval of the exact quota and load thresholds and sign-off under `loop/tick.md` §4b before touching live shift policy or `lane_driver.py`.

## 1. Goal & Problem Statement

The 24x7 overnight shift (`coordinator/overnight/lane_driver.py` and `coordinator/overnight/overnight`) enforces a slot cap of **6**, a stall cap of **3**, and a retry cap of **2**, but has no machine-enforced quota or system-load intake stop. Playbook `PB-7` ("~70% quota used") is currently prose advice only. During long nights, the shift can continue starting new tickets while the primary Mac is already overloaded (load average >20–45) or while daily/weekly provider allowance is nearly exhausted, burning the remaining quota on thrashing runs.

This spec defines an enforceable pre-launch quota-and-load intake stop inspired by `PB-7` (~70% allowance) and Copybook's hard stop rule: when usage or machine load exceeds approved thresholds, the shift **starts no new work**, parks candidate items cleanly with a deterministic reason, and records that reason in the morning receipt.

## 2. Hard Invariants & Non-Goals

- **Slot cap stays at 6**: never raise the global slot cap above 6.
- **No mid-flight kills**: the stop blocks *new* ticket starts (`ticket start` / refill intake) only; already-running threads, gate reviews, and merges of finished PRs continue so open work drains cleanly.
- **No silent threshold invention in live code**: the thresholds in §3 are proposed defaults pending Shyam's explicit confirmation.
- **Zero GitHub Actions / Woodpecker, zero paid services, zero Ascend/`cairn`/`strata` touches, zero runtime code changes in this PR**.

## 3. Proposed Thresholds for Shyam's Approval

| Signal | Proposed Stop Threshold | Proposed Resume (Hysteresis) Threshold | Data Source |
|---|---|---|---|
| Provider quota / spend (`PB-7` baseline) | **>= 70%** of daily or active-window budget for the selected build provider (`models.json` / `~/.coordinator/spend.json` or `providers-blocked.json`) | **<= 60%** (or next window reset) | Local spend/usage ledger written by `dev.coordinator.spend` (`~/.coordinator/spend.json`) |
| Primary Mac CPU load (5-minute load average) | **>= `1.5 * cpu_count`** (e.g., `>= 18.0` on a 12-core Mac, `>= 24.0` on a 16-core Mac; normalized by `os.cpu_count()` so it adapts cleanly) | **<= `1.0 * cpu_count`** for 2 consecutive passes (10 minutes) | `os.getloadavg()[1]` (5m average avoids transient 1m spikes) |
| Primary Mac memory pressure / swap | **Critical** memory pressure (`kern.memorystatus_vm_pressure_level == 4`) or free swap headroom exhausted | **Normal** (`level == 1`) for 2 consecutive passes | `sysctl -n kern.memorystatus_vm_pressure_level` (non-blocking, <50ms) |

*Alternative tighter/looser options for Shyam*:
- Quota stop: **70%** (Recommended, matches `PB-7`), or **80%** (more throughput, less daytime headroom).
- Load stop: **`1.5x` cores on 5m avg** (Recommended), or fixed **load >= 15.0** regardless of core count.

## 4. Enforcement, Park Behavior & Morning Receipt

### 4.1 Policy Configuration

Store thresholds in a single JSON policy block (e.g., `coordinator/config/factory.json` under `"shift_guard"` or `run/policy.json` if introduced in Slice 1):
```json
{
  "shift_guard": {
    "enabled": false,
    "quota_stop_pct": 70,
    "quota_resume_pct": 60,
    "load5_per_core_stop": 1.5,
    "load5_per_core_resume": 1.0,
    "resume_consecutive_passes": 2,
    "telemetry_max_age_secs": 3600
  }
}
```
`enabled` defaults to `false` until Shyam approves thresholds and activates the 24-hour watch window.

### 4.2 Exact Park Behavior When Stopped

When `shift_intake_guard()` trips inside `lane_driver.py` before starting a new ticket:
1. **No `ticket start` / `coordq start` is issued** for new builds.
2. **In-flight work drains**: existing open PRs still gatekeep, review, and merge; dead-run settling still runs.
3. **Candidate recording (no destructive board mutation)**: do *not* move ready tickets out of `stage:todo` or mutate GitHub labels (which would lose queue order). Instead, record a single deduplicated ledger + journal entry (`shift_intake_paused`, reason `quota_high` or `load_high`, measured value, threshold, candidate ticket keys held) and print a structured log line:
   `SHIFT-GUARD HOLD: no new starts (reason=load_high load5=22.4 cap=18.0 held=[MO-123, AT-45])`.
4. **Morning receipt output**: the morning summary (`overnight` / `loop/decisions.md` digest) includes a dedicated `## Shift Intake Holds` section listing start/end timestamps, peak measured quota/load, threshold tripped, and count/keys of tickets deferred until load/quota recovered.

### 4.3 Hysteresis & Recovery

- State persists atomically in `~/.coordinator/shift-guard-state.json` (`paused: bool`, `reason`, `since`, `healthy_passes: int`).
- Once paused, intake resumes only after **all** guarded metrics stay at or below their resume threshold (`<= 60%` quota AND `<= 1.0 * cores` load5 AND normal VM pressure) for `resume_consecutive_passes` (default 2) consecutive lane passes (~10 minutes), preventing rapid pause/resume flapping.

## 5. Failure Behavior (Unreadable or Stale Telemetry)

| Failure Mode | Behavior |
|---|---|
| `spend.json` missing, malformed JSON, or older than `telemetry_max_age_secs` (1 hour) | **Fail closed for new starts** (`reason=quota_telemetry_stale_or_unreadable`), log warning, record in morning receipt, do *not* silently treat unknown usage as 0%. |
| `os.getloadavg()` or `sysctl` fails / returns non-numeric value | **Fail closed for new starts** (`reason=load_telemetry_unreadable`), log error line, leave existing PRs/gates running. |
| `shift-guard-state.json` corrupted | Reset safely to `paused=True, healthy_passes=0` for the current pass, rewrite atomically (`tmp` + `os.replace`), re-evaluate live telemetry. |
| Policy config missing or negative/out-of-range threshold (`quota_stop_pct <= 0` or `> 100`) | Reject invalid config with explicit stderr line; fail closed (no new starts) until fixed. |

## 6. Implementation Slices (`<=150` Runtime Lines / `<=3` Code Files Each)

1. **Slice 1 — Guard Evaluator & Telemetry Reader** (~100 lines, 2 files: `coordinator/overnight/shift_guard.py`, existing `coordinator/overnight/selftest.py`):
   - Pure evaluator + atomic hysteresis state + stale/unreadable telemetry fail-closed tests + dry-run CLI output. Zero changes to live `lane_driver.py` yet.
2. **Slice 2 — `lane_driver.py` Intake Hook & Morning Receipt** (~65 lines, 2 files: `coordinator/overnight/lane_driver.py`, `coordinator/overnight/selftest.py`):
   - Wire `shift_guard.allow_new_start()` before new-ticket refill (behind `enabled: false` default), journal `shift_intake_paused`, surface holds in morning receipt output.
3. **Slice 3 — Enablement + 24h Watch Window** (~10 lines, 1 file: `coordinator/config/factory.json` + `loop/watch-*.md`):
   - Flip `enabled: true` with Shyam's confirmed thresholds; stop rule = unexpected zero-start hold while quota <50% and load <0.8x cores (rollback = set `enabled: false`).

## 7. Approvals Required from Shyam Before Build

1. Confirm exact **quota stop / resume %** (proposed: `70%` / `60%`).
2. Confirm exact **load stop / resume** threshold (proposed: `1.5x` / `1.0x` cores on 5m avg, plus critical VM pressure).
3. Confirm `loop/tick.md` §4b watch-window rollout once Slice 1 & Slice 2 pass Astra gate.
