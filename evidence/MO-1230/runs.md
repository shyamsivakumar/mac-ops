# Proof runs for #1230 (MO-1408)

/move-37 decision: Move 37 (commit status + branch protection) over a lane-driver-only merge refusal (bypassed by manual `gh pr merge`, as with #1220 at 183 lines) and builder-side `ticket size` (advisory).

## Red (origin/main)
`ModuleNotFoundError: No module named 'tests.test_size_status'`

## Green (branch)
`python3 -m unittest tests.test_size_status`: 8 tests OK: success within cap, failure over cap (183 lines), failure on recut, gate:whole override, no post for other repos or a malformed head, failed POST logged and ignored, timeout handled, dry-run guard present.

## Not in this PR
Requiring `mac-ops/size` in branch protection on `main` is a live change; it waits until the lanesMax 24h watch ends (tick.md 4b: one live change at a time).
