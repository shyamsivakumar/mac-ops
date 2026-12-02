# MO-1502 · Real day 2026-12-02 Morph quota

Source: `~/.pi/*/sessions/**/*.jsonl` via `quota.py sample` into a scratch ledger
(committed `policy/quota.jsonl` stays empty so the repo ledger does not absorb live history).

## quota.py report (UTC day 2026-12-02)

```
quota day 2026-12-02 (UTC)
anthropic claude-opus-5-5 spend=0.0000 in=0 out=0 cache=0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
cursor-acp default spend=0.0000 in=0 out=0 cache=0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
deepseek deepseek-v4-pro spend=0.0000 in=0 out=0 cache=0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
morph morph-kimik31 spend=68.0913 in=3570598 out=555184 cache=177767680
morph morph-dsv41flash spend=1.2196 in=1348380 out=487791 cache=83765760
morph morph-dsv41flash-1017 spend=0.0921 in=92220 out=36305 cache=6500352
  state spend=69.4031 limit=69.4031 remaining=0.00% next_reset=none
openai gpt-6.2-astra spend=0.0000 in=0 out=0 cache=0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
pi-claude-cli claude-opus-5-5 spend=89.3143 in=1756 out=394741 cache=384633149
  state spend=89.3143 limit=none remaining=n/a next_reset=none
task standard spend=0.0000 in=0 out=0 cache=0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
malformed_lines=0
```

## Morph vs dashboard (ticket numbers)

| | Morph dashboard | pi sessions (quota.py) |
|---|---:|---:|
| input (+ cacheRead) tokens | 288.1M | 273.0M |
| output tokens | 1.21M | 1.08M |
| spend | ~$69.40 by 03:40Z | $69.40 |

Per model (pi):
- morph-kimik31: $68.09 (ticket Kimi $68.09)
- morph-dsv41flash + morph-dsv41flash-1017: $1.31 (ticket DeepSeek $1.31)

## Learned Morph limit

`refusal(morph, at=2026-12-02T03:40:00Z)` sums usage with `at <= 03:40Z` → limit=$69.4031
(state remaining after that refusal: 0.0).

## Codex announced reset

`reset_event(codex, 2026-12-03T23:59:59Z, announced-eod-dec3)`; `state()` keeps the latest unexpired announcement.

## Sample stats

{"rows": 231662, "skipped": 0, "malformed": 0, "journal_ts": 0.0}
