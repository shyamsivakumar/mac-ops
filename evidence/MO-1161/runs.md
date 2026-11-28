# MO-1376 (`#1161`) Proof Runs

## Red run (on `origin/main` `9008b5e7`)

Command: `grep -q '^## Design pass' .agents/skills/factory-cut/SKILL.md || { echo "no design pass section"; exit 1; }`

```text
no design pass section
exit=1
```

## Green run (on branch)

Command: `grep -q '^## Design pass' .agents/skills/factory-cut/SKILL.md || { echo "no design pass section"; exit 1; }`

```text
exit=0
```
