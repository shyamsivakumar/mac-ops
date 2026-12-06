# MO-2110 / #2119 Empirical Proof Runs

## Red on `origin/main` (`7f50b3127`)

Command:
```
python3 -m unittest tests.test_v2_cutover_proof
```

Output:
```
E
======================================================================
ERROR: test_v2_cutover_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_cutover_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_cutover_proof'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Green on head

Command (live `~/.local/state/coordinator/journal/events-2026-12.jsonl`):
```
python3 -m unittest tests.test_v2_cutover_proof -v
```
Result: `Ran 14 tests in 5.223s` -> `OK`.

Command (repo fallback fixture `evidence/MO-2117/journal-2026-12-05-06.jsonl.gz`):
```
V2_CUTOVER_JOURNAL=evidence/MO-2117/journal-2026-12-05-06.jsonl.gz python3 -m unittest tests.test_v2_cutover_proof -v
```
Result: `Ran 14 tests in 4.554s` -> `OK`.

## Real Journal Replay Comparison (`events-2026-12.jsonl`, 2026-12-05..2026-12-06 UTC)

- Replayed events: `9,773`
- Gate verdict agreement (`coordinator.v2.gate.decide` vs recorded old-harness `gate_verdict`): `199/199` (`100.0%`)
- Land decision agreement (`coordinator.v2.land.decide` vs recorded old-harness `merged` after PASS): `81/81` (`100.0%`)
- Installed `coordinator/v2/tick.py --dry-run --json` ran all 10 axiomatic tiers (`journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask`) with `failed=0` and wall time `< 10.0s` per day slice.
- Installed `coordinator/v2/tick.py` closed ticket `#901` end-to-end across 3 ticks (`ticket_started` -> `merged` -> `ticket_closed`) with zero imports from `coordinator/bin` or `coordinator/overnight`.

## Runtime Tree Code-Line Inventory (Measured)

| Directory | `.py` files | Raw lines | Non-comment code lines |
| --- | ---: | ---: | ---: |
| `coordinator/v2` | 11 | 5,976 | 5,428 |
| `coordinator/bin` | 59 | 14,991 | 13,444 |
| `coordinator/overnight` | 10 | 6,657 | 5,846 |

Notes (declared `Partial: yes`, left for follow-up tickets):
- `coordinator/bin` and `coordinator/overnight` are excluded under `Scope -> Out` in `#2119` and must be deleted in follow-up `Deletion-only: yes` PRs once live cutover is verified and legacy tests are retired.
- `coordinator/v2` alone is currently `5,428` code lines (above the `< 4,000` target) and requires a follow-up trimming ticket.
- Live host cutover (`python3 install_coordinator.py --v2` on canonical `main`) is a host deploy and also requires live GitHub/T3 observation polling + a historical cutover watermark in `coordinator/v2/tick.py` before switching off the live launchd jobs.
