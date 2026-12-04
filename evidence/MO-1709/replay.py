from collections import defaultdict
from datetime import datetime
from pathlib import Path
import os
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "coordinator/bin"))
import journal
import learner
from status_line import read_journal
from tick_health import DRIVE_LOG, dispatch_refusals, drive_refusals


def tail(path):
    with path.open("rb") as stream:
        snapshot = os.fstat(stream.fileno())
        offset = max(0, snapshot.st_size - (2 << 20))
        stream.seek(offset)
        lines = stream.read(snapshot.st_size - offset).decode("utf-8", "replace").split("\n")
    return lines[bool(offset):-1], snapshot.st_mtime


def main():
    zone = ZoneInfo(os.environ.get("TZ", "Europe/Istanbul"))
    times = sys.argv[1:] or ["2026-12-03T12:00", "2026-12-03T19:30"]
    start, end = (datetime.fromisoformat(value).replace(tzinfo=zone).timestamp() for value in times)
    directory = os.environ.get("COORD_JOURNAL_DIR") or os.path.expanduser(journal.DEFAULT_DIR)
    queue = Path(os.environ.get("COORDQ_DIR") or Path.home() / "Code/coordinator/queue")
    rows, unreadable = read_journal(directory, start - learner.WAIT_AGE, end)
    drive, captured_at = tail(Path.home() / DRIVE_LOG)
    dispatch, _ = tail(queue / "dispatch.log")
    rows.extend(drive_refusals(drive, captured_at=captured_at, cutoff=start - learner.WAIT_AGE))
    rows.extend(dispatch_refusals(dispatch))
    print(f"Window {times[0]} to {times[1]} {zone.key}. Unreadable journal rows: {unreadable}.")
    print("| Tick | Idle (max minus live) | Waiting by reason |")
    print("| --- | --- | --- |")
    for boundary, findings in learner.replay(rows, start, end):
        groups = defaultdict(set)
        capacity = "unknown"
        for finding in findings:
            predicted = finding["predicted"]
            if finding["query"] == "idle_capacity":
                capacity = f"{predicted['idle']} ({predicted['max']} - {predicted['live']})"
            if finding["query"] == "wait":
                for reason in predicted["reasons"]:
                    groups[reason["reason"]].update(finding["frees"])
        reasons = "; ".join(f"{reason} ({len(refs)}): {', '.join(sorted(refs))}"
                            for reason, refs in sorted(groups.items())) or "none observed"
        print(f"| {datetime.fromtimestamp(boundary, zone):%H:%M} | {capacity} | {reasons} |")


if __name__ == "__main__":
    main()
