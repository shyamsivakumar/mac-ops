# RUNNER_PORT default rollout

The installed configuration already has boolean `RUNNER_PORT=true`. The
checked-in default now supplies that value on a fresh install or when an
existing config lacks the key. An explicit boolean false selects the legacy
path. Revert the PR to remove the repository default. Set the installed flag
to false if an installation has already copied the default.

## Live completion audit

The live sample covers every `coordq` builder and gate launch accepted for
`shyamsivakumar/mac-ops` from 2026-12-03 23:04 UTC through 2026-12-04 03:22 UTC
with an exclusive end. The installed config with the flag on had modification
time 23:03:55 UTC. The completion comparison uses the first run's terminal
state and time from the runner database as the expected outcome. It joins the
launch's request ID and head with the completion journal.

```text
Queue item 20629 has an outcome row without a top-level job field
Queue item 20638 has an outcome row without a top-level job field
build accepted=19 unfinished=1 terminal=18 rows=18 missing=0 extra=0 mismatch=0 canonical=18
gate accepted=21 unfinished=0 terminal=21 rows=21 missing=0 extra=0 mismatch=0 canonical=19
```

All 39 terminal launches had one matching `job_ended` row with the same
terminal outcome. The two gate retries fall outside `journal.JOB_KEY` and
retain the full identity in `data.job_id`. The 37 rows with the top-level
`job` field alone meet the threshold of 20 switched completions. One builder
was still running at the cutoff. The sample covers the local T3 backend and
spans the rollout of prerequisite changes. The narrower interval from the
last runtime prerequisite merge (02:34:16 UTC) through 03:42 UTC contains two
completed builders, one completed gate, and one unfinished builder. All three
completed jobs matched. A 20-run sample after that merge is UNVERIFIED.

Run this block from the host that owns the journal and runner database. It
prints counts and queue item numbers. Setting `COORD_JOURNAL_DIR` to a missing
directory made it exit 1 with `Live audit UNVERIFIED: FileNotFoundError`.

```sh
python3 - <<'PYTHON'
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys

window_start = datetime.fromisoformat("2026-12-03T23:04:00+00:00").timestamp()
window_end = datetime.fromisoformat("2026-12-04T03:22:00+00:00").timestamp()
repo = "shyamsivakumar/mac-ops"
journal = Path(os.environ.get("COORD_JOURNAL_DIR", "~/.local/state/coordinator/journal")).expanduser()
database = Path(os.environ.get("T3_STATE_DB", "~/.t3/userdata/statev2.sqlite")).expanduser().absolute()
status_map = {"completed": "finished", "failed": "failed", "interrupted": "stopped"}

try:
    with (journal / "events-2026-12.jsonl").open() as stream:
        rows = [row for line in stream if (row := json.loads(line))["ts"] < window_end
                and row["actor"] == "coordq"]
    launches = [row for row in rows if row["event"] == "launched" and row["ts"] >= window_start
                and row["repo"] == repo and row["kind"] in {"build", "gate"}
                and row["data"].get("tool") == "t3_thread_launch"]
    starts, completions = defaultdict(list), defaultdict(list)
    for row in rows:
        if row["event"] == "attempt_started":
            starts[row["item"]].append(row)
        if row["event"] == "job_ended":
            completions[(row["data"]["job_id"], row["head"])].append(row)

    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        results = db.execute(
            """SELECT thread_id, status, completed_at
               FROM orchestration_v2_projection_runs JOIN json_each(?) ON thread_id = value
               WHERE ordinal = 1""", (json.dumps([row["thread"] for row in launches]),))
        runs = {thread: (status, ended_at) for thread, status, ended_at in results}

    counts = {"build": Counter(), "gate": Counter()}
    keys = set()
    for row in sorted(launches, key=lambda row: row["ts"]):
        count = counts[row["kind"]]
        count["accepted"] += 1
        start, = starts[row["item"]]
        key = start["attempt"], start["head"]
        if key in keys:
            raise ValueError("duplicate launch identity")
        keys.add(key)
        status, ended_at = runs[row["thread"]]
        if ended_at is None and status in status_map:
            raise ValueError("terminal run lacks completion time")
        if ended_at is None or datetime.fromisoformat(ended_at.replace("Z", "+00:00")).timestamp() >= window_end:
            count["unfinished"] += 1
            continue
        count["terminal"] += 1
        receipts = completions[key]
        count["missing"] += not receipts
        count["extra"] += max(len(receipts) - 1, 0)
        for receipt in receipts:
            count["rows"] += 1
            count["mismatch"] += receipt["data"]["outcome"] != status_map[status]
            count["canonical"] += receipt.get("job") == key[0]
            if receipt.get("job") != key[0]:
                print(f"Queue item {row['item']} has an outcome row without a top-level job field")
except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as error:
    sys.exit(f"Live audit UNVERIFIED: {type(error).__name__}")

fields = ("accepted", "unfinished", "terminal", "rows", "missing", "extra", "mismatch", "canonical")
for kind, count in counts.items():
    print(kind, " ".join(f"{field}={count[field]}" for field in fields))
if (sum(count["canonical"] for count in counts.values()) < 20
        or any(not count["canonical"] for count in counts.values())
        or any(count["missing"] or count["extra"] or count["mismatch"] for count in counts.values())):
    sys.exit("Live audit FAIL")
PYTHON
```

## Repository proof

- On `origin/main` at `a543a39cd5c4c74dd9e1ee4501281cde2d8e92b1`,
  `python3 -m unittest tests.test_runner_flag_on` returned
  `ModuleNotFoundError: No module named 'tests.test_runner_flag_on'`.
  Copying the proposed test into the detached baseline exposed the behavior:
  the builder queued using `start` and the installer supplied no flag. The
  same command on the candidate passed all three cases.
- With only the one-line default change, `python3 coordinator/overnight/overnight
  selftest` reported six failures. The existing checkout selftest and unittest
  setup each copied the live default into fixtures whose transport replies and
  assertions target the legacy path. Their input setup now copies the same
  config without the flag. The registered cases and their assertions are
  unchanged. Runner fixtures still set their own flag and cover the enabled
  path. The full check is recorded in [check-proof.md](check-proof.md).
- `python3 scripts/design_matrix.py --frdp <ref>` reports 24 coupled cells and
  94 directed evidence cells on the base. The production flag change leaves
  the rollback paths in place.
- `git grep -noIE` over `coordinator/bin` and `coordinator/overnight`, excluding
  `t3_runner.py`, `amp_runner.py`, `cli_runner.py` and `orb_dispatch.py`, counted
  matches for the pattern below. This gives 21 files and 474 sites on the base
  and candidate. At `40f59c51` it gives 21 files and 451 sites. The recipe for
  the ticket's historical 453 is UNVERIFIED.

  ```text
  t3_thread_|t3mcp|threadId|ORB_DISPATCH|['"]T-|codex exec|claude -p|pi -p
  ```

- `python3 scripts/locality.py --squash-only --seam runner.py,t3_runner.py,amp_runner.py,cli_runner.py,orb_dispatch.py,live_runner,record_runner_completion,reconcile_launch_attempts 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..origin/main`
  counted 26 merged runner changes, 13 touching two or more functional
  requirements (50%). Eleven touched `coordq`. The next 20 merged changes
  remain UNVERIFIED.
