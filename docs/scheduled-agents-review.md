# Scheduled Agents Review (MO-1394 / #1197)

Report-only audit of every scheduled `dev.coordinator.*` LaunchAgent and other scheduled scripts in `mac-ops` against the three reliability criteria from Anthropic's scheduled-agents guide:

1. **Rolling time windows vs explicit bookmarks** — does the job scan a moving window (`now - N`, "yesterday") that skips items after an outage instead of advancing a persisted watermark?
2. **Silent "nothing new" on read failure** — does an expired token, rate limit, corrupt state file, or failed `gh`/`t3mcp`/HTTP read return an empty result or exit cleanly without alerting?
3. **Duplicate posts, dropped posts, overspend, or over-privileged tokens** — can concurrent or retried runs post twice, drop an alert, run an unnecessary LLM turn, or execute read-only polls with a write-capable token?

No runtime code, plist, script, or schedule was modified in this slice (freeze under `loop/tick.md` §4b). Every installed `dev.coordinator.*.plist` in `~/Library/LaunchAgents/` was read and verified identical to `coordinator/launchd/*.plist` after expanding `@HOME@`. No secrets or token values were copied into this report.

---

## Summary Matrix

| Job | Schedule (installed) | Entry point | 1. Rolling window? | 2. Silent "nothing new"? | 3. Dup / drop / overspend / token scope? |
|---|---|---|---|---|---|
| `dev.coordinator.dispatch` | Every 30s (`RunAtLoad`) | `coordinator/bin/coordq` (`cmd_dispatch`) | Clean (queue state) | Minor (`refill` log-only) | **Race outside lock** (`coordq:2093-2100`); write-capable `gh`/T3 |
| `dev.coordinator.inbox` | Every 60s (`RunAtLoad`; `COORD_INBOX_SHADOW=1`) | `coordinator/bin/inbox_worker.py`, `inbox_poll.py` | Clean (DB rows) | **Yes** (`inbox_worker.py:189-196,212-217`, `inbox_poll.py:43-64,86-107`) | **100-PR truncation**; read-only poll uses full-write `gh` auth |
| `dev.coordinator.gatekeep` | Every 180s (`RunAtLoad`) | `coordinator/bin/coordq` (`cmd_gatekeep`) | Clean (head-SHA keyed) | **Partial** (silent floor skip `coordq:3464-3467`) | **Recut launches `full-access`** (`coordq:3522`); polling uses full-write `gh` |
| `dev.coordinator.lanes` | Every 180s | `coordinator/overnight/lane_driver.py` (`overnight shift`) | **Yes — 3-day window** (`lane_driver.py:1771-1786`) | Partial (200 open / 300 merged caps) | Write-capable `gh` shared across read + merge phases |
| `dev.coordinator.spend` | Every 600s (`RunAtLoad`) | `coordinator/bin/coordq` (`cmd_spend`) | Clean (cumulative receipts) | Clean (fails closed via `die`) | **No lock around interrupt** (`coordq:2248-2268`); stderr-only retry |
| `dev.coordinator.tick` | Every 1800s (600s kill) | `coordinator/pi/bin/coord-tick` | Clean (`started` mark when on) | **Yes** (`model_available` fails open `coord-tick:152-166`) | **Drops alerts** (`coord-tick:203-223`), **overspend** (`COORD_TICK_PRECHECK` unset in plist), **no 600s resume** |
| `dev.coordinator.daily3` | Daily 09:00 | `coordinator/evals/hillclimb/daily3.py` (`post`) | **Local date vs UTC `ts`** (`daily3.py:51-52,211`) | **Yes** (corrupt JSON/JSONL → `[]` `daily3.py:55-65,103-110`) | **No lock in `cmd_post`** (duplicate cards/rows `daily3.py:210-245`) |
| `dev.coordinator.turncap` | `KeepAlive` + `RunAtLoad` | `coordinator/overnight/turn_cap.py` | Clean (thread state) | **Yes** (`t3_thread_list` caught to stderr `turn_cap.py:193-197`) | **Non-atomic state write** (`turn_cap.py:53-55`), **unpaginated thread list** (`turn_cap.py:88-94`) |
| `com.shyam.session-traces-daily` | Daily 17:30 | `scripts/session-traces/daily.sh` | **Yes — rolling yesterday** (`daily.sh:20`) | Partial (file-only log, no alert) | Read-only local trace eval; no agent calls |
| `com.shyam.worktree-cleaner` / `worktree-scan` | Every 900s | `scripts/worktree-cleaner/daily.sh`, `cleaner.py` | Safe 24h idle guard (not cursor) | Clean (uses `gh_gateway`) | No agent calls; read-only `gh` lookup uses default `gh` auth |
| `com.shyam.mcp-reaper` (not installed) | Every 300s (repo plist) | `scripts/mcp_reaper.py` | Clean (process scan) | N/A | Local process cleanup only; no agent calls |

---

## Per-Job Audit

### 1. `dev.coordinator.dispatch` (every 30s)
- **Plist:** `coordinator/launchd/dev.coordinator.dispatch.plist` (matches installed `~/Library/LaunchAgents/dev.coordinator.dispatch.plist`).
- **Criteria 1 (Rolling window):** Clean. Operates on persisted queue records in `~/Code/coordinator/queue/`, not a lookback time window.
- **Criteria 2 (Silent "nothing new"):**
  - `coordinator/bin/coordq:2075` — `safe_refill` logs `refill failed: {e}` without raising an alarm or incrementing a failure counter. Failure mode: a persistently failing refill (e.g., broken `gh` auth or malformed config) silently stops filling slots while `dispatch` keeps exiting 0 every 30s. Smallest fix: count consecutive refill errors in queue state and raise an owner card after 3 failures.
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - `coordinator/bin/coordq:2086-2100` — `dispatch.last` is written non-atomically (`open(..., "w")`) before taking `Lock(False)`, and `flush_provider_blocks()`, `safe_refill(a)`, and `probe_one_block()` all run **after** the `with Lock(False)` block exits at line 2097. Failure mode: if `safe_refill` or `probe_one_block` takes >30s, the next launchd tick enters `cmd_dispatch`, acquires `Lock(False)`, drains, and launches a second overlapping `safe_refill` / `probe_one_block`, risking duplicate provider probes or concurrent refill work. Smallest fix: keep `flush_provider_blocks()`, `safe_refill(a)`, and `probe_one_block()` inside `with Lock(False)` and write `dispatch.last` via atomic temp-file + `os.replace`.

### 2. `dev.coordinator.inbox` (every 60s, `COORD_INBOX_SHADOW=1`)
- **Plist:** `coordinator/launchd/dev.coordinator.inbox.plist` (matches installed; `COORD_INBOX_POLL_EVERY=300`, `COORD_INBOX_SHADOW=1`).
- **Criteria 1 (Rolling window):** Clean on event replay (SQLite rows).
- **Criteria 2 (Silent "nothing new"):**
  - `coordinator/bin/inbox_worker.py:189-196,212-217` — `poll_due()` persists `last_poll = now` **before** `inbox_poll.poll_prs()` and `inbox_poll.poll_ci()` run, and `shadow_pass` catches `ApiBudgetExhausted` only to `print(..., file=sys.stderr)` before returning `dict(ZEROS)`. Failure mode: if the poll fails or hits the API floor, `last_poll` is already stamped, suppressing retries for the next `COORD_INBOX_POLL_EVERY` (300s) with zero journal event or alarm. Smallest fix: advance `last_poll` only after both `poll_prs` and `poll_ci` complete without raising, and emit a journal row on repeated poll failures.
  - `coordinator/bin/inbox_poll.py:43-64,86-107` — Per-repo `RuntimeError`/`ValueError`/`OSError`/`SubprocessError` from `gh pr list` or `gh api` is caught, printed to stderr, and `continue`d, returning `total = 0`. Failure mode: expired `gh` credentials or transient network errors look indistinguishable from "0 PR/CI changes" and never alert. Smallest fix: return `(total, errors)` from `poll_prs`/`poll_ci`, skip advancing `last_poll` when `errors` is non-empty, and emit a structured error row to the journal.
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - `coordinator/bin/inbox_poll.py:11,21-31` — Hard cap `LIMIT = 100` open PRs with no pagination (stderr notice only). Failure mode: if a repo exceeds 100 open PRs, older open PRs silently stop receiving inbox events. Smallest fix: paginate via `gh api --paginate` or cursor/ETag bookmarking.
  - `coordinator/bin/inbox_poll.py:22-24,76-77` — Read-only polling invokes `gh` under the default user token (which holds repo write/merge permissions). Failure mode: a compromised or buggy poll script has full write privileges even though it only reads PRs and commit statuses. Smallest fix: pass a dedicated read-only `GH_TOKEN` (public_repo/read-only PAT) for read-only pollers once token separation is adopted. (`COORD_INBOX_SHADOW=1` in `coordinator/launchd/dev.coordinator.inbox.plist:22-23` currently prevents live sends.)

### 3. `dev.coordinator.gatekeep` (every 180s)
- **Plist:** `coordinator/launchd/dev.coordinator.gatekeep.plist` (matches installed).
- **Criteria 1 (Rolling window):** Clean (keyed by exact `repo#pr:head_sha` in queue state).
- **Criteria 2 (Silent "nothing new"):**
  - `coordinator/bin/coordq:3464-3467` — When `min(remaining.values()) < FLOOR`, `cmd_gatekeep` logs one line to `gatekeep.log` and returns cleanly (`return`). Failure mode: if GitHub API quota stays below `FLOOR` for hours, no PR gets gated and no owner card or journal event is raised. Smallest fix: track consecutive floor-skip passes and emit an alarm/journal event after N consecutive skips (e.g. 5 passes = 15 minutes).
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - `coordinator/bin/coordq:3520-3524` — Oversized PR `recut` launches a T3 thread with `"runtimeMode": "full-access"` (`line 3522`). Failure mode: an unattended re-cut thread runs with full filesystem/exec permissions despite only needing to split tickets/PR plans. Smallest fix: change `recut` to a non-`full-access` mode matching the workspace policy (or require owner confirmation before launching full-access).
  - `coordinator/bin/coordq:3478` — Open-PR discovery and metadata reads use the shared write-capable `gh` auth. Smallest fix: isolate read-only `gh` calls under a read-only token when token separation is implemented.

### 4. `dev.coordinator.lanes` (every 180s)
- **Plist:** `coordinator/launchd/dev.coordinator.lanes.plist` (matches installed; runs `overnight shift`).
- **Criteria 1 (Rolling window):**
  - `coordinator/overnight/lane_driver.py:1771-1786` — `settle_merged_prs()` queries GitHub with a **rolling 3-day window** (`SETTLE_LOOKBACK_DAYS = 3`, `since = time.gmtime(time.time() - SETTLE_LOOKBACK_DAYS * 86400)`) and hard cap `SETTLE_PR_LIMIT = 300`, filtering `(pr.get("mergedAt") or "") < since`. Failure mode: if the Mac sleeps, is offline, or `dev.coordinator.lanes` is paused for >72 hours (or >300 PRs merge within 3 days), merged PRs fall outside the window and their linked tickets and threads are permanently skipped from settlement/closing. Smallest fix: persist a per-repo `last_settled_merged_at` bookmark in the lane ledger (back off by a small overlap like 5 minutes for clock skew, advance only after processing the page cleanly) and paginate past 300 results.
- **Criteria 2 (Silent "nothing new"):**
  - `coordinator/overnight/lane_driver.py:126,134-136` — `OPEN_PR_LIMIT = 200` is unpaginated with no warning if `len(rows) == OPEN_PR_LIMIT`; similarly `settle_merged_prs` at `1780-1782` only prints `SETTLE TRUNCATED` to stdout without raising an owner card. Failure mode: hitting either cap silently ignores older PRs. Smallest fix: paginate both queries or raise an owner card when `len(rows) == limit`.
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - `coordinator/overnight/lane_driver.py:134,1777` — All read-only board/PR scans share the same write-capable `gh` token used for merging and closing tickets. Smallest fix: separate read-only `gh` queries from write operations (`gh pr merge`, `ticket close`) using a read-only token for read passes.

### 5. `dev.coordinator.spend` (every 600s)
- **Plist:** `coordinator/launchd/dev.coordinator.spend.plist` (matches installed).
- **Criteria 1 (Rolling window):** Clean (reads cumulative per-ticket token costs from receipts + T3 DB and live thread `updatedAt`).
- **Criteria 2 (Silent "nothing new"):** Clean. `coordinator/bin/coordq:2227-2228,2239-2240` fails closed via `die(...)` if receipts/T3 DB are unreadable or `t3_thread_list` fails, and paginates `t3_thread_list` via `nextCursor` (`lines 2234-2245`).
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - `coordinator/bin/coordq:2246-2268` — `cmd_spend` reads `cardStops`, calls `t3_thread_interrupt`, and only acquires `Lock(True)` afterward (`line 2265`) to persist `cardStops`. Failure mode: if two `coordq spend` runs overlap (e.g., manual run during the 10-minute launchd tick), both can call `t3_thread_interrupt` on the same thread before `cardStops` is written; also interrupt errors at `2262-2264` only log to stderr with no journal row or alarm. Smallest fix: take a non-blocking spend lock (or check/mark under lock) before interrupting and emit a journal event if `t3_thread_interrupt` fails twice for the same thread.

### 6. `dev.coordinator.tick` (every 1800s, killed at 600s)
- **Plist:** `coordinator/launchd/dev.coordinator.tick.plist` (matches installed; `COORD_TICK_MODEL=morph/morph-dsv41flash`).
- **Criteria 1 (Rolling window):** Uses a persisted `started` bookmark when `COORD_TICK_PRECHECK=on` (`coordinator/pi/bin/coord-tick:404-418,446-450`), which is bookmark-based — **but disabled in the live plist** (see Criteria 3).
- **Criteria 2 (Silent "nothing new"):**
  - `coordinator/pi/bin/coord-tick:152-166` — `model_available()` returns `True` on `OSError`, on `TimeoutExpired`, and on empty stdout/stderr. Failure mode: when `pi` or the provider probe is broken or times out, `coord-tick` fails open and launches a full headless `pi` tick that then fails or wastes tokens instead of reporting `WAITING`. Smallest fix: return `False` (or a distinct probe-error exit) on `OSError`/timeout/empty probe output so the tick backs off cleanly and logs the failure.
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - **Dropped alerts:** `coordinator/pi/bin/coord-tick:203-223` — `deliver()` logs `alert not delivered, no live coordinator terminal` (line 210) or `alert not sent` (line 222) and returns `None`, leaving `main()` to exit 0. Failure mode: whenever the interactive coordinator terminal is closed or `hc send` fails, `ALERT:` lines from the tick are silently dropped into `tick.log` and never reach the owner board. Smallest fix: fall back to writing an owner card via `alarms.route_update` (or durable alert queue) when no live terminal exists or `hc send` fails.
  - **Overspend:** `coordinator/launchd/dev.coordinator.tick.plist:23-35` omits `COORD_TICK_PRECHECK=on`, so `skip_reason()` at `coordinator/pi/bin/coord-tick:405-406` always returns `None`. Failure mode: every 30 minutes, even when zero wake-class journal events occurred, `coord-tick` runs a full LLM turn on `morph/morph-dsv41flash`. Smallest fix: enable `COORD_TICK_PRECHECK=on` in the plist (in a post-freeze ticket) so quiet intervals skip LLM calls until `COORD_TICK_PRECHECK_CAP` (2h).
  - **Hard 600s kill with no checkpoint:** `coordinator/pi/bin/coord-tick:297-302` kills the process group after `TIMEOUT_S` (600s) and returns `124`. Failure mode: partial investigation work is lost and re-executed from scratch on the next tick (overspend). Smallest fix: tracked in #1194 (`MO-1391`, turn checkpointing).

### 7. `dev.coordinator.daily3` (daily 09:00)
- **Plist:** `coordinator/launchd/dev.coordinator.daily3.plist` (matches installed; runs `daily3.py post`).
- **Criteria 1 (Rolling window):**
  - `coordinator/evals/hillclimb/daily3.py:51-52,211,244` — `cmd_post` keys daily idempotency on local calendar date (`today = datetime.now().strftime("%Y-%m-%d")`) while `now()` writes UTC ISO timestamps (`ts`). Failure mode: DST/timezone shifts or running near midnight UTC vs local can disagree with downstream UTC readers; additionally if launchd misses the 09:00 window while the Mac is asleep, `daily3` is skipped or runs late depending on macOS wake coalescing. Smallest fix: store an explicit timezone-qualified day key (or UTC date consistently) and log missed/late runs.
- **Criteria 2 (Silent "nothing new"):**
  - `coordinator/evals/hillclimb/daily3.py:55-65,103-110,225-227` — `read_jsonl()` silently skips malformed JSON lines (`continue`) and returns `[]` if `BURST` is missing; `live_items()` catches `json.JSONDecodeError` on `DECISIONS` and returns `[]`. Failure mode: a corrupted `decisions.json` or `burst.jsonl` causes `cmd_post` to report `"nothing to ask; the inbox and the backlog hold no question with two options"` instead of flagging corrupt input. Smallest fix: raise an explicit parse error when `DECISIONS` or `BURST` contains malformed JSON rather than treating parse failure as empty input.
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - `coordinator/evals/hillclimb/daily3.py:210-246` — `cmd_post` checks `any(r.get("posted") == today ...)` without holding a file lock, publishes up to 3 cards, and appends `{"ts": now(), "posted": today}` only at the end (`line 244`). Failure mode: two concurrent `daily3.py post` invocations (e.g., manual run + 09:00 launchd) can both pass line 212 and append duplicate guess rows; and if card 2 of 3 fails (`failed > 0`), `posted` is not written so a retry re-posts all 3 cards. Smallest fix: wrap `cmd_post` in an exclusive `fcntl.flock` lock file and record per-card posted IDs so partial retries only publish missing cards.

### 8. `dev.coordinator.turncap` (`KeepAlive` + `RunAtLoad`)
- **Plist:** `coordinator/launchd/dev.coordinator.turncap.plist` (matches installed; runs `turn_cap.py`).
- **Criteria 1 (Rolling window):** Clean (tracks per-thread turn/wrap state in `.turn_cap.json`).
- **Criteria 2 (Silent "nothing new"):**
  - `coordinator/overnight/turn_cap.py:193-197` — `one_pass()` catches `(subprocess.SubprocessError, json.JSONDecodeError, OSError)` from `running_threads()` and prints to stderr, then continues to the next loop iteration. Failure mode: if `t3mcp` is down or broken, `turn_cap.py` stays alive (`KeepAlive: True`) and silently enforces zero turn caps indefinitely with no alarm or journal event. Smallest fix: emit an owner card / journal alarm after N consecutive `t3_thread_list` failures.
  - `coordinator/overnight/turn_cap.py:88-94` — `running_threads()` calls `t3_thread_list` with `{"projectId": project_id}` without `cursor` pagination (unlike `t3_project_ids()` at lines 69-83). Failure mode: in projects with many threads, running threads beyond the first page are never seen or turn-capped, allowing runaway spend. Smallest fix: paginate `t3_thread_list` via `nextCursor` (and filter `statuses: ["running"]` if supported).
- **Criteria 3 (Duplicate / drop / overspend / token scope):**
  - `coordinator/overnight/turn_cap.py:42-55` — `save_state()` writes `.turn_cap.json` directly with `open(STATE, "w")` (non-atomic) and `load_state()` has no `JSONDecodeError` handling. Failure mode: a SIGTERM/crash mid-write truncates `.turn_cap.json`, putting the `KeepAlive` daemon into a permanent crash loop (dropping all turn-cap enforcement and risking runaway thread spend). Smallest fix: write via temp file + `fsync` + `os.replace`, and back up + alert on corrupt JSON instead of tight crash-looping.

---

## Other Scheduled Scripts in `mac-ops`

| Script / Plist | Installed? | Calls coding agent? | Findings |
|---|---|---|---|
| `scripts/session-traces/daily.sh` (`com.shyam.session-traces-daily.plist`, daily 17:30) | Yes (matches repo; last exit status `1` in `launchctl list`) | No (local trace collection/eval via `mo124`) | **Rolling yesterday window:** `scripts/session-traces/daily.sh:20` sets `DATE=$(TZ=America/Los_Angeles date -v-1d +%Y-%m-%d)`. Failure mode: if the Mac is off at 17:30 or a run fails (currently exiting `1`), that calendar day is skipped on subsequent days unless run manually with an explicit date argument. Smallest fix: track `last_completed_day` in `$STATE/session-evals/_last_daily.json` and backfill any missed days up to yesterday, plus surface non-zero exit to an owner card/log summary. |
| `scripts/worktree-cleaner/daily.sh` + `cleaner.py` (`com.shyam.worktree-cleaner.plist`, every 900s) & `com.shyam.worktree-scan.plist` (every 900s) | Yes (matches repo after `@HOME@`) | No (local git worktree cleanup/scan) | Uses a 24h idle threshold as a safety guard (appropriate, not an ingestion cursor) and routes GitHub commit checks through `gh_gateway` (`scripts/worktree-cleaner/cleaner.py:34-39`). Read-only commit lookup still uses default write-capable `gh` auth; smallest fix is shared read-only `GH_TOKEN` when adopted. |
| `scripts/mcp_reaper.py` (`scripts/com.shyam.mcp-reaper.plist`, every 300s) | No (repo template only) | No (reaps orphaned MCP processes) | Local process reaper only; no rolling-window or token-scope issues. |

*(External LaunchAgents observed in `launchctl list` outside `mac-ops` — `com.shyamsivakumar.llmwiki-daily-review` and `com.srw.agent-check` — are owned by `llmwiki` and `strategy-replay-workbench`, respectively, and are out of scope for `mac-ops` edits.)*

---

## Documentation Drift Observed

- `~/Code/coordinator/.overnight/README.md:42-48` states: *"The pi tick is retired. `dev.coordinator.tick` ... no longer runs"* and *"`dev.coordinator.gatekeep` queues a gate for every open pull request head every 60 s"*.
- **Actual live state (`launchctl list` + installed plists):**
  - `dev.coordinator.tick` is **installed and loaded**, running every **1800s** (`coordinator/launchd/dev.coordinator.tick.plist:21-22`).
  - `dev.coordinator.gatekeep` runs every **180s** (`coordinator/launchd/dev.coordinator.gatekeep.plist:12-13`), not 60s.
- **Smallest fix:** Update `~/Code/coordinator/.overnight/README.md:42-48` (or retire `dev.coordinator.tick` if Shyam confirms) in a post-freeze ticket so operators do not misread which scheduled agents are active.

---

## Recommended Priority Order for Follow-Up Fixes (Post-Freeze)

1. **Bookmark `settle_merged_prs` (`lane_driver.py:1771-1786`)** — eliminates permanent skipped ticket settlement after any >3-day outage or >300-PR burst.
2. **Fix `turn_cap.py` atomic state write + `t3_thread_list` pagination + failure alarm (`turn_cap.py:42-55,88-94,193-197`)** — prevents silent loss of runaway-spend protection.
3. **Fix `inbox_worker.py` / `inbox_poll.py` pre-stamped `last_poll` and swallowed fetch errors (`inbox_worker.py:189-196,212-217`, `inbox_poll.py:43-64,86-107`)** — ensures poll errors retry and alert instead of masquerading as "nothing new".
4. **Harden `coord-tick` alert fallback, `model_available` fail-closed probe, and `COORD_TICK_PRECHECK=on` (`coord-tick:152-166,203-223`, `dev.coordinator.tick.plist:23-35`)** — stops dropped alerts and unnecessary quiet-period LLM spend.
5. **Move `safe_refill` / `probe_one_block` inside `cmd_dispatch` lock (`coordq:2093-2100`) and lock `cmd_spend` interrupts (`coordq:2248-2268`)** — closes overlap races.
6. **Lock `daily3.py post` and fail loudly on corrupt JSON/JSONL (`daily3.py:55-65,103-110,210-246`)**, and **backfill missed days in `scripts/session-traces/daily.sh:20`**.
7. **Separate read-only `GH_TOKEN` for polling jobs and tighten `recut` `runtimeMode` (`coordq:3522`)**.
