"""Stall detection for the overnight shift.

An item that shows no new commit and no new receipt for three ticks is not
moving. The shift reports it as stalled and keeps working it: the ticket's
newer instruction keeps the no-parking policy from Refs #376, so a stall is
reported, never parked. When the whole board shows no progress for three
ticks, the shift logs the stall, sweeps the board again and alerts Shyam.
The shift keeps running until every item is done or parked.

The rule lives in this one place: `observe` decides one item and `board`
decides the board. Both are pure: they read a state mapping and return the
new state and the event, so the shift writes the records (the shift log, the
receipt and the alert) with its own writers and every record is redacted the
way the rest of the shift's records are.

The state is the shift's own record, under `run/stall-state.json`, so the
shift keeps one record of its progress and not a second list of its work:
the board is the list.
"""

import os
import sys
from pathlib import Path

if __package__ == "coordinator.overnight":
    from coordinator.bin import core_stall
    from . import alarms
else:
    _here = Path(__file__).resolve().parent
    if str(_here) not in sys.path:
        sys.path.insert(0, str(_here))
    _bin = _here.parent / "bin"
    if not (_here / "core_stall.py").is_file() and (_bin / "core_stall.py").is_file() and str(_bin) not in sys.path:
        sys.path.insert(0, str(_bin))
    import alarms
    import core_stall

# The cap the spec names: three ticks with no new commit and no new receipt.
STALL_CAP = core_stall.STALL_CAP
# The alert the coordinator's board shows Shyam.
ALERT_ID = core_stall.ALERT_ID
# The coordinator's board file. The driver writes its own alerts here, and
# the environment moves it for a fixture run.
BOARD_FILE = os.environ.get(
    "OVERNIGHT_BOARD", str(Path.home() / "Code" / "coordinator" / "decisions.json")
)

new_state = core_stall.new_state
state_path = core_stall.state_path
marker = core_stall.marker
moved = core_stall.moved
pending = core_stall.pending
board_pending = core_stall.board_pending
observe = core_stall.observe
prune = core_stall.prune
arrived = core_stall.arrived
board = core_stall.board
delivered = core_stall.delivered
continues = core_stall.continues
alarm_cause = core_stall.alarm_cause


def alert(reason, cause=None, path=None):
    """Write the alert that tells Shyam the board stopped moving.

    The alert is one item on the coordinator's board, the same board the
    merge alert and the watchdog use. The item is replaced, so one stalled
    board shows one alert and not one per tick.

    An alert that was acknowledged stays quiet for four hours: the board
    holds no item for it and the shift logs one line per tick. A
    different cause is a different alert and is written at once.

    Return the path it wrote and what it did: "wrote", "quiet" or
    "failed"."""
    target = Path(path or BOARD_FILE)

    def publish(action):
        """Read the board, change it, and write it, under the board lock.

        The board lock is taken first; when it cannot be taken the write
        falls back to a compare-and-swap, so the alarm is still published
        and two publishers still cannot erase one another's alarm."""
        item = None
        if action in ("raise", "unchecked"):
            item = {
                "id": ALERT_ID,
                "group": "Coordinator",
                "kind": "action",
                "title": "Overnight shift stalled: no board progress for 3 ticks",
                "cause": alarms.cause_of(cause or reason),
                "why": reason,
            }
        if alarms.route_update(target, ALERT_ID,
                               "raise" if item else "remove", item) != "wrote":
            return "failed"
        if action == "unchecked":
            # The key could not be written, so the answer to this alarm
            # cannot be recorded. The alarm is published anyway: a
            # storage failure must not hide a real failure from Shyam.
            print("stall: the alarm key could not be written; the answer to this alarm cannot be recorded")
        return None

    # The decision and the publication happen under the state lock, so an
    # answer that lands between them cannot be missed, and the board is
    # read, changed and written while another writer cannot read it
    # stale.
    action = alarms.decide_and_publish(ALERT_ID, cause or reason, publish)
    if action == "quiet":
        return "", "quiet"
    if action == "failed":
        return "", "failed"
    return str(target), "wrote"
