# MO-1439 (#1319) Empirical Proof — `timeout 900` + Settled Builder Reroute

## Before (origin/main `716e7a5a`)
- `lane_driver.py:check_step()` emitted `timeout 300 bash scripts/check.sh` for `alpha-agent`, killing ~500s local runs on `#459`, `#463`, `#464`.
- `lane_driver.py:send()` checked only `status != "closed"` / `archived`, reusing threads with `settled: true` and failing with `thread_not_sendable` on `#459` and `#435`.

## After (branch `mo-alpha-check-cap`)
- `lane_driver.py:send()` requires `not thread.get("settled")` (rerouting with reason `"settled"`), guarding model-mismatch checks with `if sendable and ...`.
- `lane_driver.py:check_step()` emits `timeout 900 bash scripts/check.sh` for `alpha-agent` (inside the 20-minute turn cap); `fix-check` and `AGENT-RULES.md` document `timeout 900` for full local repo checks.
- `coordinator/overnight/selftest.py` (`root_workspace`) asserts settled-thread reroute (`fresh (old settled): receipt`) and `timeout 900` on `alpha-agent`.

### Isolated selftest run (`gh_isolation.install()` + `root_workspace`)
Exit code: `0`
```
PASS root_workspace (settled-thread reroute + alpha-agent timeout 900)
alpha check_step: run the repo's full local check (`timeout 900 bash scripts/check.sh`)
```
(Full `overnight selftest` verified in `evidence/MO-1319/check-proof.md`.)
