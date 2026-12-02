# MO-1479 replay with recorded command starts

The replay now changes the active class at each recorded tool start. Every observed start or update restarts the silence clock. Only the portion of a gap with an active tool counts toward that class. The fit uses the longest gap per healthy development run and class. Classes need at least 100 healthy development runs. The limit is the next integer above the larger of nearest-rank p99 plus 20% and the longest observed development sample.

## Recorded replay

The input is the archived T3 runs and events in `~/Code/artifacts/self-healing-harness/cap-raw.tgz`, SHA-256 `20f2ca4c8c082ab4b62f2341d60e20260c1030584e9fbd634da03d8827dbc02d`. The projection matched the archive to read-only T3 records by run ID, item type, status, and update timestamp. It exported recorded starts and allowlisted command prefixes. All 18,070 scoped runs had matching timing for their tool items. The archive excludes keys outside the existing replay scope. The development and held-out date split is `2026-11-25T21:00:00Z`.

Projected source fingerprints:

| File | SHA-256 |
| --- | --- |
| `runs.csv` | `a504027150e8464dba9ab606e165cb4980704f9668633521a9c7781fcd5a4e44` |
| `items.csv` | `548ff2465bcb629f3cab2d1ffd5f89d6ab431de76bb7063d981a25019afd3a5f` |
| `caps.log` | `adf84a6ead68f9259e949c836647ebc568bcd3b70a52d3a5242b6be66b11e8ec` |

Use the projection and independent checker below as `$work/project.py` and `$work/check_held.py`. Run from the repository root with a fresh scratch directory.

```sh
work=$(mktemp -d)
# Save the scripts below in "$work" before running these commands.
PYTHONPATH=. python3 "$work/project.py" "$HOME/.t3/userdata/statev2.sqlite" \
  "$HOME/Code/artifacts/self-healing-harness/cap-raw.tgz" "$work/replay"
cp policy/turn_cap.json policy/history.jsonl "$work/"
python3 coordinator/bin/policy_gym.py --learn --gate --data "$work/replay" \
  --incumbent "$work/turn_cap.json" --history "$work/history.jsonl" \
  --trigger "MO-1479 timestamped replay"
python3 "$work/check_held.py" "$work/replay" "$work/turn_cap.json"
tail -n 1 "$work/history.jsonl"
```

```text
replay: dev=14596 held=3470 restart=4.1 min
incumbent: 14.547 h lost, healthy runs killed=0, median hang detection=10.00 min (14/59 detected)
learned: 14.494 h lost, healthy runs killed=0, median hang detection=12.47 min (13/59 detected)
learned limits (seconds): {"full_check": 722, "gh": 254, "git": 602, "model_turn": 748} -> ACCEPT
archived gh: preceding completion to update 340.835s; recorded start to update 0.479s
held-out healthy: 3048 total, 3048 with activity; cuts incumbent=0 learned=0 git_1s_control=916
{"id": "turn_cap-2", "trigger": "MO-1479 timestamped replay", "expected_outcome": "zero healthy cuts and fewer held-out hours lost", "before_metric": 14.547, "after_metric": 14.494, "version": 2, "rollback_id": "turn_cap-1", "accepted": true, "learned": {"model_turn": 748, "git": 602, "gh": 254, "full_check": 722}}
```

The independent checker reconstructs the held-out healthy runs by intersecting timestamp intervals. It checks the incumbent and candidate cut counts, then sets the Git limit to one second as a negative control. The gate uses a two-minute terminal silence as the definition of a stall in a noncompleted run. The median covers detections within the recorded stall. Overall replay loss fell and detected stalls took longer to detect.

The accepted row above came from the scratch history. The checked-in policy and history match the incumbent on main. Keep publication of new values separate from the replay fix.

## Regression checks

Run `python3 -m unittest -v tests.test_learned_limits_learn_proof`. The branch ran 10 tests and passed. Using the same tests against rejected head `9106d7a350bcd097ed3d490bb044f50780bf1223` reproduced three failures:

- The synthetic full check lasts 200 seconds and starts after 300 seconds of model silence. The old scorer fit 601 seconds and reported 30.01 minutes for the learned median. The new limit is 241 seconds and the median is 27.01 minutes. A separate test expects the Git command in a 341-second completion gap to occupy only its last second.
- The unchanged second promotion returned exit 0 on the rejected head. It now returns exit 1 and leaves the version unchanged. A stronger incumbent already using a 201-second full-check limit also rejects the slower candidate. If the policy changes after it is scored, the lock-protected publication check aborts.
- The checked-in policy contained the rejected map. The new proof checks that the map and its accepted history row are absent. `git diff --exit-code origin/main -- policy/turn_cap.json policy/history.jsonl` exited 0.

The test with a 90-second healthy Git command verifies the gate vetoes a candidate that would cut a short healthy run. The proof also covers malformed and missing tool timestamps, sparse classes, and failed history writes.

`python3 -m unittest tests.test_policy_gym_proof` ran 13 tests and passed on the existing replay path.

<details>
<summary>Timestamp projection script</summary>

```python
import csv
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

from coordinator.bin import policy_gym as gym


def project(database, archive, out):
    out.mkdir()
    run_lines, item_lines, cap_lines = gym._read_sources(archive)
    runs = {}
    for row in csv.reader(run_lines):
        if len(row) < 9 or (match := gym.KEY_RE.search(row[7])) and match[1].split("-")[0] in gym.ASCEND:
            continue
        runs[row[0]] = [row[0], "", "", "", *row[4:7], match[1] if match else "", ""]
    tool_types = gym.TOOLS | {"file_change", "file_search"}
    allow = {
        "bash scripts/check.sh": ("bash scripts/check.sh", "bash ./scripts/check.sh", "./scripts/check.sh"),
        "python3 scripts/mac_ops_fast_check.py": ("python3 scripts/mac_ops_fast_check.py", "python3 ./scripts/mac_ops_fast_check.py"),
        "python3 -m unittest": ("python3 -m unittest", "python -m unittest", "uv run python -m unittest", "uv run python3 -m unittest"),
        "git": ("git",),
        "gh": ("gh",),
        "xcodebuild": ("xcodebuild", "make", "cargo build", "go build", "swift build", "npm run build",
                       "pnpm build", "pnpm run build", "bun run build", "yarn build"),
    }
    cases = []
    for label, prefixes in allow.items():
        match = " OR ".join(f"cmd = '{p}' OR cmd GLOB '{p} *' OR cmd GLOB '{p}''*'" for p in prefixes)
        check = " AND cmd NOT GLOB '* --quick*'" if label.endswith(".py") else ""
        cases.append(f"WHEN ({match}){check} THEN '{label}'")
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("pragma temp_store=memory")
        db.execute("create temp table scope(id primary key)")
        db.executemany("insert into scope values (?)", ((rid,) for rid in runs))
        kinds = ",".join(f"'{kind}'" for kind in sorted(tool_types))
        query = f"""WITH raw AS MATERIALIZED (
          SELECT i.run_id, i.type, i.status, i.updated_at, json_extract(i.payload_json,'$.startedAt') AS started,
                 CASE WHEN i.type='command_execution' THEN ltrim(substr(json_extract(i.payload_json,'$.input'),1,256)) END AS cmd
          FROM orchestration_v2_projection_turn_items i JOIN scope s ON s.id=i.run_id WHERE i.type IN ({kinds})
        ), shell AS (
          SELECT run_id,type,status,updated_at,started,CASE
            WHEN cmd GLOB '/bin/* -lc *' OR cmd GLOB '/bin/* -c *' OR cmd GLOB 'bash -lc *'
            THEN ltrim(substr(cmd,instr(cmd,' -') + CASE WHEN substr(cmd,instr(cmd,' -'),5)=' -lc ' THEN 5 ELSE 4 END), char(32)||char(39)||char(34))
            ELSE cmd END AS cmd FROM raw
        ), timed AS (
          SELECT run_id,type,status,updated_at,started,CASE WHEN cmd GLOB 'timeout [0-9]*'
            THEN ltrim(substr(cmd,8 + instr(substr(cmd,9),' ') + 1)) ELSE cmd END AS cmd FROM shell
        ), tool AS (
          SELECT run_id,type,status,updated_at,started,CASE WHEN cmd GLOB 'heavy *' THEN substr(cmd,7) ELSE cmd END AS cmd FROM timed
        ) SELECT run_id,type,status,updated_at,started,CASE {' '.join(cases)} ELSE '' END FROM tool"""
        matched = defaultdict(list)
        for rid, kind, status, update, start, prefix in db.execute(query):
            matched[(rid, kind, status, update)].append((prefix, start or ""))

    items = [[*row[:4]] for row in csv.reader(item_lines) if len(row) >= 4 and row[0] in runs]
    archive_counts = Counter(tuple(row) for row in items if row[1] in tool_types)
    excluded, reasons = set(), Counter()
    for key, count in archive_counts.items():
        values = matched.get(key, ())
        starts = [gym.parse_ts(start, True) for _, start in values]
        end = gym.parse_ts(key[3], True)
        if not starts or len(values) != count or any(start is None or end is None or start > end for start in starts):
            excluded.add(key[0])
            reasons[key[1]] += 1
    print("archive runs", len(runs), "excluded runs", len(excluded), "unresolved item keys", dict(reasons), flush=True)
    counts = Counter()
    with (out / "items.csv").open("w", newline="") as target:
        writer = csv.writer(target)
        for row in items:
            if row[0] in excluded:
                continue
            if row[1] in tool_types:
                label, start = matched[tuple(row)].pop()
                row.extend((label, start))
                counts[label or row[1]] += 1
            writer.writerow(row)
    with (out / "runs.csv").open("w", newline="") as target:
        csv.writer(target).writerows(row for rid, row in runs.items() if rid not in excluded)
    (out / "caps.log").write_text("".join(f"- cap hit replay | t3 | replay | {m[1]} | 0 min\n"
                                        for line in cap_lines if (m := gym.HIT_RE.match(line)) and m[1] in runs and m[1] not in excluded))
    print("retained timestamps by prefix/item type", dict(counts), flush=True)


if __name__ == "__main__":
    project(*map(Path, sys.argv[1:]))
```

</details>

<details>
<summary>Independent healthy-run checker</summary>

```python
import csv
import datetime as dt
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

replay_dir, policy_file = map(Path, sys.argv[1:])
split = dt.datetime.fromisoformat("2026-11-25T21:00:00+00:00").timestamp()
prefix_kind = {
    "bash scripts/check.sh": "full_check", "python3 scripts/mac_ops_fast_check.py": "full_check",
    "python3 -m unittest": "unittest", "git": "git", "gh": "gh", "xcodebuild": "build",
}
tools = {"command_execution", "dynamic_tool", "mcp_tool_call", "web_search", "subagent", "file_change", "file_search"}
ignored = {"run_interrupt_request", "run_interrupt_result", "checkpoint"}
active_status = {"pending", "running", "waiting", "in_progress"}


def timestamp(value):
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


with (replay_dir / "runs.csv").open() as source:
    runs = {}
    for row in csv.reader(source):
        start, end = map(timestamp, row[5:7])
        if row[4] == "completed" and start is not None and end is not None and start <= end:
            runs[row[0]] = start, end
with (replay_dir / "items.csv").open() as source:
    items = defaultdict(list)
    for rid, kind, status, raw_update, *meta in csv.reader(source):
        update = timestamp(raw_update)
        if rid in runs and kind not in ignored and update is not None:
            items[rid].append((update, kind, status, *meta))

policy = json.loads(policy_file.read_text())
limits = policy["learned"]
cuts = [0, 0, 0]
held, with_items, archive_example = 0, 0, False
for rid, (start, end) in runs.items():
    events = sorted(items[rid])
    if start < split:
        last = start
        for update, kind, status, *meta in events:
            if status == "interrupted" or update >= end - 1:
                continue
            if kind == "command_execution" and meta[0] == "gh" and round(update - last, 3) == 340.835:
                duration = update - timestamp(meta[1])
                print(f"archived gh: preceding completion to update {update-last:.3f}s; recorded start to update {duration:.3f}s")
                assert round(duration, 3) == 0.479
                archive_example = True
            last = update
        continue
    held += 1
    observations = set()
    intervals = []
    for ordinal, (update, kind, status, *meta) in enumerate(events):
        if start <= update <= end:
            observations.add(update)
        if kind in tools and update >= start:
            began = max(start, timestamp(meta[1]))
            stopped = min(end, update) if status not in active_status else end
            if began < stopped:
                intervals.append((began, ordinal, stopped, prefix_kind.get(meta[0], "tool")))
                observations.add(began)
    cut = [end - start > policy["wall_cap_seconds"]] * 3
    if observations:
        with_items += 1
        ticks = sorted(observations | {start, end})
        for index, left in enumerate(ticks[:-1]):
            covering = max((iv for iv in intervals if iv[0] <= left < iv[2]), default=None)
            kind = covering[3] if covering else "model_turn"
            fallback = policy["model_silence_seconds" if kind == "model_turn" else "tool_silence_seconds"]
            gap = ticks[index+1] - left
            thresholds = (fallback, limits.get(kind, fallback), 1 if kind == "git" else limits.get(kind, fallback))
            cut = [was_cut or gap >= threshold for was_cut, threshold in zip(cut, thresholds)]
    cuts = [total + int(was_cut) for total, was_cut in zip(cuts, cut)]

print(f"held-out healthy: {held} total, {with_items} with activity; cuts incumbent={cuts[0]} learned={cuts[1]} git_1s_control={cuts[2]}")
assert archive_example and held == 3048 and cuts[:2] == [0, 0] and cuts[2] > 0
```

</details>
