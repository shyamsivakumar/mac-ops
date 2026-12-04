# Learner hold and dependency review fixes

The lane merged #1860 at `95d3d6ec0` while the Astra review fixes were being verified. This follow-up is based on main at `e418b656d`. It preserves the evidence from #1860.

With the two corrected cases overlaid on `e418b656d`, the command below reported `Ran 2 tests` and `FAILED (failures=2)`. It reported `Ran 2 tests` and `OK` with the fixes.

`python3 -m unittest tests.test_learner_tick.FastLearnerTest.test_shared_qualified_dependency_can_free_tickets_in_two_repos tests.test_learner_tick.FastLearnerTest.test_short_dependency_ref_honors_hold_without_matching_a_pr_number`

A hold recommendation now counts the held ticket alone. Dependents still wait for the issue to close. Tickets from different repositories can share one qualified dependency. A compound dependency refusal can still hide a separate approval requirement. Automatic actions and overnight gain remain unverified.
