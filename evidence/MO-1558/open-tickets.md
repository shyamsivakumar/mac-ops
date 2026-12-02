# Standing instruction backfill

Snapshot at 2026-12-02T16:23:57+00:00 for `shyamsivakumar/mac-ops`.

The lane selects `stage:todo` tickets in `start_next`. The script read all open issue pages for that label, excluded open PR references from T3, and re-read any candidate before editing its body.

| Result | Count | Issues |
| --- | ---: | --- |
| Open queued tickets | 2 | [#1493](https://github.com/shyamsivakumar/mac-ops/issues/1493), [#1558](https://github.com/shyamsivakumar/mac-ops/issues/1558) |
| Updated and confirmed | 0 | None |
| Skipped after checking PRs or live state | 2 | [#1493](https://github.com/shyamsivakumar/mac-ops/issues/1493), [#1558](https://github.com/shyamsivakumar/mac-ops/issues/1558) |
| Instruction already present | 0 | None |
| Failed | 0 | None |

The live re-read showed #1493 was closed and #1558 had already started. Both issue bodies were skipped.
