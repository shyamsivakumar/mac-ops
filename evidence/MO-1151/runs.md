# MO-1371 (`#1151`) Proof Runs

## Red run (on `origin/main` `d98eaa82`)

Command: exact proof script from `#1151` (4 open PRs in `proof/repo`, fake `gh` sleeping 1s on `statuses`, `comments`, and `compare`).

```text
FAIL pr_reads=12.5 elapsed=12.9s order=[1, 2, 3, 4] rc=0
exit 1
```

Matches expected red signature `^FAIL pr_reads=1[0-9]`.

## Green run (on branch)

Command: exact proof script from `#1151`.

```text
PASS pr_reads=3.2 elapsed=3.6s order=[1, 2, 3, 4] rc=0
exit 0
```
