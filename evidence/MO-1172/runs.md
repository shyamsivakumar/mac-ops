# MO-1381 (`#1172`) Proof Runs

## Red run (on `origin/main` `9008b5e7`)

Command: `grep -q 'Failure paths checked' coordinator/config/AGENT-RULES.md || { echo "no failure paths rule"; exit 1; }`

```text
no failure paths rule
exit=1
```

## Green run (on branch)

Command: `grep -q 'Failure paths checked' coordinator/config/AGENT-RULES.md || { echo "no failure paths rule"; exit 1; }`

```text
exit=0
```
