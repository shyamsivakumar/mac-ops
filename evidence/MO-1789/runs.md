# Dispatch bounds evidence

## Incident correction

Shyam's correction on issue #1789 attributes the gap to battery maintenance sleep. The read-only power and dispatch logs agree.

```text
pmset -g log
2026-12-04 00:16:21 +0300 Entering Sleep state due to 'Clamshell Sleep'
2026-12-04 00:51:12 +0300 Entering Sleep state due to 'Maintenance Sleep'
2026-12-04 01:43:21 +0300 DarkWake from Deep Idle
2026-12-04 01:47:50 +0300 DarkWake to FullWake from Deep Idle

python3 coordinator/bin/coordq logs dispatch --since 1d --tail 12 --grep '^2026-12-04 00:(4[09]|50|51):.*(gatekeep stopped|supervisor regate|20561)|^2026-12-04 01:43:'
2026-12-04 00:50:58 gatekeep stopped: [gh api repos/shyamsivakumar/strategy-replay-workbench/pulls/2698 ...] timed out after 39 seconds
2026-12-04 00:50:58 supervisor regate ... deferred: 1
2026-12-04 00:51:23 started #20561 t3_thread_launch
2026-12-04 01:43:49 started #20562 t3_thread_launch
```

`coordq logs journal --since 1d --grep 'dispatch stuck|20561|factory-watchdog'` found one matching `alarm_raised` row with `data.alarm=factory-watchdog`. The row does not identify a hung subprocess. The 39-second GitHub timeout had already returned, and release #20561 had already started before the silence.

On the test host, `python3 -c 'import time; print(time.get_clock_info("monotonic").implementation)'` printed `mach_absolute_time()`. The macOS SDK header for `mach_continuous_time()` distinguishes it from `mach_absolute_time()` because continuous time advances during sleep. The alarm rearm test simulates an early wakeup against the awake deadline.

## Red and green

`python3 -m unittest tests.test_dispatch_pass_bounded` on origin/main `113bb27886bed130b7b07d2444d0a342e9deb461` exited 1 with `ModuleNotFoundError: No module named 'tests.test_dispatch_pass_bounded'`.

The proof on the candidate uses a temporary journal and queue, a real local child with a receipt file, and a real file lock. The full check receipt identifies the checked source commit. The two fresh processes call the same supervisor entry point used by launchd. The installed launchd service was not restarted for the test.

```text
python3 -m unittest tests.test_dispatch_pass_bounded
Ran 9 tests in 6.067s
OK
The pass limit killed an in-flight launch. The next pass obtained the original receipt.
A lock held through the awake limit produced dispatch_overrun for drain and exit 124. A fresh supervisor started the waiting item once.
The refill overrun killed the ticket command and its child process.
Child killed at its timeout. Item 2 started, then item 1 retried with the original request ID. Two accepted launches.
```

The test module also covers malformed queue input, an alarm delivered before the awake budget expires, a named recovery step, a pruned gate whose proof is already recorded, and an Amp launch whose reply was lost. Amp has no request ID for launch. Its unconfirmed item keeps its queue entry and waits for reconciliation.

With the new test and its proof fixture copied onto the same detached base, the same command ran eight tests and failed. The Amp test observed `['amp', 'amp', 'amp', 'second']` before the fix and expects `['amp', 'second']`. The held-lock supervisor test hit the fixture's 15-second process timeout on that base. The scratch worktree was removed after the run.

The earlier full check also found `test_unreadable_board_keeps_behavior_and_logs` red on `113bb278`. A detached base run reproduced the unexpected `alarm_raised` row routed to the owner board. Upstream fixed the fixture in #1799 at `1a18cd750`.
