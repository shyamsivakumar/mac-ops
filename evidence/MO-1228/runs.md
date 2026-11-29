# Proof runs for #1228 (MO-1407)

## Red (origin/main 2fc5db16)
`clove fallback hardening missing` (exit 1)

## Green (branch)
`python3 scripts/proof_clove_worktrees.py`: cases 1-4 plus
- PASS 6 clove_new_failed (fail): fake `clove new` exits 3 -> git-worktree fallback
- PASS 6 clove_new_failed (junk): fake `clove new` prints non-JSON -> git-worktree fallback (previously a traceback)
- PASS 7 path_requested: `--path` honored via git-worktree
`--live` case 5: real clove clone on mac-ops created and removed cleanly.

## Pi extension (Node harness)
Flag off: 0 tools, 0 clove calls. Repo whose remote is `.../cairn.git` under a non-excluded path: 0 tools, 0 clove calls. Enabled mac-ops: 3 tools; a tool call from a `slash-eureka` cwd is refused ("not enabled").
