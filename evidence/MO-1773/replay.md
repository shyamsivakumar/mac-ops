# Overnight refusal replay

## Input and command

The replay uses the local harness `drive.log` and the Dec 3 to 4, 2026 tick window in the drive's timezone (UTC+03). The log has clock-only pass headers. Date each pass from the captured log file's modification time, walking backward across midnight. The replay reads the redacted subset from `coordq logs` using a scratch alias for its dispatch source.

```sh
scratch=$(mktemp -d)
drive="$HOME/.local/state/harness-loop/drive.log"
ln -s "$drive" "$scratch/dispatch.log"
COORDQ_DIR="$scratch" coordq logs dispatch --since 2d --tail 12000 \
  --grep '^=== [0-9]|^ticket #[0-9]+.*refused:|^#[0-9]+ [0-9a-f]+: (PASS -> merge 1 |no gate -> nothing queued$)' \
  > "$scratch/drive-redacted.log"
stat -f %m "$drive" > "$scratch/captured-at"
TZ=Europe/Istanbul PYTHONPATH=coordinator/bin python3 - "$scratch" <<'PY'
from datetime import datetime
from pathlib import Path
import sys
from tick_health import drive_refusals, refusal_spikes

root = Path(sys.argv[1])
start = int(datetime(2026, 12, 3, 19).timestamp())
stop = int(datetime(2026, 12, 4, 1).timestamp())
rows = drive_refusals((root / "drive-redacted.log").read_text().splitlines(),
                      captured_at=int((root / "captured-at").read_text()),
                      cutoff=start - 1800)
stage = [r for r in rows if r.get("ticket") and
         r["data"]["reason"] == "needs exactly one stage label, found 0"]
pair = [r for r in rows if r.get("pr") in (1729, 1737) and
        r["data"]["reason"].rstrip(".") == "the merge commit cannot be cleanly created"]
for end in range(start + 1800, stop + 1, 1800):
    count = sum(end - 1800 < r["ts"] <= end for r in rows)
    print(datetime.fromtimestamp(end).isoformat(), count,
          refusal_spikes(stage, now=end), refusal_spikes(pair, now=end))
PY
```

## Result

The first missing-stage refusal was recorded at 19:22:39. The first tick after it raised an alert on 11 tickets after 22 refusals. The capture contains 384 missing-stage refusals on 19 distinct issue numbers. The merge conflicts on #1729 and #1737 crossed 20 occurrences by 22:30. A separate row-selection run with the complete redacted input found that the merge alert first included exactly those two PRs.

| Tick end (local) | Drive refusals per 30 min | Missing-stage alert, count / issue count | #1729 and #1737 merge alert, count / PR count |
| --- | ---: | ---: | ---: |
| Dec 3 19:30 | 79 | 22 / 11 | |
| Dec 3 20:00 | 33 | 33 / 11 | |
| Dec 3 20:30 | 94 | 71 / 13 | |
| Dec 3 21:00 | 132 | 133 / 16 | |
| Dec 3 21:30 | 197 | 232 / 19 | |
| Dec 3 22:00 | 157 | 327 / 19 | |
| Dec 3 22:30 | 124 | 384 / 19 | 21 / 2 |
| Dec 3 23:00 | 75 | | 33 / 2 |
| Dec 3 23:30 | 22 | | 35 / 2 |
| Dec 4 00:00 | 14 | | |
| Dec 4 00:30 | 15 | | |
| Dec 4 01:00 | 0 | | |

## Red and green

`python3 -m unittest tests.test_refusal_spike_detector` on base `d7580443879e23763bc782117c5cc5595e7fab2b` exited 1 with `ModuleNotFoundError: No module named 'tests.test_refusal_spike_detector'`. The same command on the change ran 6 tests and printed `OK`.

Owner-board delivery, GitHub auto-fixes, learner ingestion and the STATUS display are unverified in this part. The replay uses the same detector as the tick diagnostic. It performs no writes to active issues, claims or boards.
