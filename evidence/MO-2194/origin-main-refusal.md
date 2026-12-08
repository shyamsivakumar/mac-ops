# The `pr view 169` refusal is on origin/main, and is not from a test

1. origin/main already records it: `evidence/MO-2117/check-proof.md` line 14 (merged before this PR) shows the same refusal, `pr view 169 --json state,reviewDecision,author,comments,reviews,headRefOid,mergeCommit,statusCheckRollup`.
2. The call string is omp's gh-view tool (`@oh-my-pi/pi-coding-agent/src/tools/gh-view.ts`). No mac-ops code, test or installed coordinator file contains it (`rg -L "state,reviewDecision" ~/.local/lib/coordinator/current ~/.local/bin coordinator tests` finds only omp).
3. Every one of the 134 `tests/test*.py` modules and the overnight selftest were run one at a time under their own `COORDINATOR_TEST_ISOLATION_DIR`, with the fake gh tracing each refusal's process ancestry (2026-12-07). None made a `pr view 169` call. The only refusals were `pr view 1` and `api repos/other/project/pulls/99/merge -X PUT` from `tests.test_tick_external_call_bounds`, which are owned by A++ S1 (#2210).
4. tunerise#169 had a live Opus gate (an omp/T3 thread) during the failing full runs.

So the isolation row's single refusal comes from outside the run and does not come from this PR. Hermetic isolation (S1 #2210) owns making the check immune to it.
