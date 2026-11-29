# Proof runs for MO-1207 (#1207 / MO-1381)

## Red run (base `ade801f0`)
- Live `lanes.log` crashed on every pass with `KeyError: 'shyamsivakumar/strategy-replay-workbench'` while `loop/lanes-ledger.json` held `_board_snapshot.repos = ['shyamsivakumar/mac-ops']` (`_pass: 8601`, `refreshed_pass: 8600`).
- Local repro calling `lane_driver.board_snapshot(ledger)` with a 1-repo cached snapshot and 2-repo `LANE_REPOS` returned `['shyamsivakumar/mac-ops']` without refreshing.

## Green run
- `board_snapshot` now treats any cache missing a repo from `LANE_REPOS` (or missing `prs`/`issues` lists or valid `refreshed_pass`) as stale and refreshes all repos in `LANE_REPOS`.
- `cmd_act` merges the acted-on repo's fresh snapshot entry into a complete prior multi-repo snapshot (preserving `_pass` and all other repos) or removes `_board_snapshot` when no complete prior snapshot exists, and restores `lane_driver.LANE_REPOS` in `finally`.
- Verified via `selftest.py` (`api_budget` and `overnight_act`) and `scripts/mac_ops_fast_check.py` under `heavy`.
