# Clove worktree pilot evidence (mac-ops)

Date: 2026-11-29
Host: macOS 27.2.1 (APFS, ASIF via `diskutil`), `clove` 0.1.33 (`/opt/homebrew/bin/clove`, CLI only; desktop cask and `clove service install` not installed; `prune.auto = false`).
Baseline commit: `69ae9585d3e621463f250259541f5d814782f258` (`origin/main`).

## Stage 0 vs Stage 1 benchmark (`mac-ops`)

| Metric | Stage 0: `git worktree add` | Stage 1: `clove new` #1 (warm spare) | Stage 1: `clove new` #2 (cold) |
|---|---:|---:|---:|
| Wall-clock time | 206.4 ms | 184.5 ms (`total_ms: 122.6 ms`) | 934.8 ms (`total_ms: 885.8 ms`) |
| Tree apparent size (`du -sk`) | 15,548 KB | 15,548 KB | 15,548 KB |
| APFS Data volume `df -k` delta | +16,608 KB | +1,172 KB | +2,312 KB |
| Clove own blocks (`own_bytes`) | n/a | 3,489,792 B (3.3 MB) | 3,424,256 B (3.3 MB) |
| `git status --porcelain` | clean | clean | clean |
| Secret-named files copied | 0 | 0 | 0 |

Notes:
- One-time `clove init --yes` on `mac-ops` built the golden ASIF image (`33M`) in `14.4s` (`create image 1.3s`, `mount 429ms`, `fetch 602ms`, `checkout 168ms`, `index 50ms`, `unmount 11.8s`).
- Both `~/.zshrc` shell-init and launchd background service prompts were declined (`n`).
- `~/.config/clove/config.toml` and repo `.clove.toml` set `copy = []` and `[prune] auto = false`. `clove -C ~/Code/mac-ops config get` confirmed `copy` is empty and `prune.auto` is `false` before `clove init`.
- `clove -C ~/Code/mac-ops doctor` exited `0` both before and while active clones were mounted (`disk images: ASIF via diskutil`, `state volume: APFS`, `golden: gen 1 at 69ae9585d3, fresh`, `spare clone: mounted, gen 1`).
- Throwaway clones were removed cleanly with `clove rm` (`1,695 ms` and `1,593 ms`), leaving `~/Code/mac-ops` clean on `main`.

## Stage 2 proof (flagged create path, default OFF)

Command: `python3 scripts/proof_clove_worktrees.py --live` (hermetic cases 1-4 run without `--live`)

```
PASS 1 flag_off: git-worktree flag_off
PASS 2 excluded (slash-eureka/demo-app): git-worktree excluded_repo
PASS 2 excluded (cairn): git-worktree excluded_repo
PASS 2 excluded (strata): git-worktree excluded_repo
PASS 3 repo_not_inited: git-worktree repo_not_inited
PASS 4 clove_missing: git-worktree clove_missing
PASS 5 clove_enabled: clove /Users/shyamsivakumar/Code/mac-ops.clove/clove-proof-on/mac-ops
```

Pi extension (`runtime/pi/extensions/clove.js`) verification (Node ESM harness):
- `CLOVE_WORKTREES` unset: 0 tools registered, 0 `clove` calls, no prompt hint.
- `CLOVE_WORKTREES=1` in `slash-eureka`, `cairn`, `strata`: 0 tools registered, 0 `clove` calls, no prompt hint.
- `CLOVE_WORKTREES=1` in un-inited repo: 0 tools registered, no prompt hint.
- `CLOVE_WORKTREES=1` in clove-inited `mac-ops`: registers `clove_new`, `clove_list`, `clove_remove` and appends opt-in hint.

Note on `scripts/remote_fast_check.sh`: left on `git worktree` per plan.

## Stage 3 check (T3 worktree hook)

Verified against installed `/Applications/T3 Code (Beta).app/Contents/Resources/app.asar` and `t3mcp schema t3_thread_launch`:
- `t3_thread_launch` `workspaceStrategy.type` accepts only `"root" | "existing_worktree" | "worktree"`.
- `GitWorkflowService.createWorktree` delegates directly to `gitManager.createWorktree` (running `git worktree add`).
- No custom worktree creation command or hook setting exists in T3.
- Per plan, T3 and `coordq` remain on `git worktree add` and no T3 internals were patched.

## Stage 4 (prune) dry run

`python3 scripts/worktree-cleaner/cleaner.py --dry-run --no-report` scanned 199 worktrees across 82 repos: 48 safe (all clean, pushed, no open PR; in mac-ops, alpha-trader, llmwiki, tunerise, fantasy-football-toolkit only), 151 held (16 dirty, 2 open PR, 9 PR not closed for head, 3 remote commit unverified, 147 rows in excluded repos). No row in Ascend, cairn, or strata was eligible. Removal goes through the existing cleaner's `--apply`, which removes only rows that pass every safety check.
