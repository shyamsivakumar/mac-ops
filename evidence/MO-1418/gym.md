# MO-1418 Policy Gym Replay Evidence

## 1. Prototype inputs and side-by-side reproduction (`capgym.py` / `t2_bandit.py` vs `policy_gym.py`)

Running the prototype scripts directly on this Mac fails because their unpacked input folder (`~/Code/coordinator/five-pass/tests/raw/cap/runs.csv`) is absent (and `/workspace/rea-6aw0ron0k/Harness-Learning` is not present here):

```text
$ (cd ~/Code/coordinator/five-pass/tests && python3 proto/capgym.py)
FileNotFoundError: [Errno 2] No such file or directory: '/Users/shyamsivakumar/Code/coordinator/five-pass/tests/proto/../raw/cap/runs.csv'
EXIT:1

$ (cd ~/Code/coordinator/five-pass/tests && python3 t2_bandit.py)
FileNotFoundError: [Errno 2] No such file or directory: '/Users/shyamsivakumar/Code/coordinator/five-pass/tests/proto/../raw/cap/runs.csv'
EXIT:1
```

The same raw snapshot archive exists at `~/Code/artifacts/self-healing-harness/cap-raw.tgz` (`runs.csv.gz`, `items.csv.gz`, `caps.log`), using the exact same split (`2026-11-25T21:00:00Z`, dev 2026-11-14..2026-11-25 TRT, held-out 2026-11-26..2026-12-01 TRT, `n=1610` held-out runs, `n=4599` dev runs after excluding 3 split-crossing runs, measured median restart 4.1 min, dev-only restart median 2.4 min, Ascend keys excluded).

Side-by-side on `cap-raw.tgz` (`split=2026-11-25T21:00:00Z`):

| Scoring mode | Incumbent 45-min wall cap | Candidate `(300, 1800, None)` | Silence-only `(60, 300, None)` | Note |
| --- | --- | --- | --- | --- |
| Prototype (`clamp_wall=False`, matches `capgym.py:39-45`) | **19.3 h** | **14.1 h** | **29.1 h** | Exact match to `results/capgym.txt` and `results/t2.txt` |
| Corrected `--gate` (`clamp_wall=True`, default) | **14.6 h** | **14.1 h** (`ACCEPT`) | **29.1 h** (`REJECT`) | Clamps 7 failed runs stalling across 2700 s wall deadline (`-4.7 h` post-wall silence removed) |

```text
$ python3 -c '
import sys; sys.path.insert(0, "coordinator/bin")
import policy_gym as pg
r = pg.load_replay(pg.DEFAULT_DATA, pg.DEFAULT_SPLIT)
inc = pg.load_policy(pg.DEFAULT_POLICY)
for mode, cw in (("prototype-unclamped (clamp_wall=False)", False), ("corrected-gate (clamp_wall=True)", True)):
    ih = pg.hours_lost(r["held"], inc, r["restart"], clamp_wall=cw)
    bh = pg.hours_lost(r["held"], (300, 1800, None), r["restart"], clamp_wall=cw)
    sh = pg.hours_lost(r["held"], (60, 300, None), r["restart"], clamp_wall=cw)
    print(f"{mode}: incumbent={ih:.1f} h | best(300,1800,None)={bh:.1f} h | silence(60,300,None)={sh:.1f} h")
'
prototype-unclamped (clamp_wall=False): incumbent=19.3 h | best(300,1800,None)=14.1 h | silence(60,300,None)=29.1 h
corrected-gate (clamp_wall=True): incumbent=14.6 h | best(300,1800,None)=14.1 h | silence(60,300,None)=29.1 h
```

## 2. Corrected `--gate` CLI runs on held-out days

```text
$ printf '{"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": null}\n' > "$TMPD/best.json"
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/best.json" --gate
replay: dev=4599 held=1610 restart=4.1 min
incumbent .../policy/turn_cap.json: held-out 14.6 h lost
candidate .../best.json (300.0, 1800.0, None): held-out 14.1 h lost (-0.5 h) -> ACCEPT
EXIT:0
```

```text
$ printf '{"model_silence_seconds": 60, "tool_silence_seconds": 300, "wall_cap_seconds": null}\n' > "$TMPD/silence.json"
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/silence.json" --gate
replay: dev=4599 held=1610 restart=4.1 min
incumbent .../policy/turn_cap.json: held-out 14.6 h lost
candidate .../silence.json (60.0, 300.0, None): held-out 29.1 h lost (+14.5 h) -> REJECT
EXIT:1
```

## 3. Leakage-free `--pick-dev` selection (dev-only restart median 2.4 min)

`pick_dev` uses only dev runs that finish before `split` and dev-only restart waits (2.4 min), picking `(120, 1800, 2700)`. On held-out days it loses 16.9 h vs 14.6 h incumbent and is rejected by `--gate`:

```text
$ python3 coordinator/bin/policy_gym.py --pick-dev --gate
replay: dev=4599 held=1610 restart=4.1 min
incumbent .../policy/turn_cap.json: held-out 14.6 h lost
candidate dev-pick (120, 1800, 2700): held-out 16.9 h lost (+2.3 h) -> REJECT
EXIT:1
```

## 4. Missing replay data fails closed

```text
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/best.json" --data /nonexistent/cap-raw.tgz --gate
policy_gym: missing replay data: /nonexistent/cap-raw.tgz
EXIT:1
```

## 5. History rows written by `policy_gym.py --gate` (`policy/history.jsonl` schema)

```text
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/best.json" --gate --history "$TMPD/history.jsonl" --trigger mo1418-best --expected-outcome "reduce held-out hours lost"
EXIT:0
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/silence.json" --gate --history "$TMPD/history.jsonl" --trigger mo1418-silence-only --expected-outcome "minimize silent minutes"
EXIT:1
$ cat "$TMPD/history.jsonl"
{"id": "turn_cap-1", "trigger": "mo1418-best", "expected_outcome": "reduce held-out hours lost", "before_metric": 14.602, "after_metric": 14.144, "version": 1, "rollback_id": "turn_cap-v0", "accepted": true}
{"id": "turn_cap-2", "trigger": "mo1418-silence-only", "expected_outcome": "minimize silent minutes", "before_metric": 14.602, "after_metric": 29.061, "version": 1, "rollback_id": "turn_cap-1", "accepted": false}
```

## 6. Red-then-green proof (`python3 -m unittest tests.test_policy_gym_proof`)

On `origin/main` (`02310d6a`):

```text
ModuleNotFoundError: No module named 'tests.test_policy_gym_proof'
FAILED (errors=1)
EXIT:1
```

On branch head:

```text
Ran 13 tests in 8.022s
OK
EXIT:0
```
