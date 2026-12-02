# MO-1523 check proof

| Run | Command | Result |
|---|---|---|
| origin/main 794ec92a | proof: `design_matrix.rebound()` | AttributeError (no fold) |
| this branch | proof | OK: lane_dead.py, lane_merge.py fold into lane_driver.py |
| this branch | `python3 -m unittest tests.test_design_matrix` | OK, baseline unchanged |
| planted: new board writer in claims.py | same | RED: writer coordinator/bin/claims.py -> decisions.json |
| planted: lane_fix.py imports status_line (tier 5) | same | RED: import coordinator/overnight/lane_driver.py -> coordinator/bin/status_line.py |
| with split 2b+2c applied | `/usr/bin/python3 -m unittest` | OK, 1315 tests, no test changed |

Fold membership is read from lane_driver._bind_lane_actions (the modules whose functions run in lane_driver's globals), not declared.
