# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `fd783db1764afaf575ad1a79cfa93872ef6823d7`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 86

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 20727 -> 20884; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1535 tests ran (unittest exited 0, selftest exited 0) | 86.1 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.9 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 71 findings, all in the baseline | 0.4 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.2 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.2 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-g6wwttfm -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-g6wwttfm/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.8 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/overnight/lane_driver.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/lane_driver.py` | passed |  | 0.1 |
| python syntax: coordinator/overnight/lane_fix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/lane_fix.py` | passed |  | 0.1 |
| python syntax: tests/test_conflict_resolver_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_conflict_resolver_proof.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Conflict resolver proof

Command: `python3 -m unittest tests.test_conflict_resolver_proof`

The proof module is new. I copied the same test into a detached worktree at
`origin/main` (`256b44563c11d3e8cb742c174423ef3d3030c80a`) so both revisions
ran the dispatch assertions.

| Revision | Result |
| --- | --- |
| origin/main with the proof only | Exit 1. `Ran 12 tests` and `FAILED (failures=12, errors=2)` including subtests. |
| Checked commit above | Exit 0. `Ran 12 tests` and `OK`. |

On origin/main, the conflicting FAIL case got the generic check message and
failed `assertIn("merge origin/main", args["message"])`. The superseded PASS
case returned `#667 fix-check: queued #1`. The new proof also checks that a
malformed or timed-out thread read queues zero messages and can recover on
the next pass. The cap and the split vote each send zero conflict messages.

## Replay with Alpha Agent #667

GitHub reported #667 as conflicting at `c6cf4239ead57f4024374f9d0694e3b4a6883b1b`.
In a read-only inspection of its builder thread, the 19:49:11 UTC handoff
asked the builder to merge origin/main, keep both sides' intent, run the
full check, push the branch and update the PR body. GitHub then reported
`72fb8cfda2a2fe3dcb59c1b5e51c86a510a4891c` as mergeable. Its parents are the
previous PR head and `48ad314731f18fcb211ad82b0460b4805da03bc4` from main.
The live handoff predates the candidate.

I replayed those PR heads through `lane_driver.pr_pass`, using the actual
coordq queue and drain in a temporary directory and an isolated T3 receiver.
The replay supplies the PASS described in the ticket as input. The queue's
action key blocked a second send after the replay erased the lane ledger.
In a second run, a replacement appeared before the next lane pass. That
pass dropped the pending item and the subsequent drain delivered zero
additional messages. Git independently reported five conflicts when it tried to merge the old
head and main. The observed merge commit had both expected parents.

```text
AT    #667 fix-conflict: queued #1
AT    skip check:shyamsivakumar/alpha-agent#667:c6cf4239ead57f4024374f9d0694e3b4a6883b1b:conflict: already recorded by the queue
receiver: 1 message for c6cf4239ead57f4024374f9d0694e3b4a6883b1b
git: 5 conflicts at c6cf4239ead57f4024374f9d0694e3b4a6883b1b, observed merge head 72fb8cfda2a2fe3dcb59c1b5e51c86a510a4891c
supersession: queued item #2 dropped before drain; zero additional deliveries
```

Candidate delivery through the installed lane to a live T3 thread is
UNVERIFIED. The replay did not change Alpha Agent or its builder thread.
If the queue delivers before the next lane pass sees a replacement, the
builder's message asks it to verify the PR is still current before acting.

<details>
<summary>Replay command</summary>

Fetch the two GitHub refs into an isolated directory and point
`ALPHA_PROOF_REPO` at it. Run the Python block from the mac-ops worktree with
`PYTHONPATH=.` and `COORD_JOURNAL_DIR` set to a temporary journal directory.

```python
import argparse
import io
import os
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tests.test_conflict_resolver_proof import ConflictResolverProof, REPO
from tests.test_coordq_action_key import ActionKeyTests

old = "c6cf4239ead57f4024374f9d0694e3b4a6883b1b"
new = "72fb8cfda2a2fe3dcb59c1b5e51c86a510a4891c"
case, queue = ConflictResolverProof(), ActionKeyTests()
case.setUp()
queue.setUp()
queue.q.live = lambda: 0
delivered = []
case.pr.update(headRefOid=old, headRefName="t3/agent-rules-implementation-1",
               body=f"Refs #468\nBuilder check: PASS {old}")
case.lane.MERGE_REPOS = [REPO]
case.read_json.side_effect = lambda cmd, **_: (
    [{"number": 468, "labels": []}] if cmd[2] == "list" else {"state": "OPEN", "labels": []}
)

def enqueue(cmd, **_):
    args = argparse.Namespace(args=cmd[2], tool="t3_thread_send", title=cmd[cmd.index("--title") + 1],
                              priority=800, action_key=cmd[cmd.index("--action-key") + 1])
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err), patch.object(queue.q, "drain"):
        try:
            queue.q.cmd_start(args)
        except SystemExit as exc:
            raise subprocess.CalledProcessError(exc.code, cmd, stderr=err.getvalue())
    return out.getvalue().strip()

def receive(tool, args, rules, **_):
    assert tool == "t3_thread_send"
    delivered.append(args)
    return 0, "{}"

def dispatch(cmd, **kwargs):
    if cmd[1] == "drop":
        queue.q.cmd_drop(argparse.Namespace(id=int(cmd[2])))
        return "dropped"
    return enqueue(cmd, **kwargs)

case.run.side_effect = dispatch
case.read_queue.side_effect = queue.q.load
with patch.object(queue.q, "journal_rows", return_value=[]), \
     patch.object(queue.q, "active_thread_ids", return_value=set()), \
     patch.object(queue.q, "live_thread_ids", return_value=set()), \
     patch.object(queue.q, "call", side_effect=receive):
    case.lane.pr_pass(REPO, case.ledger)
    queue.q.drain()
    case.ledger.clear()
    case.lane.pr_pass(REPO, case.ledger)
    assert len(delivered) == 1 and not queue.q.load()["items"]
    assert delivered[0]["threadId"] == "builder-667"
    assert old in delivered[0]["message"] and "merge origin/main" in delivered[0]["message"]
    print(f"receiver: {len(delivered)} message for {old}")
    print(delivered[0]["message"])
    git = ["git", "-C", os.environ["ALPHA_PROOF_REPO"]]
    parents = subprocess.check_output([*git, "show", "-s", "--format=%P", new], text=True).split()
    assert parents == [old, "48ad314731f18fcb211ad82b0460b4805da03bc4"]
    conflict = subprocess.run([*git, "merge-tree", "--write-tree", *parents], capture_output=True, text=True)
    assert conflict.returncode == 1 and conflict.stdout.count("CONFLICT (") == 5
    print(f"git: 5 conflicts at {old}, observed merge head {new}, parents {' '.join(parents)}")
    case.pr.update(headRefOid=new, mergeable="MERGEABLE", body=f"Refs #468\nBuilder check: PASS {new}")
    case.gate_verdict.return_value = ("absent", None, "")
    case.lane.pr_pass(REPO, case.ledger)
    assert len(delivered) == 1 and not queue.q.load()["items"]

    queue.q.save({"next": 2, "items": []})
    case.pr.update(headRefOid=old, mergeable="CONFLICTING", body=f"Refs #468\nBuilder check: PASS {old}")
    case.gate_verdict.return_value = ("PASS", None, "")
    case.lane.pr_pass(REPO, case.ledger)
    assert [item["id"] for item in queue.q.load()["items"]] == [2]
    case.prs[668] = dict(case.pr, number=668, headRefOid=new, mergeable="MERGEABLE",
                        body=f"Refs #468\nBuilder check: PASS {new}")
    case.gate_verdict.return_value = ("absent", None, "")
    case.lane.pr_pass(REPO, case.ledger)
    queue.q.drain()
    assert len(delivered) == 1 and not queue.q.load()["items"]
    print("supersession: queued item #2 dropped before drain; zero additional deliveries")
case.doCleanups()
queue.doCleanups()
```

</details>
