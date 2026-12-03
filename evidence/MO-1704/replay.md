# Replay of the last 20 mac-ops gate verdicts

The December 2026 coordinator journal recorded 15 PASS and 5 FAIL outcomes in the 20 mac-ops gate verdicts through line 22355.
T3 returned all 15 original PASS replies. Each named a receipt path and ended with the exact-head CHECK line. None contained a head-bound check record or identified a PR status check.

Replay used the original terminal markers and check citations with `gate_policy.complete_pass(reply, head)` for the old acceptance rule and `gate_policy.verdict(reply, head)` for the pinned check-record rule.
All 15 uncited PASS replies are refused. The five recorded failures remain failures. Journal FAIL rows do not retain the reply, so the replay carries their recorded outcome.

| Journal line | PR | Reviewed head | Recorded verdict | Check records | Replay |
| --- | --- | --- | --- | --- | --- |
| 20114 | #1722 | `e7004c1606df2b989070b04b0d9782d258b74b11` | PASS | 0 | PASS refused |
| 20340 | #1723 | `556ddbcd36cafee7bfe2f3340fefa1b624969bf4` | PASS | 0 | PASS refused |
| 20429 | #1724 | `4200faac35e7e88bfc742cec5a1f7a0898b25f9e` | PASS | 0 | PASS refused |
| 20543 | #1727 | `fafcc9eca8dcfabe1a8a3ef15e9795c66ce0b2be` | PASS | 0 | PASS refused |
| 20612 | #1726 | `4de10fdf0c922b1d55fa22e543d3385d92febfcc` | PASS | 0 | PASS refused |
| 20632 | #1728 | `7be9685e89dd5166f3ec650cb994cc5619006d07` | PASS | 0 | PASS refused |
| 20856 | #1730 | `141c143006a38fc7f82643e41a06b89aecc4acf0` | PASS | 0 | PASS refused |
| 20934 | #1725 | `431a7384e78a7565b8a36c8616f58335d007118e` | FAIL | — | FAIL |
| 20954 | #1735 | `e45a892ac9aff9ac1c356957ab7db6bab58ec805` | PASS | 0 | PASS refused |
| 21021 | #1737 | `3a66879a9e6b3580fd797ad3e9e801e4a525b38f` | FAIL | — | FAIL |
| 21146 | #1725 | `e0b0cc5311be0a23416ac54b8ffed5b68c890764` | PASS | 0 | PASS refused |
| 21239 | #1697 | `592c265dd3bf74a73165b0db27dfe3b5fbd5b6cc` | PASS | 0 | PASS refused |
| 21252 | #1740 | `038512d621edc5e68abf2ad91db5a50d97e80a50` | FAIL | — | FAIL |
| 21517 | #1746 | `f295bc8d3f4fb4701ee6ca62167721b77476d209` | PASS | 0 | PASS refused |
| 21753 | #1754 | `59826e59fbbd5ce04c4cc1772e711cdaf30d9040` | PASS | 0 | PASS refused |
| 21934 | #1756 | `0446f2535265f3966213f138475b3d4a20b6159c` | PASS | 0 | PASS refused |
| 21999 | #1743 | `41241f2437b4006d060106aaa8a22fca152fd9d9` | FAIL | — | FAIL |
| 22138 | #1761 | `2253ab936264bad16ee9bac3dc47e8ef3574e3f4` | PASS | 0 | PASS refused |
| 22328 | #1764 | `7d05c95a1a9cb08dbf1a24ee587d7e1aa68f4e08` | PASS | 0 | PASS refused |
| 22355 | #1765 | `f20c3104e01bdc6bd667e8e0dd9f1bd0ad96569b` | FAIL | — | FAIL |

The focused test accepts a passing record for the reviewed head and checks the same lane entry point with an uncited reply and a later cited reply.
