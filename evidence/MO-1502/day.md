# MO-1502 · Real day 2026-12-02 Morph quota

Source: `~/.pi/*/sessions/**/*.jsonl` via `quota.py sample` into a scratch ledger
(committed `policy/quota.jsonl` stays empty so the repo ledger does not absorb live history).

## quota.py report (UTC day 2026-12-02)

```
quota day 2026-12-02 (UTC)
provider     model                             spend        input     output    cacheRead
anthropic    claude-opus-5-5                  0.0000            0          0            0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
cursor-acp   default                          0.0000            0          0            0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
deepseek     deepseek-v4-pro                  0.0000            0          0            0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
morph        morph-kimik31                   68.0913      3570598     555184    177767680
morph        morph-dsv41flash                 1.2196      1348380     487791     83765760
morph        morph-dsv41flash-1017            0.0921        92220      36305      6500352
  state spend=69.4031 limit=69.4031 remaining=0.00% next_reset=none
openai       gpt-6.2-astra                    0.0000            0          0            0
  state spend=0.0000 limit=none remaining=n/a next_reset=none
pi-claude-cli claude-opus-5-5                 88.9430         1750     393647    382948336
  state spend=88.9430 limit=none remaining=n/a next_reset=none
task         standard                         0.0000            0          0            0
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

`refusal(morph, at=2026-12-02T03:40:00Z)` set `limit=69.4031` (spend reached).
`state(morph).remaining` = 0.0.

## Codex announced reset

`reset_event(codex, 2026-12-03T23:59:59Z, announced-eod-dec3)` → next_reset recorded for Codex EOD Dec 3.

## Sample stats

{"rows": 197, "skipped": 0, "malformed": 0, "cursor": 1796195160.393}
