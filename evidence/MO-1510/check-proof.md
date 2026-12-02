# MO-1510 check proof

Base origin/main 39bd2530 (after #1496, #1497, #1498, #1505).

| Run | Command | Result |
|---|---|---|
| origin/main | `/usr/bin/python3 -m unittest` | FAILED (failures=9, errors=1), Ran 1270 |
| this branch | `/usr/bin/python3 -m unittest` | OK, Ran 1270 in 102.9 s |
| this branch | `python3 scripts/mac_ops_fast_check.py` | passed (syntax + selected tests) |
| this branch | 41 tests in the five orb/placement/attempt files | OK |

Failing on main: test_orb_amp_model_resolution_proof (8), test_orb_parallel_dispatch (1), test_attempt_every_launch_proof (1); cause: #1496 made placement dynamic (slots, load), these tests assumed a fixed Amp placement. Fix pins placement to the real place() with local slots full; LOCAL repos stay local.
