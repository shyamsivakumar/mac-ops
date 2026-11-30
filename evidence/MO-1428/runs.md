# Proof runs for #1275 (MO-1428)

## Red (origin/main `2af10aa1`)
Fixture park against a stub that returns structured `{"code":"thread_not_found"}`:
`REFUSED: the parking lot` — lot kept, exit 1.

## Green (branch)
`python3 -m unittest tests.test_parking_thread_missing_retry` — 6 OK.
Confirmed absence rewrites the parking lot and snag log after one retry;
transient timeout and substring-only errors still refuse without rewriting.
