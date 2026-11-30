# Design: One Shared Size-Capped Context Store with Per-Task `STATE.md` (`MO-1392` / `#1195`)

Status: **Design spec only** (0 runtime code lines, 0 code files). Implementation slices wait for design approval; no existing `CLAUDE.md`, `notes.md`, or `coordinator-refresh` files are modified in this ticket.

## 1. Goal & Problem Statement

Coordinator standing context is currently spread across unbounded files: `CLAUDE.md`, `notes.md` (490 lines / 84,567 bytes), `specs/lane.md`, `loop/tick.md`, `playbook.md`, `AGENT-RULES.md`, and `loop/decisions.md` (945 lines / 355,612 bytes). `coordinator/bin/coordinator-refresh` appends a new `## Handoff <stamp>` section to `notes.md` on every refresh with no cap, causing monotonic startup bloat and stale/contradictory guidance across fresh Coordinator sessions and headless ticks.

This spec defines **one shared, size-capped context store** with an explicit cap per file and a `<= 40`-line `STATE.md` per active task so every Coordinator thread and tick boots from the exact same small, predictable context budget.

## 2. Hard Invariants & Non-Goals

- **Confirmed starting caps (exact values from source brief — never silently invented)**:
  - Goal file: **<= 8,000 characters**
  - Standing instructions file: **<= 16,000 characters**
  - Auto-kept memory file: **<= 10,000 characters** (proposed explicit starting cap leaving 2,000 chars inside the 48,000-char boot ceiling for parked-task index + `coordq status` summary; confirm with Shyam before Slice 1 freezes it)
  - Per-task `STATE.md`: **<= 40 lines AND <= 2,000 characters** (prevents single-line bloat from breaking the startup token budget)
- **No silent truncation of critical decisions**: writers refuse or require explicit compaction when over cap.
- **No wholesale deletion of history**: existing `notes.md` and `loop/decisions.md` stay archived on disk, readable on demand, never loaded wholesale on startup.
- **Zero runtime code changes, zero GitHub Actions/Woodpecker, zero paid services, zero Ascend/`cairn`/`strata` touches, slot cap stays at 6**.

## 3. Shared Context Store Layout & Caps

Root directory: `~/Code/coordinator/context/` (configurable via `$COORD_CONTEXT_DIR` for isolated tests).

| File Path | Purpose | Hard Cap | Update Cadence |
|---|---|---|---|
| `context/GOAL.md` | Current portfolio priorities, active milestones, and Shyam's standing priorities. | **8,000 chars** | Updated only when Shyam changes portfolio goals or an epic closes. |
| `context/INSTRUCTIONS.md` | Distilled standing operating rules for Coordinator threads & ticks (replaces reading 5 overlapping docs at boot). | **16,000 chars** | Updated via gated `mac-ops` PR or explicit standing-rule change. |
| `context/MEMORY.md` | Compact durable facts (active watch windows, known upstream flakiness, key tab IDs, permanent lessons). | **10,000 chars** (confirm with Shyam) | Auto-compacted on `coordinator-refresh` when a milestone closes; superseded facts move to archive. |
| `context/tasks/<repo-key>-<issue>/STATE.md` | Live working state for one active task/epic: Goal (1 line), Approved items, Remaining work, Key decisions, Active PR/branch. | **40 lines AND 2,000 chars** | Updated atomically at each milestone (start, PR opened, gate verdict, re-cut, merge/close). |
| `context/archive/<YYYY-MM>/` | Rotated older handoffs, retired `STATE.md` files, and immutable snapshots of `notes.md` / `loop/decisions.md`. | Unbounded (never loaded at startup) | Appended on rotation / task close. |

Complete startup boot input budget (every single item read at boot is bounded):
- Core files (`GOAL.md` + `INSTRUCTIONS.md` + `MEMORY.md`): `8,000 + 16,000 + 10,000 = 34,000 chars`.
- Active task slots (max **6** loaded inline at boot, matching the slot cap of 6): `<= 6 * 40 = 240 lines` AND `<= 6 * 2,000 = 12,000 chars`.
- Parked-task path index (tasks beyond the 6 active slots, filename only): **`<= 1,000 chars`** (deterministically truncated with a `(+N more parked tasks in context/tasks/)` tail line if paths exceed 1,000 chars).
- `coordq status` boot summary: **`<= 1,000 chars`** (compact queue summary; full status read on demand).
- **Hard boot ceiling across ALL boot inputs**: **`34,000 + 12,000 + 1,000 + 1,000 = 48,000 chars`** (`<= 48,000 chars` total, ~12k tokens vs >100k tokens reading raw `notes.md` + `decisions.md`). `context_store.py boot-pack` enforces the 48,000-char total invariant across all six components before emitting boot input.

### 3.1 Per-Task `STATE.md` Template (<= 40 Lines, <= 2,000 Chars)

```markdown
# <KEY>-<N> · <Short Title>
Updated: <YYYY-MM-DD HH:MM UTC> | Status: <todo|building|gated|blocked|done>
PR/Branch: <pr or none> | Owner: <tab/thread>

## Approved
- <explicit Shyam approval or standing rule>

## Remaining
- <concrete next step>

## Key Decisions
- <date>: <decision + rationale>
```

## 4. Cap Enforcement, Milestone Triggers & `coordinator-refresh` Integration

### 4.1 Strict Cap Enforcement (No Silent Truncation)

A single helper CLI (`context_store.py`) mediates writes and checks:
1. **`context_store.py check`**: exits 0 iff `GOAL.md <= 8000 chars`, `INSTRUCTIONS.md <= 16000 chars`, `MEMORY.md <= 10000 chars`, every active `context/tasks/*/STATE.md` is both `<= 40 lines` AND `<= 2000 chars`, and the assembled boot pack (including parked-task path index `<= 1000 chars` and `coordq status` summary `<= 1000 chars`) is `<= 48000 chars`. Prints exact offending path and overage on non-zero exit.
2. **`context_store.py write --path <file> --in <candidate>`**:
   - Validates cap *before* touching the live file.
   - If over cap, **refuses with exit code 2** and prints `REFUSED: <path> is <actual> (cap <limit>); compact or archive older bullets first` — never silently truncates the tail (where recent decisions live!).
   - If within cap, writes via `<target>.<pid>.tmp` + `fsync` + `os.replace` (atomic).
3. **`context_store.py init-task <KEY-N> --title "..."`**:
   - If `STATE.md` does not exist on a newly started task, creates `context/tasks/<KEY-N>/STATE.md` cleanly with one atomic template write (`~12 lines`, well under 40). Idempotent if already present.

### 4.2 Milestone Update Triggers

`STATE.md` is updated only at concrete state transitions (not every chat turn):
- Task starts (`init-task` if missing).
- Shyam approves a scope/threshold/decision.
- PR opens or receives a gate verdict (PASS/FAIL + head SHA).
- Task is re-cut, blocked, or closed (on close, move `STATE.md` to `context/archive/<YYYY-MM>/<KEY-N>-STATE.md`).

### 4.3 `coordinator-refresh` Integration & History Archive Migration

Currently `coordinator/bin/coordinator-refresh` has:
- `HANDOFF_PROMPT`: appends `## Handoff <stamp>` to `~/Code/coordinator/notes.md`.
- `FIRST_PROMPT`: tells the fresh session to read `CLAUDE.md`, `notes.md` (latest Handoff first), and `coordq status`.

Planned migration (in Slice 2–3, only after design approval):
1. **Archive wholesale history**: freeze historical `notes.md` and `loop/decisions.md` in place (or snapshot into `context/archive/legacy-notes-2026-11.md` and `context/archive/legacy-decisions-2026-11.md`). Agents read archives only via targeted grep/search when investigating past incidents — never at session startup.
2. **Update `coordinator-refresh` handoff flow**:
   - `HANDOFF_PROMPT` asks the retiring Coordinator to update `context/MEMORY.md` and active `context/tasks/*/STATE.md` via `context_store.py write` (which enforces caps before `DONE` is accepted) and rotate retired handoff notes into `context/archive/<YYYY-MM>/`.
   - `FIRST_PROMPT` reads the bounded boot pack: `context/GOAL.md` (`<= 8,000 chars`), `context/INSTRUCTIONS.md` (`<= 16,000 chars`), `context/MEMORY.md` (`<= 10,000 chars`), up to the **6** active `context/tasks/*/STATE.md` files (each `<= 40 lines` and `<= 2,000 chars`), the parked-task path index (`<= 1,000 chars`), and the `coordq status` summary (`<= 1,000 chars`), staying strictly `<= 48,000 chars` total.
3. **Fail-closed initialization when `context/` is absent**: `coordinator-refresh` never bypasses the `48,000`-char hard boot ceiling by reading raw unbounded `notes.md`. If `context/` does not exist yet (e.g., before Slice 2 seeding), `context_store.py boot-pack` exits non-zero with an explicit initialization instruction (`context/ not initialized; run context_store.py seed or slice-2 migration before booting under the capped store`), halting startup cleanly rather than loading unbounded legacy notes.

## 5. Failure Paths Checked

- **Over-cap write**: `context_store.py write` refuses with exit 2 and leaves the existing file byte-identical (no silent truncation).
- **Absent `context/` store at boot**: `context_store.py boot-pack` refuses unbounded legacy `notes.md` boot and prints the initialization command, preserving the `<= 48,000`-char ceiling unconditionally.
- **Missing `STATE.md` on new task**: `init-task` creates the template atomically in one write; readers seeing a missing `STATE.md` report `STATE: uninitialized` rather than crashing.
- **Invalid task key / path traversal (`../evil`, `.`, `..`)**: reject `.` and `..` explicitly, require every task ID to match `^[A-Za-z0-9][A-Za-z0-9._-]*$` (disallowing leading dots and path separators), and verify `os.path.realpath(target)` stays strictly inside `os.path.realpath(context/tasks/)` before constructing or writing any path.
- **Concurrent refresh + tick read**: atomic `os.replace` guarantees readers never observe half-written files.

## 6. Implementation Slices (`<=150` Runtime Lines / `<=3` Code Files Each)

1. **Slice 1 — `context_store.py` Cap Enforcer & `STATE.md` Initializer** (~120 lines, 2 files: `coordinator/bin/context_store.py`, existing test file):
   - Implement `check`, `write`, `init-task`, `archive-task` with exact caps, path validation, atomic writes, and full unit tests.
2. **Slice 2 — Initial Store Seed & Archive Snapshot** (~0 runtime lines, docs/data only):
   - Seed `context/GOAL.md`, `context/INSTRUCTIONS.md`, `context/MEMORY.md` from current `CLAUDE.md`/`notes.md`; archive full legacy `notes.md` and `loop/decisions.md` intact; prove `context_store.py check` passes.
3. **Slice 3 — `coordinator-refresh` & Tick Boot Cutover** (~45 lines, 2 files: `coordinator/bin/coordinator-refresh`, `tests/test_answer_format.py` or existing test):
   - Switch `HANDOFF_PROMPT` and `FIRST_PROMPT` to `context/` (halting with an initialization instruction via `context_store.py boot-pack` when `context/` is absent) and verify startup token count drops sharply.

## 7. Confirmation Needed Before Build

1. Confirm the `MEMORY.md` cap (**10,000 chars** proposed, reserving `1,000 chars` each for parked-task paths and `coordq status` inside the `48,000`-char boot ceiling; `GOAL.md = 8,000 chars`, `INSTRUCTIONS.md = 16,000 chars`, `STATE.md <= 40 lines` already match the source brief).
2. Approve Slice 1–3 rollout.
