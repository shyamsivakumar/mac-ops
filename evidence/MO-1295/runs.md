# MO-1432 · Fresh gate request id on a re-gate of the same head

## Proof script

`python3 evidence/MO-1295/gate-fresh-id.py` runs the real `ticket gate --dry-run`
path over a fixture of the 2026-11-30 incident: sams-llm-wiki PR 336 at
`3c8c19ee546bf66dd921f46dc722b6cdf56ddd25`, whose gate thread
`c9e04b68` finished FAIL and was relaunched six times onto that same thread.
The pull request is merged now, so the live command stops at the state check:

```
$ python3 coordinator/bin/ticket gate shyamsivakumar/sams-llm-wiki#336 --dry-run
refused: pull request #336 is merged
```

Every read in the script is a fixture and the launch id comes from the code
under test, so the same script runs on `origin/main` and on this branch.

## Red: origin/main at dd8f2336, from a detached worktree

```
plain head key: gate:shyamsivakumar/sams-llm-wiki#336:3c8c19ee546bf66dd921f46dc722b6cdf56ddd25

1. re-gate after the finished FAIL thread c9e04b68
   (dispatch-receipts pruned by hand, as the incident notes describe)
  launch client request: gate:shyamsivakumar/sams-llm-wiki#336:3c8c19ee546bf66dd921f46dc722b6cdf56ddd25
  differs from the plain key: False
  RED: the re-gate asks T3 for the id it already answered with thread c9e04b68
```

## Green: this branch

```
plain head key: gate:shyamsivakumar/sams-llm-wiki#336:3c8c19ee546bf66dd921f46dc722b6cdf56ddd25

1. re-gate after the finished FAIL thread c9e04b68
   (dispatch-receipts pruned by hand, as the incident notes describe)
  launch client request: gate:shyamsivakumar/sams-llm-wiki#336:3c8c19ee546bf66dd921f46dc722b6cdf56ddd25:a2
  differs from the plain key: True
  the queued command carries it: True

2. a second dry run while that gate runs
  id kept: gate:shyamsivakumar/sams-llm-wiki#336:3c8c19ee546bf66dd921f46dc722b6cdf56ddd25:a2
  the duplicate is refused: exit 2: refused: a gate thread for this head is already on its way: a gate thread already ran for this head (thread bbbb

3. the same id twice is never derived
  next id: gate:shyamsivakumar/sams-llm-wiki#336:3c8c19ee546bf66dd921f46dc722b6cdf56ddd25:a3

all assertions held
```

## Selftest

The gate id and the settled-retry record are asserted in `coordinator/overnight/selftest.py`
(the `gate-settle` eval), so the isolated selftest entry point covers them:

```
$ python3 coordinator/overnight/overnight selftest
...
PASS gate-settle
...
```

`python3 coordinator/overnight/selftest.py` run directly exits 1 on `no-parking:
live filesystem forbidden` on `origin/main` as well: that eval reads the live
dispatch receipts file when the isolation shim is not installed. It is red
before this change and after it, so it is not a result of this branch.
