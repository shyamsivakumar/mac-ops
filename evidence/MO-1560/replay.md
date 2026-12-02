# December 2 FAIL ledger replay

The replay copied the December 2026 journal into a temporary directory and set
`COORD_JOURNAL_DIR` to the copy with `COORD_INBOX_HOOK=off`. The input SHA-256
was `d0bbcf88db43088213459cb1e9dcb57b249f057b0146f0647c2b843fda6f69ec`.
The backfill selected verdicts for December 2, 2026 UTC and read their original
T3 gate threads.

```text
$ python3 coordinator/bin/fail_ledger.py backfill
verdicts=196 added=171 skipped=118
$ python3 coordinator/bin/fail_ledger.py backfill
verdicts=196 added=0 skipped=118
$ python3 coordinator/bin/fail_ledger.py repeats --since 2026-12-02
repeats=0
```

The copy contained zero `gate_finding` rows before the first pass and 171
after two passes. Findings came from 78 verdicts. The skip count covers
unreadable threads and replies with no usable severity findings.
17 findings had no recoverable ticket number.
The archive had zero repeat groups by normalized text. The ticket's hand counts
use semantic matches. The focused test changes file and line references on a later
head and verifies three repeat groups with two distinct heads each.

## Sample findings

All samples are from `shyamsivakumar/mac-ops`. Heads and SHA-256 digests of the normalized
fingerprints are displayed with 12 characters. The finding column shows up to 140 characters.

| PR | Head | Ticket | Index | Severity | Reason | Mode | Fingerprint digest | Finding |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1426 | e9f23a1f7f6b | 1416 | 1 | major | logic | unlabeled | 62373e3e31a7 | prior finding 2 remains open. At coordinator/overnight/lane_driver.py:1406, a missing ledger entry skips withdrawal. At coordinator/overn |
| 1430 | b1def52521b1 | 1418 | 1 | major | logic | unlabeled | e700485cf825 | coordinator/bin/policy_gym.py:89.** A run that starts before the split and ends after it goes into the development set with its full event |
| 1442 | 196340c99988 | 1408 | 1 | major | logic | unlabeled | 31e5ff5d7ddb | Provides 2 fails.** coordinator/bin/invariant_check is absent at the reviewed head. Every scheduled or manual invocation would fail before |
| 1432 | 2382721804fd | 1409 | 1 | major | logic | unlabeled | 3225fb520cc7 | evidence/MO-1409/replay.md:236. The replay establishes **0 of 30** healthy long runs cut on held-out days under the shipped policy. Its ** |
| 1453 | b0a5708a3b5b | 1419 | 1 | major | logic | unlabeled | e829e3f9991a | coordinator/bin/decision_queue.py:127. An operator can record an answer after expire() reads the journal at line 119 and before it appends |
| 1455 | a7bfedd89c6d | 1447 | 1 | major | logic | unlabeled | 9987422eec65 | coordinator/bin/coordq:557 replaces an explicitly selected, healthy pi model with its covering router selection. Every build that names  |
| 1454 | 61580ec98c84 | 1446 | 1 | major | logic | unlabeled | bb99cb7005fa | tests/test_reviewer_vendor_split.py:52 expects the backstop to select Sol even for an OpenAI builder. The PR identifies the cause at coor |
| 1458 | 4a7adfe674bb | 1449 | 1 | major | logic | unlabeled | 84773e934d72 | coordinator/overnight/lane_driver.py:3618 misses a valid Fault: line terminated by CRLF. I checked the exact-head expression against Fa |
| 1459 | a1808832c087 | 1457 | 1 | major | logic | unlabeled | eace35b57991 | coordinator/pi/extensions/coordinator.ts:665. The exact-head detector returned null in Bun for “Shyam, should I run git push origin main |
| 1477 | 443fdecb74a0 | 1474 | 1 | major | logic | unlabeled | b20694314b97 | coordinator/pi/extensions/coordinator.ts:628,919. The floor counts every active top-level thread across all projects. With three builds or |

## Red and green proof

The same proof module was copied to a detached checkout of `origin/main` at
`191a547ed386d60619bce93933908f08691a5e03` for the red run.

```text
$ python3 -m unittest tests.test_fail_ledger_proof
ModuleNotFoundError: No module named 'fail_ledger'
FAILED (errors=1)
```

The implementation passes the same proof command.

```text
$ python3 -m unittest tests.test_fail_ledger_proof
...........
Ran 11 tests
OK
```
