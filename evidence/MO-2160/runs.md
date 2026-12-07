# MO-2112 / #2160 — Harness v2 trim: `coordinator/v2/start.py`

## Before / After line budget

- Base (`origin/main` `3507b5d0e47594b1b0ffd99263252f7bb2a41057`):
  - `grep -v -E '^\s*(#|$)' coordinator/v2/start.py | wc -l` = **871** (budget: 450)
- Trimmed (`mo2160-trim-start-py`):
  - `grep -v -E '^\s*(#|$)' coordinator/v2/start.py | wc -l` = **449** (budget: 450, -422 code lines / -48.5%)

## Red on `origin/main` (`3507b5d0e47594b1b0ffd99263252f7bb2a41057`)

```text
$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/start.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',450);n>450 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_start_proof']))"
LINES 871 BUDGET 450
OVER BUDGET
EXIT=1
```

Baseline proof test on `origin/main`:
```text
$ python3 -m unittest tests.test_v2_start_proof
.............
----------------------------------------------------------------------
Ran 13 tests in 4.312s

OK
```

## Green on branch (`mo2160-trim-start-py`)

```text
$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/start.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',450);n>450 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_start_proof']))"
LINES 449 BUDGET 450
.............
----------------------------------------------------------------------
Ran 13 tests in 4.841s

OK
```

## Unchanged test file & differential equivalence vs `origin/main`

- `git diff --stat origin/main -- tests/test_v2_start_proof.py`: empty (byte-identical to `origin/main`).
- `ruff check --select F,B coordinator/v2/start.py`: `All checks passed!`
- Differential comparison (`origin/main:coordinator/v2/start.py` vs branch `coordinator/v2/start.py`):
  - All 17 constants/event-sets and all 4 NamedTuple definitions (`StartCandidate`, `Refusal`, `ParkAction`, `Ready` fields and defaults): identical.
  - Full 7,644-row snapshot (`evidence/MO-2117/journal-2026-12-05-06.jsonl.gz`): `FULL JOURNAL EXACT MATCH!`
  - All 94 chronological 2026-12-06 pass replays: `CHRONOLOGICAL 94 PASSES EXACT MATCH!`
  - 22 synthetic edge-case inputs + 3 Opus 5.5 self-review edge cases (nested HTML comments in heading blockers, `plan_tickets` dict keys, arbitrarily large negative ints for `slots`/`live_builders`): `ALL 22 EDGE CASES EXACT MATCH!` / `ALL 3 SELF-REVIEW EDGE CASES EXACT MATCH!` (Opus 5.5 also fuzzed 30,000 random inputs with 0 critical/major findings).
