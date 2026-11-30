# Item K gate replay, last 10 merged mac-ops PRs (#1276–#1290)

One read-only Astra thread per PR, each given only the rule text. Thread ids are in `replay-v1.json` and `replay-v2.json`.

## v1 wording (`rule-v1.txt`)

```
$ python3 evidence/MO-1292/replay.py collect evidence/MO-1292/replay-v1.json
```

| PR | Verdict | First unproven claim |
| --- | --- | --- |
| #1290 | FAIL | Only the git-write rule matches against dispatchText(cmd) |
| #1288 | FAIL | Pre-merge re-read requests mergeable |
| #1286 | FAIL | PASS routes to merge in pr_action |
| #1284 | FAIL | List and read route through t3_call with the orb bridge enabled. |
| #1282 | FAIL | 18 bug-fix PRs across the full 30-day window |
| #1281 | FAIL | Shyam approved Coder Item H |
| #1280 | FAIL | Builder check passed at the pinned head |
| #1279 | FAIL | Reverts the REA rules that landed directly on main |
| #1277 | FAIL | score.lock matches the labels, split and scorer |
| #1276 | FAIL | Builder check passed at the specified head |

**Totals:** FAIL 10 MINOR 0 PASS 0 of 10

## v2 wording, the one shipped (`rule-v2.txt`, taken from `gate_bar.GATE_BAR`)

```
$ python3 evidence/MO-1292/replay.py launch evidence/MO-1292/rule-v2.txt evidence/MO-1292/replay-v2.json 1290 1288 1286 1284 1282 1281 1280 1279 1277 1276
$ python3 evidence/MO-1292/replay.py collect evidence/MO-1292/replay-v2.json
```

| PR | Verdict | Gap |
| --- | --- | --- |
| #1290 | MINOR | Missing origin/main failure and head results for payload and blocked cases |
| #1288 | MINOR | Missing origin/main failure and reviewed-head pass output for conflict handling |
| #1286 | MINOR | Missing regression and board output |
| #1284 | MINOR | Missing run output for the four routing and error-handling checks |
| #1282 | MINOR | Sample counts presented as full-window totals; Coordinator behavior lacks run evidence. |
| #1281 | MINOR | Seven DROP decisions lack individually traceable replay outcomes. |
| #1280 | MINOR | Builder check lacks command and output |
| #1279 | MINOR | Missing pre-revert comparison and proof of required REA constraints |
| #1277 | MINOR | No run shows a kept harness edit |
| #1276 | PASS |  |

**Totals:** FAIL 0 MINOR 9 PASS 1 of 10
