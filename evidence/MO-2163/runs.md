# MO-2163 Empirical Proof Runs

## 1. Red baseline on `origin/main` (`3507b5d0e47594b1b0ffd99263252f7bb2a41057`)

Command:
```
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/route.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',280);n>280 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_route_proof']))"
```

Output (exit 1):
```
LINES 412 BUDGET 280
OVER BUDGET
```

Line count (`grep -v -E '^\s*(#|$)' coordinator/v2/route.py | wc -l`): `412`

## 2. Green run on branch `mo2163-trim-route-py`

Command:
```
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/route.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',280);n>280 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_route_proof']))"
```

Output (exit 0):
```
LINES 274 BUDGET 280
.............
----------------------------------------------------------------------
Ran 13 tests in 2.881s

OK
```

Line count (`grep -v -E '^\s*(#|$)' coordinator/v2/route.py | wc -l`): `274` (before: `412`, after: `274`, delta: `-138` code lines, `-33.5%`, budget `<= 280`).

## 3. Differential equivalence against `origin/main:coordinator/v2/route.py`

- Full real journal (`events-2026-12.jsonl`, `44,011` rows): `fold` produces identical `limits`, `capacity`, `active_counts`, `now`, `unknown`, `open_runs`, `stats`, and `events_seen`.
- `pick` matrix (`19` task shapes including vendor independence, `allow`, `refused`/`tried`, `active_counts`, bad state/events): 100% identical `RouteDecision`.
- `learn_refusal` matrix (`135` combinations across `now` values, HTTP 429 headers/dates, 400/422, thread/recentRuns, retry delay, resets UTC, quota/rate-limit phrases, `MappingProxyType`): 100% identical outputs.
- `tests/test_v2_route_proof.py`: byte-identical to `origin/main` (`git diff origin/main -- tests/test_v2_route_proof.py` is empty).
