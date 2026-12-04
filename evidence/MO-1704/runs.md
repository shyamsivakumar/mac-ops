# Gate retry verification

The December coordinator journal contained 14 PASS and six FAIL verdicts in the latest 20 mac-ops entries through line 23457. The old queue treated all 14 stored PASS replies as finished. The new queue classifies all 13 uncited replies as eligible for retry. The cited reply for PR #1783 still counts as complete in the replay. The journal stores only the outcome for FAIL entries. Those entries are shown as recorded.

```sh
MO1704_REPLAY_JOURNAL="$HOME/.local/state/coordinator/journal/events-2026-12.jsonl" \
MO1704_REPLAY_THROUGH=23457 python3 evidence/MO-1704/retry-proof.py
```

| Journal line | PR | Head | Verdict | Cited check rows | Retry eligible |
| --- | --- | --- | --- | --- | --- |
| 21239 | #1697 | `592c265dd3bf74a73165b0db27dfe3b5fbd5b6cc` | PASS | 0 | True |
| 21252 | #1740 | `038512d621edc5e68abf2ad91db5a50d97e80a50` | FAIL | n/a | n/a |
| 21517 | #1746 | `f295bc8d3f4fb4701ee6ca62167721b77476d209` | PASS | 0 | True |
| 21753 | #1754 | `59826e59fbbd5ce04c4cc1772e711cdaf30d9040` | PASS | 0 | True |
| 21934 | #1756 | `0446f2535265f3966213f138475b3d4a20b6159c` | PASS | 0 | True |
| 21999 | #1743 | `41241f2437b4006d060106aaa8a22fca152fd9d9` | FAIL | n/a | n/a |
| 22138 | #1761 | `2253ab936264bad16ee9bac3dc47e8ef3574e3f4` | PASS | 0 | True |
| 22328 | #1764 | `7d05c95a1a9cb08dbf1a24ee587d7e1aa68f4e08` | PASS | 0 | True |
| 22355 | #1765 | `f20c3104e01bdc6bd667e8e0dd9f1bd0ad96569b` | FAIL | n/a | n/a |
| 22397 | #1766 | `d33007e3249a602c60a0ee2abec71ab569b86192` | PASS | 0 | True |
| 22451 | #1769 | `52b90383e567838fe439f5e4822c58299f278050` | PASS | 0 | True |
| 22484 | #1770 | `3c76503779e377a988a662a249decb80693a2254` | PASS | 0 | True |
| 22579 | #1768 | `c84b4e4f15f3f755347a22d8fe5be2669c1707bb` | PASS | 0 | True |
| 22719 | #1729 | `f024db9cfbcefbd0db3510e081b3a589dc37399a` | PASS | 0 | True |
| 22767 | #1775 | `4790d15b3ed83cce6805e6a8ec0a8113f5d92119` | PASS | 0 | True |
| 22881 | #1731 | `ac547e8bbc8e4d2238e0e4115716e4637b674ae5` | FAIL | n/a | n/a |
| 22887 | #1745 | `e1fdf326af2d6eae15522af0965215dee78365b4` | PASS | 0 | True |
| 22930 | #1771 | `8d21a09e6550d2bcc0701e0136b69923dc288caa` | FAIL | n/a | n/a |
| 23330 | #1776 | `fd86e23d79d734b714d70f15ce11e0341f65f97c` | FAIL | n/a | n/a |
| 23387 | #1783 | `a28808867e13646cfdf4e66addcf74ff2bc48be5` | PASS | 1 | False |

PASS=14 FAIL=6 SPLIT=0 uncited_PASS_retry_eligible=13

## Regression proof

- Run `python3 evidence/MO-1704/retry-proof.py <detached baseline checkout>` with `origin/main` at `57e86686572937d425d04e4f92bc5034d62719c9`. The uncited PASS completes the queue, the retry receipt is missing, and the cited alternate and voted reports return `none`. The output includes `AssertionError: None != 'primary'` and `AssertionError: 'none' != 'PASS'`.
- Run `python3 evidence/MO-1704/retry-proof.py` on the change. The scratch queue prints `regating shyamsivakumar/mac-ops#7` and `queued gate:shyamsivakumar/mac-ops#7` once. The run ends with `Ran 9 tests` and `OK`. The tests exercise a later cited reply, a wrong head, an invented check, an unreadable receipt, a stale receipt after a runtime edit, a running alternate and a vote with several reports.
- Run `python3 -m unittest tests.test_verdict_needs_check_records tests.test_gate_no_merge_access tests.test_reviewer_cannot_merge`. The run ends with `Ran 11 tests` and `OK`. The original ticket module already passes on the baseline with four tests. The fresh proof reproduces the two findings reopened after #1771.

An alternate FAIL with an uncited primary reproduced `AssertionError: True is not false` at `eb21e296434e508dfdff9bacc87cab70291abfdb`. The queue now keeps that case eligible for retry, in agreement with the lane.
