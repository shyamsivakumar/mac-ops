# Morning Harness Trace Report — 2026-12-04

## Top 5 Lessons
1. [incident] Enforce end-to-end enqueue test (Pattas sender ID drop before broker) (caught_by=shyam, enforcement=test, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7099, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7111, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7115)
2. [incident] Enforce refusal when a partial PR closes its issue (caught_by=check, enforcement=coordq_refusal, evidence=events-2026-12.jsonl:25144, events-2026-12.jsonl:25359, events-2026-12.jsonl:25361)
3. [incident] Enforce stale busy-marker and lock auto-clear check (caught_by=check, enforcement=coordq_refusal, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6184, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6188, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6192)
4. [incident] Enforce gate/lane refusal before merging a held PR (caught_by=check, enforcement=gate_rule, evidence=events-2026-12.jsonl:26381, events-2026-12.jsonl:26442, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6600)
5. [incident] Enforce cold-cache gate fallback test (gate cache deadlock) (caught_by=check, enforcement=test, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7083)

## Enforced Yesterday
- Merged PRs: shyamsivakumar/mac-ops#1805, shyamsivakumar/mac-ops#1801, shyamsivakumar/alpha-agent#702, shyamsivakumar/mac-ops#1809, shyamsivakumar/mac-ops#1804, shyamsivakumar/mac-ops#1803, shyamsivakumar/mac-ops#1793, shyamsivakumar/mac-ops#1811, shyamsivakumar/mac-ops#1815, shyamsivakumar/mac-ops#1814
- Tickets filed: none

## Trend
- Incidents found: Shyam=17 vs checks=15
- Miss-to-fix time: 134.8 min
- Review rounds per PR: 1.84
- Wasted runs: 34

## Unreadable Sources
- none
