# MO-1383 · Match PR builder threads by branch/worktree and keep build-here PRs off needs-you

## Baseline red (on origin/main `1a6097d4`)
- `lane_driver.pr_action` returned `("needs-you", "needs-you")` whenever `builder` was empty, including for `build: "here"` repos (`shyamsivakumar/mac-ops` PR #1379) and PRs whose live builder ran in an existing worktree (`scripture-scroll` PR #91) without a launch receipt.
- `overnight` had no PR branch / worktree matching (`find_builder_by_branch` did not exist) and `lane_driver.CFG` was `{}` in a fresh board process.

## Round 1 -> Round 2 (Astra gate findings on `ce2b070e`)
1. Loaded repo settings from `config_path()` into `lane_driver.CFG` in `overnight.collect_items` when `lane_driver.CFG` is empty, and added an end-to-end `collect_items` proof test.
2. Required verified `projectId` match for branch/worktree ownership in `find_builder_by_branch` (exact `(repo, number)` linked PR matches still establish ownership without `project_id`).
3. Unified builder-candidate exclusions (`is_builder_thread_candidate`: subagent/delegated IDs, non-builder `taskType`, review/gate/prereview/self-review titles) across both `find_builder_by_branch` and `resolve_pr_builder` title fallback.

## Verification
- `python3 -m unittest -v tests.test_builder_branch_match_proof tests.test_lane_duplicate_suppression` -> 17/17 OK (0.260s)
- `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1383/check-proof.md` -> see `evidence/MO-1383/check-proof.md`.
