# MO-2210 / #2210 Empirical Proof Runs (`ref_states` in `coordinator/v2/tick.py`)

## 1. Red run on `origin/main` (`9b1fd0397`)

Command (run in a clean detached worktree at `origin/main` with the proof test in `tests/test_v2_tick_current_state_proof.py`):

```sh
python3 -m unittest tests.test_v2_tick_current_state_proof -v
```

Output (`RED_EXIT=1`):

```text
test_failure_paths_unreadable_partial_malformed_truncated_and_cli (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_fetch_current_multi_repo_multi_ticket_pr_paginated_t3_and_mid_wait_changes (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_settled_history_plans_nothing_and_only_open_work_is_planned (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_text_blocker_ref_states_unblocks_closed_github_issue_without_journal_event (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... FAIL

======================================================================
FAIL: test_text_blocker_ref_states_unblocks_closed_github_issue_without_journal_event (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/private/tmp/mo2210-red-1oyNHq/tests/test_v2_tick_current_state_proof.py", line 379, in test_text_blocker_ref_states_unblocks_closed_github_issue_without_journal_event
    self.assertEqual(len(gh_queries), 2)
AssertionError: 1 != 2

----------------------------------------------------------------------
Ran 4 tests in 0.032s

FAILED (failures=1)
```

## 2. Green run on `mo2210-tick-ref-states`

Command:

```sh
python3 -m unittest tests.test_v2_tick_current_state_proof -v
```

Output (`GREEN_EXIT=0`):

```text
test_failure_paths_unreadable_partial_malformed_truncated_and_cli (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_fetch_current_multi_repo_multi_ticket_pr_paginated_t3_and_mid_wait_changes (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_settled_history_plans_nothing_and_only_open_work_is_planned (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_text_blocker_ref_states_unblocks_closed_github_issue_without_journal_event (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.025s

OK
```

Hermetic check (`scripts/hermetic_check`):

```text
Ran 153 tests in 39.739s
OK (skipped=7)
hermetic_check: PASS (13 modules, HOME=/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-hermetic-home-ppwk_bfl)
```
