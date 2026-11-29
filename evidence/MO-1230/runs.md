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

## Prereview round 2 (Astra, head e02a0b98)
Fixed in scope:
- A size class that disagrees with its own counts can no longer post success; the class is recomputed from lines and files (`size_class_counts`). Covers finding 7. `test_class_that_disagrees_with_counts_posts_nothing`.
- The status description names the PR it was measured on, and an event without an integer PR number posts nothing. `test_description_names_the_pr`, `test_event_without_pr_number_posts_nothing`.

Known limits, for the follow-up that turns the check on in branch protection (not fixed here; each needs the merge path or a separate read, outside this ticket's scope):
- Findings 1 and 2: a status is per SHA. Removing `gate:whole` and then failing to publish, or two PRs sharing one SHA with different labels, can leave a stale or borrowed success. Mitigation planned for that follow-up: the lane driver re-checks size at merge admission, and gatekeep re-posts on every pass (already the case), so a stale success lasts one pass.
- Finding 3: `pr_size` reads files by PR number. `gate_candidates` already pins the head and `gate_changed_count` defers a list whose row count disagrees with the PR's `changed_files`.
- Finding 5: size is only posted for candidates that reach the gate; a PR held for reviewer or builder reasons gets its status on the pass that releases it.
- Finding 6: posting is bounded at 15s per candidate (down from 40s).
