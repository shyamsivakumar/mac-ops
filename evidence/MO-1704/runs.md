# Gate retry verification

## Replay after #1771 (latest 20 mac-ops verdicts through journal line 26917, run 2026-12-04)

The 14 PASS replies after #1771 each cite one check record for the reviewed head, so the new queue classifies none of them as eligible for retry. A PASS that cites the passing receipt is still accepted, and the gate adds no extra objection.

```sh
MO1704_REPLAY_JOURNAL="$HOME/.local/state/coordinator/journal/events-2026-12.jsonl" \
MO1704_REPLAY_THROUGH=26917 python3 evidence/MO-1704/retry-proof.py
```

| Journal line | PR | Head | Verdict | Cited check rows | Retry eligible |
| --- | --- | --- | --- | --- | --- |
| 24056 | #1797 | `1b73975cbd87400ccfe157b0e6ec0fb0758c394d` | PASS | 1 | False |
| 24085 | #1793 | `6144c6ce726417a8437612283f30c22733991b94` | FAIL | n/a | n/a |
| 24400 | #1804 | `ec812c34c652b36bb1486813ad8be1b6aaec182f` | PASS | 1 | False |
| 24431 | #1807 | `eb21e296434e508dfdff9bacc87cab70291abfdb` | FAIL | n/a | n/a |
| 24458 | #1793 | `19eebbfa6f974d33cf32306d462860e44bed7a7b` | FAIL | n/a | n/a |
| 24558 | #1811 | `ae29b12fe42ca3f58edba014ce82a853af9c7f06` | FAIL | n/a | n/a |
| 24736 | #1815 | `037d09b5d736a463d89a67aa2dc191a4f96ea261` | PASS | 1 | False |
| 24772 | #1814 | `6c73dc82bdd44eb1b85e6e1e6bf78b302f576b3f` | PASS | 1 | False |
| 25038 | #1817 | `9ec0a1884ec01e0b2ea2cac4a38516777002b2ef` | PASS | 1 | False |
| 25145 | #1818 | `e5bb37bf3bd5ef137cc8fc943081e6d3d5ec0858` | PASS | 1 | False |
| 25446 | #1821 | `71460410ff86f6f0052e5dc1ccd051b05558a9f6` | PASS | 1 | False |
| 25671 | #1823 | `8ebfc50595578c66bce3154b5055e9c7de8bf990` | PASS | 1 | False |
| 26029 | #1825 | `38455dcb1835c806a76129787b2b11ccb5a78aa0` | FAIL | n/a | n/a |
| 26123 | #1826 | `24289cd66367500b723fe0e1a980391a3ef794d9` | FAIL | n/a | n/a |
| 26619 | #1830 | `d0aa53a173d54cae2f664edfd4de31ae90df818a` | PASS | 1 | False |
| 26745 | #1832 | `81de2fe87c2d747293239bc3ca511ec78a679422` | PASS | 1 | False |
| 26815 | #1800 | `4edd46f00eeacd879754effb287fdf425cf7b72c` | PASS | 1 | False |
| 26837 | #1835 | `e20f169bd8a1f2ab2b0505fe6ad8c14f406f514b` | PASS | 1 | False |
| 26884 | #1831 | `c0476031ccfd8d216b25652b4e11d07b2b980d1c` | PASS | 1 | False |
| 26899 | #1834 | `10bedc04ee9cc425c008047b53e55b7197dafeeb` | PASS | 1 | False |

PASS=14 FAIL=6 SPLIT=0 uncited_PASS_retry_eligible=0

## Replay before #1771 (latest 20 through journal line 23457, recorded by attempt 3)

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

## Regression proof (rerun 2026-12-04 on base d10b2039f)

- `python3 evidence/MO-1704/retry-proof.py /tmp/mo1704-base` on a detached `origin/main` checkout at `d10b2039f36b79a2f44e73427e34575b44d847f1` returned `FAILED (failures=12)`. The failures include `AssertionError: None != 'primary'` (no retry recorded for an uncited PASS), `AssertionError: 'none' != 'PASS'` (a voted PASS lost its citations) and `AssertionError: 'SPLIT' != 'none'` (an alternate FAIL finished an uncited primary).
- `python3 evidence/MO-1704/retry-proof.py` on this branch returned `Ran 9 tests` and `OK`. The scratch queue printed one `regating shyamsivakumar/mac-ops#7` line and one `queued gate:shyamsivakumar/mac-ops#7` line.
- `python3 -m unittest tests.test_verdict_needs_check_records` returned `Ran 4 tests` and `OK`. The module came with #1771 and already passes on the base.

## History
- Run `python3 evidence/MO-1704/retry-proof.py <detached baseline checkout>` with `origin/main` at `57e86686572937d425d04e4f92bc5034d62719c9`. The uncited PASS completes the queue, the retry receipt is missing, and the cited alternate and voted reports return `none`. The output includes `AssertionError: None != 'primary'` and `AssertionError: 'none' != 'PASS'`.
- Run `python3 evidence/MO-1704/retry-proof.py` on the change. The scratch queue prints `regating shyamsivakumar/mac-ops#7` and `queued gate:shyamsivakumar/mac-ops#7` once. The run ends with `Ran 9 tests` and `OK`. The tests exercise a later cited reply, a wrong head, an invented check, an unreadable receipt, a stale receipt after a runtime edit, a running alternate and a vote with several reports.
- Run `python3 -m unittest tests.test_verdict_needs_check_records tests.test_gate_no_merge_access tests.test_reviewer_cannot_merge`. The run ends with `Ran 11 tests` and `OK`. The original ticket module already passes on the baseline with four tests. The fresh proof reproduces the two findings reopened after #1771.

An alternate FAIL with an uncited primary reproduced `AssertionError: True is not false` at `eb21e296434e508dfdff9bacc87cab70291abfdb`. The queue now keeps that case eligible for retry, in agreement with the lane.
