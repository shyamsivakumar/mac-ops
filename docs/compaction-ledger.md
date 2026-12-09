# Dead-v1 Compaction Ledger

Measured via Python `ast` import-graph reachability and active entrypoint targets.

## Category Summary

| Category | Files | Lines |
| --- | ---: | ---: |
| `LIVE_V2` | 48 | 24238 |
| `ACTIVE_TOOLING` | 43 | 18943 |
| `DEAD_V1_CANDIDATE` | 3 | 505 |
| `CORE_TS` | 25 | 23005 |
| **Python Total** | **94** | **43686** |

## Top Deletable v1 Candidates (Pending S2 `replay_gate --days 7` Sign-Off)

| File | Lines | Notes |
| --- | ---: | --- |
| `scripts/srw_image_prune.py` | 187 | Zero incoming Python/entrypoint edges |
| `scripts/coord_wake_metrics.py` | 164 | Zero incoming Python/entrypoint edges |
| `scripts/gh-usage-report.py` | 154 | Zero incoming Python/entrypoint edges |

## Temporary Strangler Lines (`coordinator/core-ts/`)

- Measured `coordinator/core-ts/` TypeScript source: **25 files / 23005 lines** (excluding `node_modules/` and `dist/`).
- `coordinator/core-ts/` holds temporary strangler lines for the read-only Effect-TS `coord` CLI and schema-generated event types (`coordinator/v2/journal.py --dump-registry`); Python `coordinator/v2/` remains the sole live tick loop until cutover.

## `coordinator/tools/` Coupling Note

- `coordinator/v2/` imports **0** modules from `coordinator/tools/`.
- Remaining `coordinator/tools/` modules stay reachable in `LIVE_V2` only via `install_coordinator.py` (`v2_smoke_checks` -> `ticket`, `alarms`, `models`), making `ticket` decoupling the next compaction wave after S2 `replay_gate --days 7` signs off.
