# MO-1439 (#1319) Empirical Proof — `timeout 900` + Settled Builder Reroute

## Before (`origin/main` `716e7a5a`)
Measured directly against `origin/main` (`716e7a5a`) with the same isolated `lane_driver` harness:
- `lane_driver.check_step("shyamsivakumar/alpha-agent", ...)` returned generic `"run the repo's full local check"`, while `fix-check` told builders `"every command under timeout 300"` (no `timeout 900` allowance for full repo checks like `alpha-agent`'s ~500s `bash scripts/check.sh`).
- `lane_driver.send()` on a `settled: True` thread returned `"receipt"` with `actions=['send']` (attempting `t3_thread_send` onto a settled thread instead of rerouting `['fresh']`, triggering `thread_not_sendable` in production on `#459`/`#435`).

```
check_step(alpha-agent): "run the repo's full local check"
send(settled=True): 'receipt' actions: ['send']
```

## After (branch `mo-alpha-check-cap`)
- `lane_driver.py:send()` excludes `thread.get("settled")` (rerouting with reason `"settled"`, `actions=['fresh']`), guarding model-mismatch checks with `if sendable and ...`.
- `lane_driver.py:check_step()` emits `run the repo's full local check (\`timeout 900 bash scripts/check.sh\`)` for `alpha-agent` (inside the 20-minute turn cap); `fix-check` and `AGENT-RULES.md` document `timeout 900` for full local repo checks.
- `coordinator/overnight/selftest.py` (`root_workspace`) asserts settled-thread reroute (`fresh (old settled): receipt`, `actions=['fresh']`) and `timeout 900` on `alpha-agent`.

```
SEND REROUTE builder: receipt
check_step(alpha-agent): "run the repo's full local check (`timeout 900 bash scripts/check.sh`)"
send(settled=True): 'fresh (builder settled): receipt' actions: ['fresh']
PASS root_workspace
```
(Full `overnight selftest` verified in `evidence/MO-1319/check-proof.md`.)
