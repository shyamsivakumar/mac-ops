# Coordinator FR/DP grid on main

The Python source boundary is `coordinator/bin` and `coordinator/overnight`, as in the existing design matrix. `policy/fr_dp.json` records the jobs, functional requirements, code units, and ownership of the state names recognized by the scanner. A bare module owns its top-level code and unlisted functions. A `module:function` entry overrides that default.

Both snapshots contain 15 jobs. The historical snapshot has **24** cells above the diagonal. The build base has **25**. Both have a 12-job block, the 2-job Inbox and Journal block, and a Model singleton. Each off-diagonal X has a source witness in the outputs below. A diagonal X indicates ownership.

## Why the count differs

The ticket cites 16 cells and an 11-job block that includes Model. Under the checked-in ownership map, Model has incoming references and no edge back to another job. The large block contains Route and Claims. Dispatch imports Route in `coordq:80`, and Route calls back into Dispatch from the routing override in `coordq:640` on the historical snapshot. Drive calls the Claims-owned `claim_options` at `lane_driver.py:383`, and that function calls Drive's `read_json` at line 840. The design note gives no cell-by-cell derivation of 16. The grids below record the derived cells and the source lines used for this measurement.

The build base adds three cross-job cells. All three come from the daily canary in `lane_watch.py`. Report → Stall is the worker launch at line 414. Stall → Route is the worker's `route` import at line 453, and Stall → Dispatch is its Python invocation at line 479. The worker has the module's default Stall ownership. Together the three cells raise the minimum by one. A witness line can move when unrelated lines change.

The pass groups mutually reachable jobs. If one block depends on another, its reachable set strictly contains the other's reachable set, so sorting by set size places dependencies first. Within each block the pass tries every possible first job, caches the best order of the remainder, and adds the cells from the first job to that remainder. Each pair occupies one cell regardless of its number of sites. Lexical ties make the result stable. Source resolution covers static imports, same-file symbol references, imported attributes (including stores), and the existing subprocess and state-writer recognizers. File reads use the same path resolver. Runtime-computed names, arbitrary object aliases, and state outside the named files fall outside the static measurement.

## Red and green proof

On `b10f8fd8f20a824fbbc29e7b5c473a4414ec141d`, in a detached worktree with only the new proof file copied in, `python3 -m unittest tests.test_frdp_grid_proof` exited 1.

```text
FAIL: test_frdp_repository_grid_is_reproducible (tests.test_frdp_grid_proof.FrdpGridProof)
AssertionError: False is not true : --frdp did not print a grid
Ran 5 tests in 1.273s
FAILED (failures=8)
```

The same command on the candidate passed all five tests. The planted `A -> C` call increased the minimum from 2 to 3. The test checked both minima against all 24 orders of its four jobs and verified that reversing registry iteration order left the output byte-identical. The proof also checked an aliased import, an imported function call, a cross-module global assignment, a subprocess, state reads and writes, shadowed names, and failures for malformed or missing code.

## Build base

```sh
python3 scripts/design_matrix.py --frdp b10f8fd8f20a824fbbc29e7b5c473a4414ec141d
```

```text
FR / DP	Model	Inbox	Journal	Cards	Claims	Intake	Route	Drive	Gate	Stall	Close	Recover	Report	Dispatch	Schedule
Model	X	.	.	.	.	.	.	.	.	.	.	.	.	.	.
Inbox	.	X	X	.	.	.	.	.	.	.	.	.	.	.	.
Journal	.	X	X	.	.	.	.	.	.	.	.	.	.	.	.
Cards	.	.	X	X	.	.	.	X	X	.	.	.	.	X	.
Claims	.	.	X	.	X	X	.	X	.	.	.	.	.	.	.
Intake	X	.	X	X	X	X	.	.	X	.	X	.	.	X	.
Route	X	.	X	.	.	X	X	.	.	.	.	.	.	X	.
Drive	X	.	X	X	X	X	X	X	X	X	X	X	X	X	X
Gate	X	.	X	X	.	X	X	X	X	.	X	.	.	X	.
Stall	.	X	X	X	.	.	X	X	X	X	.	.	X	X	X
Close	.	.	X	X	X	X	.	X	X	X	X	.	.	.	X
Recover	X	.	X	X	X	X	.	X	.	X	.	X	.	X	.
Report	.	.	X	X	.	X	.	X	.	X	X	.	X	.	X
Dispatch	X	.	X	X	X	X	X	X	X	X	X	X	X	X	.
Schedule	.	.	.	X	.	X	.	X	.	X	X	.	X	X	X
Blocks:
Model
Inbox, Journal
Cards, Claims, Intake, Route, Drive, Gate, Stall, Close, Recover, Report, Dispatch, Schedule
coupled cells above the diagonal: 25
Cards -> Dispatch: coordinator/overnight/lane_cards.py:5
Cards -> Drive: coordinator/overnight/lane_cards.py:5
Cards -> Gate: coordinator/overnight/lane_driver.py:340
Cards -> Journal: coordinator/bin/board.py:14
Claims -> Drive: coordinator/overnight/lane_driver.py:840
Claims -> Intake: coordinator/bin/ticket:1492
Claims -> Journal: coordinator/bin/claims.py:6
Close -> Cards: coordinator/bin/ticket:2631
Close -> Claims: coordinator/bin/ticket:2646
Close -> Drive: coordinator/overnight/lane_driver.py:1124
Close -> Gate: coordinator/bin/ticket:2592
Close -> Intake: coordinator/bin/ticket:2582
Close -> Journal: coordinator/bin/merge_watch.py:3
Close -> Schedule: coordinator/overnight/overnight:5460
Close -> Stall: coordinator/overnight/lane_merge.py:8
Dispatch -> Cards: coordinator/bin/coordq:27
Dispatch -> Claims: coordinator/bin/coordq:21
Dispatch -> Close: coordinator/bin/coordq:22
Dispatch -> Drive: coordinator/bin/coordq:3687
Dispatch -> Gate: coordinator/bin/coordq:17
Dispatch -> Intake: coordinator/bin/coordq:2093
Dispatch -> Journal: coordinator/bin/coordq:30
Dispatch -> Model: coordinator/bin/coordq:78
Dispatch -> Recover: coordinator/bin/coordq:1292
Dispatch -> Report: coordinator/bin/coordq:31
Dispatch -> Route: coordinator/bin/coordq:80
Dispatch -> Stall: coordinator/bin/coordq:26
Drive -> Cards: coordinator/overnight/lane_driver.py:25
Drive -> Claims: coordinator/overnight/lane_driver.py:383
Drive -> Close: coordinator/overnight/lane_driver.py:37
Drive -> Dispatch: coordinator/overnight/lane_driver.py:28
Drive -> Gate: coordinator/overnight/lane_driver.py:38
Drive -> Intake: coordinator/overnight/lane_driver.py:1473
Drive -> Journal: coordinator/overnight/lane_driver.py:41
Drive -> Model: coordinator/overnight/lane_driver.py:26
Drive -> Recover: coordinator/overnight/lane_driver.py:48
Drive -> Report: coordinator/overnight/lane_driver.py:161
Drive -> Route: coordinator/overnight/lane_driver.py:500
Drive -> Schedule: coordinator/overnight/overnight:1519
Drive -> Stall: coordinator/overnight/lane_driver.py:27
Gate -> Cards: coordinator/bin/coordq:4172
Gate -> Close: coordinator/bin/coordq:4247
Gate -> Dispatch: coordinator/bin/coordq:4098
Gate -> Drive: coordinator/overnight/lane_verdict.py:12
Gate -> Intake: coordinator/bin/ticket:2400
Gate -> Journal: coordinator/bin/coordq:4099
Gate -> Model: coordinator/bin/coordq:4364
Gate -> Route: coordinator/bin/coordq:4712
Inbox -> Journal: coordinator/bin/inbox_replay.py:7
Intake -> Cards: coordinator/bin/ticket:20
Intake -> Claims: coordinator/bin/ticket:14
Intake -> Close: coordinator/bin/ticket:9
Intake -> Dispatch: coordinator/bin/coordq:1969
Intake -> Gate: coordinator/bin/ticket:10
Intake -> Journal: coordinator/bin/ticket:16
Intake -> Model: coordinator/bin/ticket:7
Journal -> Inbox: coordinator/bin/journal.py:441
Recover -> Cards: coordinator/bin/supervisor.py:6
Recover -> Claims: coordinator/bin/coordq:251
Recover -> Dispatch: coordinator/bin/coordq:198
Recover -> Drive: coordinator/overnight/lane_dead.py:10
Recover -> Intake: coordinator/overnight/lane_driver.py:1555
Recover -> Journal: coordinator/bin/coordq:245
Recover -> Model: coordinator/overnight/lane_driver.py:1586
Recover -> Stall: coordinator/overnight/lane_dead.py:10
Report -> Cards: coordinator/overnight/overnight:1419
Report -> Close: coordinator/bin/journal_coverage.py:4
Report -> Drive: coordinator/overnight/lane_watch.py:401
Report -> Intake: coordinator/bin/invariant_check:5
Report -> Journal: coordinator/bin/coord_logs.py:10
Report -> Schedule: coordinator/overnight/overnight:1417
Report -> Stall: coordinator/overnight/lane_watch.py:414
Route -> Dispatch: coordinator/bin/coordq:640
Route -> Intake: coordinator/bin/ticket:2205
Route -> Journal: coordinator/bin/route.py:8
Route -> Model: coordinator/bin/coordq:641
Schedule -> Cards: coordinator/overnight/overnight:168
Schedule -> Close: coordinator/overnight/overnight:8487
Schedule -> Dispatch: coordinator/overnight/overnight:170
Schedule -> Drive: coordinator/overnight/overnight:1726
Schedule -> Intake: coordinator/bin/coord-watch:413
Schedule -> Report: coordinator/overnight/overnight:1779
Schedule -> Stall: coordinator/overnight/overnight:166
Stall -> Cards: coordinator/overnight/overnight:1874
Stall -> Dispatch: coordinator/overnight/lane_watch.py:479
Stall -> Drive: coordinator/overnight/lane_driver.py:541
Stall -> Gate: coordinator/overnight/lane_driver.py:572
Stall -> Inbox: coordinator/overnight/lane_watch.py:175
Stall -> Journal: coordinator/bin/tick_health.py:10
Stall -> Report: coordinator/overnight/lane_watch.py:236
Stall -> Route: coordinator/overnight/lane_watch.py:453
Stall -> Schedule: coordinator/overnight/overnight:1848
```

## Snapshot cited in the ticket

```sh
python3 scripts/design_matrix.py --frdp a518f2eebae55fdf513824a629e2509b44cdf94e
```

```text
FR / DP	Model	Inbox	Journal	Cards	Claims	Close	Intake	Report	Route	Drive	Gate	Stall	Dispatch	Recover	Schedule
Model	X	.	.	.	.	.	.	.	.	.	.	.	.	.	.
Inbox	.	X	X	.	.	.	.	.	.	.	.	.	.	.	.
Journal	.	X	X	.	.	.	.	.	.	.	.	.	.	.	.
Cards	.	.	X	X	.	.	.	.	.	X	X	.	X	.	.
Claims	.	.	X	.	X	.	X	.	.	X	.	.	.	.	.
Close	.	.	X	X	X	X	X	.	.	X	X	X	.	.	X
Intake	X	.	X	X	X	X	X	.	.	.	X	.	X	.	.
Report	.	.	X	X	.	X	X	X	.	X	.	.	.	.	X
Route	X	.	X	.	.	.	X	.	X	.	.	.	X	.	.
Drive	X	.	X	X	X	X	X	X	X	X	X	X	X	X	X
Gate	X	.	X	X	.	X	X	.	X	X	X	.	X	.	.
Stall	.	X	X	X	.	.	.	X	.	X	X	X	.	.	X
Dispatch	X	.	X	X	X	X	X	X	X	X	X	X	X	X	.
Recover	X	.	X	X	X	.	X	.	.	X	.	X	X	X	.
Schedule	.	.	.	X	.	X	X	X	.	X	.	X	X	.	X
Blocks:
Model
Inbox, Journal
Cards, Claims, Close, Intake, Report, Route, Drive, Gate, Stall, Dispatch, Recover, Schedule
coupled cells above the diagonal: 24
Cards -> Dispatch: coordinator/overnight/lane_cards.py:5
Cards -> Drive: coordinator/overnight/lane_cards.py:5
Cards -> Gate: coordinator/overnight/lane_driver.py:340
Cards -> Journal: coordinator/bin/board.py:14
Claims -> Drive: coordinator/overnight/lane_driver.py:840
Claims -> Intake: coordinator/bin/ticket:1492
Claims -> Journal: coordinator/bin/claims.py:6
Close -> Cards: coordinator/bin/ticket:2626
Close -> Claims: coordinator/bin/ticket:2641
Close -> Drive: coordinator/overnight/lane_driver.py:1124
Close -> Gate: coordinator/bin/ticket:2587
Close -> Intake: coordinator/bin/ticket:2577
Close -> Journal: coordinator/bin/merge_watch.py:3
Close -> Schedule: coordinator/overnight/overnight:5460
Close -> Stall: coordinator/overnight/lane_merge.py:8
Dispatch -> Cards: coordinator/bin/coordq:27
Dispatch -> Claims: coordinator/bin/coordq:21
Dispatch -> Close: coordinator/bin/coordq:22
Dispatch -> Drive: coordinator/bin/coordq:3687
Dispatch -> Gate: coordinator/bin/coordq:17
Dispatch -> Intake: coordinator/bin/coordq:2093
Dispatch -> Journal: coordinator/bin/coordq:30
Dispatch -> Model: coordinator/bin/coordq:78
Dispatch -> Recover: coordinator/bin/coordq:1292
Dispatch -> Report: coordinator/bin/coordq:31
Dispatch -> Route: coordinator/bin/coordq:80
Dispatch -> Stall: coordinator/bin/coordq:26
Drive -> Cards: coordinator/overnight/lane_driver.py:25
Drive -> Claims: coordinator/overnight/lane_driver.py:383
Drive -> Close: coordinator/overnight/lane_driver.py:37
Drive -> Dispatch: coordinator/overnight/lane_driver.py:28
Drive -> Gate: coordinator/overnight/lane_driver.py:38
Drive -> Intake: coordinator/overnight/lane_driver.py:1473
Drive -> Journal: coordinator/overnight/lane_driver.py:41
Drive -> Model: coordinator/overnight/lane_driver.py:26
Drive -> Recover: coordinator/overnight/lane_driver.py:48
Drive -> Report: coordinator/overnight/lane_driver.py:161
Drive -> Route: coordinator/overnight/lane_driver.py:500
Drive -> Schedule: coordinator/overnight/overnight:1519
Drive -> Stall: coordinator/overnight/lane_driver.py:27
Gate -> Cards: coordinator/bin/coordq:4153
Gate -> Close: coordinator/bin/coordq:4228
Gate -> Dispatch: coordinator/bin/coordq:4079
Gate -> Drive: coordinator/overnight/lane_verdict.py:5
Gate -> Intake: coordinator/bin/ticket:2395
Gate -> Journal: coordinator/bin/coordq:4080
Gate -> Model: coordinator/bin/coordq:4345
Gate -> Route: coordinator/bin/coordq:4693
Inbox -> Journal: coordinator/bin/inbox_replay.py:7
Intake -> Cards: coordinator/bin/ticket:20
Intake -> Claims: coordinator/bin/ticket:14
Intake -> Close: coordinator/bin/ticket:9
Intake -> Dispatch: coordinator/bin/coordq:1969
Intake -> Gate: coordinator/bin/ticket:10
Intake -> Journal: coordinator/bin/ticket:16
Intake -> Model: coordinator/bin/ticket:7
Journal -> Inbox: coordinator/bin/journal.py:441
Recover -> Cards: coordinator/bin/supervisor.py:6
Recover -> Claims: coordinator/bin/coordq:251
Recover -> Dispatch: coordinator/bin/coordq:198
Recover -> Drive: coordinator/overnight/lane_dead.py:10
Recover -> Intake: coordinator/overnight/lane_driver.py:1555
Recover -> Journal: coordinator/bin/coordq:245
Recover -> Model: coordinator/overnight/lane_driver.py:1586
Recover -> Stall: coordinator/overnight/lane_dead.py:10
Report -> Cards: coordinator/overnight/overnight:1419
Report -> Close: coordinator/bin/journal_coverage.py:4
Report -> Drive: coordinator/overnight/lane_watch.py:398
Report -> Intake: coordinator/bin/invariant_check:5
Report -> Journal: coordinator/bin/coord_logs.py:10
Report -> Schedule: coordinator/overnight/overnight:1417
Route -> Dispatch: coordinator/bin/coordq:640
Route -> Intake: coordinator/bin/ticket:2200
Route -> Journal: coordinator/bin/route.py:8
Route -> Model: coordinator/bin/coordq:641
Schedule -> Cards: coordinator/overnight/overnight:168
Schedule -> Close: coordinator/overnight/overnight:8487
Schedule -> Dispatch: coordinator/overnight/overnight:170
Schedule -> Drive: coordinator/overnight/overnight:1726
Schedule -> Intake: coordinator/bin/coord-watch:413
Schedule -> Report: coordinator/overnight/overnight:1779
Schedule -> Stall: coordinator/overnight/overnight:166
Stall -> Cards: coordinator/overnight/overnight:1874
Stall -> Drive: coordinator/overnight/lane_driver.py:541
Stall -> Gate: coordinator/overnight/lane_driver.py:572
Stall -> Inbox: coordinator/overnight/lane_watch.py:172
Stall -> Journal: coordinator/bin/tick_health.py:10
Stall -> Report: coordinator/overnight/lane_watch.py:233
Stall -> Schedule: coordinator/overnight/overnight:1848
```
