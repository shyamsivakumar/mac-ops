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

4. the automatic gatekeep retry
  first retry id: gate:o/r#7:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:gate-1:retry:1
  retry queued, not launched: gave up lines: none
  retry that returned its own thread: 2026-11-30 13:16:38 gave up gate:o/r#7:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa: the retry returned the thread it replaced
  legacy queued, not launched: gave up=False
  legacy launched, returned the dead gate: gave up=True
  legacy launched, returned a fresh thread: gave up=False

all assertions held
```

Section 4 reads the retry's own receipt, `:retry:<n>`, not the head's.
The head's receipt is the dead gate until the retry launches, so reading
it settled a retry that was still waiting in the queue: the head was
recorded `givenUp` with the retry item still pending, and the retry that
followed could never be retried again. The first line of section 4 is
that case, and it prints no `gave up`; the second line is a retry whose
launch really did come back as the dead thread, and it is recorded once.

The last three lines are a retry queued before the attempt number was
part of the id, so its launch receipt is under `:retry`: it is settled
when that receipt is the dead gate, and left alone while it has not
launched or when it came back as a fresh thread.

## Existing selftests

The isolated entry point the check runs stays green, and the two test modules
over the touched code still pass unchanged:

```
$ COORDQ_DIR=$(mktemp -d) COORD_JOURNAL_DIR=$(mktemp -d) \
    python3 coordinator/overnight/overnight selftest
... 38 PASS
$ echo $?
0

$ python3 -m unittest tests.test_ticket_gate_live tests.test_gatekeep_retry_limit
Ran 33 tests in 0.401s
OK
```

## Check proof

`python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1295/check-proof.md`
passed on this head; the proof file is committed next to this note and records
31 checks passed, none failed, none skipped.

`python3 coordinator/overnight/selftest.py` run directly exits 1 on
`FAIL no-parking: live filesystem forbidden` on `origin/main` as well: that
eval reads the live dispatch receipts file when the isolation shim is not
installed. It is red before this change and after it, so it is not a result
of this branch. The isolated entry point above installs the shim and passes.

No new test file was added and no existing test was edited, so this proof
script carries the regression check for the new id derivation; the
overnight selftest eval that would guard it needs an edit to an existing
test file, which `ticket size` refuses (see the PR's Left for later).
