# MO-1314 (SUM-2) Empirical Proof Runs

## Baseline (origin/main `c6542782`)

1. Historical `hc send` audit:
   - `grep -c 'send' ~/.local/state/herdr-core/default/core.log` -> `0` (`herdr-core` does not log `hc send` payloads).
   - 16 `From Coder` user messages were recovered from `t1j`'s pi session file. Of the last 10, 9 have no saved approved-ticket file (**UNVERIFIED**) and 1 references `~/Code/coordinator/inbox/kcosr-summarizer-tickets-2026-11-30.md`.
   - Per SUM-2 acceptance check 1, historical baseline is recorded as **UNVERIFIED**, and `handoff_check.py --record-log` records future sends before claiming a live baseline of 0.

2. Red run on `origin/main`:
```sh
python3 coordinator/bin/handoff_check.py --help
```
```
can't open file '.../coordinator/bin/handoff_check.py': [Errno 2] No such file or directory
exit: 2
```

## After (branch `mo1314-sum2-handoff-check`)

1. Fixture with deliberate extra paragraph (`Also write exhaustive tests and do not touch file X.`):
```sh
python3 coordinator/bin/handoff_check.py --approved tests/fixtures/sum2-approved.md --candidate tests/fixtures/sum2-added-instructions.md ; echo exit:$?
```
```
added_instruction_sentences=1
status=FAIL
added: Also write exhaustive tests and do not touch file X.
exit:1
```

2. Approved text as candidate:
```sh
python3 coordinator/bin/handoff_check.py --approved tests/fixtures/sum2-approved.md --candidate tests/fixtures/sum2-approved.md ; echo exit:$?
```
```
added_instruction_sentences=0
status=PASS
exit:0
```

3. Unit suite:
```sh
python3 -m unittest tests.test_empirical_proof
```
13 tests OK.
