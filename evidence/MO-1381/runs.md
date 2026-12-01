# MO-1381 Runs — Cache Amp thread reads and handle export read-throttling

## Live failure reproduction
- `lanes.log` repeatedly logged `overnight: REFUSED: the parking lot was not written: the Amp thread could not be read` (~60% of cycles).
- Direct probe against live Amp thread `T-01a23221-4d59-7500-99ff-cbce3e21bec0`:
  - `amp threads export T-01a23221-4d59-7500-99ff-cbce3e21bec0` exited `1`:
    `Error: Failed to export thread: Too many full reads of this thread. Try again in a minute.`
- Direct probe against non-existent Amp thread `T-00000000-0000-0000-0000-000000000000`:
  - `amp threads export` exited `1`:
    `Thread https://ampcode.com/threads/T-00000000-0000-0000-0000-000000000000 does not exist.`

## Changes
- `coordinator/bin/orb_dispatch.py`: added `ReadThrottled(OrbError)` and `ThreadNotFound(OrbError)` classified from `threads export` output without exposing raw CLI stderr/stdout.
- `coordinator/bin/orb_bridge.py`: cached terminal (`readText`) and short-TTL (`ORB_READ_TTL`, default 25s, `readAt`) reads directly in existing `orb-projects.json` rows when `persist=True` under `WRITE_LOCK`; returned `running` fallback on `ReadThrottled`; returned structured `{"code": "thread_not_found"}` on `ThreadNotFound`; preserved `verdict_checks_head` validation on cached reads.
- `coordinator/overnight/overnight`: included thread ID and diagnostic detail in `read_thread_data()` `RepoError` for Amp threads so `read_thread_record()` can retry/skip `thread_not_found` and logs identify failing Amp threads.
- `tests/test_orb_read_cache_proof.py`: proof tests covering `orb_dispatch`, `orb_bridge` cache + throttle + head check + `read_builder_model`, and `overnight.read_thread_record`.
