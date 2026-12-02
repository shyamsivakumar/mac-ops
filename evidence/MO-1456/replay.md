# MO-1456 decision replay

The replay reads the 14 days ending at 14:07 UTC on December 2, 2026, from the local coordinator journal. It counts historical card displays and replays the lane's decision IDs through the new publisher. The replay applies acknowledgments in timestamp order, runs expiry at five-minute intervals, and calls the production morning report on every eligible cycle. The simulated report clock uses UTC. All replay writes go to temporary queue, journal and board files.

The counts cover PR decisions moved by this ticket and merge-wait cards the lane now handles itself. Owner handoffs, alarms and cards from other publishers are outside the lane totals. The batch column counts new morning report files containing a decision batch. Each eligible cycle calls the same writer that runs in the shift.

## Daily counts

| UTC day | Before cards | After batches | Enqueued | Before repeats | After repeats |
| --- | ---: | ---: | ---: | ---: | ---: |
| November 18 to 26 | 0 | 0 | 0 | 0 | 0 |
| 2026-11-27 | 3 | 0 | 3 | 0 | 0 |
| 2026-11-28 | 36 | 1 | 35 | 0 | 0 |
| 2026-11-29 | 11 | 1 | 11 | 0 | 0 |
| 2026-11-30 | 21 | 1 | 20 | 0 | 0 |
| 2026-12-01 | 9 | 1 | 8 | 1 | 0 |
| 2026-12-02 | 2 | 1 | 0 | 0 | 0 |
| Total | 82 | 5 | 77 | 1 | 0 |

The peak fell from 36 cards to one batch in a day, below the limit of five. The replay invoked the production report writer on 252 eligible cycles and wrote five reports with a decision batch. The replay reduced displays after an answer from one to zero. The first eligible report of the day shows unexpired decisions from earlier passes.

## Focused proof

`python3 -m unittest tests.test_lane_decision_queue_proof`

- Baseline at `origin/main` (`ae880102dfb3a918c66a9f94e78c866668898800`) reported `ModuleNotFoundError: No module named 'tests.test_lane_decision_queue_proof'` and `FAILED (errors=1)`.
- A scratch board probe on the same baseline recorded `Done` and then called the old publisher. The board contained `['closed-not-planned-AT-637']` after the call.
- The branch reported `Ran 12 tests` and `OK`. The tests use the overnight wiring, a scratch queue and journal, and fake PR reads.

## Replay command

```bash
sed -n '/^\`\`\`python$/,/^\`\`\`$/p' evidence/MO-1456/replay.md | sed '1d;$d' | python3 - 2026-12-02T14:07:00+00:00
```

```python
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

sys.path[:0] = ["coordinator/overnight", "coordinator/bin"]
import decision_queue
from lane_cards import decision_route
import lane_driver as lane
from selftest import load_runner

end = datetime.fromisoformat(sys.argv[1]).astimezone(timezone.utc)
start = end - timedelta(days=14)
rows = []
for path in sorted((Path.home() / ".local/state/coordinator/journal").glob("events-*.jsonl")):
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if not any(f'"{event}"' in line for event in ("decision", "decision_shown", "decision_answered")):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            event, timestamp = row.get("event"), row.get("ts")
            if event not in ("decision", "decision_shown", "decision_answered"):
                continue
            if not isinstance(timestamp, (int, float)) or not 0 <= timestamp <= end.timestamp():
                continue
            data = row.get("data") or {}
            subject = data.get("subject") if event == "decision" and isinstance(data, dict) else row.get("item")
            if not isinstance(subject, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", subject):
                continue
            if (decision_route({"id": subject}) or subject.startswith("merge-pass-stuck-")):
                rows.append((timestamp, event, subject))

counts = Counter()
answered = set()
runner = load_runner()
first_tick = (int(start.timestamp()) + 299) // 300 * 300
rows += [(float(ts), "shift", "") for ts in range(first_tick, int(end.timestamp()) + 1, 300)]
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    board, queue = root / "decisions.json", root / "decision-queue.json"
    board.write_text('{"items": []}')
    env = {"COORD_JOURNAL_DIR": str(root / "journal"), "COORD_DECISION_QUEUE": str(queue),
           "COORDINATOR_OWNER_BOARD": str(root / "owner.json"), "COORD_INBOX_HOOK": "off"}
    runner.wire_lane_decisions(lane)
    clock = start.timestamp()

    class ReplayDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock, tz)

    with patch.dict(os.environ, env), patch.object(lane, "DECISIONS_PATH", str(board)), \
         patch.object(lane.time, "time", lambda: clock), patch.object(runner, "datetime", ReplayDateTime), \
         patch.object(runner, "PT", timezone.utc), patch.object(runner, "emit"), \
         patch.object(runner, "tick_alarm", return_value=""):
        for timestamp, event, subject in sorted(rows, key=lambda row: row[0]):
            when = datetime.fromtimestamp(timestamp, timezone.utc)
            clock = timestamp
            if event == "shift":
                decision_queue.expire()
                if runner.report_window(when):
                    counts[(when.date(), "report_passes")] += 1
                    report = root / "receipts" / f"morning-{when:%Y-%m-%d}.md"
                    existed = report.exists()
                    assert runner.write_morning_report(root) == 0
                    assert report.exists()
                    if not existed and "Pending irreversible decisions" in report.read_text():
                        counts[(when.date(), "batches")] += 1
                continue
            if event == "decision":
                lane.journal.record_decision(subject, "recorded", "historical", "replay")
                answered.add(subject)
            elif event == "decision_answered":
                lane.journal.emit(event, "coordq", item=subject)
                decision_queue.withdraw(subject)
                answered.add(subject)
            elif when >= start:
                counts[(when.date(), "before")] += 1
                counts[(when.date(), "repeat_before")] += subject in answered
                prior = queue.read_bytes() if queue.exists() else b""
                lane.publish_decision({"id": subject, "title": "Historical lane ask"})
                after = queue.read_bytes() if queue.exists() else b""
                pending = json.loads(after)["items"] if after else {}
                counts[(when.date(), "queued")] += subject in pending and after != prior
                counts[(when.date(), "repeat_after")] += subject in answered and (
                    subject in pending or lane.card_on_board(subject))

keys = "before", "batches", "queued", "repeat_before", "repeat_after"
days = [start.date() + timedelta(days=i) for i in range((end.date() - start.date()).days + 1)]
print("| UTC day | Before cards | After batches | Enqueued | Before repeats | After repeats |")
print("| --- | ---: | ---: | ---: | ---: | ---: |")
for day in days:
    print(f"| {day} | " + " | ".join(str(counts[(day, key)]) for key in keys) + " |")
print("| Total | " + " | ".join(str(sum(counts[(day, key)] for day in days)) for key in keys) + " |")
eligible = sum(counts[(day, "report_passes")] for day in days)
print(f"Production report calls during eligible cycles: {eligible}")
assert eligible > 2 * len(days)
assert max(counts[(day, "batches")] for day in days) <= 5
assert sum(counts[(day, "repeat_after")] for day in days) == 0
```
