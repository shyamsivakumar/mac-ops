# Learner recommendation checks

The consolidated ticket's full repository receipt is [MO-1709/check-proof.md](../MO-1709/check-proof.md).

On origin/main at `768981d88e82de650bdca8f20851c97f11c39ac2`, `python3 -m unittest tests.test_learner_levers` returned `ModuleNotFoundError`. On this change the same command runs two tests and returns `OK`. It checks the two-observation rule, the skipped boundary, a missed prediction, a missing sample and a ready ticket that starts while waiting.

`python3 evidence/MO-1709/check-lever-tick.py` runs scheduled tick health against a temporary journal, drive log and board. It printed `The first observation left the board empty. The second published one card. The third withdrew it.` The card names #42 and predicts one fewer idle builder.

## Recorded replay

Run `TZ=Europe/Istanbul python3 evidence/MO-1709/lever-replay.py`. A top lever requires positive idle capacity and waiting work in two adjacent intervals. The replay observed the three requested blocker types. The available capacity observations selected #1650 twice. They did not select the other blockers as top levers.

```text
12:00 first observed dependency on #1620: shyamsivakumar/mac-ops#1630
12:00 first observed whole cell: shyamsivakumar/mac-ops#1619, shyamsivakumar/mac-ops#1621
13:00 top: Fast-track blocking ticket shyamsivakumar/mac-ops#1650 -> shyamsivakumar/mac-ops#1651, shyamsivakumar/mac-ops#1653, shyamsivakumar/mac-ops#1654, shyamsivakumar/mac-ops#1664, shyamsivakumar/mac-ops#1665, shyamsivakumar/mac-ops#1666, shyamsivakumar/mac-ops#1669, shyamsivakumar/mac-ops#1670
13:30 top: Fast-track blocking ticket shyamsivakumar/mac-ops#1650 -> shyamsivakumar/mac-ops#1651, shyamsivakumar/mac-ops#1653, shyamsivakumar/mac-ops#1654, shyamsivakumar/mac-ops#1664, shyamsivakumar/mac-ops#1665, shyamsivakumar/mac-ops#1666, shyamsivakumar/mac-ops#1669, shyamsivakumar/mac-ops#1670
14:30 first observed runner.py whole-file claim: shyamsivakumar/mac-ops#1657, shyamsivakumar/mac-ops#1662
Unreadable journal rows: 0
```
