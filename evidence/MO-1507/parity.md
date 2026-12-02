# MO-1507 board view parity

## Origin/main failure (acceptance red)

```
python3 -m unittest tests.test_board_view_proof
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_board_view_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Head command

```
python3 coordinator/bin/views.py --diff
```

Full stdout: `evidence/MO-1507/views-diff.txt`.

## Counts (selected board = decisions.json)

| Side | Count |
| --- | ---: |
| Open items in journal view (all boards) | 312 |
| Open items on selected decisions.json board | 229 |
| In scoped view, not in `decisions.json` | 225 |
| In `decisions.json`, not in scoped view | 0 |
| Unreadable board-event rows | 0 |

## Title reconstruction (Provides, journal only)

Title is rebuilt only from journal rows, keyed by `(board, id)` like
withdrawals: a `decision_shown` / `board_cli` title applies to that board
only. An `alarm_raised` without a journaled title uses that row's `group`
or `id`. The view never reads the board file for titles, so editing a
card cannot change replay of the same rows.

## Mismatch class (scoped view not in decisions.json)

Live decisions.json raises with no journaled clear (225): writers
cleared the file without `alarm_withdrawn` for that board path
(`lane_driver.py`, `coordq`, `ticket`, `alarms.py`, `board.py`,
`decision_queue.py`).

## Acceptance (unit)

`tests/test_board_view_proof.py`: raise/withdraw, raise×2, answered not
open, per-board withdraw, --diff board filter, journaled titles, title
stable if board file changes, decision_shown title does not cross boards,
unreadable counted, CLI does not write the board.
