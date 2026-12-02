# MO-1511 check proof

Head dc6eed48b40abb0edc6e637d4f80cee577b31e25 (origin/main merged in).

| Run | Command | Result |
|---|---|---|
| this head | `/usr/bin/python3 -m unittest` | OK, Ran 1314 in 171.7 s |
| this head | `python3 -m unittest tests.test_harness_queued_launch_proof` | OK (3 tests, through cmd_start and drain with the real guard) |
| origin/main | same proof test | FAIL: the queued item carries no harness mark and drain refuses it |
| mutation: drain stops copying the mark | same proof test | FAIL: (0, ['refused: ... built only by the Harness tab']) != (1, []) |

Live bug: dispatch.log 2026-12-02 12:27:52-55, #19772 refused 3 times then DROPPED.
