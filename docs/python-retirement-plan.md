# Python Retirement Plan (`mac-ops`)

Verified audit of every non-`evidence/` Python file (130 `.py` / suffixless Python files, plus 4 suffixless Python executables and 1 `.patch` companion) after Steps 1–4 migrate `acp-serve`, `check`, `heavy`, `install`, and `ticket` into the native TypeScript `coord` CLI (`coordinator/core-ts`).

> [!IMPORTANT]
> **No Python files are deleted in Step 4.** The coordinator executes Category A deletions only after integrating Steps 1–4 (`sandbox.ts`, `ci.ts`, `heavy.ts`, `install.ts`, `ticket.ts`, and `cli.ts` wiring) so live LaunchAgents, Pi extensions, Claude/Pi hooks, and remaining tests keep passing without interruption.

---

## 1. Live Caller Audit (`rg` & Host Inspection Summary)

Read-only searches across `coordinator/pi/`, `coordinator/launchd/`, `~/Library/LaunchAgents/`, `runtime/`, `scripts/`, `coordinator/tools/`, `heavy.py`, `board_governor.py`, `~/.claude/`, `~/.pi/`, and `tests/` established the live dependency boundaries below:

1. **Pi Coordinator Extension (`coordinator/pi/extensions/coordinator.ts`)**:
   - Line `620`: `STATUS_BIN = path.join(HOME, ".local/bin/status_line.py")` -> `coordinator/tools/status_line.py`.
   - Lines `633–634`, `853`: `DECISION_QUEUE_MOD = path.join(HOME, ".local/bin/decision_queue.py")` invoked via `python3 -c` -> `coordinator/tools/decision_queue.py` -> imports `alarms.py`, `journal.py`, `core_store.py` (`journal.py` imports `core_store.py`, `inbox.py`).
   - Lines `229`, `291`: `DATA_CMD` / `prose` regexes allow-list the `ticket` command name, matching `coord ticket` or legacy `ticket`; no `.py` file import.
2. **Pi Interactive Binaries (`coordinator/pi/bin/`)**:
   - `coordinator/pi/bin/coord-ask` (called by `coordinator/pi/phone-relay/CLAUDE.md:12–13`), `coordinator/pi/bin/kshow`, `coordinator/pi/bin/kpane` are standalone Python CLIs symlinked into `~/.local/bin/`.
3. **Claude Code & Pi Deny Hooks (`runtime/`, `scripts/install_deny_rules.py`, `~/.claude/`)**:
   - `~/.claude/settings.json:288,298` runs `python3 /Users/shyamsivakumar/.claude/hooks/deny-merge-guard.py`.
   - `runtime/agents/deny-guard.ts:66,90` (installed to `~/.pi/agent/extensions/deny-guard.ts`) invokes `spawnSync("python3", [SPEC.hook_path])`.
   - `scripts/install_deny_rules.py` generates and installs both from `runtime/agents/deny-merge-guard.py` and `runtime/agents/deny-rules.json`.
4. **Active Host LaunchAgents (`~/Library/LaunchAgents/*.plist`)**:
   - `dev.coordinator.m1-health.plist:10` -> `~/.local/bin/emit-m1-health` -> `scripts/emit_m1_health.py`.
   - `dev.coordinator.acp-supervisor.plist:10` -> currently `coordinator/acp/acp_supervisor.py` (migrated by Step 3 `install.ts` to `coord acp-serve`).
   - `dev.coordinator.v2.tick.plist:16` -> already targets `/Users/shyamsivakumar/.local/bin/coord`.
   - `com.shyam.load-backstop.plist:20` (`KeepAlive: true`) -> `load_backstop.py` -> imports `board_governor.py` -> imports `board_resources.py`, `board_restart.py`, `agent_heavy_wait_pause.py`. Crucially, `board_resources.py:301–309` (`_heavy_module()`) executes `import heavy` at runtime (`heavy.py`).
   - `com.shyam.board-governor.plist:20` (`Disabled: true`) -> `board_governor.py`.
   - `com.shyam.worktree-cleaner.plist` & `com.shyam.worktree-scan.plist` -> `scripts/worktree-cleaner/{daily,scan}.sh` -> `scripts/worktree-cleaner/cleaner.py` -> imports `coordinator/tools/gh_gateway.py` -> imports `journal.py`, `core_gh_cli.py`, `core_store.py`.
   - `com.shyam.session-traces-daily.plist` -> `scripts/session-traces/daily.sh` -> `mo124` -> `session_traces/*`.
   - **Not installed in `~/Library/LaunchAgents/`**: `coordinator/launchd/dev.coordinator.daily3.plist` and `scripts/com.shyam.mcp-reaper.plist` have zero matching plists in `~/Library/LaunchAgents/`.
5. **Independent Isolation Cross-Check (`scripts/isolation_probe.py`)**:
   - `scripts/isolation_probe.py:18` imports `from coordinator.tools.core_runner import sandbox_profile` (`core_runner.py` uses stdlib only for `sandbox_profile`).
6. **UI Visual Gate (`scripts/ui_evidence.py`)**:
   - Invoked by builders/gates per `coordinator/core-ts/src/tick.ts:639` (`Verify UI screenshots via scripts/ui_evidence.py`) and `coordinator/config/AGENT-RULES.md:38`.
7. **Python Test Harness Bootstrap (`tests/__init__.py`)**:
   - `tests/__init__.py:25–29` unconditionally loads `coordinator/tools/gh_isolation.py` on any `unittest` import of `tests.*` so live `gh` and logs stay isolated.

---

## 2. Category A — Safe to Delete Immediately in Step 4

Once `coord` handles `acp-serve`, `check`, `heavy`, `install`, and `ticket`, these **68 `.py` files + 1 suffixless script (`ticket`) + 3 suffixless CI scripts + 1 `.patch` file** have zero active LaunchAgent, Pi extension, or live Claude/Codex hook callers.

### 2.1 ACP Supervisor & Runner (`coordinator/acp/*`) — 4 files

Replaced by `coord acp-serve` and `install.ts` (`dev.coordinator.acp-supervisor.plist` points to `~/.local/bin/coord acp-serve`).

| File | Exact `rg` Findings |
| :--- | :--- |
| `coordinator/acp/__init__.py` | Only imported by `tests/test_v2_acp_runner_proof.py:15` and internal `coordinator.acp` imports. |
| `coordinator/acp/acp.py` | Only imported by `coordinator/acp/acp_supervisor.py:12`, `tests/test_v2_acp_runner_proof.py:15`. |
| `coordinator/acp/acp_supervisor.py` | Only referenced by `install_coordinator.py:1842,2305`, `coordinator/launchd/dev.coordinator.acp-supervisor.plist:10`, `~/Library/LaunchAgents/dev.coordinator.acp-supervisor.plist:10` (replaced by `install.ts`), `tests/test_v2_acp_runner_proof.py:15`, `tests/test_coord_cutover.py:47`. |
| `coordinator/acp/runner.py` | Only imported by `coordinator/acp/acp.py:8`, `coordinator/acp/acp_supervisor.py:12`, `tests/test_v2_acp_runner_proof.py:15`. |

*(Also update/retire `coordinator/launchd/dev.coordinator.acp-supervisor.plist` template if kept in repo, since `install.ts` generates the plist directly.)*

### 2.2 Legacy Agent Input Gates & Cursor Retry Patch — 7 `.py` + 1 `.patch`

Zero callers in `coordinator/pi/`, `~/Library/LaunchAgents/*.plist`, `runtime/`, `~/.claude/settings.json`, or `~/.claude/hooks/`. Live `~/.local/bin/pi` and `~/.local/bin/cursor-agent` are already direct symlinks to upstream binaries.

| File | Exact `rg` Findings |
| :--- | :--- |
| `scripts/omp_agent_gate.py` | Only referenced by `scripts/install_omp_gate.py:25`, `agent_heavy_wait_pause.py:40` (process name list). |
| `scripts/pi_agent_gate.py` | Only referenced by `scripts/install_pi_gate.py:25`, `agent_heavy_wait_pause.py:39` (process name list). |
| `scripts/cursor_agent_gate.py` | Only referenced by `scripts/install_cursor_gate.py:20`, `agent_heavy_wait_pause.py:38`, `verification/verify_cursor_protocol.py`. |
| `scripts/install_omp_gate.py` | Only referenced by `install_agents.py:401`. |
| `scripts/install_pi_gate.py` | Only referenced by `install_agents.py:385`. |
| `scripts/install_cursor_gate.py` | Zero callers anywhere in `coordinator/`, `runtime/`, `scripts/`, `tests/`, or `~/Library/LaunchAgents/`. |
| `scripts/omp_cursor_retry.py` | Only referenced by `scripts/install_omp_gate.py:94–95`. |
| `scripts/omp_cursor_retry.patch` | Companion patch loaded solely by `scripts/omp_cursor_retry.py:13`. |

### 2.3 Replaced Entrypoints, Installers & Check Runners — 9 files (+ 3 suffixless scripts)

| File | Exact `rg` Findings |
| :--- | :--- |
| `coordinator/tools/ticket` | Replaced by `coord ticket` (`coordinator/core-ts/src/ticket.ts`). Only referenced by `install_coordinator.py:1203`, `scripts/mac_ops_fast_check.py:35,38`, `scripts/bloat_ledger.py:15`, `coordinator/config/AGENT-RULES.md:26` (doc), `coordinator/config/tickets.json:20` (`hotFiles`), `coordinator/core-ts/src/start.ts:12` (`hotFiles`), and Category A `tests/`. Zero `coordinator/pi/`, LaunchAgent, or hook callers. |
| `install_coordinator.py` | Replaced by `coord install` (`install.ts`). Once `coordinator/core-ts/src/cli.ts:394` is wired to `install.ts`, only referenced by `scripts/mac_ops_fast_check.py:500,520`, `coordinator/tools/gh_gateway.py:675` (unused `installation_receipt()` helper), and Category A `tests/`. |
| `install_agents.py` | Manual bootstrapper only invoking retired `scripts/install_{pi,omp}_gate.py`. Zero LaunchAgent, Pi extension, or hook callers. |
| `update_references.py` | One-shot Nov 2026 path migration script; only imported by `tests/case_update_references.py`. |
| `scripts/mac_ops_fast_check.py` | Replaced by `coord check` (`ci.ts`). `runtime/agents/deny-merge-guard.py:100,121,157,849` only matches the filename string in bash-guard rules; zero execution callers in LaunchAgents, Pi, or hooks. |
| `scripts/hermetic_check` | Replaced by `coord check`; zero callers outside `scripts/bloat_ledger.py:17`. |
| `scripts/replay_gate` | Replaced by `coord check` / `coord replay`; only called by `scripts/merge_candidate:87` and `tests/test_coord_cutover.py`. |
| `scripts/merge_candidate` | Zero callers in `coordinator/pi/`, LaunchAgents, `runtime/`, or `tests/`. |
| `scripts/bloat_ledger.py` | Only imported by `tests/test_coord_cutover.py`, `tests/test_fast_check_quick.py`. |
| `scripts/design_matrix.py` | Only executed by `coordinator/tools/ticket:1451` and named as registry string in `coordinator/tools/core_policy.py:427` / `tests/test_close_check_registry_proof.py`. |
| `scripts/mcp_reaper.py` | `scripts/com.shyam.mcp-reaper.plist` is not installed in `~/Library/LaunchAgents/`; zero callers in `coordinator/`, `runtime/`, or `tests/`. |
| `scripts/shared_npm_install.py` | Only referenced as path constant `SHARED_INSTALLER` in `coordinator/tools/core_runner.py:13` (unused by `sandbox_profile` / `scripts/isolation_probe.py`). |

### 2.4 Dead `coordinator/tools/*.py` Modules — 18 files

Unreachable from all Category B roots (`status_line.py`, `decision_queue.py`, `emit_m1_health.py`, `isolation_probe.py`, `worktree-cleaner/cleaner.py`, `install_deny_rules.py`, `deny-merge-guard.py`, `tests/__init__.py`).

| File | Exact `rg` Findings (Only Used By Category A Files / Tests) |
| :--- | :--- |
| `coordinator/tools/answer_format.py` | `ticket`, `core_gh.py`, `core_policy.py`, `gate_policy.py` |
| `coordinator/tools/claims.py` | `ticket`, `core_policy.py`, `core_store.py` (check: `core_store.py` has zero `claims` imports; only `ticket`, `core_policy.py`, `install_coordinator.py`) |
| `coordinator/tools/close_check.py` | `ticket`, `core_policy.py`, `tests/case_gh_read_helper_proof.py`, `tests/test_close_check_registry_proof.py` |
| `coordinator/tools/coord_logs.py` | `proof_run.py` |
| `coordinator/tools/core_gh.py` | `prompt_paths.py`, `proof_file.py`, `mac_ops_fast_check.py` |
| `coordinator/tools/core_policy.py` | `close_check.py`, `gate_bar.py`, `gate_policy.py`, `gate_reply.py`, `proof_run.py`, `mac_ops_fast_check.py` |
| `coordinator/tools/core_scheduler.py` | `models.py`, `mac_ops_fast_check.py` |
| `coordinator/tools/gate_bar.py` | `ticket`, `core_gh.py`, `core_policy.py`, `gate_policy.py` |
| `coordinator/tools/gate_policy.py` | `ticket`, `close_check.py`, `core_gh.py` |
| `coordinator/tools/gate_reply.py` | `gate_policy.py` |
| `coordinator/tools/models.py` | `ticket`, `coordinator/acp/runner.py`, `core_scheduler.py`, `install_coordinator.py` |
| `coordinator/tools/pr_refs.py` | `ticket`, `coordinator/loop/stuck.py` |
| `coordinator/tools/prompt_paths.py` | `ticket`, `close_check.py` |
| `coordinator/tools/proof_file.py` | `ticket`, `close_check.py`, `gate_policy.py`, `tests/test_close_check_registry_proof.py` |
| `coordinator/tools/proof_run.py` | `ticket` |
| `coordinator/tools/queue_file.py` | `ticket` |
| `coordinator/tools/tickets_config.py` | `ticket`, `coordinator/evals/hillclimb/daily3.py`, `tests/case_tickets_config*_proof.py`, `tests/history_store_proof.py` |

*(Count check: 17 `.py` modules above + `coordinator/tools/ticket` in §2.3 = 18 dead files under `coordinator/tools/`.)*

### 2.5 Unscheduled Loop, Eval & Legacy Verification Scripts — 12 files

Zero active LaunchAgent, Pi extension, or hook callers.

| Directory | Files | Exact `rg` Findings |
| :--- | :--- | :--- |
| `coordinator/loop/` (2) | `coordinator/loop/stuck.py`, `coordinator/loop/watch.py` | Zero LaunchAgent or Pi callers (`watch.py` still calls retired `emp_thread_list` and non-existent `board_sweep.py`). |
| `coordinator/evals/hillclimb/` (6) | `arms/plain_agent.py`, `build_labels.py`, `burst.py`, `climb.py`, `daily3.py`, `ledger.py` | `coordinator/launchd/dev.coordinator.daily3.plist` is not in `~/Library/LaunchAgents/`; only tested by `tests/case_daily3_post.py`. |
| `evals/ladder/` (2) | `evals/ladder/outcomes.py`, `evals/ladder/score.py` | Offline manual scorer invoked only by `daily3.py` / `climb.py`. |
| `verification/` (2) | `verification/verify_cursor_protocol.py`, `verification/check_cursor_model.py` | Verify retired `scripts/cursor_agent_gate.py` and its TLA+ spec (`CursorInputGate.tla`). |

### 2.6 Obsolete Python Tests (`tests/*.py`) — 19 files

Tests covering only Category A modules replaced by `coord` TypeScript tests (`sandbox.test.ts`, `ci_heavy_install.test.ts`, `ticket.test.ts`, `tick.test.ts`, `parity*.test.ts`):

- `tests/test_v2_acp_runner_proof.py` (`coordinator/acp/*`)
- `tests/test_coord_cutover.py` (`install_coordinator.py`, `scripts/bloat_ledger.py`, `acp_supervisor.py`)
- `tests/test_install_atomic.py` (`install_coordinator.py`)
- `tests/case_install_verified_live_proof.py` (`install_coordinator.py`)
- `tests/case_install_config_drift_proof.py` (`install_coordinator.py`)
- `tests/case_ticket_preflight.py` (`coordinator/tools/ticket`)
- `tests/case_ticket_section_headings.py` (`coordinator/tools/ticket`)
- `tests/case_tickets_config_proof.py` (`coordinator/tools/ticket`, `tickets_config.py`)
- `tests/case_tickets_config_loader_proof.py` (`tickets_config.py`)
- `tests/test_ticket_text_blockers.py` (`coordinator/tools/ticket`)
- `tests/ticket_start_proof.py` (`coordinator/tools/ticket`)
- `tests/case_gh_read_helper_proof.py` (`coordinator/tools/ticket`, `close_check.py`)
- `tests/test_close_check_registry_proof.py` (`close_check.py`, `scripts/design_matrix.py`)
- `tests/test_fast_check_quick.py` (`scripts/mac_ops_fast_check.py`, `bloat_ledger.py`, `gh_isolation.py`)
- `tests/test_no_time_caps_proof.py` (`scripts/mac_ops_fast_check.py`)
- `tests/case_update_references.py` (`update_references.py`)
- `tests/case_daily3_post.py` (`coordinator/evals/hillclimb/daily3.py`)
- `tests/case_history_store.py` & `tests/history_store_proof.py` (`tickets_config.py` / `journal.py` duckdb probe)

---

## 3. Category B — Keep Until External Hook / Host Cutover

These **61 `.py` files + 4 suffixless Python executables** remain actively required by external hooks, Pi extensions, LaunchAgents, independent security cross-checks, or retained Python tests.

### 3.1 Pi Extension Callers & Transitive Dependencies (`coordinator/pi/`)

| File | Active Caller & Exact `rg` Evidence | Cutover Condition |
| :--- | :--- | :--- |
| `coordinator/tools/status_line.py` | `coordinator/pi/extensions/coordinator.ts:620` (`~/.local/bin/status_line.py`). Stdlib-only. | Port status line query into `coord` and switch `coordinator.ts:620`. |
| `coordinator/tools/decision_queue.py` | `coordinator/pi/extensions/coordinator.ts:633–634,853` (`~/.local/bin/decision_queue.py`). Imports `alarms`, `journal`, `core_store`. | Port decision queue enqueue into `coord` and switch `coordinator.ts:853`. |
| `coordinator/tools/alarms.py` | Imported by `decision_queue.py`. Imports `journal`, `core_store`. | Retire with `decision_queue.py`. |
| `coordinator/tools/journal.py` | Imported by `decision_queue.py`, `alarms.py`, `gh_gateway.py`. Imports `core_store`, `inbox`. | Retire after `decision_queue.py` and `cleaner.py` cut over. |
| `coordinator/tools/core_store.py` | Imported by `decision_queue.py`, `alarms.py`, `journal.py`, `gh_gateway.py`. | Retire after Pi extension and `cleaner.py` cut over. |
| `coordinator/tools/inbox.py` | Imported by `journal.py:166` (`_record_inbox`) and `__import__("inbox")` at `journal.py:120`. | Retire with `journal.py`. |
| `coordinator/pi/bin/coord-ask` | Standalone CLI referenced by `coordinator/pi/phone-relay/CLAUDE.md:12–13` (`~/.local/bin/coord-ask`). | Replace in `coord` / Node if Pi relay migrates. |
| `coordinator/pi/bin/kshow`, `coordinator/pi/bin/kpane` | Interactive Pi/Herdr image viewers (`~/.local/bin/kshow`, `~/.local/bin/kpane`). | Replace or keep as standalone utilities. |

### 3.2 Claude Code & Pi Deny Hooks

| File | Active Caller & Exact `rg` Evidence | Cutover Condition |
| :--- | :--- | :--- |
| `runtime/agents/deny-merge-guard.py` | Installed to `~/.claude/hooks/deny-merge-guard.py`; invoked by `~/.claude/settings.json:288,298` and `runtime/agents/deny-guard.ts:66,90`. | Port hook logic to native binary / `coord` and update `~/.claude/settings.json` + `deny-guard.ts`. |
| `scripts/install_deny_rules.py` | Installs `deny-merge-guard.py` + `deny-guard.ts` from `runtime/agents/deny-rules.json`. | Retire alongside `deny-merge-guard.py`. |

### 3.3 Active Host LaunchAgents & Runtime Callers

| File | Active Caller & Exact `rg` Evidence | Cutover Condition |
| :--- | :--- | :--- |
| `scripts/emit_m1_health.py` | `~/Library/LaunchAgents/dev.coordinator.m1-health.plist:10` (`~/.local/bin/emit-m1-health`). Standalone stdlib-only M1 probe. | Move M1 health poll into `coord` and update LaunchAgent plist. |
| `load_backstop.py` | `~/Library/LaunchAgents/com.shyam.load-backstop.plist:20` (`KeepAlive: true`). Imports `board_governor`. | Retire `com.shyam.load-backstop.plist` host job. |
| `board_governor.py` | Imported by `load_backstop.py:11`; `~/Library/LaunchAgents/com.shyam.board-governor.plist:20` (`Disabled: true`). Imports `board_resources`, `board_restart`, `agent_heavy_wait_pause`. | Retire with `com.shyam.load-backstop.plist` and `com.shyam.board-governor.plist`. |
| `board_resources.py` | Imported by `board_governor.py:22`. Calls `_heavy_module()` (`import heavy`) at line `306`. | Retire with `board_governor.py`. |
| `board_restart.py` | Imported by `board_governor.py:23` and `formal/restart/replay_latch.py`. | Retire with `board_governor.py`. |
| `agent_heavy_wait_pause.py` | Imported by `board_governor.py:21`. | Retire with `board_governor.py`. |
| `heavy.py` | CLI replaced by `coord heavy` (`heavy.ts`), **but** still imported at runtime by `board_resources.py:306` (`import heavy`) under active `com.shyam.load-backstop.plist`. | Delete once `board_resources.py` / `load_backstop.py` cut over (or decouple `board_resources.py`). |
| `install.py` | Imported by `tests/case_agent_heavy_wait_pause.py:16,362,366` (governor test suite). | Delete with governor test suite (or remove `install.FILES` check there). |
| `scripts/worktree-cleaner/cleaner.py` | `~/Library/LaunchAgents/com.shyam.worktree-cleaner.plist` & `com.shyam.worktree-scan.plist` via `daily.sh` / `scan.sh`. Imports `gh_gateway`. | Port cleaner to TS or keep as standalone job. |
| `coordinator/tools/gh_gateway.py` | Imported by `scripts/worktree-cleaner/cleaner.py:39`. Imports `core_gh_cli`, `core_store`, `journal`. | Retire after `cleaner.py` stops using it. |
| `coordinator/tools/core_gh_cli.py` | Imported by `coordinator/tools/gh_gateway.py`. | Retire with `gh_gateway.py`. |
| `mo124` + `session_traces/*` (8 `.py` files) | `~/Library/LaunchAgents/com.shyam.session-traces-daily.plist` -> `scripts/session-traces/daily.sh` -> `mo124` (`__init__.py`, `__main__.py`, `behavioral.py`, `collect.py`, `cost_report.py`, `eval_day.py`, `scrub.py`, `store.py`). | Port session-trace collection/eval or keep as offline analytics job. |
| `scripts/ui_evidence.py` | Required by `coordinator/core-ts/src/tick.ts:639` and `coordinator/config/AGENT-RULES.md:38` for `type:ui` PRs. | Port `ui-evidence` subcommand into `coord`. |

### 3.4 Independent Security Cross-Check & Formal/Verifier Helpers

| File | Active Caller & Exact `rg` Evidence | Cutover Condition |
| :--- | :--- | :--- |
| `scripts/isolation_probe.py` | Independent Python cross-check for Layer 2 Seatbelt (`sandbox_profile`) against `sandbox.ts`. | Keep permanently as independent cross-check (or inline `sandbox_profile` to drop `core_runner.py`). |
| `coordinator/tools/core_runner.py` | Imported by `scripts/isolation_probe.py:18` (`sandbox_profile`). | Inline `sandbox_profile` into `isolation_probe.py` or keep. |
| `formal/restart/replay_latch.py` | Verifies retained `board_restart.py`. | Retire with `board_restart.py`. |
| `verification/worktree-cleaner/{check,check_t3}.py` | Verify retained `scripts/worktree-cleaner/cleaner.py`. | Retire with `cleaner.py`. |

### 3.5 Retained Python Tests (`tests/*.py`) — 28 files + `gh_isolation.py`

| File / Group | What It Covers |
| :--- | :--- |
| `tests/__init__.py`, `tests/_support.py`, `coordinator/tools/gh_isolation.py` | Shared Python `unittest` isolation harness (`tests/__init__.py:25–29` loads `gh_isolation.py`). |
| `tests/case_coordinator_{guard_deploy_prose_proof,guard_payload,guard_pr_actions_proof,guard_secret_proof,mirror}.py` (5) | Test `coordinator/pi/extensions/coordinator.ts` via Bun subprocesses. |
| `tests/test_{install_deny_rules,deny_ios_on_m4_proof,enforce_rule_gh_pr_cli,enforce_rule_heavy_wrapper,enforce_rule_sleep_loop}.py`, `tests/case_enforce_rule_gh_pr_cli_proof.py` (6) | Test `runtime/agents/deny-merge-guard.py` and `scripts/install_deny_rules.py`. |
| `tests/case_alarm_heal_proof.py`, `tests/case_journal.py`, `tests/case_journal_no_silent_drop.py`, `tests/test_coordinator_cards_routing_proof.py` (4) | Test Category B `alarms.py`, `journal.py`, `core_store.py`. |
| `tests/test_tick_external_call_bounds.py`, `tests/case_worktree_cleaner_commit_cache.py` (2) | Test Category B `gh_gateway.py` and `scripts/worktree-cleaner/cleaner.py`. |
| `tests/test_ios_m1_only_proof.py`, `tests/test_heavy_host_headroom.py`, `tests/test_heavy_laptop_ios_proof.py`, `tests/case_heavy_review_slots.py`, `tests/case_agent_heavy_wait_pause.py` (5) | Test `emit_m1_health.py`, `board_governor.py`, `agent_heavy_wait_pause.py`, `heavy.py`, `install.py`. |
| `tests/test_session_traces.py`, `tests/case_session_traces_daily.py`, `tests/case_session_traces_fallback.py` (3) | Test Category B `session_traces/*`. |
| `tests/test_models_neon_opus_proof.py` (1) | Pure JSON policy check on `coordinator/models.json`. |

*(Historical `evidence/**/*.py` scripts — 29 files — are PR proof receipts per `docs/conventions.md`, never imported at runtime, and are left intact.)*

---

## 4. Coordinator Execution Checklist (Post-Integration)

1. Verify `coordinator/core-ts/src/cli.ts` wires `acp-serve`, `check`, `heavy`, `install`, and `ticket`, and `cd coordinator/core-ts && bun test && bun run typecheck` passes.
2. Delete all Category A files listed in §2 (68 `.py` + `coordinator/tools/ticket` + `scripts/{hermetic_check,replay_gate,merge_candidate}` + `scripts/omp_cursor_retry.patch`), and remove any stale references in `scripts/ruff-baseline.txt` / `coordinator/config/tickets.json` (`hotFiles`) if desired.
3. Re-run:
   - `cd coordinator/core-ts && bun test && bun run typecheck`
   - `python3 -m unittest discover -s tests -p "*.py"` (verifies all 28 retained Category B test suites + `tests/__init__.py` -> `gh_isolation.py` still pass with zero `ImportError` / `FileNotFoundError`)
   - `python3 scripts/isolation_probe.py` (verifies independent Layer 2 Seatbelt cross-check remains green)
