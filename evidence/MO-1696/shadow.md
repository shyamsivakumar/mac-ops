# MO-1696 shadow: old vs new cell verdicts against #1620 (gate trust B), 2026-12-03

```
R1a #1648: old refuse (7 cells) | new refuse (no function claim)
R1b1 #1662: old refuse (7 cells) | new refuse (no function claim)
R2d #1653: old refuse (2 cells) | new allow
R2e1 #1664: old refuse (2 cells) | new allow
R2e2 #1665: old refuse (1 cells) | new refuse (no function claim)
R2f2a #1669: old refuse (5 cells) | new refuse (no function claim)
R2f2b #1670: old refuse (1 cells) | new refuse (no function claim)
R2g #1654: old refuse (7 cells) | new allow
R3a #1655: old refuse (7 cells) | new allow
R3c #1657: old refuse (7 cells) | new refuse (no function claim)
M4 #1634: old refuse (2 cells) | new allow
M6 #1635: old refuse (10 cells) | new allow
M8 #1633: old refuse (6 cells) | new allow
M9 #1632: old refuse (2 cells) | new allow
M15a #1641: old refuse (4 cells) | new allow
M17b #1638: old refuse (7 cells) | new allow
M18 #1640: old refuse (8 cells) | new allow
M3a #1643: old refuse (8 cells) | new allow
would free 12 of 18; allowed pairs sharing a function or file: 0
```

Safety check in the same run: for each allowed pair, claims._overlap over both scopes (evidence and tests excluded) found 0 shared functions and 0 shared whole files.
