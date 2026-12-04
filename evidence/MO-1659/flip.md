# RUNNER_PORT default rollout

The installed configuration already has boolean `RUNNER_PORT=true`. The
checked-in default now supplies that value on a fresh install or when an
existing config lacks the key. An explicit boolean false selects the legacy
path. Revert the PR to remove the repository default. Set the installed flag
to false if an installation has already copied the default.

## Live completion audit

The live sample covers the T3 builder and gate launches for
`shyamsivakumar/mac-ops` from 2026-12-03 23:04 UTC through 2026-12-04 03:22 UTC
with an exclusive end. The installed config with the flag on had modification
time 23:03:55 UTC. The audit starts from T3's original thread creation
events for this project. It selects MCP launches whose original titles have
the builder or gate shapes used by `ticket.build_start` and `coordq`'s gate
launcher. It requires the journal launch set to match that independent set.
It then joins each launch's request ID and head to the completion journal
and compares the terminal outcome with the first run in the runner database.

```text
Launch census: backend=40 journal=40 missing_launch=0 extra_launch=0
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
import re
import sqlite3
import sys

start = "2026-12-03T23:04:00.000Z"
end = "2026-12-04T03:22:00.000Z"
window_start, window_end = (datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
                            for value in (start, end))
repo = "shyamsivakumar/mac-ops"
project = "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33"
builder_title = re.compile(r"^MO-\d+ · ")
gate_title = re.compile(r"MO-(?:\d+|PR) review #\d+ [0-9a-f]{8}")
journal = Path(os.environ.get("COORD_JOURNAL_DIR", "~/.local/state/coordinator/journal")).expanduser()
database = Path(os.environ.get("T3_STATE_DB", "~/.t3/userdata/statev2.sqlite")).expanduser().absolute()
status_map = {"completed": "finished", "failed": "failed", "interrupted": "stopped",
              "cancelled": "stopped", "rolled_back": "stopped", "archived": "stopped"}
active_states = {"queued", "running", "waiting", "pending", "starting"}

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
            """SELECT e.stream_id, json_extract(e.payload_json, '$.title'), r.status, r.completed_at
               FROM orchestration_events e
               LEFT JOIN orchestration_v2_projection_runs r ON r.thread_id = e.stream_id AND r.ordinal = 1
               WHERE e.event_type = 'thread.created' AND e.occurred_at >= ? AND e.occurred_at < ?
                 AND json_extract(e.payload_json, '$.projectId') = ?
                 AND json_extract(e.payload_json, '$.creationSource') = 'mcp'""", (start, end, project))
        runs = {}
        for thread, title, status, ended_at in results:
            if gate_title.fullmatch(title):
                kind = "gate"
            elif builder_title.match(title):
                kind = "build"
            else:
                continue
            if thread in runs:
                raise ValueError("duplicate backend launch")
            runs[thread] = (kind, status, ended_at)

    journal_threads = {row["thread"] for row in launches}
    missing_launch = len(runs.keys() - journal_threads)
    extra_launch = len(journal_threads - runs.keys())
    print(f"Launch census: backend={len(runs)} journal={len(launches)} "
          f"missing_launch={missing_launch} extra_launch={extra_launch}")
    if missing_launch or extra_launch or len(journal_threads) != len(launches):
        sys.exit("Live audit FAIL: launch census differs")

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
        launch_kind, status, ended_at = runs[row["thread"]]
        if launch_kind != row["kind"]:
            raise ValueError("launch kind differs")
        if (status not in status_map and status not in active_states
                or (ended_at is not None) != (status in status_map)):
            raise ValueError("invalid runner status or completion time")
        if ended_at is None or datetime.fromisoformat(ended_at.replace("Z", "+00:00")).timestamp() >= window_end:
            count["unfinished"] += 1
            count["extra"] += len(completions[key])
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

## Audit failure cases

The original audit passed two synthetic runs with 21 backend launches and
20 valid completion rows. In the first, the 21st launch and completion were
both absent from the journal. The revised audit reports
`backend=21 journal=20 missing_launch=1 extra_launch=0` and exits 1 with
`Live audit FAIL: launch census differs`. In the second, the 21st run was
cancelled with no completion time. The revised audit exits 1 with
`Live audit UNVERIFIED: ValueError` after matching all 21 launch records.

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
