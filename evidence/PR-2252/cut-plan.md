# Cut plan for PR #2252 (head 1d1434761000a0dd390d3ebfd56ad7b0dbae38dd)

Gatekeep routed this PR to re-cut: 23 code files, +2828/-8588 lines against the
150-line, 3-file cap. No in-place fix can make it fit, so this file plans the cut.
The `ticket open` tool and `gh` are not available in the fixer sandbox, so no
tickets were opened. Base: 73d040807f1ca3c327487a8a05d40a06155182c6.

## Changed code lines per file (additions + deletions)

| File | + | - | Total | Tickets at ~120 |
| --- | ---: | ---: | ---: | ---: |
| util.ts | 161 | 5 | 166 | 2 |
| acp.ts | 313 | 1234 | 1547 | 13 |
| tick.ts | 215 | 601 | 816 | 7 |
| behavioral.ts | 168 | 655 | 823 | 7 |
| ci.ts | 176 | 536 | 712 | 6 |
| sandbox.ts | 159 | 532 | 691 | 6 |
| self_heal.ts | 136 | 555 | 691 | 6 |
| ticket.ts | 123 | 560 | 683 | 6 |
| install.ts | 138 | 502 | 640 | 6 |
| heavy.ts | 77 | 457 | 534 | 5 |
| cli.ts | 156 | 374 | 530 | 5 |
| acp_delivery.ts | 95 | 409 | 504 | 5 |
| shell.ts | 143 | 356 | 499 | 5 |
| ui_evidence.ts | 68 | 300 | 368 | 4 |
| decision_queue.ts | 72 | 270 | 342 | 3 |
| tamper.ts | 73 | 230 | 303 | 3 |
| learn.ts | 54 | 241 | 295 | 3 |
| status_line.ts | 64 | 218 | 282 | 3 |
| service_proxy.ts | 44 | 114 | 158 | 2 |
| checkpoint.ts | 27 | 55 | 82 | 1 |
| medic.ts + journal.ts | 31 | 49 | 80 | 1 |
| package.json | 1 | 1 | 2 | rides with ticket 1 |

About 95 tickets in total.

## Order

1. `util.ts` part 1: `errMsg`, `sha256Hex`, `sleepMs`, `expandHome`, `isPidAlive`,
   `pushAll`, `REVIEW_KINDS`, `RUNNER_ALIASES`, `isGateKind`, `normalizeRunnerAlias`.
2. `util.ts` part 2: `readJsonRecordSync`, `atomicWriteSync`, `atomicWriteJsonSync`,
   `execCmd`/`execCmdBytes`, `listJournalFiles[Sync]`.
3. Then one chain per consumer file, split by function group. Each ticket switches
   one group to the shared helpers and drops its local copies. Once util.ts lands,
   the files do not depend on each other, so the chains can run in parallel.

## Behavior changes that need their own proof (not pure moves)

- `acp.ts` `resolveAcpConfigPath`: the old lookup order was `MAC_OPS_ROOT`, a cwd
  walk-up, then `~/Code/mac-ops`. The new code only calls `resolveRepoRoot()`.
  Proof: with `MAC_OPS_ROOT` set to a temp repo that holds `acp_runners.json`, the
  resolved path must be that file and not the bundled default.
- Review-job detection: the local `REVIEW_KINDS` set is replaced by
  `isGateKind(kind, taskType)`. Proof: gate, review, prereview, vote and one
  non-gate kind each classify the same as before.

## Open question for the owner

A ~95-ticket chain for a cleanup that is mostly deletions is costly. Confirm the cut
is wanted before opening it. The alternative is to drop this PR and land only
tickets 1-2 plus the two behavior changes above.
