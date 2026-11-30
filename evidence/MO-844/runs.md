# MO-1199 / #844 close record

## (a) Labels and splits
- `labels.jsonl`: 155 real labels (sources: board/session decisions + Daily 3 records)
- `split.json`: FINAL 25 / DEV 100 / HELDOUT 30 (seeded sha256 rule)
- `score.lock` matches labels, split, and `evals/ladder/score.py`

## (c) Keep-or-revert loop
Offline locked climb (no model spend), 2026-11-30:

```
python3 coordinator/evals/hillclimb/climb.py --arm recorded --baseline random --repeats 5
KEEP lift 42.22 se 8.01 n 27
```

`~/Code/coordinator/evals/hillclimb/climb_log.jsonl` now holds the KEEP row
(held-out lift above noise). FINAL was not touched.
