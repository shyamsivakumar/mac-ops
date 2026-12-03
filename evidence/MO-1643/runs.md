# MO-1643 round ledger proof

## Baseline

In a detached worktree at `ed07d0d208f180ef04b9d247d31a2688124806af`,
run `python3 -m unittest -v tests.test_gate_state_proof` after copying in only
the new proof test. The baseline exits 1:

```text
AttributeError: 'str' object has no attribute 'get'
TypeError: int() argument must be a string, a bytes-like object or a number, not 'NoneType'
AssertionError: 4 is not None
Ran 5 tests
FAILED (failures=5, errors=3)
```

Existing normal counts and the queue's isolation between pull requests pass on
the baseline. The lane also fails four damaged-row assertions by returning false
from its round-cap check.

## Candidate

`python3 -m unittest -v tests.test_gate_state_proof` exits 0:

```text
test_gatekeep_skips_bad_pr_and_still_selects_healthy_pr ... ok
test_lane_holds_when_ledger_changes_during_gate_wait ... ok
test_legacy_receipts_and_repeated_head_are_counted_once ... ok
test_normal_counts_and_validated_extra_round ... ok
test_seven_bad_rows_hold_on_both_paths ... ok
Ran 5 tests
OK
```

Runtime search `rg -l 'rounds:\{repo\}#' coordinator -g '!selftest.py'`
moves from two files to one. `rg -n 'GATE_ROUND_CAP *=' coordinator` moves from
two definitions to one. Both remaining hits are in `coordinator/bin/gate_state.py`.
The M0 pinned history has 5 round-counter seam PRs, all touching at least two
functional requirements. The matched old reader pair changed together in 0 PRs.
The 20-PR post-merge measurement is UNVERIFIED.
