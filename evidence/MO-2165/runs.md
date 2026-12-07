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

## After (branch `mo2165-trim-v2-fix`, post-Opus-5.5 self-review fix)

Command:
```sh
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/fix.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',250);n>250 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_fix_proof']))"
```

Output (exit 0):
```text
LINES 245 BUDGET 250
.........
----------------------------------------------------------------------
Ran 9 tests in 1.596s

OK
```

`grep -v -E '^\s*(#|$)' coordinator/v2/fix.py | wc -l`: `245` (before: `379`, after: `245`, budget: `<= 250`)

`git diff origin/main -- tests/test_v2_fix_proof.py | wc -l`: `0` (byte-identical to `origin/main`)

## Exact parity vs `origin/main` (including Opus 5.5 self-review fix)

- Verified all 7 internal event/severity sets (`_KNOWN_FIX`, `_FIX_TARGET_EVS`, `_VERDICT_EVS`, `_MERGED_EVS`, `_HEAD_EVS`, `_KNOWN_JOURNAL_EVS`, `_SEVS`) match `origin/main:coordinator/v2/fix.py` verbatim (`0` added, `0` removed), and `launch_deferred` returns identical `unknown` output.
- Full 7-field `Decision` differential check (including `unknown`) across all 2,374 real `events-2026-12.jsonl` decision points (`gate_verdict`, `fix_sent`, `fix_resent`, `round_cap`, `merged`, `dropped`):
```text
FULL 7-FIELD DIFFERENTIAL CHECK (incl. unknown): 2374 real journal decision points checked, 0 diffs
```

## Integration & lint checks

- `python3 -m unittest tests.test_v2_tick_proof`: `Ran 15 tests in 5.930s, OK (skipped=1)`
- `uvx ruff@0.14.0 check --select F,B coordinator/v2/fix.py`: `All checks passed!`
