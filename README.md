# mac-ops

TypeScript coordinator harness (`coord`) and `uid=502` Seatbelt/`pf` isolation for unattended coding agents on macOS.

## Architecture: 6-File `coord` Harness

All runtime code lives in 6 modules under `coordinator/core-ts/src/` (Effect v4 + TypeScript):

| Module | Responsibility |
| --- | --- |
| `state.ts` | Event-sourced JSONL journal (`v2`), Effect `Schema` events, expiring leases, `foldState`, and git/process helpers |
| `sandbox.ts` | `uid=502` (`agent-builder`) Seatbelt/`pf` command builder, `git bundle` handoff, load headroom check, isolation probes, ACP supervisor |
| `gate.ts` | Blind cross-vendor quotes-only gate (`buildBlindGatePrompt`, `decideGate`), `AGENT-RULES.md` cap/TTL check, `finding_rules.json` grep check, UI manifest & `runCheckSuite` |
| `improve.ts` | Scrubbed JSONL session trace analyzer (`analyzeSession`), daily scorecards (`scoreDay`), outlier-gated improvement planner (`planImprovements`) |
| `loop.ts` | 3-stage `runTick` pipeline (leases/load -> pure builder -> host check + blind gate + merge/1-fix/decision), `installCoordinator`, `runTicketCli` |
| `cli.ts` | `coord` CLI subcommand dispatcher |

## CLI Commands

```sh
coord status                                        # Folded leases, runs, verdicts, open decisions
coord tick [--dry-run] [--json] [--journal <p>]     # Run one 3-stage tick (admit, check, blind gate, merge)
coord acp-serve [--state-dir <p>] [--config <p>]    # ACP supervisor managing uid=502 builder/gate workers
coord check [--full] [--dry-run] [--json]           # Local CI: workflows, finding rules, rulebook cap, tsc, bun test
coord score                                         # Daily merges, latency, and per-PR effort scorecards
coord improve                                       # Analyze JSONL traces; emit proposals only at >= 10 outliers
coord probe                                         # Paired unsandboxed-vs-sandboxed uid=502 negative-control probes
coord install [--dry-run] [--verify]                # Stage release to ~/.local/lib/coordinator, link coord, write plists
coord ticket <list|open|close>                      # Minimal gh ticket wrapper
coord ui-evidence <record|verify>                   # SHA-pinned screenshot manifests for type:ui PRs
coord version                                       # Print coord version
```

## `uid=502` Sandbox & Credential Isolation

Builders and gate reviewers run as the non-admin `agent-builder` user (`uid=502`) rather than Shyam's `uid=501` account:

- **Execution fence (`scripts/agent-builder-exec`):** Installed at `/usr/local/libexec/agent-builder-exec`. Strips secret env vars, restricts writes to `/Users/agent-builder/{worktrees,scratch}` (or scratch-only with `--no-checkout-write`), and denies reads to `/Users/shyamsivakumar`, Keychain, `~/.ssh`, browser profiles, `.env*`, and `gh`/`ssh` exec.
- **Network egress (`scripts/agent-builder-pf.conf`):** Seatbelt permits only outbound `:443` and `:53`; the host `pf` anchor (`scripts/install-agent-builder-pf.sh`, rollback via `scripts/host-isolation-rollback.sh`) blocks `:443`/`:53` to loopback, RFC1918 LAN, link-local, ULA, and Tailscale CGNAT (`100.64.0.0/10`) for `uid=502`.
- **Pure Builder, Trusted Committer:** Builders get only the ticket, `coordinator/config/AGENT-RULES.md`, and repo-local `.agents/skills/*/SKILL.md`. Commits enter and leave `uid=502` worktrees solely via `git bundle` (`--bundle-in`/`--bundle-out`); the host `uid=501` Coordinator owns checks, `git push`, PRs, and merges.
- **Verification:** `coord probe` and `python3 scripts/isolation_probe.py` run paired negative-control probes that fail closed (`VACUOUS`) if an unsandboxed baseline fails.

## Verification & Development

```sh
cd coordinator/core-ts
bun run typecheck
bun test
coord check --full
```

- **CI policy:** Agent checks only (`coord check`); GitHub Actions and Woodpecker workflows are banned.
- **Rulebook:** `coordinator/config/AGENT-RULES.md` is capped at `<= 8` rules and `<= 250` words, each with a 30-day `[expires: YYYY-MM-DD]` TTL.

## Docs

- [How we build](docs/conventions.md)
- [Sandbox architecture](docs/sandbox-architecture.md)
- [Agent isolation inventory](docs/agent-isolation.md)
- [UI visual gate](docs/ui-visual-gate.md)
- [Governor & controller evals](docs/evals.md)
