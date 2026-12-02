# MO-1461 follow-up proof

PR #1548 merged at `ecd7ff3dfa374efccec059ef2b26f6b6b0bbafd0` before the builder review fixes could be published. This receipt covers the follow-up on `origin/main` at `702869f3823e5c48b0ce5c8c668ef955db1ba562`.

I copied the updated proof module into a detached checkout of that base and ran `python3 -m unittest tests.test_round_cap_default_fixer_proof`.

```text
AssertionError: 'at most two ordered tickets' not found in '#590: no fix round after 4 failed reviews, the round cap is on coordq status'
AssertionError: 'round cap extended' not found in '#590: no fix round after 3 failed reviews, the round cap is on coordq status'
AssertionError: 'round cap is on coordq status' not found in 'would merge'
AssertionError: Expected 'park' to have been called once. Called 0 times.
AssertionError: 'round cap extended' not found in '#590: no fix round after 3 failed reviews, the round cap is on coordq status'
AssertionError: 'Re-cut' unexpectedly found in '#590: no fix round after 4 failed reviews, the round cap is on coordq status. Re-cut proposal: at most two ordered tickets.'
Ran 8 tests in 1.198s
FAILED (failures=6)
```

On the follow-up branch the same proof passed all 8 cases. With the existing escalation suite, `python3 -m unittest tests.test_round_cap_default_fixer_proof tests.test_coordq_round_cap_escalation_proof` returned `Ran 16 tests` and `OK`.

The updated fixture covers a prose gate finding, an unrelated push during a fix, the fixer's explicit reported SHA, recovery of the earlier gate after a head change, a size-only justification split across sentences, and the existing Ascend and Harness dispatch rules. The full repository check is in `review-fixes-check-proof.md`.
