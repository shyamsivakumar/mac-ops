# MO-1507 board view parity

Command (head of this evidence tree):

```
python3 coordinator/bin/views.py --diff
```

Full stdout: `evidence/MO-1507/views-diff.txt`.

## Counts

| Side | Count |
| --- | ---: |
| Open items in journal view | 249 |
| Items in `decisions.json` | 4 |
| In view, not in `decisions.json` | 245 |
| In `decisions.json`, not in view | 0 |
| Unreadable board-event rows | 0 |

Every live `decisions.json` id is in the view: (none missing).

Live decisions ids present in both: `close-race-losers-3`, `factory-watchdog`, `merge-pass-stuck-AT-667`, `preview-auth0-vars`.

## Mismatch classes (view not in decisions.json)

`--diff` compares the journal view to **decisions.json only**. Owner-board and scratch-board opens therefore show up here even when the view is correct for those paths.

1. **Owner board opens (15)** — journal `alarm_raised` with `board=.../mac-ops-owner.json` (for example `herdr-build-MO-*`, `prompt-merge-MO-*`, `close-check-mac-ops-*`). These are not expected in `decisions.json`. Not a missing withdraw; the compare target is the Shyam board only.

2. **Scratch / selftest boards (6)** — `alarm_raised` / `board_cli` rows whose `board` path is under `/tmp`, `/var/folders`, or `.t3/userdata/antigravity-tmp` (for example `daily3-2026-11-27-a`, `overnight-selftest`). Overnight selftest writes the live journal. Ghost opens until a later withdraw for that id.

3. **Live decisions.json raises with no journaled clear (224)** — last board event is `alarm_raised` (or `board_cli` raise) on `~/Code/coordinator/decisions.json`, but the file no longer holds the id (`lane-*`, `recut-*`, `partial-*`, `closed-not-planned-*`, …). A remove that went through `alarms.board_update` / `route_update` would append `alarm_withdrawn`. These clears did not: either the file was replaced outside that path, or `alarm_event` returned no withdraw (item already absent / suppressed). Coupled-cell writers that touch the board today: `lane_driver.py`, `coordq`, `ticket`, `alarms.py`, `board.py`, `decision_queue.py` (and other FR6 sites named in the harness design). This slice only reads; later slices make the journal the single writer.

## Reverse gaps (on a board, not in the view)

Not printed by `--diff` (owner board), but checked while writing this file:

- `factory-overnight-stall`, `lane-print-flush-crash` are on `mac-ops-owner.json` and absent from the view.
- Cause: the live journal's latest row for `factory-overnight-stall` is an overnight-selftest `alarm_withdrawn` on a scratch owner board, which closes the id globally. `lane-print-flush-crash` has no raise in the recent two-month journal window (or was raised without a journal row). Same class: a writer / test harness that does not journal against the live board path.

## Acceptance (unit)

Proven in `tests/test_board_view_proof.py`: raise then withdraw → empty; raise twice → one item; answered decision → not open; unreadable rows counted, not fatal; `--diff` prints both sides; CLI does not write the board file.
