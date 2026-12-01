# MO-1412 · 14-Day Replay Evidence (`verify_fix.py`)

## Scope of Replay
- **Window**: merged `shyamsivakumar/mac-ops` commits from `2026-11-18T00:00:00Z` to `2026-12-02T00:00:00Z` (14 days: **416** first-parent commits total).
- **Fault-fix tickets evaluated**: **12** merged MO tickets that map to a concrete fault signature in the live coordinator journal (`~/.local/state/coordinator/journal/`, latest event `2026-12-01T23:13:04Z`) or `~/Code/coordinator/five-pass/tests/results/incidents.jsonl` (snapshot end `2026-12-01T14:57:00Z`). This includes all 7 fixes from `~/Code/coordinator/five-pass/tests/proto/fixcheck.py` plus 5 subsequent Nov 30 – Dec 1 fault fixes. The remaining 404 commits in the 14-day window are feature, doc, test, or policy changes without a fault signature.
- **Parameters**: default `--window-hours 72.0`, `--min-window-hours 12.0`, `--max-ratio 0.25`, report-only (without `--reopen`).

## Batch Replay Verdicts (`python3 coordinator/bin/verify_fix.py --batch - --json`)

| Ticket | Merged PR | Merge Time (UTC) | Source | Fault Signature | Before (72h) | After (<=72h) | Elapsed | Bad Lines | Verdict |
|---|---|---|---|---|---:|---:|---:|---:|---|
| MO #950 | PR #952 | 2026-11-24T19:19:53Z | journal | `round_cap` | 37 (12.33/d) | 30 (10.00/d) | 171.9h | 0 | **not fixed** |
| MO #983 | PR #983 | 2026-11-26T00:31:21Z | journal | `close_failed check=scope` | 94 (31.33/d) | 60 (20.00/d) | 142.7h | 0 | **not fixed** |
| MO #999 | PR #999 | 2026-11-26T13:35:17Z | journal | `refused` | 75 (25.00/d) | 42 (14.00/d) | 129.6h | 0 | **not fixed** |
| MO #1252 | PR #1252 | 2026-11-29T21:30:09Z | incidents | `PROVIDER_QUOTA` | 18 (6.00/d) | 3 (1.74/d) | 41.5h | 0 | **not fixed** |
| MO #1262 | PR #1263 | 2026-11-30T02:54:27Z | incidents | `MODEL_UNAVAILABLE` | 17 (5.67/d) | 24 (15.98/d) | 36.0h | 0 | **not fixed** |
| MO #1266 | PR #1274 | 2026-11-30T05:45:11Z | journal | `launch_failed error~=thread_not_found` | 3 (1.00/d) | 0 (0.00/d) | 41.5h | 0 | **fixed** |
| MO #1017 | PR #1343 | 2026-11-30T21:58:31Z | incidents | `CONTEXT_OVERFLOW` | 11 (3.67/d) | 0 (0.00/d) | 17.0h | 0 | **fixed** |
| MO #1351 | PR #1353 | 2026-11-30T22:55:10Z | journal | `refused "reason~=mac-ops is built only"` | 16 (5.33/d) | 2 (1.98/d) | 24.3h | 0 | **not fixed** |
| MO #1355 | PR #1357 | 2026-11-30T22:55:18Z | journal | `close_failed check=scope` | 43 (14.33/d) | 14 (13.83/d) | 24.3h | 0 | **not fixed** |
| MO #1375 | PR #1376 | 2026-12-01T13:52:20Z | journal | `launch_failed "error~=not available on Amp"` | 31 (10.33/d) | 0 (0.00/d) | 9.3h | 0 | **too early** |
| MO #1388 | PR #1390 | 2026-12-01T17:54:36Z | journal | `close_failed check=scope` | 29 (9.67/d) | 0 (0.00/d) | 5.3h | 0 | **too early** |
| MO #1396 | PR #1397 | 2026-12-01T19:49:46Z | journal | `close_failed check=scope` | 26 (8.67/d) | 0 (0.00/d) | 3.4h | 0 | **too early** |

**Summary**: **7 `not fixed`**, **2 `fixed`**, **3 `too early`** (0 unreadable lines across all live journal and incident files).

## Known Non-Fixes Flagged (with numbers)
1. **MO #950 (PR #952, `round_cap`)**: before **37 events (12.33/d)** -> after **30 events (10.00/d)** over 72h post-merge (171.9h elapsed). Rate remained at 81% of baseline -> **`not fixed`**.
2. **MO #1262 (PR #1263, `MODEL_UNAVAILABLE`)**: before **17 events (5.67/d)** -> after **24 events (15.98/d)** over 36.0h post-merge. Rate nearly tripled (+182%) -> **`not fixed`**.
3. **MO #983 (PR #983, `close_failed check=scope`)**: before **94 events (31.33/d)** -> after **60 events (20.00/d)** over 72h post-merge -> **`not fixed`**.
4. **MO #1355 (PR #1357, `close_failed check=scope`)**: before **43 events (14.33/d)** -> after **14 events (13.83/d)** over 24.3h post-merge -> **`not fixed`**.

## Standalone CLI Runs (verbatim)
```
$ python3 coordinator/bin/verify_fix.py --ticket 950 --merged-at 2026-11-24T19:19:53Z --signature "round_cap" --source ~/.local/state/coordinator/journal --now 2026-12-01T23:13:04Z
#950 not fixed before=37(12.333/d) after=30(10.0/d) elapsed=171.89h bad_lines=0

$ python3 coordinator/bin/verify_fix.py --ticket 1262 --merged-at 2026-11-30T02:54:27Z --signature "MODEL_UNAVAILABLE" --source ~/Code/coordinator/five-pass/tests/results/incidents.jsonl --now 2026-12-01T14:57:00Z
#1262 not fixed before=17(5.667/d) after=24(15.981/d) elapsed=36.04h bad_lines=0

$ python3 coordinator/bin/verify_fix.py --ticket 1266 --merged-at 2026-11-30T05:45:11Z --signature "launch_failed error~=thread_not_found" --source ~/.local/state/coordinator/journal --now 2026-12-01T23:13:04Z
#1266 fixed before=3(1.0/d) after=0(0.0/d) elapsed=41.46h bad_lines=0

$ python3 coordinator/bin/verify_fix.py --ticket 1375 --merged-at 2026-12-01T13:52:20Z --signature "launch_failed \"error~=not available on Amp\"" --source ~/.local/state/coordinator/journal --now 2026-12-01T23:13:04Z
#1375 too early before=31(10.333/d) after=0(0.0/d) elapsed=9.35h bad_lines=0
```

## Red-then-Green Proof Command
Command: `python3 -m unittest tests.test_verify_fix_proof`
- **On `origin/main` (`02310d6a`)**: FAILED (`ModuleNotFoundError: No module named 'tests.test_verify_fix_proof'`).
- **On branch `mo1412-verify-fix`**: PASSED (`Ran 11 tests in 0.010s — OK`).
