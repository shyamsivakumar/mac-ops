# T3 background wake experiment, December 3, 2026

The 06:48 UTC experiment asked each thread to run six copies of `sleep 25; date -u +%T` and end with `DONE`. T3's `t3_thread_read` activity (last 65 items, last 10 runs) showed the following outcomes.

| Thread | Turns | Last completion (UTC) | Result |
| --- | ---: | --- | --- |
| [EXP early-end sol plain](t3-thread://v2/7434ce78-72dc-40e9-b6ff-3c147c2d610a/mcp:launch:5349812f73e5a54fd83a5c5d07c33c9b821106d30e8fedda6e9726bb28d4fc71) | 1 | 06:51:32.122 | DONE |
| [EXP early-end sol rules](t3-thread://v2/7434ce78-72dc-40e9-b6ff-3c147c2d610a/mcp:launch:38e13c4267e09ba70bda0243ed92bdac0f32bf5e76cff34685702f6823be3f8b) | 1 | 06:51:46.408 | DONE |
| [EXP early-end opus plain](t3-thread://v2/7434ce78-72dc-40e9-b6ff-3c147c2d610a/mcp:launch:5f2475a0235f47a40fb47f9c9ab23e83eb66d8d89476e0baec8cbe36c196ce9e) | 7 | 06:51:49.214 | DONE |
| [EXP early-end opus rules](t3-thread://v2/7434ce78-72dc-40e9-b6ff-3c147c2d610a/mcp:launch:45d5a639c69f59e8ff6ceb7fe2f0259af02f9cbf2d3e8ab6a9a57af40314f047) | 7 | 06:51:47.980 | DONE |

The ticket described both Opus threads as stalled at run six. Their current histories contain the final wakes. In the plain Opus trace, activity 36 reports the background command ID, 37 records the matched wait, and 38 says `Run 6 is in progress`. Activity 40 belongs to turn seven and reads `Command "Wait 25 seconds then print UTC time (run 6)" finished`. Activity 43 records `DONE`. The rules variant has the same wake and final answer positions. Opus ended each command turn and relied on a new T3 turn to collect the result.

The [RCA · #lakshmiammal Dec 2 (report)](t3-thread://v2/7434ce78-72dc-40e9-b6ff-3c147c2d610a/mcp:launch:215024fc4da083d73bc2f11101535b36eac99d5fdf19ee8b95fbdfeb994a0e2d) completed a first turn at 06:43:41.010 and a later turn at 06:48:19.776. The history establishes an early end. The cause of that early end is unverified.

## Receipt

The test replays the observed Opus activity with the later notification and run removed. The Opus rerun after a shared install is UNVERIFIED. The installed supervisor was outside this builder run.

The red proof copied only the new test module into a detached worktree at `origin/main`, commit `609f86bd76fb8d4982cf656635a06cc9aaeeaa91`.

```text
$ python3 -m unittest tests.test_background_wake_resend_proof
FAIL: test_lost_wake_sends_once_across_dispatch_passes
AssertionError: 0 != 1
Ran 7 tests
FAILED (failures=5)
```

The same proof on the implementation passed.

```text
$ python3 -m unittest tests.test_background_wake_resend_proof
Ran 7 tests
OK
```

### Read-only check against T3

The supervisor uses the same command-line endpoint as the coordinator. On this host, `t3mcp call t3_thread_read -` with `view: "activity"` and no position returned activity 0 to 28 from the rules thread. Adding `beforePosition: 9007199254740991` returned positions 13 to 44 and `hasMore: false`. The final command and notification are in the latter window.

I passed the returned activity through `supervisor._background_tasks` on the completed run. I then supplied run six with activity before position 40 to model a missing final notification and wake turn.

```text
Opus rules: run 7 reports 0 pending; run 6 without final wake reports 1 pending
Opus plain: run 7 reports 0 pending; run 6 without final wake reports 1 pending
```

No live continuation was sent for this check. T3 rejected the upstream comment on [the existing wake-loss report](https://github.com/pingdotgg/t3code/issues/33041) with `This issue belongs to a repository outside the selected project and cannot be changed from here.`
