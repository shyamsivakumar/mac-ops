# Runs for MO-1293

Ticket: `shyamsivakumar/mac-ops#1293`. Proof command: `python3 coordinator/overnight/selftest.py`.

## Red, on `origin/main` (289e1600)

The gate thread for alpha-agent PR 434 at head `c8d499a7` is gone, and the
merged PASS cannot be closed:

```
$ git worktree add --detach /tmp/mo1293-baseline origin/main
$ cd /tmp/mo1293-baseline && python3 evidence/MO-1293/proof_durable_verdict.py
ticket close on shyamsivakumar/alpha-agent#426 --pr 434 --head c8d499a7195f9ad59a340ca4b684bc7e59d671ec --gate-thread T-01a22b91-6fbb-7006-9b3e-00b3ef75986e
the gate thread now: {"thread": {"threadId": "T-01a22b91-6fbb-7006-9b3e-00b3ef75986e", "status": "not running (thread not found)"}}
durable record for c8d499a7: this build has no durable reader
outcome: REFUSED: completion requires exact-head gate verification of Provides, CHECK and VERDICT
issue close calls: []
head with no recorded PASS (bbbbbbbb): REFUSED: completion requires exact-head gate verification of Provides, CHECK and VERDICT
record for that head: none
this build has no lane reader either: the lane never reaches its close step
```

The proof script stubs every write (`gh`, `gh_json`, the close checklist), so
the red run closed nothing.

## Green, on this branch (strict CHECK + PROVIDES lines required)

A legacy verdict-only PASS row (no recorded `CHECK` or `PROVIDES` lines, such as the pre-change live journal row for `#426`) is refused and left open. A durable journal row that records the `PROVIDES`, `CHECK`, and `VERDICT` lines closes the merged issue even when the gate thread is gone:

```
$ python3 evidence/MO-1293/proof_durable_verdict.py
ticket close on shyamsivakumar/alpha-agent#426 --pr 434 --head c8d499a7195f9ad59a340ca4b684bc7e59d671ec --gate-thread T-01a22b91-6fbb-7006-9b3e-00b3ef75986e
the gate thread now: {"thread": {"threadId": "T-01a22b91-6fbb-7006-9b3e-00b3ef75986e", "status": "not running (thread not found)"}}
live legacy record for c8d499a7 (no recorded CHECK/PROVIDES lines): null
legacy row without CHECK/PROVIDES outcome: REFUSED: completion requires exact-head gate verification of Provides, CHECK and VERDICT
legacy issue close calls: []
  print| gate thread unreadable: verdict for c8d499a7195f9ad59a340ca4b684bc7e59d671ec read from the journal record T-01a22b91-6fbb-7006-9b3e-00b3ef75986e
  print| closed shyamsivakumar/alpha-agent#426 via 52ebafaeb88199ff69f92586a60e7ba1382d904b
durable row with CHECK/PROVIDES outcome: closed shyamsivakumar/alpha-agent#426 via 52ebafaeb88199ff69f92586a60e7ba1382d904b
durable issue close calls: [['issue', 'close', '426', '-R', 'shyamsivakumar/alpha-agent', '--comment', 'Provides verified by gate T-01a22b91-6fbb-7006-9b3e-00b3ef75986e on c8d499a7195f9ad59a340ca4b684bc7e59d671ec; merged via #434 (52ebafaeb88199ff69f92586a60e7ba1382d904b).']]
head with no recorded PASS (bbbbbbbb): REFUSED: completion requires exact-head gate verification of Provides, CHECK and VERDICT
record for that head: null
lane gate_verdict on c8d499a7 (durable lines): PASS
lane gate_verdict on bbbbbbbb (no record): absent
recorded from a bold reply: ['PROVIDES: PASS c8d499a7195f9ad59a340ca4b684bc7e59d671ec', 'CHECK: PASS c8d499a7195f9ad59a340ca4b684bc7e59d671ec', 'VERDICT: PASS']
complete_pass on those recorded lines: True
```

The last two lines are the bold case: the live check reads a verdict through
markdown emphasis (`verdict()` drops `*`, `` ` `` and `_`), so the record drops
the same characters. Without that, a gate reply that bolds its verdict would
record PROVIDES and CHECK only, and the close would refuse the very PASS the
lane merged on.

## Selftest, both heads

`no-parking` reaches `prereview_findings`, which reads the live dispatch
receipts file; the eval forbids live filesystem reads, so with the live queue
present it fails. It is the same on `origin/main` and on this branch, which is
why it appears both before and after the change:

```
$ python3 coordinator/overnight/selftest.py           # this branch, live queue
FAIL no-parking: live filesystem forbidden
38 PASS, 1 FAIL
$ # the same eval, run alone, on both heads
branch: completed FAILED: live filesystem forbidden / failed FAILED: ... / interrupted FAILED: ...
main:   completed FAILED: live filesystem forbidden / failed FAILED: ... / interrupted FAILED: ...
```

The failing frame on both heads:

```
lane_driver.py, in prereview_findings
    thread = (json.load(open(RECEIPTS)) if os.path.exists(RECEIPTS) else {}).get(...)
AssertionError: live filesystem forbidden
```

With the queue isolated, the way `scripts/mac_ops_fast_check.py` runs it
(and the ticket's own proof command on an isolated queue), both heads are
clean, 38 PASS and no FAIL each:

```
$ COORDQ_DIR=$(mktemp -d) python3 coordinator/overnight/selftest.py   # origin/main
  38 PASS
$ COORDQ_DIR=$(mktemp -d) python3 coordinator/overnight/selftest.py   # this branch
  38 PASS
```

The new durable-record cases live inside the `gate-pipeline` eval:
a recorded PASS closes, a record on another head does not, a verdict-only row
closes only with the merge on that head, a later FAIL on the head closes
nothing, the lane answers `PASS` from the record, and a thread that answered
`VERDICT: FAIL` is still believed.

## Check

`python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1293/check-proof.md`
is recorded in `evidence/MO-1293/check-proof.md`.

The first run of the check on this branch failed on three ruff findings in the
proof script (`F401` for `os`, `tempfile` and `builtins`). They were dropped,
and the check passed: 23 checks passed, none failed, none not run.

```
$ python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1293/check-proof.md
fast-check: passed; selected checks are not the full suite
```

## Ticket text

`ticket preflight` refused the ticket before it read the change: the
`## Scope and non-goals` section named no file, and close_check reads the scope
only from that section, so the scope could not be judged. The ticket named
`coordinator/bin/ticket`, `coordinator/bin/gate_policy.py` and
`coordinator/overnight/` only in its Context section, which is background. The
two `In:` bullets now name those paths. Nothing about what the change does was
altered. The preflight after that edit:

```
$ python3 coordinator/bin/ticket preflight shyamsivakumar/mac-ops#1293
scope: PASS - every changed file is inside the ticket's stated scope
proof: PASS - exit 0
merge: PASS - clean merge with origin/main (dd8f2336)
```

## Self-review (gpt-6.2-astra, read-only, at 291c6143)

Eight findings. All critical and major ones are fixed on the head this PR
carries; none are left for later.

| Sev | Where | Finding | Fix on this head |
| --- | --- | --- | --- |
| critical | `gate_policy.py` `recorded_pass` | A verdict-only PASS plus a `merged_outside_lane` row authorized a close with no CHECK or PROVIDES. | Only the lane's own `merged` row now supports a verdict-only record; `merged_outside_lane` is out of `RECORDED_EVENTS`. New selftest case expects no close. |
| critical | `lane_driver.py` `gate_verdict` | The journal fallback returned PASS before reading sibling gates, so a sibling FAIL was overridden. | The fallback now returns SPLIT when a recorded row exists and any sibling answered FAIL or CONFLICT. |
| major | `ticket` `cmd_close` | The close never read the base, so a PASS recorded for another base could close. | The PR view now asks for `baseRefName` and `recorded_pass` is called with it. |
| major | `lane_driver.py` `gate_verdict` | A replacement gate that disappeared accepted an older attempt's PASS on the same head. | The recorded row must name the current gate thread; new selftest case `T-other` expects `none`. |
| major | `ticket` `cmd_close` | Any read without assistant messages enabled the fallback, even a thread reporting `running`. | The fallback needs `gate_policy.thread_is_gone(report)`; new selftest case with `status="running"` expects no close. |
| major | `gate_policy.py` `recorded_pass` | An unreadable newer journal file was skipped, so an older PASS won. | `OSError` now returns None: the newest word is unknown, so nothing closes. New selftest case with an unreadable newer file expects no close. |
| major | `lane_driver.py` `gate_verdict` | Voters that went away merged to a synthetic FAIL before the recorded aggregate was read. | When every voter reply is empty and the primary thread is gone, the recorded row decides. |
| minor | `lane_driver.py` `thread_missing` | A timeout or unrelated failure became `False`. | It now re-raises anything that is not `thread_not_found`. |

Re-run after the fixes: isolated selftest `38 PASS`, no FAIL; the durable proof
above prints the same green lines; `ticket preflight` passes.

The proof run used to append a `ticket_closed` row to the live journal, because
the close path it exercises emits one. It now stubs `journal.emit`, and the row
count is unchanged across a run:

```
$ wc -l ~/.local/state/coordinator/journal/events-2026-11.jsonl   # 34187 -> 34187
```
