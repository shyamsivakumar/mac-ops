# MO-2116 / #2164 Empirical Proof Runs

## 1. Red baseline on `origin/main` (`3507b5d0e47594b1b0ffd99263252f7bb2a41057`)

Command:
```sh
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/launch.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',250);n>250 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_launch_proof']))"
```

Output (exit 1):
```
LINES 382 BUDGET 250
OVER BUDGET
```

Line count (`grep -v -E '^\s*(#|$)' coordinator/v2/launch.py | wc -l`): `382`

## 2. Green run on branch `mo2164-trim-launch-py` (after Opus 5.5 self-review fixes)

Command:
```sh
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/launch.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',250);n>250 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_launch_proof']))"
```

Output (exit 0):
```
LINES 248 BUDGET 250
........
----------------------------------------------------------------------
Ran 8 tests in 4.036s

OK
```

Line count (`grep -v -E '^\s*(#|$)' coordinator/v2/launch.py | wc -l`): `248` (down from `382`, `-134` code lines / `-35.1%`).

Pinned Python 3.9 check:
```sh
$ /usr/bin/python3 -m unittest tests.test_v2_launch_proof
........
----------------------------------------------------------------------
Ran 8 tests in 4.034s

OK
```

Static checks:
```sh
$ uvx ruff@0.14.0 check --select F,B coordinator/v2/launch.py
All checks passed!

$ uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 coordinator/v2/launch.py
Success: no issues found in 1 source file

$ uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 coordinator/v2/tick.py
Success: no issues found in 1 source file
```

Differential equivalence against `origin/main:coordinator/v2/launch.py`:
- All 16 public constants and `LaunchRequest`/`Plan` fields + type annotations: 100% identical.
- All helper functions (`identity`, `model_shape_ok`, `is_retired`, `vendor_of`, `supports_amp`) across 22 edge-case inputs: 100% identical.
- All `160/160` verifiable 2026-12-05 journal replay launches + 13 extra edge cases + all 4 Opus 5.5 self-review repro cases (`expires_at=0` on provider events, non-finite `inf` priority, `list` subclass with `events=None`, typed `NamedTuple` annotations): 100% byte-for-byte identical.
- `tests/test_v2_launch_proof.py`: untouched (byte-identical to `origin/main`).
