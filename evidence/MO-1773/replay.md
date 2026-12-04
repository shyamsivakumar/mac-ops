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

`python3 -m unittest tests.test_refusal_spike_detector` on base `d7580443879e23763bc782117c5cc5595e7fab2b` exited 1 with `ModuleNotFoundError: No module named 'tests.test_refusal_spike_detector'`. The same command on the change ran 2 tests, including six threshold cases, and printed `OK`.

Owner-board delivery, GitHub auto-fixes, learner ingestion and the STATUS display are unverified in this part. The replay uses the same detector as the tick diagnostic. It performs no writes to active issues, claims or boards.

## Input failure and rollback

The isolated probe uses a directory in place of the drive log and a journal with one invalid byte row followed by four valid refusals. The result preserves the valid alert and reports both input failures. With the off switch set, the probe rejects any journal read.

```sh
PYTHONPATH=coordinator/bin python3 - <<'PY'
import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import tick_health as health

with tempfile.TemporaryDirectory() as work:
    home = Path(work)
    (home / health.DRIVE_LOG).mkdir(parents=True)
    now = time.time()
    journal = home / time.strftime("events-%Y-%m.jsonl", time.gmtime(now))
    rows = [{"ts": now, "event": "refused", "pr": n, "repo": "shyamsivakumar/mac-ops",
             "data": {"reason": "checked base changed"}} for n in range(1737, 1741)]
    journal.write_bytes(b"\xff\n" + b"".join(json.dumps(r).encode() + b"\n" for r in rows))
    with patch.object(Path, "home", return_value=home), \
            patch.dict(health.os.environ, {"COORD_JOURNAL_DIR": work, "COORD_REFUSAL_SPIKES": ""}):
        output = health.refusal_alarm(now)
        assert "ALARM: refusal drive log unreadable" in output, output
        assert "ALARM: refusal journal unreadable" in output, output
        assert "checked base changed (4 in 30 min, 4 in episode)" in output, output
        print(output)
        with patch.dict(health.os.environ, {"COORD_REFUSAL_SPIKES": "off"}), \
                patch.object(health, "read_journal", side_effect=AssertionError("read while disabled")):
            assert health.refusal_alarm(now) == ""
            print("PASS refusal spike off")
PY
```

The probe printed `ALARM: refusal drive log unreadable`, `ALARM: refusal journal unreadable`, a `checked base changed (4 in 30 min, 4 in episode)` alert and `PASS refusal spike off`.

## Full check control

The full fast-check on detached `origin/main` at `d7580443879e23763bc782117c5cc5595e7fab2b` exited 1. Its test isolation check recorded `the run needed a call the fake gh does not answer: api repos/shyamsivakumar/alpha-agent/issues/501`. The isolated existing `HarnessSpeedRulesSlice2ProofTests.test_ticket_check_body_and_cmd_size_product_guidance_vs_mac_ops_strict` case on that checkout recorded unhandled reads for issues 501, 502 and 503. PR #1827 added the unconditional issue scope read to `ticket size`.

## Read-only journal path regression

I ran this probe against the first PR head `e20f169bd8a1f2ab2b0505fe6ad8c14f406f514b` and got `PermissionError: legacy journal is read-only`. The fixed code prints `PASS diagnostic leaves the journal untouched` under the same conditions.

```sh
PYTHONPATH=coordinator/bin python3 - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import tick_health as health

with TemporaryDirectory() as home, patch.dict(health.os.environ, {"HOME": home, "COORD_JOURNAL_DIR": "", "COORD_REFUSAL_SPIKES": ""}):
    with patch.object(health.journal, "_migrate_legacy", side_effect=PermissionError("legacy journal is read-only")) as migrate:
        assert health.refusal_alarm(1796313600) == ""
        migrate.assert_not_called()
    assert list(Path(home).iterdir()) == []
    print("PASS diagnostic leaves the journal untouched")
PY
```


## Refill input and current-window output

On the previous detector, the new dispatch-only case returned an empty alert and the current-window case raised KeyError for window_count. The command above ran the four tests and reproduced both errors before the fixes. After the fixes all four tests passed. The dispatch-only alert names four refs from example/other. The sustained merge case reports 12 in the current window and 21 in the episode. It retains #1729 in the episode references while the current window names #1737.
