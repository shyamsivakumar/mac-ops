# Proof runs for #1230 (MO-1408)

/move-37 decision: Move 37 (commit status + branch protection) over a lane-driver-only merge refusal (bypassed by manual `gh pr merge`, as with #1220 at 183 lines) and builder-side `ticket size` (advisory).

## Red (origin/main)
`ModuleNotFoundError: No module named 'tests.test_size_status'`

## Green (branch)
`python3 -m unittest tests.test_size_status`: 8 tests OK: success within cap, failure over cap (183 lines), failure on recut, gate:whole override, no post for other repos or a malformed head, failed POST logged and ignored, timeout handled, dry-run guard present.

## Not in this PR
Requiring `mac-ops/size` in branch protection on `main` is a live change; it waits until the lanesMax 24h watch ends (tick.md 4b: one live change at a time).

## Prereview fixes (Astra, head 18aea32f)
- Success needs a known size class, non-negative int counts and a boolean `whole`; anything else posts nothing (a required check then holds the merge). `test_unreadable_verdicts_post_nothing`.
- The reply must echo the posted state and context; otherwise the post counts as unconfirmed. `test_mismatched_reply_is_not_confirmed`.
- Timeout cut from 40s to 15s per post to bound a scan.
- Accepted edges: a status lands on a head that has since moved, or two PRs share one SHA. Branch protection checks the status on the PR's current head, so a stale or shared head cannot merge a different diff; the next pass posts the new head's own status.
