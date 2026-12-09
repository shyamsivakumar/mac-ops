# Dead-v1 Compaction Ledger

Measured via Python `ast` import-graph reachability and active entrypoint targets.

## Category Summary

| Category | Files | Lines |
| --- | ---: | ---: |
| `LIVE_V2` | 29 | 14407 |
| `ACTIVE_TOOLING` | 44 | 19765 |
| `DEAD_V1_CANDIDATE` | 0 | 0 |
| `CORE_TS` | 21 | 6633 |
| **Python Total** | **73** | **34172** |

## Top Deletable v1 Candidates (Pending S2 `replay_gate --days 7` Sign-Off)

| File | Lines | Notes |
| --- | ---: | --- |

## Live Coordinator Runtime (`coordinator/core-ts/`)

- Measured `coordinator/core-ts/src/` runtime TypeScript source: **21 files / 6633 lines** (excluding `test/`, `scripts/`, `node_modules/`, and `dist/`).
- Compiled `coord` binary (`coordinator/core-ts/dist/coord`) is the sole live coordinator tick runtime; legacy `coordinator/v2/` Python runtime is removed.

## `coordinator/tools/` Coupling Note

- `coordinator/core-ts/` imports **0** modules from `coordinator/tools/`.
- Kept `coordinator/tools/` modules support `ticket`, `coordinator/pi/extensions/coordinator.ts` (`status_line.py`, `decision_queue.py`), `worktree-cleaner` (`gh_gateway.py`), and `install_coordinator.py` (`models.py`).
