# MO-2161 Proof Runs

## Before (`origin/main` `3507b5d0e47594b1b0ffd99263252f7bb2a41057`)

Line count:
```
$ grep -v -E '^\s*(#|$)' coordinator/v2/reap.py | wc -l
     776
```

Ticket proof command (red):
```
$ python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/reap.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',400);n>400 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_reap_proof']))"
LINES 776 BUDGET 400
OVER BUDGET
(exit 1)
```

## After (`coordinator/v2/reap.py` trimmed to 393 code lines)

Line count:
```
$ grep -v -E '^\s*(#|$)' coordinator/v2/reap.py | wc -l
     393
```

Ticket proof command (isolated HOME, matching `ticket preflight` / `mac_ops_fast_check.py`):
```
$ HOME=$(mktemp -d) python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/reap.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',400);n>400 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_reap_proof']))"
LINES 393 BUDGET 400
........s.
----------------------------------------------------------------------
Ran 10 tests in 3.367s

OK (skipped=1)
(exit 0)
```

Proof test unchanged (`git diff origin/main -- tests/test_v2_reap_proof.py`): empty (byte-identical to `origin/main`).

Ruff and mypy:
```
$ uvx ruff@0.14.0 check --select F,B coordinator/v2/reap.py
All checks passed!
$ uvx mypy@1.18.2 --ignore-missing-imports coordinator/v2/reap.py
Success: no issues found in 1 source file
```

Differential equivalence against `origin/main` `coordinator/v2/reap.py`:
- All 13 numeric constants and `KNOWN_EVENTS`: identical.
- `cut_decision` full parameter matrix: identical.
- Sanitized `2026-12-05` fixture (`evidence/MO-2114/replay-fixture-2026-12-05.jsonl`) at 100 timestamps across the full day: 100/100 bit-for-bit identical `ReapPlan`.
- View-path edge cases (merged/closed PRs, partial merge, stale claims, head moved, newer attempt, ended builds, stall ticks, harness-only repos): bit-for-bit identical.
- Private December journal (`events-2026-12.jsonl`, 43,946 rows) Dec 1-5 replay & 20-point Dec 5 sweep: bit-for-bit identical (`pm=15/15`, `tc=15/15`, `le=24/24`, `unknowns<=eod=0`). Note: on the un-isolated live Dec 1-7 journal file, both `origin/main` and this branch report the exact same 2 pre-existing post-Dec-5 `unknown_event` entries (`resend_no_thread` from #2169 and `launch_deferred` from `coordq`), left unchanged to strictly preserve zero behavior change.
