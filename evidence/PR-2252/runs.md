# PR #2252 fixer round 2 (on top of 534d2297c871e13578826718339ab3c9bf86fb4b)

## What changed

- `coordinator/core-ts/src/acp.ts` `resolveAcpConfigPath`: back to the base
  (73d0408) lookup order. `MAC_OPS_ROOT` is checked for
  `coordinator/config/acp_runners.json` directly, then a cwd walk-up for the same
  file, then `~/Code/mac-ops`, then the bundled default. It no longer goes through
  `resolveRepoRoot()`, which needs `tickets.json`.
- `coordinator/core-ts/test/acp_tamper.test.ts` (existing module, extended):
  - `MAC_OPS_ROOT with acp_runners.json but no tickets.json resolves to that file`
  - `isGateKind classifies kinds the same as the old REVIEW_KINDS check`: gate,
    review, prereview, vote, upper-case, build, fix, null, and taskType `review`.

## Proof command

    cd coordinator/core-ts && bun test test/acp_tamper.test.ts -t "MAC_OPS_ROOT with acp_runners|isGateKind classifies"

Expected: red on 534d229 for the `MAC_OPS_ROOT` test (it resolves to the cwd repo
or the bundled default), green on this head. The `isGateKind` test is an
equivalence check against the base logic, so it is green on both.

## Not run in this sandbox

- `bun` is not installed and `node_modules` is missing, so the proof command was
  **not run**. Red and green output still has to be captured on a host with bun.
- `scripts/mac_ops_fast_check.py` is not in this checkout, so the repo check was
  **not run**. No `Builder check: PASS` line is justified by this round.

## Still open: size cap

The 23-file refactor is still in the tree. Cutting it needs `ticket open`, which this
sandbox does not have, and the owner's answer to the question in `cut-plan.md`.
