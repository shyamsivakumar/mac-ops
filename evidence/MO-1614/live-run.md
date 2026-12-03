# MO-1614 tick outage evidence

## December 2 launchd and install records

The outage lasted 817 minutes between successful tick completions. I exposed
`~/Library/Logs/coordinator/tick.log` to `coordq logs ticks` through a temporary
`COORD_LOOP_DIR` with a `ticks.log` symlink. The relevant lines were:

```text
2026-12-02 09:10 +03 | tick | exit=0
ALARM: tick.log age 814.2 minutes; path = /Users/shyamsivakumar/Library/LaunchAgents/dev.coordinator.tick.plist
2026-12-02 22:47 +03 | tick | exit=0
```

`coordq logs gatekeep --since 36h` showed an overlapping gap from
`09:12:47` to `22:14:29` +03. The installation receipt backups recorded the
following installs. Each had zero writes to `dev.coordinator.tick.plist`.

```text
2026-12-02T09:55:21+03:00 dfd5dafae051 tick plist changed False
2026-12-02T22:27:00+03:00 8df622916b4a tick plist changed False
2026-12-02T22:45:52+03:00 256b44563c11 tick plist changed False
```

The December journal recorded `install_verified` at `22:45:53 +03` with
`match=true`. Its record has no launchd job fields. Ticks completed at 22:47,
23:18 and 23:50 +03, and launchd reported the 30-minute interval the next
morning. That sequence rules out the 22:45 install leaving the tick
unscheduled after the gap. The overlapping gap in tick and gatekeep agrees
with the ticket's Harness account of the 09:10 pause. Unified launchd log
queries for 09:05 to 09:15 and 22:42 to 22:51 returned no matching service
records. The original bootout command and the hold file at that moment
remain unverified.

On Dec 3 at 09:26 +03, `launchctl print gui/$(id -u)/dev.coordinator.tick`
reported `runs = 21`, `last exit code = 0`, and `run interval = 1800 seconds`.
`launchctl print-disabled gui/$(id -u)` reported `"dev.coordinator.tick" => enabled`.
`PlistBuddy -c 'Print StartInterval' ~/Library/LaunchAgents/dev.coordinator.tick.plist`
returned `1800`. There was no tick hold recorded. The installer
dry run refused the linked worktree with `Installation requires the canonical
checkout, not a linked worktree`.

## Dispatch regression

I ran `python3 -m unittest tests.test_tick_dead_page_proof` against detached
`origin/main` at `4b9fc038b69c75f9b6789763e88aaacece832f34`, with only the new
test file copied in. The baseline produced `FAILED (failures=4)`, including
`0 != 1 : expected one tick-dead card from dispatch`. The candidate ran the
same four cases and returned `OK`.

The fixture starts a new `supervisor.py --dispatch` process for each pass.
It uses a temporary home, queue, owner board, log, and journal. Its queue is
paused, and a launchctl fixture returns the job state. The same missing
service marker was observed on this Mac by printing an unused launchd label
with `/bin/launchctl print`. It returned exit 113 and `Could not find service`
on stderr.

| Fixture input | Owner board and journal result |
| --- | --- |
| Two passes with the job unloaded and a log aged 70 then 71 minutes | One `tick-dead` card, one `alarm_raised`, two launchctl reads, and zero new tick log lines |
| Two passes after the fixture writes fresh tick records | Zero cards and zero new pages, one `alarm_withdrawn`, and zero launchctl reads |
| Tick hold with an unrelated job also held | Zero pages and zero launchctl reads. Dispatch logged the reason. The unrelated hold alone allowed a page. Adding the tick hold withdrew that card. |
| Launchctl returns a domain error and the holds JSON is malformed | One card with `launchd state unavailable` |
| Owner board unreadable, then repaired | Zero pages on the failed pass. One page after repair, with the other card intact. |

The scheduled supervisor calls `cmd_dispatch` under `supervisor.lock`.
Keeping the board write in that call preserves the standalone tick launcher
and the existing board writer. The design matrix baseline test and the
standalone tick lock test both passed with the four dispatch cases in one
six-test run.

## Live outage exercise

UNVERIFIED. The 70-minute unload of `dev.coordinator.tick` and two scheduled
recovery ticks exceed the 45-minute builder limit. The live dispatcher was
running installed `main`. The regression exercises the candidate with a
70-minute-old fixture log and two simulated recovery ticks.
