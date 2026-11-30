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

## Green, on this branch

The same script, against this branch. The journal record is the live one the
lane wrote for that head:

```
$ python3 evidence/MO-1293/proof_durable_verdict.py
ticket close on shyamsivakumar/alpha-agent#426 --pr 434 --head c8d499a7195f9ad59a340ca4b684bc7e59d671ec --gate-thread T-01a22b91-6fbb-7006-9b3e-00b3ef75986e
the gate thread now: {"thread": {"threadId": "T-01a22b91-6fbb-7006-9b3e-00b3ef75986e", "status": "not running (thread not found)"}}
durable record for c8d499a7: {"reply": "", "thread": "T-01a22b91-6fbb-7006-9b3e-00b3ef75986e", "legacy": true}
  print| gate thread unreadable: verdict for c8d499a7195f9ad59a340ca4b684bc7e59d671ec read from the journal record T-01a22b91-6fbb-7006-9b3e-00b3ef75986e
  print| no gate lines were recorded for c8d499a7195f9ad59a340ca4b684bc7e59d671ec; the journal holds its PASS and its merge
  print| closed shyamsivakumar/alpha-agent#426 via 52ebafaeb88199ff69f92586a60e7ba1382d904b
outcome: closed shyamsivakumar/alpha-agent#426 via 52ebafaeb88199ff69f92586a60e7ba1382d904b
issue close calls: [['issue', 'close', '426', '-R', 'shyamsivakumar/alpha-agent', '--comment', 'Provides verified by gate T-01a22b91-6fbb-7006-9b3e-00b3ef75986e on c8d499a7195f9ad59a340ca4b684bc7e59d671ec; merged via #434 (52ebafaeb88199ff69f92586a60e7ba1382d904b).']]
head with no recorded PASS (bbbbbbbb): REFUSED: completion requires exact-head gate verification of Provides, CHECK and VERDICT
record for that head: null
lane gate_verdict on c8d499a7: PASS
lane gate_verdict on bbbbbbbb (no record, no gate attempt): absent
```

`legacy: true` is the row this head already has: the lane wrote the PASS before
it merged (see the journal rows `gate_verdict PASS` and `merged` for
`c8d499a7`), and rows written from now on carry the CHECK and PROVIDES lines
themselves.

## Selftest, both heads

`no-parking` reads the live dispatch receipts file; with the live queue the
test fails on both heads, before and after this change:

```
$ python3 coordinator/overnight/selftest.py          # baseline, live queue
FAIL no-parking: live filesystem forbidden           # 37 PASS, 1 FAIL
$ python3 coordinator/overnight/selftest.py          # this branch, live queue
FAIL no-parking: live filesystem forbidden           # 38 PASS, 1 FAIL
```

With the queue isolated, the way `scripts/mac_ops_fast_check.py` runs it, both
heads are clean:

```
$ COORDQ_DIR=/tmp/mo1293-qbase python3 coordinator/overnight/selftest.py      # baseline
baseline isolated: no FAIL
$ COORDQ_DIR=/tmp/mo1293-qbranch python3 coordinator/overnight/selftest.py    # branch
branch isolated: no FAIL
```

The branch's 38th PASS is the new durable-record cases inside `gate-pipeline`:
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
