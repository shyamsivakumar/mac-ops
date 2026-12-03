# MO-1708 wait graph proof

The graph API accepts directed waits as pairs of ticket identifiers. The supervisor combines live claim rows, recent coupled-cell refusals, open ticket dependencies, and open PR bases. The acquisition row determines claim age. The release checks the claims in the cycle under the claim board's existing write lock.

`waitGraph` defaults to `on` in the top-level tickets configuration. Set it to `off` to roll back the graph without reinstalling.

## Before and after

- On `origin/main` at `c0eda58195e1f87395e4d0c3e12ec8e508acea9a`, `python3 -m unittest tests.test_wait_graph_deadlock` returned `ModuleNotFoundError: No module named 'tests.test_wait_graph_deadlock'` and `FAILED (errors=1)`.
- With the reviewed fixes, the same command returned `Ran 16 tests` and `OK`. The three-ticket fixture went from three active claims to two. The cycle release named #1 in both journal records and kept the newer outside claim #4 held. The second tick wrote zero additional release events. The rollback and acyclic fixtures kept all three claims.
- `python3 -m unittest tests.test_wait_graph_deadlock tests.test_claims_board_proof tests.test_supervisor_claim_holds_proof` returned `Ran 45 tests` and `OK`.
- `python3 -m unittest tests.test_design_matrix tests.test_part_map tests.test_frdp_baseline` returned `Ran 8 tests` and `OK`. The generated map reported `15 parts, 80 files, 0 unowned, callers match the graph`.
- The installed supervisor lacks the wait-graph module reference. Live post-rollout counts are UNVERIFIED.

## Failure paths tested

- A mid-wait change is covered by `test_change_during_source_read_preserves_other_claim` and `test_release_rechecks_all_cycle_claims_under_board_lock`. They remove a cycle member's claim during a source read and immediately before release, respectively. Both keep the selected claim.
- Bad input is covered by `test_malformed_claim_source_leaves_all_claims_intact`. It records the unreadable claim board and issues no release.
- A partial source failure is covered by `test_unreadable_stack_omits_its_edges`. The PR read fails, its edges are omitted, and a cycle supported by the remaining sources can still be resolved.
- Multiple inputs are covered by `test_three_ticket_cycle_releases_youngest_acquisition` and `test_release_youngest_of_two_claims_on_cycle_edges`. They cover multi-reference Blocked by text, multi-function claims, acquisition ordering after renewal, and a newer claim outside the cycle.

The Astra review reproduced four failures on the initial head. The fixed cases are `test_pull_outage_does_not_make_pr_owner_a_start_waiter`, `test_glob_waits_use_the_claim_board_scope`, `test_malformed_repo_config_preserves_other_supervisor_work`, and `test_released_attempt_is_not_resumed_on_following_tick`. The supervisor reads PR references from the open issue listing independently of the detailed stack source, uses the claim board's normalized scope, skips malformed repo settings, and counts a cycle release as settling the old attempt for recovery.
