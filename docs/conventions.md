# How We Build Here

Conventions for the `mac-ops` `coord` TypeScript harness and supervised repos.

## Pure Builder + Trusted Committer

- **Pure Builder (`uid=502`):** Builders run in full bypass inside the non-admin `agent-builder` Seatbelt + `pf` sandbox (`scripts/agent-builder-exec`), isolated from Keychain, `~/.ssh`, host `~/Code` `.env*` files, personal `gh`, and host services.
- **Minimal Prompt:** Builders receive only ticket title/body, [AGENT-RULES.md](../coordinator/config/AGENT-RULES.md), and repo-local `.agents/skills/*/SKILL.md`. No `gh`, PR essays, or self-review ceremony.
- **Blocked Environment Escape Hatch (`BLOCKED_ENV:`):** If the sandbox, toolchain, or environment is broken and blocks progress, the builder stops without committing and emits `BLOCKED_ENV: <concrete reason>`, opening a `decision_opened` (`Needs-you`) card instead of burning retries.
- **Trusted Committer (`uid=501`):** The host Coordinator delivers commits via `git bundle` (`--bundle-in`/`--bundle-out`), runs checks on the host, and owns `git push`, PR creation, and merge.

## Blind Quotes-Only Gate

- **Cross-Vendor & Blind:** Gate reviewers run on a different vendor/thread than the builder and see ONLY:
  1. Ticket acceptance criteria
  2. `git diff`
  3. Verbatim host-run check command, exit code, and stdout/stderr
- **Zero Builder Prose:** Builder explanations, `Builder check:` claims, and prior-round comments are excluded.
- **Red Host Check Short-Circuit:** When the host check exits non-zero, `coord tick` skips the LLM gate call and routes directly to the single fix pass (or `decision_opened` after 1 fix round) with the verbatim check output.
- **Bounded Fix Loop:** On `FAIL`, allow at most 1 fixer pass with raw gate findings; a second failure opens a `decision_opened` (`Needs-you`) card.
- **UI Visual Gate:** `type:ui` tickets on `uiVisualGate: true` repos require SHA-pinned screenshots (`coord ui-evidence`) and `UI_VISUAL: PASS <head>`.

## 250-Word / 30-Day-Sunset Rulebook

- [AGENT-RULES.md](../coordinator/config/AGENT-RULES.md) holds only invariants the `uid=502` sandbox cannot enforce.
- **Hard Caps:** Max `8` numbered rules and `250` words total.
- **30-Day TTL:** Every rule ends with `[expires: YYYY-MM-DD]`; expired rules fail `coord check`.
- **1-In-1-Out:** Adding a rule requires deleting one and citing `>= 10` failure traces (`coord improve`).

## CI Is `coord check` Only

- No GitHub Actions (`.github/workflows/*`) or Woodpecker (`.woodpecker*`) files, ever.
- Run `coord check` locally before finishing: verifies zero CI workflows, `scripts/finding_rules.json` grep rules (`no-git-stash`, secret literals), `AGENT-RULES.md` cap/TTL/path refs, `tsc --noEmit`, and `bun test` (`--full` adds `coord probe`).
- Never use `git stash` (stash is shared across worktrees); commit work or use a scratch worktree.
- Never weaken or skip existing tests; prove bug fixes fail before and pass after.
- Keep diffs minimal and delete dead code rather than adding shims.
