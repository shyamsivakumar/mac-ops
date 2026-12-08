# Dead-v1 Compaction Ledger

Measured via Python `ast` import-graph reachability and active entrypoint targets.

## Category Summary

| Category | Files | Lines |
| --- | ---: | ---: |
| `LIVE_V2` | 44 | 21065 |
| `ACTIVE_TOOLING` | 25 | 12446 |
| `DEAD_V1_CANDIDATE` | 27 | 7736 |
| `CORE_TS` | 9 | 3105 |
| **Python Total** | **96** | **41247** |

## Top Deletable v1 Candidates (Pending S2 `replay_gate --days 7` Sign-Off)

| File | Lines | Notes |
| --- | ---: | --- |
| `scripts/worktree-cleaner/cleaner.py` | 1255 | Check `com.shyam.worktree-cleaner.plist` / `worktree-scan.plist` |
| `scripts/omp_agent_gate.py` | 612 | Zero incoming Python/entrypoint edges |
| `scripts/pi_agent_gate.py` | 575 | Zero incoming Python/entrypoint edges |
| `install_agents.py` | 533 | Zero incoming Python/entrypoint edges |
| `scripts/install_deny_rules.py` | 528 | Zero incoming Python/entrypoint edges |
| `scripts/cursor_agent_gate.py` | 421 | Zero incoming Python/entrypoint edges |
| `install.py` | 392 | Zero incoming Python/entrypoint edges |
| `scripts/design_matrix.py` | 280 | Zero incoming Python/entrypoint edges |
| `scripts/omp_cursor_retry.py` | 280 | Zero incoming Python/entrypoint edges |
| `scripts/shared_npm_install.py` | 266 | Zero incoming Python/entrypoint edges |
| `scripts/check_manifesto_status.py` | 264 | Zero incoming Python/entrypoint edges |
| `coordinator/tools/status_line.py` | 244 | Keep if `coordinator/pi/extensions/coordinator.ts` still invokes it |
| `scripts/install_omp_gate.py` | 203 | Zero incoming Python/entrypoint edges |
| `scripts/settle_finished.py` | 193 | Zero incoming Python/entrypoint edges |
| `scripts/srw_image_prune.py` | 187 | Zero incoming Python/entrypoint edges |
| `scripts/install_pi_gate.py` | 173 | Zero incoming Python/entrypoint edges |
| `coordinator/tools/decision_queue.py` | 166 | Zero incoming Python/entrypoint edges |
| `scripts/coord_wake_metrics.py` | 164 | Zero incoming Python/entrypoint edges |
| `scripts/gh-usage-report.py` | 154 | Zero incoming Python/entrypoint edges |
| `scripts/walk_check.py` | 145 | Zero incoming Python/entrypoint edges |

## Temporary Strangler Lines (`coordinator/core-ts/`)

- Measured `coordinator/core-ts/` TypeScript source: **9 files / 3105 lines** (excluding `node_modules/` and `dist/`).
- `coordinator/core-ts/` holds temporary strangler lines for the read-only Effect-TS `coord` CLI and schema-generated event types (`coordinator/v2/journal.py --dump-registry`); Python `coordinator/v2/` remains the sole live tick loop until cutover.

## `coordinator/tools/` Coupling Note

- `coordinator/v2/` imports **0** modules from `coordinator/tools/`.
- Remaining `coordinator/tools/` modules stay reachable in `LIVE_V2` only via `install_coordinator.py` (`v2_smoke_checks` -> `ticket`, `alarms`, `models`), making `ticket` decoupling the next compaction wave after S2 `replay_gate --days 7` signs off.
