# MO-2166 proof runs

## Red baseline on `origin/main` (`02343b259f716f043fe8a50dee1885fac9479fcd`)

```text
$ grep -v -E '^\s*(#|$)' coordinator/v2/claims.py | wc -l
     293

$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/claims.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',200);n>200 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_claims_proof']))"
LINES 293 BUDGET 200
OVER BUDGET
(exit 1)
```

## Green run on branch `mo2166-trim-claims-py`

```text
$ grep -v -E '^\s*(#|$)' coordinator/v2/claims.py | wc -l
     190

$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/claims.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',200);n>200 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_claims_proof']))"
LINES 190 BUDGET 200
........
----------------------------------------------------------------------
Ran 8 tests in 29.841s

OK
(exit 0)

$ uvx ruff@0.14.0 check --select F,B coordinator/v2/claims.py
All checks passed!

$ uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 coordinator/v2/claims.py
Success: no issues found in 1 source file

$ uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 coordinator/v2/tick.py
Success: no issues found in 1 source file

$ python3 -m unittest tests.test_v2_tick_proof
.............s.
----------------------------------------------------------------------
Ran 15 tests in 14.256s

OK (skipped=1)
```

- Differential equivalence vs `origin/main:coordinator/v2/claims.py`: all constants, NamedTuple fields/defaults, path/scope/tie helpers, edge-case streams, and all `44,560` rows in `events-2026-12.jsonl` (`live=2, expired=0, unknown=0`) matched bit-for-bit.
- `tests/test_v2_claims_proof.py`: unchanged (`git diff origin/main -- tests/` is empty).
