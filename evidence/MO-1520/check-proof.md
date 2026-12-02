# MO-1520 check proof

Code head ba7244eb85cc8f04dd8b32007e10b1c0df1b0f27.

| Run | Command | Result |
|---|---|---|
| origin/main (after #1517) | `python3 -m unittest tests.test_design_matrix` | FAIL: Baseline grew: writer coordinator/overnight/lane_dead.py -> T3 launch |
| this branch | same | OK |
| this branch, planted `t3mcp call t3_thread_launch` in claims.py | same | FAIL: writer coordinator/bin/claims.py -> T3 launch |
| this branch | `/usr/bin/python3 -m unittest` | OK, Ran 1311 in 106.3 s |

T3 launch writers measured: 5 -> 3 (bin/coordq, bin/orb_bridge.py, overnight/overnight); lane_driver.py, lane_dead.py and ticket launch through `coordq start` (the executor).
