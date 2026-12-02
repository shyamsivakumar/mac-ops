# MO-1492 merge coverage

`journal_coverage.summarize(days=3, now=now, run=replay, repos=repos)`
evaluated the same GitHub merge snapshot and UTC window before and after
`merge_watch.run_watch(state_path=scratch_cursor, now=now, run=replay, repos=repos)`.

The window was 2026-11-29 12:04:37 to 2026-12-02 12:04:37 UTC.
The replay used `merge_watch.gh_merged` to capture the configured repos
and copied just merge event fields from the local journal into a temporary
journal. Both coverage reads used the captured responses. The watcher
wrote only to the temporary journal and cursor.

| Repos | GitHub merges | Before | After |
| --- | ---: | ---: | ---: |
| All 12 watched repos | 194 | 177 (91%) | 194 (100%) |
| mac-ops | 149 | 133 (89%) | 149 (100%) |
| sams-llm-wiki | 25 | 24 (96%) | 25 (100%) |

The watcher filled 17 missing rows. The 95% bar passed on the replay.
