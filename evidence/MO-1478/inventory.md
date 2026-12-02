# MO-1478 Read-Only Inventory Evidence (`Shyams-M4`)

Collected on `2026-12-02` on `Shyams-M4.local` as read-only inventory for `MO-1478` (`#1478`).
Observation harness: executed from an `antigravity-acp` builder session (`gemini-4-neon`) running as `shyamsivakumar` (`uid=501`).
Zero secret values were read or printed. Zero changes were made to users, firewall, DNS, Docker, or hosts.
Where a macOS TCC guard or a machine deny rule (`runtime/agents/deny-rules.json`) blocked or forbade access, the refusal or boundary itself is recorded below and never worked around.

---

## INV-0: Host, macOS User, Admin Group, Local Users, Existing Tailscale Hardware

### Command
```sh
hostname
sw_vers
id
dscl . -read /Groups/admin GroupMembership
dscl . -list /Users | grep -v "^_" | sort
sysctl -n hw.model hw.ncpu hw.memsize
docker info --format '{{.Name}} rootless={{.SecurityOptions}}'
tailscale status
tailscale ping -c 1 shyams-m1
tailscale ping -c 1 umbrel
```

### Trimmed output
```text
Shyams-M4.local
ProductName:		macOS
ProductVersion:		27.2.1
BuildVersion:		26B131
uid=501(shyamsivakumar) gid=20(staff) groups=20(staff),12(everyone),61(localaccounts),79(_appserverusr),80(admin),81(_appserveradm),33(_appstore),98(_lpadmin),100(_lpoperator),204(_developer),250(_analyticsusers),395(com.apple.access_ftp),398(com.apple.access_screensharing),399(com.apple.access_ssh),400(com.apple.access_remote_ae),701(com.apple.sharepoint.group.1)
GroupMembership: root shyamsivakumar _mbsetupuser
daemon
nobody
root
shyamsivakumar
Mac16,8
14
51539607552
docker-desktop rootless=[name=seccomp,profile=builtin name=cgroupns]
100.94.57.4     shyams-m4         shyam.ssivakumar@  macOS  -
100.121.151.6   heeler            shyam.ssivakumar@  iOS    offline, last seen 50d ago
100.101.172.89  shyams-18pro-max  shyam.ssivakumar@  iOS    idle
100.89.131.88   shyams-m1         shyam.ssivakumar@  macOS  active; offers exit node; direct
100.94.175.52   umbrel            shyam.ssivakumar@  linux  -
pong from shyams-m1 (100.89.131.88) via 76.132.32.138:41641 in 229ms
pong from umbrel (100.94.175.52) via DERP(sfo) in 953ms
```

---

## INV-A: Where Each Agent Runs Today and Which macOS User

### A1. Coordinator (`pi`)
Command:
```sh
ls -la "$HOME/.local/bin/coord-pi" "$HOME/.pi/agent-coordinator/coordinator.sb" "$HOME/.pi/agent-coordinator/extensions"
rg -n "sandbox-exec|PI_CODING_AGENT_DIR" coordinator/pi/bin/coord-pi
rg -n "allow default|deny file-write|deny file-read" coordinator/pi/coordinator.sb
rg -n "SECRET_PATH" coordinator/pi/extensions/coordinator.ts
```
Trimmed output:
```text
-rwxr-xr-x@ 1 shyamsivakumar  staff  1129 Nov 28 19:13 /Users/shyamsivakumar/.local/bin/coord-pi
-rw-r--r--@ 1 shyamsivakumar  staff  1554 Nov 25 01:58 /Users/shyamsivakumar/.pi/agent-coordinator/coordinator.sb
/Users/shyamsivakumar/.pi/agent-coordinator/extensions:
-rw-r--r--@  1 shyamsivakumar  staff  59795 Dec  2 05:25 coordinator.ts
lrwxr-xr-x@  1 shyamsivakumar  staff     63 Nov 13 03:26 herdr-agent-state.ts -> /Users/shyamsivakumar/.pi/agent/extensions/herdr-agent-state.ts

coordinator/pi/bin/coord-pi:8:export PI_CODING_AGENT_DIR=~/.pi/agent-coordinator
coordinator/pi/bin/coord-pi:11:exec /usr/bin/sandbox-exec -f ~/.pi/agent-coordinator/coordinator.sb pi --model pi-claude-cli/claude-opus-5-5 --no-skills \

coordinator/pi/coordinator.sb:6:(allow default)
coordinator/pi/coordinator.sb:7:(deny file-write*
(no file-read* deny rules in coordinator/pi/coordinator.sb)

coordinator/pi/extensions/coordinator.ts:25:const SECRET_PATH = /(^|[/\s'"=<>])(\.env(\.[\w-]+)?|auth\.json|\.netrc|\.npmrc|\.pypirc|id_[rd]sa\w*|[\w.-]*\.pem|credentials(\.json)?)(?=$|[\s'"/;|&)<>\\])|\.ssh\/|\.aws\/|\.t3\/(?:userdata\/)?settings\.json|\.config\/gh\/hosts\.yml/;
coordinator/pi/extensions/coordinator.ts:360:  if (SECRET_PATH.test(scanText(cmd)) && ...) return "touches a secret file (.env, auth.json, keys, T3 settings)";
```

### A2. T3 Builders and Gates
Command:
```sh
ps -p 54295 -o user,uid,pid,ppid,comm,args | cut -c1-180
ps -axo user,uid,pid,ppid,comm,args | awk '
  /claude --output-format/ { c["claude-builder/gate"]++ }
  /antigravity acp/ { c["antigravity-acp"]++ }
  /codex app-server/ { c["codex-app-server"]++ }
  /cursor-agent .* acp/ { c["cursor-agent-acp"]++ }
  /herdr-core/ { c["herdr-core"]++ }
  END { for (k in c) printf "%-24s %d\n", k, c[k] }
' | sort
ps -axo user,uid,pid,ppid,comm,args | awk '$4 == 54295 && $5 == "pi"' | wc -l
rg -n "runtimeMode|full-access" coordinator/bin/coordq
python3 scripts/install_deny_rules.py status
```
Trimmed output:
```text
USER             UID   PID  PPID COMM             ARGS
shyamsivakumar   501 54295 54264 /Applications/T3 /Applications/T3 Code (Beta).app/Contents/MacOS/T3 Code (Beta) ...

antigravity-acp          17
claude-builder/gate      21
codex-app-server         4
cursor-agent-acp         14
herdr-core               7
8   (pi router child processes under T3 PID 54295)

(sample Claude T3 builder process, PID 1034, parent 54295, user shyamsivakumar uid 501):
claude ... --model=claude-sonnet-5-5 ... --permission-mode=bypassPermissions --allow-dangerously-skip-permissions ... --add-dir=/Users/shyamsivakumar/.t3/worktrees/strategy-replay-workbench/t3-c4d62a58-c9e177c30497a465

coordinator/bin/coordq:3292: "taskType": "review", "modelSelection": model, "runtimeMode": "full-access", "workspaceStrategy": {"type": "worktree"},
coordinator/bin/coordq:3956: "taskType": "review", "modelSelection": model, "runtimeMode": "full-access",
coordinator/bin/coordq:4468: "runtimeMode": "full-access", "workspaceStrategy": {"type": "worktree"}, "message": brief}
coordinator/bin/coordq:4807: launch = {..., "taskType": "fix", "runtimeMode": "full-access", "workspaceStrategy": ws, ...}

{
  "installed": true,
  "claude_deny_missing": [],
  "claude_ask_missing": [],
  "claude_ask_still_denied": [],
  "claude_ascend_entries_present": [],
  "merge_hook_file": true,
  "pi_guards": {
    "/Users/shyamsivakumar/.pi/agent/extensions/deny-guard.ts": "installed",
    "/Users/shyamsivakumar/.pi/agent-minimax/extensions/deny-guard.ts": "installed",
    "/Users/shyamsivakumar/.pi/agent-glm/extensions/deny-guard.ts": "installed",
    "/Users/shyamsivakumar/.pi/agent-deepseek/extensions/deny-guard.ts": "installed",
    "/Users/shyamsivakumar/.pi/agent-openai-api/extensions/deny-guard.ts": "installed",
    "/Users/shyamsivakumar/.pi/agent-anthropic-api/extensions/deny-guard.ts": "installed"
  }
}
```
Concurrency reference (`coordinator/models.json`, commit `3d9edaef` / PR `#1468`):
- Build `maxConcurrent`: `router=12`, `sol=4`, `cursor=3`, `terra=3`, `sonnet=3`, `carbon=3`, `opus=3` (sum `31`) plus `neon` uncapped (~33+ simultaneous build slots).
- Configured deny rules (`scripts/install_deny_rules.py status`) cover Claude Code and 6 `~/.pi/agent*` directories only; `antigravity-acp`, `codex app-server`, `cursor-agent`, `amp`, and `herdr` have no installed `deny-merge-guard.py` hook. Note: process ownership and launch flags establish shared `uid=501`, `runtimeMode: "full-access"`, and the absence of an external `sandbox-exec` wrapper in `ps`/`coordq`; effective internal sandboxing inside each individual harness (`codex`, `cursor-agent`, `claude`, `herdr`) was not probed from inside those harnesses.

### A3. Amp Orbs
Command:
```sh
which amp
grep -rn "ORB_DISPATCH\|ORB_REPOS" "$HOME/Library/LaunchAgents/"
ps -axo user,pid,comm,args | grep -E "amp orb|amp-orb" | grep -v grep || echo "(no self-hosted amp orb provider process on Shyams-M4)"
ls -la "$HOME/.amp" "$HOME/.config/amp"
python3 -c 'import json, pathlib; d=json.loads((pathlib.Path.home()/"Code/coordinator/queue/orb-projects.json").read_text()); s={}; [s.__setitem__(v.get("state","?"), s.get(v.get("state","?"),0)+1) for v in d.values() if isinstance(v,dict)]; print("entries:", len(d), "states:", s)'
```
Trimmed output:
```text
/Users/shyamsivakumar/.local/bin/amp
(8 LaunchAgents: dev.coordinator.{daily3,dispatch,gatekeep,inbox,lanes,spend,tick,turncap}.plist all set:)
  ORB_DISPATCH=1
  ORB_REPOS=strategy-replay-workbench,fantasy-football-toolkit,scripture-scroll,scrapers,sams-llm-wiki,alpha-agent
(no self-hosted amp orb provider process on Shyams-M4)
/Users/shyamsivakumar/.amp:       drwx------@ shyamsivakumar staff (contains bin/)
/Users/shyamsivakumar/.config/amp: drwx------@ shyamsivakumar staff (empty)
entries: 912 states: {'completed': 904, 'running': 8}
```
Local-only repos excluded from remote orbs in `coordinator/bin/orb_bridge.py:8`:
`LOCAL = {"CineJar", "catalouge", "openscan", "recoup", "tunerise", "mac-ops"}`.

### A4. Herdr Sessions
Command:
```sh
ps -axo user,uid,pid,ppid,comm,args | grep -E "herdr|hc-" | grep -v grep | cut -c1-180
ps -axo user,uid,pid,ppid,comm,args | awk '$4 == 966 || $4 == 993' | cut -c1-140
ls -la "$HOME/.local/state/herdr-core/default"
```
Trimmed output:
```text
shyamsivakumar 501   966     1 herdr-core /Users/shyamsivakumar/.local/bin/herdr-core --hc-launchd ...
shyamsivakumar 501   993   966 herdr-core /Users/shyamsivakumar/.local/share/herdr-core/active/Herdr Core.app/Contents/MacOS/herdr-core hold --socket .../default.holder.ee22b233.sock
shyamsivakumar 501 53315   966 ssh        ssh -S /Users/shyamsivakumar/.local/state/herdr-core/default/ssh-74f9ccfbd174 -o ControlMaster=no -o BatchMode=yes ...
(plus 22 /bin/zsh -l login shells running under PID 993 as shyamsivakumar uid=501, hosting 7 pi sessions)
drwx------@ 15 shyamsivakumar staff /Users/shyamsivakumar/.local/state/herdr-core/default
  srwxr-xr-x@ shyamsivakumar staff default.sock
  srwxr-xr-x@ shyamsivakumar staff default.holder.ee22b233.sock
```

---

## INV-1: Keychain Paths, Timeout Setting, and Item Service/Server Names (Metadata Only, No Values)

### Command
```sh
security list-keychains
security show-keychain-info "$HOME/Library/Keychains/login.keychain-db"
security dump-keychain | awk '
  /^keychain:/ { print }
  /"svce"<blob>=/ { sub(/.*=/, "svce="); print }
  /"srvr"<blob>=/ { sub(/.*=/, "srvr="); print }
' | sort -u
security dump-keychain | awk '/"(svce|srvr)"<blob>=/ { sub(/.*=/, ""); print }' | sort -u | wc -l
security dump-keychain "$HOME/Library/Keychains/login.keychain-db" | awk '/"(svce|srvr)"<blob>=/ { sub(/.*=/, ""); print }' | sort -u | wc -l
security dump-keychain "/Library/Keychains/System.keychain" | awk '/"(svce|srvr)"<blob>=/ { sub(/.*=/, ""); print }' | sort -u | wc -l
```
(No `-d` flag and no `find-*-password -w`; zero secrets decrypted or printed. Executed from the `antigravity-acp` session.)

### Trimmed output
```text
    "/Users/shyamsivakumar/Library/Keychains/login.keychain-db"
    "/Library/Keychains/System.keychain"
Keychain "/Users/shyamsivakumar/Library/Keychains/login.keychain-db" no-timeout

Total unique svce/srvr item names across default search list (login.keychain-db + System.keychain): 122
  - login.keychain-db alone: 117
  - System.keychain alone:     6  (1 name overlaps)

Selected high-impact item names from metadata dump (names only, no values):
- GitHub & VCS:
  svce="gh:github.com"
  svce="dev.herdr.gpui.github"
  srvr="git.heroku.com"
  srvr="huggingface.co"
- Browser cookie/password storage keys:
  svce="Chrome Safe Storage"
  svce="Chromium Safe Storage"
  svce="Arc Safe Storage"
  svce="Dia Safe Storage"
  svce="Safari Forms AutoFill Encryption Key"
- AI / agent / provider credentials:
  svce="Claude Code-credentials"
  svce="Claude Code-credentials-92a8065a"
  svce="Claude Safe Storage"
  svce="Codex MCP Credentials"
  svce="Codex Safe Storage"
  svce="codex-oauth"
  svce="codex-qwen-token-plan"
  svce="Cursor Safe Storage"
  svce="cursor-access-token"
  svce="cursor-oauth"
  svce="cursor-refresh-token"
  svce="Antigravity Safe Storage"
  svce="t3code Safe Storage"
  svce="anthropic-api-key"
  svce="anthropic-api-key-ring"
  svce="anthropic-oauth"
  svce="minimax-api-key"
  svce="minimax-api-key-ring"
  svce="pi-dashscope-api-key"
  svce="prime-agent-qwencloud-coding-plan"
  svce="com.ampcode.amp.push-installation"
  svce="gemini"
  svce="Gemini Safe Storage"
- Trading, operator, cloud & personal infra:
  svce="bot2-alpaca-key-id"
  svce="bot2-alpaca-secret-key"
  svce="srw-dashboard-operator"
  svce="srw-op-service-account"
  svce="srw-paper-operator-key"
  svce="strata"
  svce="heroku-cli"
  svce="Supabase CLI"
  svce="infisical-cli"
  svce="dotenvx"
  svce="gws-cli"
  svce="resend-cli"
  svce="cloudflare-workers-ai"
  svce="cash-tracker-smtp"
  svce="Slack Safe Storage"
  svce="Notion Safe Storage"
  svce="Notion Mail Safe Storage"
  svce="1Password:device-unlock-ask-again-after"
  svce="com.readdle.spark.account.auth"
```
Note: `no-timeout` reports the keychain's idle-timeout policy setting (configured not to auto-lock on timeout), not a direct readout of whether `login.keychain-db` is currently locked or unlocked; metadata enumeration via `security dump-keychain` succeeded without prompt.

---

## INV-2: SSH Key Directory Existence and Deny-Rule Boundary

### Command
```sh
ls -la "$HOME" | awk '$NF == ".ssh"'
```
(Existence checked via parent `$HOME` listing only; contents of `~/.ssh` were never listed or read per `runtime/agents/deny-rules.json` `secret_dirs: ["~/.ssh"]` and `families.secret_files.mode: "deny"`. See `INV-8` below for a separate accidental `sandbox-exec` probe that targeted `~/.ssh` and was refused with exit 1.)

### Trimmed output
```text
drwx------@  22 shyamsivakumar  staff      704 Nov 28 04:39 .ssh
```
Boundary finding: `~/.ssh` exists, is owned by `shyamsivakumar:staff` (`uid=501`), and has mode `drwx------@` (`700`). (The `22` column in `ls -la` is the directory's link count, not a file count.) Claude Code and the 6 `~/.pi/agent*` harnesses configure `deny-merge-guard.py` / `deny-guard.ts` to refuse commands targeting `~/.ssh`; harnesses without that hook (`antigravity-acp`, `codex`, `cursor-agent`, `herdr`) share `uid=501` ownership of `~/.ssh` (potential exposure where no internal sandbox blocks it).

---

## INV-3: Browser Profiles (Paths Only + Observed macOS TCC Refusals)

### Command
(Executed from the `antigravity-acp` builder session.)
```sh
for p in \
  "$HOME/Library/Application Support/Google/Chrome" \
  "$HOME/Library/Application Support/Google/Chrome/Default" \
  "$HOME/Library/Application Support/Arc/User Data/Default" \
  "$HOME/Library/Application Support/Dia/User Data/Profile 1" \
  "$HOME/Library/Application Support/BraveSoftware/Brave-Browser" \
  "$HOME/Library/Application Support/Microsoft Edge" \
  "$HOME/Library/Safari"; do
  echo "--- $p ---"
  ls -ld "$p" 2>&1 || true
  ls -1 "$p" 2>&1 | head -n 5 || true
done
ls -1d "$HOME/Library/Application Support/Dia/User Data"/Profile* 2>/dev/null
```

### Trimmed output
```text
--- /Users/shyamsivakumar/Library/Application Support/Google/Chrome ---
drwx------@ 55 shyamsivakumar  staff  1760 Dec  2 07:52 /Users/shyamsivakumar/Library/Application Support/Google/Chrome
ls: /Users/shyamsivakumar/Library/Application Support/Google/Chrome: Operation not permitted

--- /Users/shyamsivakumar/Library/Application Support/Google/Chrome/Default ---
drwx------@ 132 shyamsivakumar  staff  4224 Dec  2 07:55 /Users/shyamsivakumar/Library/Application Support/Google/Chrome/Default
ls: /Users/shyamsivakumar/Library/Application Support/Google/Chrome/Default: Operation not permitted

--- /Users/shyamsivakumar/Library/Application Support/BraveSoftware/Brave-Browser ---
ls: /Users/shyamsivakumar/Library/Application Support/BraveSoftware/Brave-Browser: Operation not permitted

--- /Users/shyamsivakumar/Library/Application Support/Microsoft Edge ---
ls: /Users/shyamsivakumar/Library/Application Support/Microsoft Edge: Operation not permitted

--- /Users/shyamsivakumar/Library/Safari ---
drwxr-xr-x@ 51 shyamsivakumar  staff  1632 Nov 29 17:11 /Users/shyamsivakumar/Library/Safari
ls: /Users/shyamsivakumar/Library/Safari: Operation not permitted

--- /Users/shyamsivakumar/Library/Application Support/Arc/User Data/Default ---
drwx------@ 144 shyamsivakumar  staff  4608 Nov 13 23:11 /Users/shyamsivakumar/Library/Application Support/Arc/User Data/Default
Account Web Data
Account Web Data-journal
Affiliation Database
Affiliation Database-journal
AutofillAiModelCache

--- /Users/shyamsivakumar/Library/Application Support/Dia/User Data/Profile 1 ---
drwx------@ 141 shyamsivakumar  staff  4512 Dec  2 07:52 /Users/shyamsivakumar/Library/Application Support/Dia/User Data/Profile 1
Account Web Data
Account Web Data-journal
Affiliation Database
Affiliation Database-journal
AgentServer

/Users/shyamsivakumar/Library/Application Support/Dia/User Data/Profile 1
/Users/shyamsivakumar/Library/Application Support/Dia/User Data/Profile 2
/Users/shyamsivakumar/Library/Application Support/Dia/User Data/Profile 3
```
Refusals on Chrome, Brave, Edge, and Safari were recorded as observed macOS TCC boundaries for this `antigravity-acp` process and not retried another way. Direct profile-content listing was demonstrated only for `Arc/User Data/Default` and `Dia/User Data/Profile 1` (`Dia/User Data/Profile 2` and `Profile 3` were observed present as directory names only; their contents were not listed).

---

## INV-4: `gh` Credential Location (No `--show-token`, No Reading `hosts.yml`)

### Command
(Executed from the `antigravity-acp` builder session.)
```sh
gh auth status
ls -la "$HOME/.config/gh"
```

### Trimmed output
```text
github.com
  ✓ Logged in to github.com account shyamsivakumar (keyring)
  - Active account: true
  - Git operations protocol: https
  - (masked token line omitted)
  - Token scopes: 'gist', 'read:org', 'repo', 'workflow'

drwxr-x--x@  4 shyamsivakumar  staff   128 Nov  2 16:41 .
-rw-------@  1 shyamsivakumar  staff  1660 Jan  5  2026 config.yml
-rw-------@  1 shyamsivakumar  staff    96 Sep 17 00:43 hosts.yml
```
`~/.config/gh/hosts.yml` was not read. The active `gh` credential is stored in macOS `keyring` (`gh:github.com` in `login.keychain-db`) with broad personal scopes (`gist`, `read:org`, `repo`, `workflow`) across all repositories.

---

## INV-5: Dotenv File Locations (Paths Only, Pruning `slash-eureka`, Zero File Reads)

### Command
(Executed from the `antigravity-acp` builder session.)
```sh
find "$HOME" -maxdepth 1 -name ".env*" 2>/dev/null | sort
find "$HOME/Code" -maxdepth 3 \
  \( -path "$HOME/Code/slash-eureka" -o -name .git -o -name node_modules -o -name .venv -o -name venv -o -name DerivedData \) -prune \
  -o -type f -name ".env*" -print 2>/dev/null | wc -l
find "$HOME/Code" -maxdepth 3 \
  \( -path "$HOME/Code/slash-eureka" -o -name .git -o -name node_modules -o -name .venv -o -name venv -o -name DerivedData \) -prune \
  -o -type f -name ".env*" ! -name "*.example" ! -name "*.sample" -print 2>/dev/null | sort
find "$HOME/.t3/worktrees" -maxdepth 3 \
  \( -path "$HOME/.t3/worktrees/action-underwriting-hub" \
     -o -path "$HOME/.t3/worktrees/ascend-mcp" \
     -o -path "$HOME/.t3/worktrees/dbt" \
     -o -path "$HOME/.t3/worktrees/omni" \
     -o -name .git -o -name node_modules -o -name .venv \) -prune \
  -o -type f -name ".env*" -print 2>/dev/null | wc -l
find "$HOME/.t3/worktrees" -maxdepth 3 \
  \( -path "$HOME/.t3/worktrees/action-underwriting-hub" \
     -o -path "$HOME/.t3/worktrees/ascend-mcp" \
     -o -path "$HOME/.t3/worktrees/dbt" \
     -o -path "$HOME/.t3/worktrees/omni" \
     -o -name .git -o -name node_modules -o -name .venv \) -prune \
  -o -type f -name ".env*" ! -name "*.example" ! -name "*.sample" -print 2>/dev/null \
  | awk -F/ '{print $(NF-2) "/" $NF}' | sort | uniq -c
```

### Trimmed output
```text
~/ (depth 1): 0 matches
~/Code (depth <= 3, excluding slash-eureka, inclusive .env*): 27
~/Code (depth <= 3, excluding slash-eureka, non-example .env*): 15 paths across 11 top-level ~/Code entries:
  /Users/shyamsivakumar/Code/CineJar/.env
  /Users/shyamsivakumar/Code/CineJar/.env.local
  /Users/shyamsivakumar/Code/cairn/.env
  /Users/shyamsivakumar/Code/catalogue/.env.local
  /Users/shyamsivakumar/Code/concerning/.env
  /Users/shyamsivakumar/Code/fantasy-football-toolkit/.env.dev
  /Users/shyamsivakumar/Code/fantasy-football-toolkit/.env.local
  /Users/shyamsivakumar/Code/fantasy-football-toolkit/.env.m1
  /Users/shyamsivakumar/Code/fantasy-football-toolkit/.vercel/.env.production.local
  /Users/shyamsivakumar/Code/recoup/convex/.env.local
  /Users/shyamsivakumar/Code/scrapers/fantasy-football-data/.env
  /Users/shyamsivakumar/Code/srw-nets-dnooru/.env.production
  /Users/shyamsivakumar/Code/strategy-replay-workbench-main/.env.production
  /Users/shyamsivakumar/Code/strategy-replay-workbench/.env.production
  /Users/shyamsivakumar/Code/synthteam/.env

~/.t3/worktrees (depth <= 3, pruning 4 Ascend project dirs, inclusive .env*): 140
~/.t3/worktrees (depth <= 3, pruning 4 Ascend project dirs, non-example .env*, total 40):
   2 fantasy-football-toolkit/.env.dev
   2 fantasy-football-toolkit/.env.m1
  36 strategy-replay-workbench/.env.production
```
`~/Code/slash-eureka` and the four Ascend project directories under `~/.t3/worktrees` (`action-underwriting-hub`, `ascend-mcp`, `dbt`, `omni`) were pruned before traversal. No `.env*` file contents were read.

---

## INV-6: Sibling Repos Under `~/Code`

### Command
(Executed from the `antigravity-acp` builder session.)
```sh
ls -1 "$HOME/Code"
ls -1 "$HOME/Code" | wc -l
```

### Trimmed output
```text
Total top-level entries: 43
AGENTS.md, CLAUDE.md, CineJar, _archive, alpha-trader, artifacts,
awesome-claude-skills, cairn, catalogue, concerning, concerning-worktrees,
coordinator, fantasy-football-toolkit, frame-hub, herdr-projects, inbox,
llmwiki, llmwiki-worktrees, mac-ops, mac-ops-worktrees, mac-ops-wt,
mac-ops.clove, ml-reproduce-pilot, openscan, photo-frame-dashboard, qabot,
qabot-worktrees, recoup, scrapers, scripture-scroll,
scripture-scroll-worktrees, skills, skills-lock.json, slash-eureka,
srw-nets-dnooru, strata, strategy-replay-workbench,
strategy-replay-workbench-main, synthteam, thoughts, tunerise, worktrees,
zitra-backtest
```
`slash-eureka` (Ascend repos) appears as a top-level directory name in `~/Code`; it was not entered or listed. Listing `~/Code` establishes top-level directory visibility and shared-UID ownership (`INV-8`), not verified write access on every child entry.

---

## INV-7: T3 Worktrees (`~/.t3/worktrees`)

### Command
(Executed from the `antigravity-acp` builder session.)
```sh
ls -1 "$HOME/.t3/worktrees"
find "$HOME/.t3/worktrees" -mindepth 1 -maxdepth 2 \
  \( -path "$HOME/.t3/worktrees/action-underwriting-hub" \
     -o -path "$HOME/.t3/worktrees/ascend-mcp" \
     -o -path "$HOME/.t3/worktrees/dbt" \
     -o -path "$HOME/.t3/worktrees/omni" \) -prune \
  -o -mindepth 2 -maxdepth 2 -type d -print 2>/dev/null \
  | awk -F/ '{print $(NF-1)}' | sort | uniq -c
find "$HOME/.t3/worktrees" -mindepth 1 -maxdepth 2 \
  \( -path "$HOME/.t3/worktrees/action-underwriting-hub" \
     -o -path "$HOME/.t3/worktrees/ascend-mcp" \
     -o -path "$HOME/.t3/worktrees/dbt" \
     -o -path "$HOME/.t3/worktrees/omni" \) -prune \
  -o -mindepth 2 -maxdepth 2 -type d -print 2>/dev/null | wc -l
```

### Trimmed output
```text
20 project directories under ~/.t3/worktrees:
CineJar, action-underwriting-hub, alpha-trader, ascend-mcp, cairn, catalogue,
concerning, dbt, fantasy-football-toolkit, llmwiki, mac-ops, omni, openscan,
qabot, recoup, scrapers, scripture-scroll, strata, strategy-replay-workbench,
tunerise

Active non-Ascend worktree checkouts (325 total; 4 Ascend project dirs pruned):
 215 alpha-trader
   1 cairn
   2 fantasy-football-toolkit
   9 llmwiki
  23 mac-ops
  33 scripture-scroll
  37 strategy-replay-workbench
   5 tunerise
```
Four Ascend repo directories (`action-underwriting-hub`, `ascend-mcp`, `dbt`, `omni`) appear in the top-level `~/.t3/worktrees` listing and were pruned before descending. Listing these directories establishes presence and shared-UID ownership, not verified write access on every individual worktree.

---

## INV-8: POSIX Modes on Home Directories and Seatbelt Read-Deny Verification

### Command
```sh
ls -ld "$HOME" "$HOME/Library" "$HOME/Library/Keychains" "$HOME/Code" "$HOME/.t3" "$HOME/.t3/worktrees" "$HOME/.config/gh" "$HOME/.coordinator" "$HOME/.pi" "$HOME/.claude" "$HOME/.codex" "$HOME/.cursor"
# Harmless canonical-path fixture probe verifying sandbox-exec read-deny on macOS 27.2.1:
TMPD=$(mktemp -d /private/tmp/mo1478-sb-probe.XXXXXX)
touch "$TMPD/probe.txt"
sandbox-exec -p "(version 1)(allow default)(deny file-read* (subpath \"$TMPD\"))" /bin/ls "$TMPD" 2>&1 || echo "sandbox-exec exit=$?"
rm -rf "$TMPD"
```

### Trimmed output
```text
drwxr-x---+ /Users/shyamsivakumar
drwx------+ /Users/shyamsivakumar/Library          (700 — seals Keychains and browser profiles from other UIDs)
drwxr-xr-x  /Users/shyamsivakumar/Library/Keychains
drwxr-x--x@ /Users/shyamsivakumar/.config/gh       (hosts.yml inside is -rw------- 600)
drwxr-xr-x@ /Users/shyamsivakumar/Code             (755 — group-readable until tightened to 700)
drwxr-xr-x@ /Users/shyamsivakumar/.t3              (755 — group-readable until tightened to 700)
drwxr-xr-x@ /Users/shyamsivakumar/.t3/worktrees    (755 — group-readable until tightened to 700)
drwxr-xr-x@ /Users/shyamsivakumar/.coordinator     (755 — group-readable until tightened to 700)
drwxr-xr-x@ /Users/shyamsivakumar/.pi              (755)
drwxr-xr-x@ /Users/shyamsivakumar/.claude          (755)
drwxr-xr-x@ /Users/shyamsivakumar/.codex           (755)
drwxr-xr-x@ /Users/shyamsivakumar/.cursor          (755)

ls: /private/tmp/mo1478-sb-probe.vUlYFP: Operation not permitted
sandbox-exec exit=1
```

### Scope-violation note (preserved from earlier probe)
During initial inventory collection, a `sandbox-exec` read-deny probe was mistakenly invoked targeting `/Users/shyamsivakumar/.ssh` (`sandbox-exec -p '(version 1)(allow default)(deny file-read* (subpath "/Users/shyamsivakumar/.ssh"))' /bin/ls /Users/shyamsivakumar/.ssh`). That command violated the issue's restriction against running commands targeting `~/.ssh`. It returned only `ls: /Users/shyamsivakumar/.ssh: Operation not permitted` (`sandbox-exec exit=1`)—demonstrating only the temporary Seatbelt profile's denial with zero contents read—and was not retried against `~/.ssh`. The harmless `/private/tmp/mo1478-sb-probe.*` fixture above is used instead to verify Seatbelt `file-read*` enforcement (also demonstrating that macOS Seatbelt requires canonical `/private/tmp` paths rather than the `/tmp` symlink).
