# MO-1199 / #844 close record

## (a) Labels and splits
- `~/Code/coordinator/evals/hillclimb/labels.jsonl`: **155** real labels, 153 with
  an options list (scored). Sources: coordinator pi session board/typed answers,
  decisions-board snapshots, generator code (see that folder's README).
- Per kind: other 41, recut 23, model_choice 19, release 16, ticketing 15,
  access 15, size_exception 12, merge 9, money 5. Thin kinds: money, merge.
- `split.json`: final 25 / dev 100 / heldout 30 (seeded; ids do not move).
- Agreement on dev (coordinator recommendation vs Shyam's answer):
  **89 / 100** agree, 9 disagree, 2 partial.
- N = 155 >= 100, so no extra labels were queued for Shyam.
- `score.lock` matches labels, split and `evals/ladder/score.py`.

## (c) Keep-or-revert loop
Offline locked climb, 2026-11-30 (no model calls):

```
python3 coordinator/evals/hillclimb/climb.py --arm recorded --baseline random --repeats 5
KEEP lift 42.22 se 8.01 n 27
```

`climb_log.jsonl` holds this one row. FINAL was not scored.

What this proves: the loop runs end to end on held-out, logs each step, and
decides KEEP only when lift beats noise.

What it does not prove yet: no harness prompt or rule edit has been tried and
kept. `recorded` vs `random` is a baseline measurement, not a harness change.
The first real step needs a harness arm (coordinator rules as the system prompt)
scored against `arms/plain_agent.py`, which costs about 300 model calls
(30 held-out cases x 5 repeats x 2 arms). That run waits for Shyam's OK on spend.

Known stale doc: the hillclimb README still says 133 labels; the file holds 155.
