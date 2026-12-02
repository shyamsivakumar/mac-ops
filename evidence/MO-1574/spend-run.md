# Spend job evidence

## Installed job before the fix

At 2026-12-02 19:28 UTC, the read-only launchd status for `gui/$(id -u)/dev.coordinator.spend` showed `runs = 438` and `last exit code = 1`. Its stdout and stderr both point to `~/Code/coordinator/queue/spend.log`.

`coordq logs spend --since 4h --tail 1 --grep "row.*updatedAt"` showed the failing lookup:

```python
idle = now - datetime.fromisoformat(row["updatedAt"].replace("Z", "+00:00")).timestamp()
```

## Regression proof

Ran `python3 -m unittest tests.test_spend_missing_updated_at_proof` with the same fixture on both versions. The fixture calls the CLI with a temporary queue, fake cost sources, and fake thread reads and interrupts.

- Detached `origin/main` at `8df622916b4a41782d702c3efbd2040093a51040`: exit 1, `KeyError: 'updatedAt'`, `Ran 5 tests`, `FAILED (errors=3)`.
- With the fix: exit 0, `Ran 5 tests`, `OK`. An undated row below the cap records zero stops. An undated row at the cap records a spend-cap stop. A dated row at the stall threshold stops, and one below the threshold keeps running.
- The fixture checks the exact skip message, including a count of two across pages. A failed first or later page exits 1 with `spend: cannot read every thread, nothing stopped` and records zero stops.

## Scheduled run after install

UNVERIFIED pending installation of the merged change. A completed scheduled invocation must show a new `spend: N rows had no updatedAt (not judged idle)` line in `coordq logs spend`, no traceback in that run, and `last exit code = 0` for the corresponding run in `launchctl print gui/$(id -u)/dev.coordinator.spend`.
