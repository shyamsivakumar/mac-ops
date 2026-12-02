# MO-1488 journal coverage (last 3 days)

Command:
`PYTHONPATH=coordinator/bin python3 \
coordinator/bin/journal_coverage.py --days 3`

merge_watch:
`COORD_MERGE_WATCH_STATE=/tmp/mo-1488-cursors-revised.json \
PYTHONPATH=coordinator/bin python3 \
coordinator/bin/merge_watch.py --lookback-days 3`

## Before merge_watch (earlier implementation baseline)

<!-- markdownlint-disable MD013 -->

```text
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

<!-- markdownlint-enable MD013 -->

On the watched `tickets.json` set before: **40/188 = 21%**.

## Revised implementation live run (this head)

Fresh state (`/tmp/mo-1488-cursors-revised.json`). Lookback initializes
repos without a cursor. Existing journal `merged` rows are skipped via
locked `emit_merged_once`.

```text
merge_watch: shyamsivakumar/mac-ops: wrote 3, cursor 2026-12-02T06:41:29Z
merge_watch: wrote 3 merged row(s)
```

Rerun (same state): `merge_watch: wrote 0 merged row(s)` (idempotent).

### After (revised receipt — full UTC cutoff)

<!-- markdownlint-disable MD013 -->

```text
journal coverage last 3d (since 2026-11-29T06:44:02Z UTC)
digitized/Concerning: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/CineJar: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/catalouge: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/fantasy-football-toolkit: github=1 merged_row=1 (100%) any_merge_row=1 launches=8 with_end=1 with_claim=0
shyamsivakumar/mac-ops: github=137 merged_row=137 (100%) any_merge_row=137 launches=343 with_end=35 with_claim=0
shyamsivakumar/openscan: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/recoup: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/sams-llm-wiki: github=27 merged_row=27 (100%) any_merge_row=27 launches=41 with_end=10 with_claim=0
shyamsivakumar/scrapers: github=0 merged_row=0 (n/a) any_merge_row=0 launches=0 with_end=0 with_claim=0
shyamsivakumar/scripture-scroll: github=3 merged_row=3 (100%) any_merge_row=3 launches=102 with_end=2 with_claim=0
shyamsivakumar/strategy-replay-workbench: github=22 merged_row=22 (100%) any_merge_row=22 launches=147 with_end=10 with_claim=0
shyamsivakumar/tunerise: github=1 merged_row=1 (100%) any_merge_row=1 launches=2 with_end=1 with_claim=0
TOTAL: github=191 merged_row=191 (100%) any_merge_row=191 launches=643 with_end=59 with_claim=0
```

<!-- markdownlint-enable MD013 -->

Target >= 95%: **PASS (100%)**. Cutoff is a full UTC timestamp (`2026-11-29T06:44:02Z`).

Rollback: delete journal rows with `actor: merge_watch`.

## Fixes proven

- lookback floor only initializes repos without a cursor
  (stale cursor keeps older-than-floor merges)
- `emit_merged_once` flocks the journal write path: check existing
  `merged` + append under one lock (cross-writer exactly-once)
- coverage rolling ISO lower+upper bound; launch end/claim by
  thread/item; gh error keeps launch counts
- path: `merged_outside_lane` alone is never `lane`
