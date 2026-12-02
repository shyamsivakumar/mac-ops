# MO-1511 check proof

| Run | Command | Result |
|---|---|---|
| origin/main 39bd2530 | `python3 -m unittest tests.test_harness_queued_launch_proof` | 2 errors, 1 failure (no harness mark at drain) |
| this branch | same | OK (4 tests) |
| this branch | `/usr/bin/python3 -m unittest` | only the main-red Amp tests fixed by #1512 fail (plus the known flaky test_fast_check_quick) |

Live evidence of the bug: dispatch.log 2026-12-02 12:27:52-55, #19772 FAILED 3 times then DROPPED: "refused: shyamsivakumar/mac-ops is built only by the Harness tab". The ticket had been queued by `COORD_HARNESS=1 ticket start`; the dispatch service drained it without the variable.
