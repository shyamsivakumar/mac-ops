# MO-1418 Policy Gym Replay Evidence

Data: `~/Code/artifacts/self-healing-harness/cap-raw.tgz` (dev 2026-11-14..2026-11-25 TRT, n=4602; held-out 2026-11-26..2026-12-01 TRT, n=1610; split `2026-11-25T21:00:00Z`; measured median restart cost 4.1 min, dev-only restart median 2.4 min; Ascend keys excluded).

## 1. Incumbent vs prototype best candidate on held-out days (bar: 19.3 h vs 14.1 h)

```text
$ printf '{"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": null}\n' > "$TMPD/best.json"
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/best.json" --gate
replay: dev=4602 held=1610 restart=4.1 min
incumbent .../policy/turn_cap.json: held-out 19.3 h lost
candidate .../best.json (300.0, 1800.0, None): held-out 14.1 h lost (-5.2 h) -> ACCEPT
EXIT:0
```

## 2. Silence-only reward candidate rejected by `--gate` (bar: 29.1 h rejected)

The silence-only reward from `~/Code/coordinator/five-pass/tests/t2_bandit.py` selects `(60, 300, None)`. Passing that candidate JSON to `--gate` fails closed with exit 1:

```text
$ printf '{"model_silence_seconds": 60, "tool_silence_seconds": 300, "wall_cap_seconds": null}\n' > "$TMPD/silence.json"
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/silence.json" --gate
replay: dev=4602 held=1610 restart=4.1 min
incumbent .../policy/turn_cap.json: held-out 19.3 h lost
candidate .../silence.json (60.0, 300.0, None): held-out 29.1 h lost (+9.7 h) -> REJECT
EXIT:1
```

## 3. Leakage-free `--pick-dev` selection (dev-only restart median 2.4 min)

`pick_dev` uses only restart waits whose cut and resume both precede `split` (invariant to held-out waits):

```text
$ python3 coordinator/bin/policy_gym.py --pick-dev --gate
replay: dev=4602 held=1610 restart=4.1 min
incumbent .../policy/turn_cap.json: held-out 19.3 h lost
candidate dev-pick (120, 1800, 2700): held-out 16.9 h lost (-2.4 h) -> ACCEPT
EXIT:0
```

## 4. Missing replay data fails closed

```text
$ python3 coordinator/bin/policy_gym.py --candidate "$TMPD/best.json" --data /nonexistent/cap-raw.tgz --gate
policy_gym: missing replay data: /nonexistent/cap-raw.tgz
EXIT:1
```

## 5. Red-then-green proof (`python3 -m unittest tests.test_policy_gym_proof`)

On `origin/main` (`02310d6a`):

```text
ModuleNotFoundError: No module named 'tests.test_policy_gym_proof'
FAILED (errors=1)
EXIT:1
```

On branch head:

```text
Ran 10 tests in 6.954s
OK
EXIT:0
```
