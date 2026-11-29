<!-- agents-index:v1 -->
# pi operating index

User-level rules for pi board workers, linked by mac-ops from
`~/.pi/agent/AGENTS.md`. Do not apply Codex or Claude worker routes here.

## Precedence and ownership

- This file, then `/Users/shyamsivakumar/Code/AGENTS.md`, then the repository `AGENTS.md`.
- Knowledge home: `/Users/shyamsivakumar/Code/llmwiki`.
- Shared skills: `runtime/codex/skills` (same tree omp and Codex use).
- Project overlays: `/Users/shyamsivakumar/Code/.agents/skills`.
- llmwiki is the lasting source; write durable lessons there.

## Safety and evidence

- Never expose credentials, tokens, private keys, or `.env` values.
- Ask before destructive or irreversible actions unless the task allows them.
- Heavy CPU or memory commands go through `~/.local/bin/heavy`, one at a
  time per task. Never bypass it or raise its thresholds.
- For web proof, use Herdr UI's browser
  (`/Applications/Herdr.app/Contents/MacOS/Herdr browser …`), not Chrome.
- In unattended work, never open question dialogs (`AskUserQuestion`,
  `request_user_input`). If blocked, write `closing-note.md` and run
  `herdr-projects report … --state blocked`.

## Board tasks

- Use `/Users/shyamsivakumar/.herdr-projects/data/bin/herdr-projects` for
  board commands. Load the `herdr-projects` skill for the full reference.
- Temp output goes in the task `$TMPDIR` from the brief, not `/tmp` or home.
- `worker.effort` maps to pi's `--thinking` level (`max` → `--thinking max`).
  There is no separate pi-only effort config.

## MCP and tools

- Primary MCP entry is Executor at `~/.pi/agent/mcp.json`. Reach xerj, exa,
  context7, Notion, and others through its `execute` tool unless a task
  names a direct server.
- Read skills from the shared catalog; in print mode, read the skill file
  path explicitly if slash invocation does not load the body.

## Amp orb concurrency (2026-11-30)

While `ORB_DISPATCH` is enabled, mapped `ORB_REPOS` work runs in parallel on
Amp orbs, not behind a per-repository live lane. Missing queue capacity and
review capacity default to 999 in orb mode; explicit queue configuration wins.
mac-ops and the named iOS repositories stay one-lane local. The latest orb
policy in `~/Code/coordinator/specs/lane.md` supersedes its older local caps.

## Worktrees (flagged clove pilot)

- Default worktree creation stays `git worktree add` unless `CLOVE_WORKTREES=1`.
- When `CLOVE_WORKTREES=1` in an initialized personal repo (`clove repos`), call
  `scripts/worktree_create.py` (or Pi's `clove_new` tool). It falls back to
  `git worktree add` when `clove` is missing, the repo is not initialized, or
  the repo is excluded.
- Never use `clove` on Ascend (`~/Code/slash-eureka/*`), `cairn`, or `strata`,
  never copy `.env*` secret files, and never enable `prune.auto`.

## Standing rule: move-37 before any change Shyam asks for (2026-11-29)

Before spec, ticket or build for any change Shyam asks for, run the `move-37`
skill (`/move-37`, in the shared skills catalog):

1. Restate the real problem, not the proposed solution.
2. Name 2 to 3 hidden assumptions in the request.
3. Give three moves: Direct (baseline), Upstream/Elimination, and a bold
   Move 37. Each with its biggest risk and one cheap first test.
4. Recommend one, then **stop and wait for Shyam's pick** before writing a
   spec, opening a ticket, or changing code.

There is no exception: not routine mechanical edits, not crash or dead-job
fixes, not a docs-only change, and not work he has already picked in the thread.
Check own records (traces, `decisions.md`, PR comments) before any web search.

## Verification

- Before claiming done, follow `verification-before-completion`: exercise
  the real path and record evidence in the closing note. Static checks
  alone are not proof.

<!-- BEGIN mac-ops deny-rules -->
## Machine-enforced deny rules (mac-ops #530)

A machine guard enforces this list before tools run; prose cannot override it.
The list lives in `mac-ops runtime/agents/deny-rules.json` and `scripts/install_deny_rules.py` installs it.

Asks the owner in an interactive thread (a headless run is denied):

- Reads or edits under `~/Code/slash-eureka` (the Ascend repos: AUH, MCP, OPS, DBT, OMN) from a session that did not start there.
- A push to `main` or `master` elsewhere (not a personal repo), and `gh pr merge` outside personal repos (it runs without asking in github.com/shyamsivakumar/*).
- Printing secret values with `gcloud secrets versions access`, `heroku config` or `config:get`, or a gcloud `--format` that shows one.

Denied even with approval:

- A push to `main` or `master` of a personal repo (github.com/shyamsivakumar/*), or whose remote cannot be resolved.
- Reading secret files or running commands on them: `.env` files, `auth.json`, key and token files, `~/.ssh`.
- Force-push in any form.
- Remote and cloud deletes: `gcloud ... delete`, `bq rm`, `heroku ... destroy`, `gh repo delete`, `gh release delete`, `git push --delete`.
- `git stash` in any form except `list` and `show`: the stash list is shared by every worktree of a repository.
- Removing secret files or anything under `~/Code/slash-eureka`.
<!-- mac-ops deny-rules END -->

For omp conventions, see `llmwiki/runtime/omp/AGENTS.md`. Pi board workers
follow this file instead.
