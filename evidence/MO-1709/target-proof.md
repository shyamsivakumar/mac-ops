# Learner recommendation and action evidence

## Recommendation

With the runtime files at `8c4e57bd5e4e66c9c095f4e01f85822abacb6f16` and only the five new regression cases added, `python3 -m unittest tests.test_learner_tick` reported `Ran 8 tests` and `FAILED (failures=5)`. It suggested fast-tracking an unnamed blocker, counted distinct repositories and functions together, credited tickets with independent blockers, and treated a short reference to a held ticket as eligible for fast-tracking.

With the fix, `python3 -m unittest tests.test_learner_tick tests.test_learner_levers tests.test_learner_deep` reported `Ran 12 tests` and `OK`. One recommendation now credits tickets with a single resolved target. A malformed overlap remains visible as an unknown blocker. A hold on an issue and a pull request with the same number are separate.

`python3 evidence/MO-1709/check-lever-tick.py` ran the scheduled tick with a temporary journal, drive log and board. It reported `The first observation left the board empty. The second published one card. The third withdrew it.` The card named #42 and expected one fewer idle builder.

`TZ=Europe/Istanbul python3 evidence/MO-1709/lever-replay.py` reported zero unreadable journal rows and the same two top recommendations before and after this change. Both named mac-ops #1650, at 13:00 and 13:30 on December 3. The run first observed the #1620 dependency and the whole-cell rule at 12:00 and the runner.py claim at 14:30. The 16-tick replay had six capacity samples totaling 14 idle builder-ticks with blocked work. The other ten intervals had unknown capacity.

## Automatic actions

`python3 evidence/MO-1709/claim-rollback-probe.py` used a temporary journal and reported `The current rollback API restored runner.py while another live claim held runner.py::two.` An exact claim row check does not validate the replacement scope against other claims. The claim owner needs a checked transition for both apply and undo, plus a way to keep conflicting work safe if a new claim appears during those two ticks.

The queue owner holds queue.lock during updates, and dispatch picks eligible entries by priority and ID. It exposes enqueue and drop. Fast-tracking a review or reordering a build needs a conditional priority update on the existing unreserved item and an undo that does not overwrite a newer priority. Adding function claims needs a verified function scope tied to the blocker and to the waiting ticket's approved scope. Ticket admission currently derives its scope from the issue body.

`close_check.item_scope` with the live #1709 body and evidence directory `evidence/MO-1709` returned `pass` for learner.py and `fail` for claims.py, queue_file.py, coordq and ticket. #1661 also has an open PR on coordq. The runner and review sequencing is independent of the recommendation fix.

A journal read for the preceding 24 hours on December 4 at 17:49 local time returned four learner tick receipts, no learner_action or learner_rollback receipts and zero unreadable rows. Automatic application, rollback within two ticks, the action replay and the overnight comparison remain UNVERIFIED.
