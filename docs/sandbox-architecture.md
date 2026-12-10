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
| **Phase 1 (live)** | All local `Shyams-M4` ACP builders & gates (`#2214`) | Non-admin `agent-builder` (`uid=502`) + `chmod 700` Shyam dirs + single Seatbelt + transport wrapper [scripts/agent-builder-exec](../scripts/agent-builder-exec) (`/usr/local/libexec/agent-builder-exec`) + `coord` TS harness (`coord acp-serve`) + `git bundle` (`--bundle-in`/`--bundle-out`) handoff + Coordinator-owned `git push` / `gh` | Blocks Keychain (`INV-1`), `~/.ssh` (`INV-2`), Arc/Dia profiles (`INV-3`), personal `gh` (`INV-4`), sibling `~/Code` & `.env*` (`INV-5`/`6`/`7`), `admin` / `herdr-core` sockets (`INV-0`/`A4`), `uid=502->501` `.git/config` escalation, `localhost` egress, and non-443/53 ports | High: `agent-builder` holds dedicated subscription CLI auth (`claude`, `antigravity`, `cursor`) isolated from Shyam's UID | **$0**, live on `Shyams-M4` |
| **Phase 2** | Linux repos (`SRW`, `scrapers`, `FFBT`, `llmwiki`) | Ephemeral per-task Linux container/microVM (macOS 27 `container` or Colima/Docker `--cap-drop=ALL`) + single-worktree mount + allowlist egress proxy | Adds kernel/VM boundary between builders, stops builder-to-builder cross-reads, and blocks `localhost`/LAN/Tailscale egress | Medium-High: pass scoped OAuth/session mount or host-side auth proxy only (no raw API keys or personal tokens) | **$0** on M4 (`docker-desktop` / `Virtualization.framework`) |
| **Phase 3** | iOS/Xcode repos on `shyams-m1` (`CineJar`, `STS`, `OPN`, `RCP`, `CTL`, `TNR`) | Ephemeral APFS-cloned macOS VMs via Tart (`Virtualization.framework`) | Full macOS kernel + TCC + Keychain isolation even for untrusted builds and Simulator runs | High: pre-baked VM base image with Xcode + scoped builder auth | **$0** software (needs `shyams-m1` disk cleanup per `docs/m1-ci-box.md`) |

## 3. Coordinator & ACP Integration Contract

- **Single Seatbelt + transport wrapper (`scripts/agent-builder-exec`, installed at `/usr/local/libexec/agent-builder-exec`):**
  - Invoked by the TypeScript `coord` harness ([coordinator/core-ts/src/sandbox.ts](../coordinator/core-ts/src/sandbox.ts), [coordinator/core-ts/src/acp.ts](../coordinator/core-ts/src/acp.ts), `coord acp-serve`) via `sudo -n -u agent-builder -H /usr/local/libexec/agent-builder-exec` (spawned with `cwd: "/"` so `0700` host directories never fail `getcwd`).
  - Uses fd 3 (`3<<'PYEOF'`) for the embedded Python policy runner so ACP JSON-RPC stdin passes straight through to the sandboxed agent process.
  - Validates canonical non-symlink `--worktree` under `/Users/agent-builder/worktrees` and `--scratch` under `/Users/agent-builder/scratch`, strips secret env vars (`SECRET_ENV_RE`), sets `HOME=/Users/agent-builder`, `TMPDIR=<scratch>`, and `CLAUDE_CODE_TMPDIR=<scratch>`, and passes `COORDINATOR_ROLE=gate` only when `--role gate` is explicitly requested.
  - Locks writes to scratch + worktree (or scratch-only via `--no-checkout-write` for gate/review jobs), blocks reads from `/Users/shyamsivakumar`, `/private/tmp`, `/private/var/folders`, and credential paths (`.ssh`, `.git-credentials`, `.netrc`, `.config/gh`, `.aws`), and denies `gh`/`ssh` exec (plus `git` with `--no-git-exec`).
  - Supports `--kill <pid>` (used by `killAgentPid`) to terminate only `agent-builder`-owned processes/process groups cleanly on finish or supervisor restart.
- **`git bundle` handoff (`--bundle-in` / `--bundle-out`) & no personal `gh` in builders:**
  - The host Coordinator (`uid=501`) streams commits into `/Users/agent-builder/worktrees/...` via `--bundle-in --worktree <p> [--branch <name>]` and extracts commits back via `--bundle-out <base> --worktree <p>` without sharing a host `.git` directory—eliminating `uid=502 -> uid=501` `.git/config` escalation.
  - `coord tamper-check` (`coordinator/core-ts/src/tamper.ts`) verifies clean delivery and branch-push/PR creation remain strictly on the Coordinator host plane.
- **Seatbelt network egress & macOS CIDR limits:**
  - Seatbelt enforces `(deny network-outbound (remote ip "*:*"))` and `(allow network-outbound (remote tcp "*:443") (remote udp "*:53") (remote tcp "*:53"))`, blocking `localhost` (`herdr-core`, `t3mcp`, local services), RFC1918 LAN, and Tailscale on all non-443/53 outbound ports while allowing external HTTPS `:443` and DNS `:53`.
  - **macOS Seatbelt CIDR/localhost limitation:** macOS `sandbox-exec` rejects CIDR ranges (`10.0.0.0/8`, `192.168.0.0/16`, `100.64.0.0/10`) in `remote ip`, and `(deny network-outbound (remote ip "localhost:*"))` placed after `allow *:443` matches external IPs too on macOS 27. Consequently, blocking TCP `:443` specifically to localhost/LAN/Tailscale peers requires a host `pf` anchor (`user agent-builder`) or Phase 2 container/VM egress proxy.
- **Negative-control verification (`coord probe` + `scripts/isolation_probe.py`):**
  - `coord probe` ([coordinator/core-ts/src/sandbox.ts](../coordinator/core-ts/src/sandbox.ts) `runIsolationProbes` + `checkHostIsolation`) and `python3 scripts/isolation_probe.py` run paired unsandboxed-vs-sandboxed negative-control probes over synthetic canaries (failing as `VACUOUS` if an unsandboxed baseline fails, never passing silently): `worktree_write_allow`, `outside_write_deny`, `secret_canary_read_deny`, `gh_ssh_exec_deny`, `localhost_egress_deny`, `lan_tailscale_egress_deny`, `stdin_passthrough_fd3`, and `env_secret_strip`.

## 4. Approval Gates

Nothing changes on the live host without Shyam's explicit approval (`docs/agent-isolation.md` §4): creating `agent-builder` and running `chmod 700` on `~/Code`/`~/.t3`, provisioning a repo-scoped GitHub App/token, changing firewall/Tailscale egress rules (with 5-minute rollback timer), or reclaiming disk on `shyams-m1`.
