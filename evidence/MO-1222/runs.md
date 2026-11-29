# Proof runs for #1222 (MO-1403)

Re-cut piece of #1221 (source head e0e0f2d1); one workflow, four steps, line spans computed from the AST of `coordinator/bin/coordq` on origin/main.

## Red (origin/main)
`HQFlow gatekeep workflow missing` (exit 1)

## Green (branch)
`HQFlow gatekeep map OK`. The index and default resolve to `pr-gatekeep-review`; the re-cut branch is a leaf; scope comes before proof on the continuing branch.

## Schema
`npx --yes hqflow@0.8.0 validate --root . --json` -> `"valid": true`, `"issues": []`.

## Cross-check with close_evidence (coordinator/overnight/selftest.py)
`close_evidence` covers an out-of-scope file and a PR head that moves during the checks. The `verify-ticket-scope` step describes both refusals (out-of-scope file, moved head; candidate stops for this pass). `verify-head-proof` says a failed required proof stops review for that head.

`hqflow init` side files (`.codehq/SKILL.md`, `.gitignore` runtime line) are out of this ticket's scope and were left out.
