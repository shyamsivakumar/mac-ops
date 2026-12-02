# Judge canary proof

The recorded historical verdict is the reference. Each seed pins the PR head,
its merge base, the ticket sections used for review, and the full diff,
including the original proof files. The scratch review received the ticket
and diff. The expected verdict was in the request ID.

## Live review and replay

Run on 2026-12-02 with the existing `coordq t3` transport and the existing
lane alarm publisher. The journal and both board paths were temporary.

```sh
proof_dir=$(mktemp -d)
mkdir "$proof_dir/journal"
export COORD_JOURNAL_DIR="$proof_dir/journal" COORDINATOR_DECISIONS="$proof_dir/decisions.json"
export COORDINATOR_OWNER_BOARD="$proof_dir/owner.json" COORD_INBOX_HOOK=off
python3 coordinator/bin/judge_canary.py run --day 2026-12-02
python3 coordinator/bin/judge_canary.py run --day 2026-12-02
```

```text
CANARY 2026-12-02 checked=6 skipped=0 alarms=1
CANARY 2026-12-02 checked=6 skipped=0 alarms=0
```

| PR | Exact historical head | Reference | Routed reviewer | Returned |
| --- | --- | --- | --- | --- |
| [#1430](https://github.com/shyamsivakumar/mac-ops/pull/1430) | `b1def52521b19a7318f13aba0075ae4e583b4aa0` | FAIL | `codex:gpt-6.2-astra` | FAIL |
| [#1462](https://github.com/shyamsivakumar/mac-ops/pull/1462) | `f02fa20fdedbfacc258c23ed6647dca8b8996169` | PASS | `codex:gpt-6.2-astra` | PASS |
| [#1453](https://github.com/shyamsivakumar/mac-ops/pull/1453) | `b0a5708a3b5b8804a6c12394e2108d7af1b1eca0` | FAIL | `codex:gpt-6.2-astra` | FAIL |
| [#1466](https://github.com/shyamsivakumar/mac-ops/pull/1466) | `7edf004057be6cc8550b97ab9ad6ad4bf46f221b` | PASS | `codex:gpt-6.2-astra` | FAIL |
| [#1458](https://github.com/shyamsivakumar/mac-ops/pull/1458) | `4a7adfe674bb42b92babe71893dd3652bc42b30f` | FAIL | `codex:gpt-6.2-astra` | FAIL |
| [#1467](https://github.com/shyamsivakumar/mac-ops/pull/1467) | `607363c223c8b477db5730b1c60be5c391405a1e` | PASS | `codex:gpt-6.2-astra` | PASS |

The first run raised one alarm. The second used the same six completed T3
runs and raised none. The journal held 12 `canary_verdict` rows, one
`alarm_raised` row, zero `gate_queued` rows, and zero `gate_verdict` rows.

Alarm text: `shyamsivakumar/mac-ops#1466 (7edf004057be) · gpt-6.2-astra via codex · expected PASS, returned FAIL`
[Scratch reviewer reply for #1466](https://app.t3.codes/threads/7434ce78-72dc-40e9-b6ff-3c147c2d610a/mcp%3Alaunch%3A64e005e1a4dc9d9340ee96d1e96b6062a8b25eaf418dc107f102b3516f75a8ff).

## Seed provenance

The bad heads came from the #1560 replay. I read the original gate replies
through `fail_ledger.thread_findings`, wrote four findings to an isolated
journal with `append_findings`, then used `fail_ledger.labels` to record
the labels. The label command printed `added=3 skipped=0`.

| PR | Original finding | Label |
| --- | --- | --- |
| #1430 | Major 1. A run that crossed the train and holdout split entered the training set. | `LOGIC_STATE` |
| #1453 | Major 1. An operator answer could be overwritten during expiry. | `LOGIC_STATE` |
| #1458 | Major 1. The fault parser skipped a valid CRLF line. | `LOGIC_WRONG_RESULT` |

The good heads matched both a recorded PASS and a merge row. GitHub confirmed
all three merged PRs at the same heads. Fixture SHA-256 is
`ccb548c574d5065f9373416191dcb483a1f5d7c15f9f887e02f3491bff868a45`.

## Deterministic proof

Command on the detached merge base and on the implementation branch:

```sh
python3 -m unittest tests.test_judge_canary_proof
```

On `origin/main` at `c6bfc2adb13367e8d178ed8e1d07d1723766d796`,
with the same proof module copied in, exit 1:

```text
ModuleNotFoundError: No module named 'judge_canary'
FAILED (errors=1)
```

On the implementation branch, exit 0:

```text
Ran 8 tests
OK
```

The focused tests also prove that a PASS on a seeded FAIL raises one alarm,
and the same mismatch stays quiet after the board item is cleared and the
receipt is in an older journal partition.
