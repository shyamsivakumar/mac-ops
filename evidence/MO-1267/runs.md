# Proof runs for #1267 (MO-1426)

Live symptom: hourly `overnight selftest` raised `overnight-selftest` with `FAIL inbox: expected True, got False` from load-sensitive fixture asserts.

## Red (origin/main `7d020b97`)
`AssertionError: hammer wall-clock still present`

## Green (branch)
`ok`

## Overnight selftest
Two consecutive `python3 coordinator/overnight/overnight selftest` runs: exit 0, `PASS inbox`, zero FAIL lines.
