# MO-2251 proof: antigravity disabled + `coord auth` CLI

Proof command (from `coordinator/core-ts`):

    bun test test/acp_tamper.test.ts test/shell.test.ts

Run with bun 1.4.5 and `bun install --frozen-lockfile`.

## Red: base `eb41340` (main after #2250), branch tests

`acp_runners.json`, `src/acp.ts` and `src/cli.ts` were restored to `eb41340`. The test files are from the branch.

```
error: expect(received).toBe(expected)
Expected: 0
Received: 1
(fail) status_line, decision_queue, and coord learn CLI > coord auth status/setup/login --dry-run exposes interactive harness auth flows [0.30ms]
error: expect(received).toBe(expected)
Expected: false
Received: true
(fail) acp.ts registry, config resolution, isolation & launch command > loads coordinator/config/acp_runners.json with claude, codex, and cursor enabled (antigravity disabled) and expands ~ paths [0.23ms]
 24 pass
 2 fail
Ran 26 tests across 2 files. [3.15s]
```

## Green: branch `b60d67c`

```
 26 pass
 0 fail
 303 expect() calls
Ran 26 tests across 2 files. [2.90s]
```

## Fast check

```
$ bun run typecheck
$ bun run tsc --noEmit
exit 0
```
