# MO-1435 / #1300 · Push & Open PR Before Self-Review + No-PR Builder Relaunch

## Summary
- `coordinator/bin/ticket` (`SELF_GATE_RULE`) & `coordinator/config/AGENT-RULES.md`: require passing builds (never a failing check) to push and open the READY PR (`Refs #<n>`, `Builder check: PASS <full sha>`) before starting or waiting on self-review, and to record `Self-review: UNVERIFIED` if self-review cannot finish (gate still runs).
- `coordinator/overnight/lane_driver.py`:
  - `settle_idle_completed`: skips idle-settling completed builder threads (`ticket:<repo>#<n>` receipt) that ended with no PR, preventing `thread_not_sendable`.
  - `passing_local_commit` & `recover_dead_runs`: detects unsettled completed builder threads whose issue is OPEN, have no open/merged PR (`dead_ticket_prs`), have a passing local commit ahead of `origin/main` (rejecting failing checks), and have no live builder or same-pass relaunch on that worktree, then relaunches on `existing_worktree` with a finish-and-open-PR brief (printing the relaunch in `DRY` mode too).
- Tests added to existing files (no new test files): `coordinator/overnight/selftest.py` (`completed_no_pr_recovery` called from `dead_run_recovery`) and `tests/test_answer_format.py` (`test_self_gate_in_builder_brief_and_pre_pr_mode`).

## Proof

### 1. Printed Build Brief Order (`ticket.assemble_brief`)
```text
Self-gate: once the repo check and proof pass on your local HEAD (never on a failing check), push the branch and open the READY PR (`Refs #<n>`, `Builder check: PASS <full sha>`) before starting or waiting on self-review, so passing work is never only local. Print the real gate brief (`ticket gate <owner/repo>#<issue> --pre-pr --print-brief`, or `ticket gate <owner/repo>#<pr> --print-brief` after pushing), answer every item as the gate would with quoted proof on your exact head, and fix your own Majors (pushing updates and refreshing `Builder check: PASS <full sha>`). If self-review cannot finish before the turn limit or quota, record `Self-review: UNVERIFIED` in the PR body; the gate still runs. Fixers change only the lines a finding names.
```

### 2. Dry-Run Before (`origin/main`) vs After (`HEAD`) on Completed No-PR Builder
```text
=== BEFORE ===
IDLE-SETTLE fixture-done: completed and idle, settle
=== AFTER ===
IDLE-SETTLE fixture-done: skip, builder ended without PR
NO-PR fixture-done: relaunch task/standard on /tmp/fixture-pass-wt
```

### 3. Tests & Size Check
- `python3 coordinator/overnight/selftest.py dead-run-recovery`: `PASS dead-run-recovery`
- `python3 -m unittest tests.test_answer_format tests.test_gate_bar_convergence tests.test_orb_bridge -q`: `Ran 29 tests in 4.896s — OK`
- `gate_policy.size_numbers()`: `runtime=100`, `proof=58`, `files=2` (`<= 150` lines, `<= 3` files)
- `ruff check --select F,B` on modified lines: zero issues.

## Failure Paths Checked
- **Mid-wait state change**: `recover_dead_runs` checks live GitHub issue state (`CLOSED` -> settle), `dead_ticket_prs` (`OPEN` -> skip, `MERGED` -> settle), and live T3 threads on the same ticket or `worktreePath` -> skip (`completed_no_pr_recovery` + `dead_run_recovery` in `coordinator/overnight/selftest.py`).
- **Bad input**: missing/unreadable issue state, failing check reply (`Builder check: FAIL`), or non-integer/zero `rev-list --count` -> fails closed without relaunching (`completed_no_pr_recovery` `fixture-done-fail` in `coordinator/overnight/selftest.py`).
- **Partial failure**: `dead_ticket_prs` raising `RuntimeError` or returning `truncated=True`, or invalid T3 thread list -> fails closed, leaves thread unsettled (`completed_no_pr_recovery` `fixture-done-err` in `coordinator/overnight/selftest.py`).
- **Multi-value input**: two completed threads pointing at the same `worktreePath` (`/tmp/fixture-pass-wt`) -> relaunches at most one, skips the second as `worktree busy` so two builders never run on one worktree at once (`completed_no_pr_recovery` `fixture-done-ok` + `fixture-done-dup` in `coordinator/overnight/selftest.py`).
