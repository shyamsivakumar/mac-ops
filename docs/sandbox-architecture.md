# Best-in-Class Sandbox & Credential Isolation Architecture

Reference architecture for `mac-ops` (`Shyams-M4` macOS 27.2.1, `shyams-m1`, and ACP subscription runners), complementing the live host inventory in [agent-isolation.md](agent-isolation.md).

## 1. What the Best Production Coding-Agent Harnesses Do

Across production agent systems (Devin, Amp Orbs, Codex Cloud, Cursor Cloud Agents, Stripe Minions), four invariants hold:

1. **Separate the Execution Plane from the Credential Plane ("Zero Secrets in Sandbox").**
   Agents never hold personal Keychain access, `~/.ssh`, `.env.production`, or broad `gh` tokens inside their execution environment. Instead, a host-side credential-injecting HTTP/Git/gh proxy or broker attaches short-lived, single-repo, branch-scoped capabilities only to approved outbound operations.
2. **Pure Builder, Trusted Committer (Unifying Bypass/Yolo with Safety).**
   Agents run in full bypass/yolo inside a hard kernel or VM boundary rather than relying on user-space bash regex hooks across five different agent CLIs. The host Coordinator verifies diffs, checks, and tests, and owns `git push`, PR creation, and merge.
3. **Workload-Matched Kernel/VM Boundaries + Default-Deny Egress.**
   - **Linux / Python / TypeScript / Web workloads:** Ephemeral per-task microVM or rootless container (Firecracker, Apple `Virtualization.framework` via macOS 27 native `container`, or Colima/Docker `--cap-drop=ALL`), single-worktree bind mount, and default-deny networking routed through an allowlist egress proxy that blocks `localhost` (`herdr-core`, `t3mcp`), home LAN, and Tailscale peers.
   - **macOS / Xcode / iOS Simulator workloads:** Dedicated non-admin UID + per-worktree Seatbelt (`sandbox-exec`) fence for fast local builds, or ephemeral APFS-cloned macOS VMs via **Tart** (`cirruslabs/tart` on `Virtualization.framework`, ~3–5s clone boot, full Xcode/Simulator, zero host visibility).
4. **Snapshot-and-Extract Output.**
   Pull only verified git commits or diffs out of the sandbox and discard the ephemeral filesystem after each run.

## 2. Three-Phase Architecture for Shyam's Stack

| Phase | Target Workloads | Mechanism | Blast Radius Blocked | Subscription Login Fit | Cost / Rollout |
| --- | --- | --- | --- | --- | --- |
| **Phase 1** | All local `Shyams-M4` ACP builders & gates (`#2214`) | Non-admin `agent-builder` UID + `chmod 700` Shyam dirs + `core_runner.sandbox_profile(allow_checkout_write=True, allow_git_exec=True)` + Coordinator-owned `git push` / `gh` | Blocks Keychain (`INV-1`), `~/.ssh` (`INV-2`), Arc/Dia profiles (`INV-3`), personal `gh` (`INV-4`), sibling `~/Code` & `.env*` (`INV-5`/`6`/`7`), and `admin` / `herdr-core` sockets (`INV-0`/`A4`) | High: `agent-builder` holds dedicated subscription CLI auth (`claude`, `antigravity`, `cursor`) isolated from Shyam's UID | **$0**, ~2–3h after Shyam's OS-user approval |
| **Phase 2** | Linux repos (`SRW`, `scrapers`, `FFBT`, `llmwiki`) | Ephemeral per-task Linux container/microVM (macOS 27 `container` or Colima/Docker `--cap-drop=ALL`) + single-worktree mount + allowlist egress proxy | Adds kernel/VM boundary between builders, stops builder-to-builder cross-reads, and blocks `localhost`/LAN/Tailscale egress | Medium-High: pass scoped OAuth/session mount or host-side auth proxy only (no raw API keys or personal tokens) | **$0** on M4 (`docker-desktop` / `Virtualization.framework`) |
| **Phase 3** | iOS/Xcode repos on `shyams-m1` (`CineJar`, `STS`, `OPN`, `RCP`, `CTL`, `TNR`) | Ephemeral APFS-cloned macOS VMs via Tart (`Virtualization.framework`) | Full macOS kernel + TCC + Keychain isolation even for untrusted builds and Simulator runs | High: pre-baked VM base image with Xcode + scoped builder auth | **$0** software (needs `shyams-m1` disk cleanup per `docs/m1-ci-box.md`) |

## 3. Coordinator & ACP Integration Contract

- **Builder-mode Seatbelt fence (shipped, opt-in):** [coordinator/tools/core_runner.py](../coordinator/tools/core_runner.py) `sandbox_profile(scratch, home, allow_checkout_write=True, allow_git_exec=True)` locks writes to the assigned worktree, keeps `~/.ssh`/`.aws`/`.git-credentials`/`.netrc`/`gh` read-denied, and blocks `gh` and `ssh` execution.
- **No personal `gh` or push authority in builders:** Once `#2214` (ACP adapter) and `#2215` (post-gate tamper check) land, wrap ACP child processes under `agent-builder` + `sandbox_profile(...)` and move branch push / PR creation to the Coordinator host plane.
- **Negative-control verification before enabling:** Every phase must pass automated denial probes (reading `~/.ssh`, querying `login.keychain-db`, writing outside the worktree, and reaching `herdr-core` / LAN / Tailscale) before routing live tickets through it. For Layer 2 builder Seatbelt verification, `python3 scripts/isolation_probe.py` serves as the paired canary negative-control gate: it runs paired unsandboxed-vs-sandboxed probes over synthetic temp canaries (so missing setup fails as `VACUOUS` rather than passing silently) and verifies secret env stripping.

## 4. Approval Gates

Nothing changes on the live host without Shyam's explicit approval (`docs/agent-isolation.md` §4): creating `agent-builder` and running `chmod 700` on `~/Code`/`~/.t3`, provisioning a repo-scoped GitHub App/token, changing firewall/Tailscale egress rules (with 5-minute rollback timer), or reclaiming disk on `shyams-m1`.
