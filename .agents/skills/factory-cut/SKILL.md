---
name: factory-cut
description: Cut a spec, plan, or oversized PR into <= 150-line, <= 3-file tickets and open them with `coord ticket open`.
---

# Factory Cut

Slice any large spec, plan, or PR into small, dependency-ordered tickets before opening issues.

## Slicing Rules

1. **Read the source:** For an existing PR, inspect `gh pr view <n> -R <owner/repo> --json files,headRefOid` and `gh pr diff <n> -R <owner/repo>`.
2. **Enforce size caps:** Keep each ticket to `<= 150` code lines (additions + deletions, aiming for `<= 120` so review fixes fit) across `<= 3` code files.
   - Exclude docs, `*.md`, `evidence/`, `fixtures/`, and test-only proof fixtures from the code cap when sizing.
   - Split large files by cohesive function group, ordering pure helpers and state owners before wiring.
3. **Short design check:** For each behavior slice, identify the owning module/state store, the exact files to change, invariants to preserve, and failure paths (bad input, partial failure, mid-wait state change).
4. **Clear acceptance and verification:** Specify exact acceptance criteria and a local check or test command (`coord check`, `bun test`, or repo-specific check) that verifies the behavior. No GitHub Actions or Woodpecker CI workflows, ever.
5. **Chain dependencies:** List `Blocked by: #<number>` with real issue numbers in dependency order so slices touching the same file never race.

## Ticket Body Outline

Keep each ticket body focused and concise:

- **Goal & Context:** Why this slice exists and the source spec/PR/files.
- **Scope (`In` / `Out`):** Exact target files (`<= 3` code files, `<= 150` code lines) and explicit non-goals.
- **Blocked by:** `#<number>` or `Nothing.`
- **Acceptance & Verification:** Concrete behavior checks and the local test/check command (`docs/conventions.md`).

## Opening Tickets

Preview each ticket with `--dry-run`, then run without `--dry-run` in dependency order:

```sh
coord ticket open \
  --repo <owner/repo> \
  --title "<title>" \
  --body-file <file> \
  --labels stage:todo,type:<type>,priority:<n> \
  --dry-run
```

`coord ticket open` is a thin wrapper over `gh issue create`: verify size caps, file lists, and dependency numbers yourself before removing `--dry-run`.
