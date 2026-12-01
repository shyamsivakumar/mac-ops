# MO-1386 · Coordinator guard checks commands, not coordq/t3mcp payload prose, for deploy and infra rules

## Baseline red (on origin/main `1a6097d4`)
- `checkBash` in `coordinator/pi/extensions/coordinator.ts` ran only `DENY[0]` (git writes) and `GH_PR_RE` against `dispatchText(cmd)`, while running `DENY[6]` (hosting CLIs: `vercel`, `fly`, `flyctl`, `railway`, `netlify`, `heroku`, `wrangler`, `terraform`, `pulumi`, `alchemy`) and the remaining `DENY`/`checkRm`/`checkClobber` checks against raw `cmd`.
- A lone `coordq start '{"taskType": "rca", "message": "Read-only RCA: why did `vercel` deploy fail?"}'` was blocked with `"deploys and infra go through T3 threads under an approval"`.
- Single-quoted payloads containing bash escaped apostrophes (`'\''`) or `--flag='...'` did not match `dispatchText`'s `PLAIN` pattern.

## Change
- Updated `dispatchText` in `coordinator/pi/extensions/coordinator.ts` to allow bash-safe `'\''` escaped apostrophes inside single-quoted literals, `--flag='...'`, multiline single-quoted strings, and `~/.local/bin/` prefixes on lone `coordq` / `t3mcp` / `hc send` dispatches while still failing closed on double quotes, shell operators, command substitution, `#`, and trailing lines after heredocs.
- Updated `checkBash` to evaluate `DENY`, `checkRm`, and `checkClobber` against `dispatched` (leaving `SECRET_PATH` / `scanText(cmd)` unchanged).

## Round 1 -> Round 2 (Astra gate findings on `97ffbfb0`)
1. Preserved single-quoted `--no-verify`, `--admin`, `--force`, and `-f` tokens in `dispatchText` so quoting a forbidden flag cannot bypass `DENY[2]`.
2. Stripped trailing blank newlines after closing heredoc delimiters and single-line dispatch commands so benign commands ending in `EOF\n` pass while commands after `EOF\n` (e.g. `EOF\nvercel deploy\n`) remain blocked.

## Verification
- `python3 -m unittest -v tests.test_coordinator_guard_deploy_prose_proof tests.test_coordinator_guard_payload tests.test_coordinator_guard_pr_actions_proof tests.test_coordinator_guard_secret_proof` -> 12/12 OK (0.887s)
- `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1386/check-proof.md` -> see `evidence/MO-1386/check-proof.md`.
