# MO-2165 Proof Runs (Refs #2165)

## Before (origin/main `02343b259f716f043fe8a50dee1885fac9479fcd`)

Command:
```sh
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/fix.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',250);n>250 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_fix_proof']))"
```

Output (exit 1):
```text
LINES 379 BUDGET 250
OVER BUDGET
```

`grep -v -E '^\s*(#|$)' coordinator/v2/fix.py | wc -l`: `379`

## After (branch `mo2165-trim-v2-fix`)

Command:
```sh
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/fix.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',250);n>250 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_fix_proof']))"
```

Output (exit 0):
```text
LINES 229 BUDGET 250
.........
----------------------------------------------------------------------
Ran 9 tests in 1.270s

OK
```

`grep -v -E '^\s*(#|$)' coordinator/v2/fix.py | wc -l`: `229` (before: `379`, after: `229`, budget: `<= 250`)

`git diff origin/main -- tests/test_v2_fix_proof.py | wc -l`: `0` (byte-identical to `origin/main`)

## Differential equivalence vs `origin/main`

Compared `origin/main:coordinator/v2/fix.py` vs trimmed `coordinator/v2/fix.py` across all 2,369 real `events-2026-12.jsonl` decision points (`gate_verdict`, `fix_sent`, `fix_resent`, `round_cap`, `merged`, `dropped`):
```text
DIFFERENTIAL CHECK: 2369 real journal decision points checked, 0 diffs
```

## Integration check (`tests.test_v2_tick_proof`)

```text
Ran 15 tests in 11.512s
OK (skipped=1)
```
