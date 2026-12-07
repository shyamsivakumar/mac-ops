# MO-2161 / MO-2113 Trim Proof Runs (`coordinator/v2/reap.py`)

## Before (`origin/main` `02343b259f716f043fe8a50dee1885fac9479fcd`)

```text
$ git show origin/main:coordinator/v2/reap.py | grep -v -E '^\s*(#|$)' | wc -l
     777

$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/reap.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',400);n>400 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_reap_proof']))"
LINES 777 BUDGET 400
OVER BUDGET
EXIT=1
```

## After (`coordinator/v2/reap.py` trimmed to 397 code lines, post-Opus 5.5 self-review fixes)

- Non-blank, non-comment code lines: **777 -> 397** (`-380` lines / `-48.9%`, budget `<= 400`).
- `tests/test_v2_reap_proof.py`: byte-identical to `origin/main` (`02343b259`).
- All 3 Major findings (`M1` separate `tk_open` map, `M2` `_work_target_key` int attempt fallback to `data.request`, `M3` clean merge with `origin/main` `02343b259`) and 3 Minor findings (`m1` views `open_ci` `last_ts` precedence, `m2` views `0.0` `last_ts` fallback, `m4` emitted event JSON key order) from Opus 5.5 self-review fixed and verified.

```text
$ grep -v -E '^\s*(#|$)' coordinator/v2/reap.py | wc -l
     397

$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/reap.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',400);n>400 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_reap_proof','-v']))"
LINES 397 BUDGET 400
Ran 10 tests in 16.380s
OK

$ uvx ruff@0.14.0 check --select F,B coordinator/v2/reap.py
All checks passed!
```

## Differential Equivalence (`origin/main:coordinator/v2/reap.py` `02343b259` vs trimmed `coordinator/v2/reap.py`)

Verified exact equality on `runs`, `claims`, `events` (including exact `json.dumps` key order), `unknown`, and `warnings` across:
- 289 timestamps across `evidence/MO-2114/replay-fixture-2026-12-05.jsonl` + fixed-point pass
- Full unfiltered 44,282-row December journal at 13 timestamps + 0 unknowns
- 14 synthetic edge cases (including Opus 5.5 self-review cases A, A2, B, C, C2) + `cut_decision`
