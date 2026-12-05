# Morning Harness Trace Report — 2026-12-04

## Top 5 Lessons
1. [incident] Enforce end-to-end enqueue test (Pattas sender ID drop before broker) (caught_by=shyam, enforcement=test, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7099, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7111, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7115)
2. [incident] Enforce stale busy-marker and lock auto-clear check (caught_by=unknown, enforcement=coordq_refusal, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6184, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6188, pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6192)
3. [incident] Enforce cold-cache gate fallback test (gate cache deadlock) (caught_by=check, enforcement=test, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:7083)
4. [incident] Enforce gate/lane refusal before merging a held PR (caught_by=unknown, enforcement=gate_rule, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6600)
5. [incident] Enforce refusal when a partial PR closes its issue (caught_by=check, enforcement=coordq_refusal, evidence=pi:2026-11-29T11-01-15-727Z_01a226f7-5f4f-72b2-b329-4e68094f5691.jsonl:6019)

## Enforced Yesterday
- Merged PRs: shyamsivakumar/mac-ops#1805, shyamsivakumar/mac-ops#1801, shyamsivakumar/mac-ops#1809, shyamsivakumar/mac-ops#1804, shyamsivakumar/mac-ops#1803, shyamsivakumar/mac-ops#1793, shyamsivakumar/mac-ops#1811, shyamsivakumar/mac-ops#1815, shyamsivakumar/mac-ops#1814, shyamsivakumar/mac-ops#1816 (+63 more)
- Tickets filed: MO-1 (enqueue-bug-pattas), MO-2 (stale-busy-markers), MO-3 (gate-cache-deadlock), MO-4 (lane-merged-held-pr), MO-5 (partial-pr-closes-issue), MO-6 (review-over-3:shyamsivakumar/alpha-agent#715), MO-7 (review-over-3:shyamsivakumar/alpha-agent#731), MO-8 (review-over-3:shyamsivakumar/strategy-replay-workbench#2892), MO-9 (review-over-3:shyamsivakumar/alpha-agent#717), MO-10 (review-over-3:shyamsivakumar/alpha-agent#747), MO-11 (review-over-3:shyamsivakumar/alpha-agent#702), MO-12 (review-over-3:shyamsivakumar/alpha-agent#757), MO-13 (rule-gh-pr-cli), MO-14 (rule-heavy-wrapper), MO-15 (rule-sleep-loop), MO-16 (rule-coauthored), MO-17 (wasted-runs)

## Trend
- Incidents found: Shyam=1 vs checks=9 (unknown=2)
- Miss-to-fix time: 85.2 min (n=5)
- Review rounds per PR: 1.91
- Wasted runs: 18

## Unreadable Sources
- none
