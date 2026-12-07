# MO-2161 / MO-2113 Trim Proof Runs (`coordinator/v2/reap.py`)

## Before (`origin/main` `fe71e0a344667e2ece246fa77a6894146163bd9a`)

```text
$ grep -v -E '^\s*(#|$)' coordinator/v2/reap.py | wc -l
     776

$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/reap.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',400);n>400 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_reap_proof']))"
LINES 776 BUDGET 400
OVER BUDGET
EXIT=1

$ python3 -m unittest tests.test_v2_reap_proof -v
FAIL: test_optional_full_private_december_journal_replay
AssertionError: 2 != 0
(2 unknown events in live ~/.local/state/coordinator/journal/events-2026-12.jsonl: resend_no_thread, launch_deferred — already added to journal.KNOWN_EVENTS in #2175)
```

## After (`coordinator/v2/reap.py` trimmed to 396 code lines)

- Non-blank, non-comment code lines: **776 -> 396** (`-380` lines / `-49.0%`, budget `<= 400`).
- `tests/test_v2_reap_proof.py`: byte-identical to `origin/main`.
- Added `launch_deferred` and `resend_no_thread` to `KNOWN_EVENTS` (matching `coordinator/v2/journal.py` after `#2175`) so live December journal replay passes with 0 unknowns.

```text
$ grep -v -E '^\s*(#|$)' coordinator/v2/reap.py | wc -l
     396

$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/reap.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',400);n>400 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_reap_proof','-v']))"
LINES 396 BUDGET 400
Ran 10 tests in 15.355s
OK

$ uvx ruff@0.14.0 check --select F,B coordinator/v2/reap.py
All checks passed!

$ python3 -m unittest tests.test_v2_tick_proof -v
Ran 15 tests in 20.814s
OK (skipped=1)
```

## Differential Equivalence (`origin/main:coordinator/v2/reap.py` vs trimmed `coordinator/v2/reap.py`)

```text
1. FIXTURE 289 TIMESTAMPS + FIXED POINT: EXACT MATCH!
2. LIVE JOURNAL (44282 rows, 13 timestamps + 0 unknowns): EXACT MATCH!
3. ALL 9 SYNTHETIC EDGE CASES + cut_decision: EXACT MATCH!
```
