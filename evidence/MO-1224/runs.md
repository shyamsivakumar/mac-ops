# Proof runs for #1224 (MO-1405)

Live symptom: hourly `overnight selftest` raised `overnight-selftest` with `FAIL gate-round-cap: expected True, got False` (wall-clock assertion in `gatekeep_parallel_reads`); the same suite passed 3/3 on an idle machine.

## Red (origin/main `69ae9585`)
`AssertionError: wall-clock check still present`

## Green (branch)
`ok`

## Negative control
With `LIST_WORKERS=1` patched in: `expected (True, True), got (True, False)`. A sequential reader still fails the eval.
