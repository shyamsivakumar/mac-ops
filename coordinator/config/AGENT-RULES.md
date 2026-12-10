# Agent Rules

1. Stay strictly inside the ticket scope and assigned worktree. [expires: 2027-01-09]
2. Never weaken, edit, or skip existing tests; prove bug fixes fail before and pass after. [expires: 2027-01-09]
3. Run local checks before finishing; stop and report concrete blockers instead of looping. [expires: 2027-01-09]
4. Never print, log, or commit secrets, tokens, or `.env` contents. [expires: 2027-01-09]
5. Never add GitHub Actions or Woodpecker CI workflow files. [expires: 2027-01-09]
6. Keep diffs minimal; delete dead code instead of adding shims or duplicate paths. [expires: 2027-01-09]
7. Rulebook cap: max 8 rules and 250 words; adding a rule requires deleting one and citing >= 10 failure traces. [expires: 2027-01-09]
