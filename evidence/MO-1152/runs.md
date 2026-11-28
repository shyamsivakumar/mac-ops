# MO-1372 (`#1152`) Proof Runs

## Red run (on `origin/main` `d98eaa82`)

Command: exact proof script from `#1152` (6 blocked candidates + 1 unblocked candidate in the same repo, `o/r`).

```text
FAIL asked=[1, 2, 3, 4, 5]
exit 1
```

Matches expected red signature `^FAIL asked=\[1, 2, 3, 4, 5\]`.

## Green run (after patch)

Command: exact proof script from `#1152`.

```text
PASS asked=[1, 2, 3, 4, 5, 6, 7]
exit 0
```
