# Thread completion replay

The December 2 parity replay and December 3 Opus wake-loss replay produced eight `run_early_end` rows, eight simulated continues, and two shadow proposals. A second replay added zero rows, zero sends, and zero proposals.

## T3 records

I read `run.updated` events from T3's local SQLite database in read-only mode. The activity read used `t3_thread_read` with `view=activity`, `beforePosition=9007199254740991`, and `limit=100`. Git returned equal parents for the two adjacent checkpoints in each case below. The original EXP worktrees had been cleaned up, so I resolved their checkpoint refs in this mac-ops worktree, which shares the Git objects and refs.

I copied each completion and its run activity into a temporary queue and journal and passed it through the supervised dispatch drain. The Opus replay stopped at the recorded run end and removed the native notification and follow-up turn to model a lost wake. I replayed the eligible threads as idle and used a fake T3 send. The T3 histories now show the later wakes and completed turns. [Recorded EXP history](../MO-1617/experiment.md)

| Run | T3 event sequence | Seconds | Final reply position | Signature | Continues |
| --- | ---: | ---: | ---: | --- | ---: |
| Parity #641 Terra | 5055345 | 38.564 | 18 | `status_line` | 1 |
| Parity #642 Terra | 5055379 | 30.114 | 17 | `status_line` | 1 |
| Parity #677 Terra | 5055489 | 30.064 | 17 | `status_line` | 1 |
| Parity #678 Terra | 5055619 | 44.631 | 20 | `status_line` | 1 |
| EXP Opus plain turn 4 | 5088695 | 4.941 | 26 | `background_command_then_wait` | 1 |
| EXP Opus plain turn 5 | 5088863 | 5.389 | 32 | `background_command_then_wait` | 1 |
| EXP Opus plain turn 6 | 5088979 | 5.072 | 38 | `background_command_then_wait` | 1 |
| EXP Opus rules turn 6 | 5088969 | 4.985 | 38 | `background_command_then_wait` | 1 |

The lakshmiammal RCA turns 1 and 2 ended in 165.414 and 28.134 seconds and had equal checkpoint parents. Their final activity items were substantive RCA reports, so the replay recorded zero early ends and zero continues for them. The same outcome held for Sol's parity #642 reply, the finished Sol EXP threads, and both final Opus EXP replies. The direct-launch positive controls are the four intermediate Opus turns. [December 2 baseline](../MO-1602/before-after.md)

```text
first replay rows=8 continues=8
second replay added rows=0 continues=0
GYM 2026-12-03 proposals=2 duplicates=0 capped=0
GYM 2026-12-03 proposals=0 duplicates=2 capped=0
Investigate recurring early ends (status_line) (5231b3f72a6c) [4 runs]
Investigate recurring early ends (background_command_then_wait) (d3791b45ff55) [4 runs]
```

## Regression command

Run `python3 -m unittest tests.test_early_end_events_proof`. The red run uses the same new proof module in a detached worktree from `origin/main` at `14e4983a`. It fails because the drain produces no `run_early_end` rows or continues and the supervisor produces no `backstop_catch` row.

The head proof covers a busy or superseded run, a queued send canceled after a race, a failed activity read, a malformed activity reply, an ambiguous send, a changed checkpoint parent, and the 180-second boundary. It also covers an Ascend project, a healthy pending background task, a two-task wait, a tool error, and suppression of a timer resend for a handled ticket.

## After installation

UNVERIFIED. Count `backstop_catch` rows grouped by UTC date and action in the coordinator journal. Record the installed commit and the first full UTC day measured. The source replay establishes classification, idempotency, and shadow proposal behavior. The deployed count and time from a direct T3 completion to the next drain require installed evidence.
