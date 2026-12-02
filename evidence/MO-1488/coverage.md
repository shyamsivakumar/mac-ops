# MO-1488 journal coverage (last 3 days)

Command: `PYTHONPATH=coordinator/bin python3 coordinator/bin/journal_coverage.py --days 3`
merge_watch: `COORD_MERGE_WATCH_STATE=/tmp/mo-1488-cursors.json PYTHONPATH=coordinator/bin python3 coordinator/bin/merge_watch.py --lookback-days 3`

## Before merge_watch

```
journal coverage last 3d (since 2026-11-29 UTC)
digitized/Concerning: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/CineJar: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/catalouge: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/fantasy-football-toolkit: github=1 merged_row=1 (100%) any_merge_row=1 launches=8 with_end=2 with_claim=1
shyamsivakumar/mac-ops: github=133 merged_row=7 (5%) any_merge_row=133 launches=326 with_end=46 with_claim=57
shyamsivakumar/openscan: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/recoup: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/sams-llm-wiki: github=28 merged_row=7 (25%) any_merge_row=7 launches=41 with_end=13 with_claim=5
shyamsivakumar/scrapers: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/scripture-scroll: github=3 merged_row=3 (100%) any_merge_row=3 launches=102 with_end=4 with_claim=11
shyamsivakumar/strategy-replay-workbench: github=22 merged_row=21 (95%) any_merge_row=22 launches=147 with_end=48 with_claim=102
shyamsivakumar/tunerise: github=1 merged_row=1 (100%) any_merge_row=1 launches=2 with_end=2 with_claim=1
TOTAL: github=188 merged_row=40 (21%) any_merge_row=167 launches=626 with_end=115 with_claim=177
```

Ticket brief cited 174/329 (53%) across a wider set; this PR's watched set is `tickets.json` repos (+ sams-llm-wiki already listed). On that set before: **40/188 = 21%** with a `merged` row (mac-ops 5%, sams-llm-wiki 25%).

## merge_watch run

```
merge_watch: shyamsivakumar/mac-ops: wrote 126
merge_watch: shyamsivakumar/sams-llm-wiki: wrote 20
merge_watch: shyamsivakumar/strategy-replay-workbench: wrote 1
merge_watch: wrote 147 merged row(s)
```

Rerun: `merge_watch: wrote 0 merged row(s)` (idempotent).

## After merge_watch

```
TOTAL: github=188 merged_row=187 (99%) any_merge_row=187 launches=626 with_end=115 with_claim=177
```

mac-ops 133/133 (100%), sams-llm-wiki 27/28 (96%). Target >= 95%: **PASS (99%)**.
One sams-llm-wiki merge still lacks a `merged` row (GitHub lists 28; journal has 27). Left for later if a follow-up wants the last one.

Rollback: delete journal rows with `actor: merge_watch`.

## Self-review fixes (round 1)
- path: only gate_queued/gate_verdict/merge_held + actor lane ⇒ `lane` (not merged_outside_lane alone)
- truncation: at LIMIT, cursor is held; coverage refuses truncated gh pages
- cursor: floor bound only (no discard of same-day merges older than cursor timestamp)
- overlap: re-read journal for an existing `merged` row immediately before emit
- coverage window: exact rolling `since` ISO bound on GitHub mergedAt
- launches: end/claim matched by thread/item only (not bare ticket)

## Gate fix round (c2af430 findings)
- `path`: `merged_outside_lane` alone is never `lane` (needs gate_queued/gate_verdict/merge_held + actor lane)
- coverage rolling ISO lower+upper bound on GitHub `mergedAt`
- launch end/claim by thread/item only (retried ticket does not end a later thread)
- gh error keeps journal launch counts in per-repo and TOTAL
