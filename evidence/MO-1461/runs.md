# MO-1461 round-cap proof

Command: `python3 -m unittest tests.test_round_cap_default_fixer_proof`

## Before

I copied only the new proof module into a detached `origin/main` worktree at `ae880102dfb3a918c66a9f94e78c866668898800`.

```text
AssertionError: 'round cap extended' not found in '#590: no fix round after 3 failed reviews, the round cap is on coordq status'
AssertionError: 'round cap is on coordq status' not found in 'would merge'
AssertionError: True is not false
Ran 6 tests in 0.318s
FAILED (failures=4)
```

## After

The same command passed on the patch. The fixture checks that the journal write precedes dispatch, the fixer gets the last findings, and both gatekeep modes admit only the fixer's checked head on the reviewed base. It also checks the stop on journal write failure, a failed extra verdict with no open findings, and the difference between a size finding and an explicit design rejection. The Harness-only dispatch rule still stops a general lane fixer.

```text
Ran 6 tests
OK
```

The full repository check and its input commit are in `check-proof.md`.
