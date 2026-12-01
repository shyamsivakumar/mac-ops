# MO-1383 Runs

## Summary
- Added `worktree_branch` and `find_builder_by_branch` in `coordinator/overnight/lane_driver.py` to match PR builders by `branch`, checked-out `worktreePath` git branch (`.git` file `gitdir:` or `.git/HEAD`), or `pullRequests`/`linkedPullRequest` repo+number while excluding review/gate/subagent threads, wrong-project threads, and `main`/`master`.
- Updated `lane_driver.pr_action` to return `(state, "none")` instead of `("needs-you", "needs-you")` for `build: "here"` repos (`shyamsivakumar/mac-ops`), keeping `("needs-you", "needs-you")` intact for non-`build: here` repos with no matching builder.
- Updated `coordinator/overnight/overnight` (`read_live_threads` + `resolve_pr_builder` + `build_board`) to retain live thread records and resolve PR builders by launch receipt, live PR branch/worktree (preferring a live branch-matched builder over a dead receipt), recent project PR branch/worktree, and title fallback, caching `t3_thread_list` and `t3_thread_read` per pass.

## Proof Run
- `python3 -m unittest tests.test_lane_duplicate_suppression tests.test_builder_branch_match_proof`: 15 tests OK (0.163s).
- Runtime diff: 2 files (`coordinator/overnight/lane_driver.py`, `coordinator/overnight/overnight`), 128 changed lines (<= 150).
- Full fast check recorded in `evidence/MO-1383/check-proof.md`.
