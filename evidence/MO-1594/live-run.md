# FAIL ledger verdict proof

## Read-only gate on a disposable PR

[Draft PR #1597](https://github.com/shyamsivakumar/mac-ops/pull/1597) targeted `main` at head `ed68561e2c92776a646109c02e7ce720173ff95e`. The draft carried a Provides claim that its baseline code did not meet and had no builder check receipt. A Claude Opus 5.5 reviewer used the repository brief from `gate_policy.build_gate_brief(..., manual=True, json_verdict=True)`. The reviewer checked GitHub and the exact-head source, returned a three-finding JSON block, and ended with the following lines.

```text
PROVIDES: FAIL ed68561e2c92776a646109c02e7ce720173ff95e
CHECK: FAIL ed68561e2c92776a646109c02e7ce720173ff95e
VERDICT: FAIL
```

The reply was fetched once from the completed T3 review, with no truncation. Its UTF-8 SHA-256 is `cbec73b81f1dec29ff2b483fbbc23d1684f130d7dae0f272262c13dad9c3e117`. The draft was then closed.

## Journal and gym run in temporary state

`env PYTHONPATH=coordinator/bin:coordinator/overnight python3 -` ran the worktree's `lane_driver.gate_verdict` and `lane_driver.journal_verdict` against that reply. An isolated dispatch receipt used the probe builder's `gpt-6.2-sol` model. The reader returned the real reply at verdict time and refused all subsequent reads. At the settlement boundary, the script compared each stored finding to the JSON entry and asserted the exact repo, PR, head, thread, builder model and paths. It then repeated the verdict and compared the journal bytes.

The same process ran `gym.run("2026-12-03")` in shadow mode with a temporary home, journal and GitHub cache. The dry probe had one synthetic peer head carrying the first finding's fingerprint so the repeat rule had two distinct heads. External GitHub calls were disabled for this step. The proposal's evidence included the real probe head.

```text
lane_verdict=FAIL report_reads=1
before_settlement=3 exact_text=3 paths=2 builder_model=gpt-6.2-sol
retry_new_rows=0 after_verdict_thread_reads=0
GYM 2026-12-03 proposals=1 duplicates=0 capped=0
shadow_proposal_source=gate_finding heads=2 includes_probe=yes
```

## Regression command

`python3 -m unittest tests.test_fail_ledger_at_verdict_proof` ran with the new proof module over `origin/main` at `a6b0bc52b829599cb8d33d089f193fb2b2515f73`. It failed on missing paths, missing rows, truncated prose and a partial write that settled the gate. The same command passed on the implementation. The partial-write case completes the original merge-pass candidate, serializes the lane ledger, and recovers the missing row from that ledger when a later verdict arrives. The old thread is unavailable during recovery.

```text
origin/main: AssertionError: Lists differ: [None, None] != [['src/worker.py', 'src/retry.py'], []]
origin/main: ValueError: not enough values to unpack (expected 1, got 0)
implementation: Ran 4 tests
implementation: OK
```
