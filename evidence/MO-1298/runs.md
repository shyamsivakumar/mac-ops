# Amp gate verdicts on November 30, 2026

The reported `thread_not_found` came from T3 reads of Amp thread IDs. Amp kept the transcripts and each inspected historical gate ended with a verdict. The original overnight reader missed those verdicts because it called `t3mcp` directly. The local gatekeeper could make the same read when `ORB_DISPATCH` was unset.

## Before

I launched one read-only gate on the 9-line, closed alpha-agent PR #312 at
`aa7667cfdf2d93c12b55ba785a5dd18fbae00a98` through
`orb_bridge.call("t3_thread_launch", ...)` with the production Amp reviewer,
`openai/gpt-6.2-astra`. I isolated the registry and receipts with
`COORDQ_DIR`. I checked the live and backed-up receipts and the registry for
a prior gate on the head before launch.

- At 09:49:49 UTC the bridge returned `T-01a22bdc-4898-7493-b14b-1338fa970bc1`.
  The immediate `t3mcp call t3_thread_read` returned exit 1 and
  `thread_not_found`.
- `amp threads export T-01a22bdc-4898-7493-b14b-1338fa970bc1` returned the
  assistant's last item at 09:50:50 UTC. Its state was
  `{"type":"complete","stopReason":"end_turn"}`. The transcript update
  was 09:51:00 UTC. The last lines were:

  ```text
  PROVIDES: PASS aa7667cfdf2d93c12b55ba785a5dd18fbae00a98
  CHECK: FAIL aa7667cfdf2d93c12b55ba785a5dd18fbae00a98
  VERDICT: FAIL
  ```

- I byte-compared the installed scripts to
  `git show origin/main:coordinator/overnight/overnight` and
  `git show origin/main:coordinator/bin/orb_bridge.py` at
  `dd8f233659f5ad5bbb92641ab6f82a16dd06eabd`. I called
  `read_gate_report(thread, deadline, head)` from the matching runner after
  the gate finished. It returned
  `origin/main overnight at exact HEAD: no recorded VERDICT raw T3: True`.

## Four theories

1. **Amp evicted the thread before the read.** I ran `amp threads export <id>`
   and `t3mcp call t3_thread_read '{"threadId":"<id>","limit":1}'` on the five
   reported IDs. Amp returned exit 0 on all five, while T3 returned exit 1 and
   `thread_not_found` on all five. The new #312 ID was missing from T3 from its
   first read while Amp still had the run. Amp eviction is unverified and is
   unnecessary to explain the observed error.
2. **The final step failed after the PR comment.** I selected the last
   assistant text block from each Amp export. All five contained `PROVIDES`,
   `CHECK`, and `VERDICT`. On #436 the last line was `VERDICT: FAIL` after
   `CHECK: FAIL d245d78193686dab60a6ef6e5bc32e93c1cb2934`. The PR comment was
   followed by a finished reply in Amp.
3. **The bridge lost its mapping.** A field-only read of
   `orb-projects.json` and `dispatch-receipts.json*` found a registry entry
   and a head-specific receipt for all five historical IDs across the current
   files and backups. `coordq logs lanes --since 2d --tail 700 --grep
   'T-01a22b97-df5b|T-01a22b35-c08b|T-01a22b91-6fbb|T-01a22bc9-e2b2'`
   returned `t3mcp call t3_thread_read ... failed (1)` and
   `OrchestratorMcpFailure` with `thread_not_found`. I confirmed the same
   failure with the original `read_gate_report` and its direct T3 call.
   The reader bypassed the Amp bridge even though the bridge was configured:
   `launchctl print gui/<uid>/dev.coordinator.lanes` showed
   `ORB_DISPATCH => 1`.
4. **The gate hit a context, token, or time limit.** In each
   `amp threads export <id>`, I read the final item state, timestamps, and
   the usage counts below. All five ended with `complete/end_turn`. The last
   items arrived less than 2 minutes 30 seconds after creation, and the
   reported input context stayed below one third of the model's limit.

| Amp thread ID | PR and head | Last assistant item (UTC) | Input / limit | Verdict |
| --- | --- | --- | --- | --- |
| `T-01a22b97-df5b-7773-a83f-6aece6760069` | alpha-agent #436 `d245d781` | 08:37:00 | 67,564 / 272,000 | FAIL |
| `T-01a22b70-aae2-76bc-a1c2-d9d160b22b10` | alpha-agent #434 `034a381c` | 07:54:31 | 73,976 / 272,000 | FAIL |
| `T-01a22b35-c08b-7462-9638-2589a07cb4d6` | alpha-agent #423 `5567c5b8` | 06:48:45 | 51,359 / 272,000 | FAIL |
| `T-01a22b91-6fbb-7006-9b3e-00b3ef75986e` | alpha-agent #434 `c8d499a7` | 08:29:31 | 67,803 / 272,000 | PASS |
| `T-01a22bc9-e2b2-74ae-9084-4d5eda991150` | sams-llm-wiki #339 `ff87e4f8` | 09:31:00 | 45,282 / 272,000 | PASS |

The archived receipt identifies the `T-01a22b35` gate as PR #423. The actual
PR #434 gate at `05743d93` is `T-01a22b64-d1f3-755f-a38c-5b88d7526d20` and
also exported a completed FAIL. The `T-01a22b91` gate is for PR #434, which
reviewed ticket #426. The queue backups for #436 and #339 show `at: null`
on their original dispatch rows.

## After

I launched three read-only Astra gates through the same Amp bridge on three
distinct closed alpha-agent PRs. The receipts and registry had no prior gate
on any of the three heads. The gates checked the PR head, diff, and exact
builder-check line. I used a scratch queue and disabled PR writes and merges
in the brief. All three provider replies ended in `complete/end_turn`.

| PR | Head | Amp thread | Launch UTC |
| --- | --- | --- | --- |
| #311 | `3dfc71bf2d197e0c7b801bcc41a0ee4048b1eb2b` | `T-01a22bde-b270-71bf-999f-07e2a70d275d` | 09:53:28 |
| #310 | `4947d9ecee09e52122871a62ce2f18348666c5c6` | `T-01a22bdf-ae8b-7300-a6ad-c415d05a6393` | 09:53:32 |
| #309 | `200b4462effe51130918cd51669f16f25e0a2bbe` | `T-01a22bdf-c29c-77ef-931f-e36cf15c94b2` | 09:53:37 |

I ran `python3 evidence/MO-1298/proof_orb_gate.py <scratch-queue>` with the
three launch receipts. The proof first invokes the real gatekeeper read with
`ORB_DISPATCH=0`, then checks the registry on disk. It next gives the lane,
board, and parking readers an unavailable Amp executable. The raw T3 reads
returned `thread_not_found` for all three. Disabling Amp access simulated loss
of the provider transcript. The Amp threads remained readable outside that
test.

```text
shyamsivakumar/alpha-agent#311 Amp unavailable: lane=FAIL board=FAIL parking=readable wrong-head=refused
shyamsivakumar/alpha-agent#310 Amp unavailable: lane=FAIL board=FAIL parking=readable wrong-head=refused
shyamsivakumar/alpha-agent#309 Amp unavailable: lane=FAIL board=FAIL parking=readable wrong-head=refused
```

`COORDQ_DIR=<empty temporary directory> python3 coordinator/overnight/selftest.py`
exited 0, including `PASS gate-pipeline`, `PASS gate-settle`, and
`PASS no-parking`. Running the same test without queue isolation reproduced
the baseline `FAIL no-parking: live filesystem forbidden` on the host with
an existing live queue. The repository fast check supplies queue isolation.

## Failure paths checked

- Mid-wait state change. The pending-tool fixture in
  `proof_orb_gate.py` supplied verdict text followed by a tool request.
  The bridge returned `running` and wrote no receipt.
- Bad input. The malformed export fixtures returned `preparing` without
  storing a report. The replay supplied a different head to the board
  reader and it refused the verdict on all three probes.
- Partial failure. The proof checked the registry stayed unchanged during
  a read-only gatekeeper call. It then disabled Amp after persisting the
  report and confirmed the three readers still had each verdict. A simulated
  Amp timeout before persistence returned `preparing` with no report.
- Multi-value input. The live replay stored three PR heads in one registry
  and read each original thread ID and verdict. The replay fails if any read
  calls the gate launcher.

## Harness case re-reads

With `ORB_DISPATCH=0` and a scratch queue, I loaded
`coordinator/overnight/overnight` and ran its `read_gate_report` function
against the two original Amp exports:

```text
sams-llm-wiki #339 ff87e4f83b72abb586705d09f301bada6543640e overnight VERDICT: PASS
alpha-agent #436 d245d78193686dab60a6ef6e5bc32e93c1cb2934 overnight VERDICT: FAIL
```

I also called `lane_driver.settle_dead_run` with the #339 thread ID while
blocking raw T3 subprocesses. It returned `True` through the Amp bridge.
The Amp route is taken for any thread ID that starts with `T-`, which is the
test `orb_bridge.call` already used and the one `tests/test_coordq_t3_board`
pins; T3 ids are `mcp:launch:…`, so no local id can reach it.
`python3 evidence/MO-1428/parking_thread_missing_retry.py` ran six checks
and exited 0.

## Preflight

`python3 coordinator/bin/ticket preflight shyamsivakumar/mac-ops#1298`
exited 1:

```text
scope: FAIL - the ticket names no file in this repository, so the scope cannot be judged: the ticket has to name the files it changes
proof: PASS - exit 0
merge: PASS - clean merge with origin/main (dd8f2336)
```

The gate reads scope from the issue's Scope In section. The implementation
changes `coordinator/bin/orb_bridge.py`, `coordinator/bin/coordq`, and
`coordinator/overnight/overnight`. The issue needs to name the authorized
paths before preflight can pass.

## Re-read on 2026-11-30 10:11 UTC (attempt 2)

The three gates launched for the original "After" run (`alpha-agent` #311,
#310, #309) have since been pruned from the live receipts. I re-ran the same
replay against three live Amp gate receipts that survived, so the proof does
not depend on the earlier artifacts:

```text
gate:shyamsivakumar/alpha-agent#450:a7b9ae000b44a025c4847cd8e0f542b07fe16f9b -> T-01a22be4-5f1d-7283-88f6-5e1177f13420
gate:shyamsivakumar/alpha-agent#451:0a8d1c8c26655e81c1ef1c91ec725d28d2c5dc57 -> T-01a22be5-8841-7063-b927-1b010b286e63
gate:shyamsivakumar/alpha-agent#452:4a328097ae342b2ed11b0dc6e5fb8dc48b47c427 -> T-01a22be6-308b-742e-bcb0-5b8f5d7d7957
```

The scratch queue held those three receipts and their registry rows, with no
`gateReport` on any row. `amp threads export` reads all three today, each
ending `VERDICT: FAIL` for its own head. The raw T3 read of the same ids
still exits non-zero with `thread_not_found`, so the red signature is live.

```sh
python3 evidence/MO-1298/proof_orb_gate.py <scratch-queue>
```
Exit code: `0`. Output:
```text
tool-pending export: running, no receipt
malformed exports: preparing, no receipt
Amp read timeout: preparing, no receipt
shyamsivakumar/alpha-agent#450 a7b9ae000b44a025c4847cd8e0f542b07fe16f9b T3=thread_not_found Amp=VERDICT: FAIL persisted=yes
shyamsivakumar/alpha-agent#451 0a8d1c8c26655e81c1ef1c91ec725d28d2c5dc57 T3=thread_not_found Amp=VERDICT: FAIL persisted=yes
shyamsivakumar/alpha-agent#452 4a328097ae342b2ed11b0dc6e5fb8dc48b47c427 T3=thread_not_found Amp=VERDICT: FAIL persisted=yes
shyamsivakumar/alpha-agent#450 Amp unavailable: lane=FAIL board=FAIL parking=readable wrong-head=refused
shyamsivakumar/alpha-agent#451 Amp unavailable: lane=FAIL board=FAIL parking=readable wrong-head=refused
shyamsivakumar/alpha-agent#452 Amp unavailable: lane=FAIL board=FAIL parking=readable wrong-head=refused
```

## Self-review fixes (2026-11-30)

An Astra self-review of the first head found five majors. Each was reproduced
before it was fixed, and `review_fixes()` in `proof_orb_gate.py` now runs all
four cases on every proof run.

1. **A verdict for another head could be used.** `read_gate` checked the head
   only when the transcript state was `completed`, and the lane read the
   thread without a head at all. Now any report whose last lines carry a
   `VERDICT` must have a `CHECK` naming the requested head, whatever the
   state, and the lane passes the head (`lane_driver.last_reply(thread, head)`).
   `orb_bridge.call` reads an Amp thread even when `ORB_DISPATCH` is off, so a
   stored report is readable without the launch flag. The lane still reaches
   `t3mcp` directly in that mode because its own `t3()` only routes through the
   bridge when dispatch is on: with dispatch off the lane reads no verdict,
   exactly as it does on origin/main, and no Amp gate is launched in that mode
   either. Fixing that needs `lane_driver.py`, a fourth code file.
2. **A `failed` run bypassed the head check.** A report for head `b` with
   `Error: command failed` appended was classified `failed` and exposed. It is
   now refused like any other report for another head.
3. **A last-round report could never be stored.** The last-round brief puts
   `Open critical or major findings: <n>` between `CHECK` and `VERDICT`, and
   `verdict_checks_head` compared only the last two lines. It now looks for the
   `CHECK` in the last three lines and keeps the verdict as the last line.
4. **The first successful read could still be lost.** The board read and the
   round-1 thread list now persist a validated report (`persist=True`), not
   only the gatekeeper.
5. **A rate-limited gate could exhaust the reviewer chain.** A rate limit came
   back as `failed` with the text in `items` and no `thread.error`, so
   `coordq`'s `failure_word` saw no rate limit and retried the same reviewer.
   It now returns `error={"code": "rate_limited", ...}` with the launch
   selection (`model`, `providerInstanceId`) on `thread`, which `remember`
   keeps, so the cooldown names the reviewer it came from.

Left for later, both because they need a fourth code file the ticket's cap
(Cap: three files) refuses: the lane's `t3()` does not route an Amp read when
`ORB_DISPATCH` is off (unchanged from origin/main), and an Amp `settle` returns
`{}`, so the lane's `settle_dead_run` reports success although Amp has no
settle operation.

```
$ python3 evidence/MO-1298/proof_orb_gate.py <scratch queue>
...
other-head and failed-run reports refused; last-round footer kept
rate limit: thread.error names the reviewer, launch selection kept
lane with dispatch off and Amp missing: own head FAIL, other head no verdict
```
