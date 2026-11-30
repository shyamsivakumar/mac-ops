# MO-1338 Evidence Runs

## Problem
Coordinator (`t56`) reported 11 open PRs stuck with zero merges across two live failure classes:
1. `overnight board` (`coordinator/overnight/overnight`) parked gate-FAIL PRs when the original builder hit its 8-min hard budget or had no builder thread, and emitted raw `coordq start ... --tool t3_thread_send` commands for `check` and `rebase` actions targeting settled builder threads.
2. `coordq fix` (`coordinator/bin/coordq`) and `lane_driver.act_on_pr` (`coordinator/overnight/lane_driver.py`) tried to `t3_thread_send` onto settled/exhausted builder threads instead of launching a fresh fixer within the gate round cap, and refused to re-pick `check`/`rebase`/`fix` actions even after `coordq` dropped them into `queue.json["failed"]` (`thread_not_sendable`).

## Changes
- `coordinator/overnight/overnight`: Removed the 8-min builder hard-budget park and no-builder skip on gate FAIL (only parks at `retry_cap`); routed `check` and `rebase` board `actionCommand`s through `overnight act {repo}#{number}`.
- `coordinator/bin/coordq`: Updated `cmd_fix` to ignore dropped `fixedHeads` ids in `queue.json["failed"]`, allow missing builders, and launch a fresh fixer (`t3_thread_launch`) via `_fresh_fix_args` (reusing an idle non-root worktree on the PR branch or creating a fresh `origin/<branch>` worktree).
- `coordinator/overnight/lane_driver.py`: Added `dropped_ledger_item()`, updated `send(..., force_fresh=False)` to re-pick dropped ledger items with `:retry<id>` `clientRequestId` on a fresh thread and reuse idle branch worktrees safely, and updated `act_on_pr()` to launch fresh fixers (`force_fresh=True`) on gate FAIL and allow `check`/`rebase` without a live builder thread.
- `coordinator/overnight/selftest.py` & `tests/test_lane_duplicate_suppression.py`: Updated replay/pipeline tests for fresh-fixer launches and added regression coverage for dropped `fix`/`check` re-pick and `coordq fix` fresh-fixer dispatch.

## Verification
- `python3 -m unittest tests.test_lane_duplicate_suppression -v`: 10/10 OK (zero ResourceWarnings).
- `python3 coordinator/overnight/selftest.py`: ALL selftests PASS (including `send-integrity`, `gate-pipeline`, `gate-round-cap`, `no-parking`).
- `ruff check --select F,B` on all touched lines: 0 hits.
- `gate_policy.size_numbers`: runtime <= 150 lines across 3 runtime files.
