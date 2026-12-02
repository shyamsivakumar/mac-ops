# MO-1588: runs

Before (test alone, 5 runs each): 41bcca7e (before #1585): ok ok ok ok ok; c1b226b7 (#1585's merge): ok ok ok ok ok.
Before, under CPU load (one busy loop per core), 5 runs: all OK (the failure needs full-suite spawn contention).
Full suite on main 372364af: Ran 1559 tests, OK. The single failure: drive.log 'MAIN SUITE: RED FAIL: test_slow_script_times_out_stale_never_blocks_turn_and_coalesces_mid_wait' after #1585.
After (this branch), the test alone: OK, OK, OK.
