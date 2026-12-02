# MO-1507 board view parity

Command (head of this evidence tree):

```
python3 coordinator/bin/views.py --diff
```

Full stdout: `evidence/MO-1507/views-diff.txt`.

## Counts (selected board = decisions.json)

`--diff` scopes the journal view to the selected `--decisions` path before
comparing ids, so owner-board and scratch-board opens are not mismatches.

| Side | Count |
| --- | ---: |
| Open items in journal view (all boards) | 305 |
| Open items on selected decisions.json board | 229 |
| Items in `decisions.json` | 4 |
| In scoped view, not in `decisions.json` | 225 |
| In `decisions.json`, not in scoped view | 0 |
| Unreadable board-event rows | 0 |

File-only ids: (none).
View-only on decisions.json (sample up to 20): close-3-superseded-1505, close-check-alpha-agent-414-541, close-check-alpha-agent-428-543, close-check-alpha-agent-474-492, close-check-alpha-agent-529-545, close-check-alpha-agent-530-602, close-check-alpha-agent-553-577, close-check-alpha-agent-554-580, close-check-alpha-agent-562-590, close-check-alpha-agent-566-601, close-check-alpha-agent-567-599, close-check-mac-ops-1408-1442, close-check-mac-ops-524-12, closed-not-planned-AT-481, closed-not-planned-AT-486, closed-not-planned-AT-534, closed-not-planned-AT-537, closed-not-planned-AT-570, closed-not-planned-AT-576, closed-not-planned-FFBT-579….

## Mismatch class (scoped view not in decisions.json)

**Live decisions.json raises with no journaled clear (225)** — last board
event for the id on this path is `alarm_raised` / `board_cli` raise, but the
file no longer holds it. A remove through `alarms.board_update` /
`route_update` would append `alarm_withdrawn` for that board. Coupled-cell
writers today: `lane_driver.py`, `coordq`, `ticket`, `alarms.py`, `board.py`,
`decision_queue.py`. This slice only reads.

## Board isolation

Withdrawals are keyed by `(board, id)`. A scratch `alarm_withdrawn` no longer
clears the same id on the owner board. Owner-board opens remaining in the
view: 22. Owner-board ids still absent from the view:
lane-print-flush-crash — raise missing
from the recent journal window, or never journaled on the live owner path.

## Title gap (Provides)

`alarm_raised` journals group and board, not title. Title is filled only from
`decision_shown` or `board_cli` raise/patch. Across the full view:
titled=6, title=None=299. On the live owner board path, view
items with a titled file card but `title=None` in the view:
21 (close-check-mac-ops-1465-1467, factory-overnight-stall, herdr-build-MO-1477, herdr-build-MO-1480, herdr-build-MO-1486, proof-MO-1486, prompt-merge-MO-1477, close-check-mac-ops-1478-1480, lane-close-failed-MO-1480, herdr-build-MO-1470, prompt-merge-MO-1495, herdr-build-MO-1496…).
Provides claim narrowed: title is present when the journal recorded one.

## Acceptance (unit)

`tests/test_board_view_proof.py`: raise/withdraw, raise×2, answered not open,
per-board withdraw, --diff board filter, journaled titles, unreadable counted,
CLI does not write the board.
