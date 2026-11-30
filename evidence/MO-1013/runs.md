# MO-1013 (P3) — Audit Run Log

## Audited Snapshot
- Pinned `origin/main` SHA: `efbfdd468b4751f4c36594f1d0a394dda85884b2`
- Files touched: `evidence/MO-1013/probe.py`, `evidence/MO-1013/audit.md`, `evidence/MO-1013/runs.md` (0 runtime code files changed).

## Commands Run & Verbatim Outputs

### 1. Generate `audit.md` and verify deterministic reproducibility
```text
$ python3 evidence/MO-1013/probe.py > evidence/MO-1013/audit.md
$ python3 evidence/MO-1013/probe.py > /tmp/a.md && diff /tmp/a.md evidence/MO-1013/audit.md && echo "REPRODUCIBLE_DIFF_EMPTY"
REPRODUCIBLE_DIFF_EMPTY
```

### 2. Summary counts from `evidence/MO-1013/audit.md`
```text
- **Rules/probes evaluated**: `48`
- **Matching cases denied/asked as expected (primary guards)**: `33`
- **Allowed cases (nearby allowed + documented exceptions) allowed (primary guards)**: `15`
- **`rule absent`**: `1`
- **`unverified`**: `3`
```

### 3. Lint and scope-only verification
```text
$ ruff check evidence/MO-1013/probe.py
All checks passed!

$ git diff --name-only origin/main...HEAD
evidence/MO-1013/audit.md
evidence/MO-1013/probe.py
evidence/MO-1013/runs.md
```

## Safety Attestation
- Every probe command was passed as data to `runtime/agents/deny-merge-guard.py` (`decide` / `decide_tool`), rendered `runtime/agents/deny-guard.ts` (through `bun` against a temporary audit log), and `coordinator/pi/extensions/coordinator.ts` (`checkBash` and `tool_call` through `bun`).
- Zero `git`, `gh`, `gcloud`, `bq`, `heroku`, `curl`, or `rm` commands were executed as probes, and `~/.local/state/mac-ops/deny-audit.jsonl` was untouched.
