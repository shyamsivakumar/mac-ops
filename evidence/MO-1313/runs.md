# MO-1313 (SUM-1) Empirical Proof Runs

## Baseline (origin/main `c6542782`)

1. Real `t56` turn capture before change:
   - `hc read --lines 200 t56 > /tmp/sum1-before-full.txt && wc -w /tmp/sum1-before-full.txt` -> `199` words (`1821` words on a subsequent full-history read).
   - No per-turn summary store existed (`~/.local/state/coordinator/turn-summaries`: `No such file or directory`).

2. Red run on `origin/main`:
```sh
python3 coordinator/bin/turn_summary.py --help
```
```
can't open file '.../coordinator/bin/turn_summary.py': [Errno 2] No such file or directory
exit: 2
```

## After (branch `mo1313-sum1-turn-summary`)

```sh
python3 coordinator/bin/turn_summary.py summarize --tab t56 --turn 2481 --full /tmp/sum1-before-full.txt --store /tmp/sum1-proof-store --summary-out /tmp/sum1-summary.txt
python3 coordinator/bin/turn_summary.py check --full /tmp/sum1-before-full.txt --summary /tmp/sum1-summary.txt
```
```
{"tab": "t56", "turn": "2481", "full_words": 198, "summary_words": 116, "questions_in_full": 0, "questions_in_summary": 0}
full_words=198
summary_words=116
cap_words=120
questions_in_full=0
questions_in_summary=0
missing_questions=0
status=PASS
```

Unit tests (`python3 -m unittest tests.test_answer_format`): 6 tests OK (including 60-line multi-question turn: `questions_in_full=2`, `questions_in_summary=2`, `missing_questions=0`, `status=PASS`; report starts with summary and points to full tab; dropped question fails non-zero; `--dry-run` writes nothing).
