# Design: Report-Only Bedtime List of Safe Overnight Tasks (`MO-1395` / `#1198`)

Status: **Design spec only** (0 runtime code lines, 0 code files). Implementation and scheduling wait for Shyam confirming the exact bedtime clock time and lifting/approving the schedule change under `loop/tick.md` §4b.

## 1. Goal & Problem Statement

Once a day, roughly one hour before Shyam's usual bedtime, produce a **strictly report-only** shortlist of **3 to 5** tasks from that day's unfinished work that an agent can safely execute overnight — or state plainly that nothing qualifies without inventing tasks.

Even when the primary Mac is under load or Shyam wants a conservative safety net before sleep, this report gives Shyam a clear morning/evening reading list with zero side effects: it starts **zero** threads, edits **zero** GitHub issues/labels, and touches **zero** queues.

## 2. Hard Invariants & Non-Goals

- **Strictly report-only**:
  - **Zero auto-starts** (never calls `ticket start`, `coordq start`, `t3_thread_launch`, or `hc send`).
  - **Zero board mutations** (never calls `gh issue edit`, `gh pr merge`, or `board.py raise/remove`).
- **Pending Shyam's clock time (do NOT invent)**: the exact daily trigger time (e.g., `22:00` vs `23:00` local time) is **TBD** and left unconfigured until Shyam explicitly states it.
- **No LaunchAgent installed in this ticket**: creating or loading a new LaunchAgent requires Shyam's approval under `loop/tick.md` §4b.
- **Zero GitHub Actions/Woodpecker, zero paid services, zero runtime code changes, slot cap stays at 6**.

## 3. Selection Rubric (Every Criterion Required)

Read candidates from that day's unfinished open tickets (`overnight board --json`, `stage:todo` / unblocked `stage:backlog` with `Blocked by: None`). A candidate qualifies **only if all 5 safety checks pass**:

1. **Clear done-line**: issue body has a non-empty `## Acceptance and proof` section with explicit, objectively verifiable pass criteria.
2. **Zero decisions needed from Shyam**: no open `Needs you` card in `decisions.json`, no unresolved `Shyam,` question, no `stage:hold`, and no `merge:shyam-review` label.
3. **Isolated branch or worktree**: task fits inside a single repo worktree (`<= 150` runtime lines / `<= 3` files, or `type:design` prose doc) with no cross-repo lockstep deploy.
4. **Exact check command present**: issue body contains a concrete `Proof command:` (not missing/ambiguous) that can run locally without manual UI interaction.
5. **Reversible**: rollback is a clean `git revert` or worktree discard (no irreversible DB migration, external side effect, or stateful publish).

### 3.1 Mandatory Exclusions (Hard Reject)

Any candidate whose repo, labels, title, or body touches any of the following is **unconditionally excluded**:
- **Merges** (auto-merge or production branch merges)
- **Deploys** (LaunchAgent/plist changes, server/app deploys, App Store releases)
- **Sends** (external emails, Slack/WhatsApp/social posts, user-facing messages)
- **Money** (live broker orders, billing, subscriptions, paid API/cloud spend)
- **Credentials / secrets** (`.env`, API keys, tokens, signing certs, key rotation)
- **Production data** (live DB writes, customer/user records, backups deletion)
- **Protected repos/scopes**: **Ascend**, **`cairn`**, and **`strata`**

### 3.2 Ranking & Cap (3 to 5 Items, Never Invented)

- Sort qualifying candidates by: `(priority ascending, unblocked children count descending, smaller scope first)`.
- Emit at most **5** candidates (ideally **3 to 5** when enough qualify; if only 1–2 qualify, list only those 1–2).
- **Empty-list guarantee**: if **0** tasks satisfy all 5 safety checks and all exclusions, write explicitly:
  `No tasks met all overnight safety criteria today (0 of <N> open candidates qualified). Nothing was invented and no work was started.`

## 4. Output Location & Report Format

- Output path: `~/Code/coordinator/loop/bedtime-report-<YYYY-MM-DD>.md` (plus atomic symlink/copy `~/Code/coordinator/loop/bedtime-report-latest.md`, overridable via `--out` for isolated dry runs).
- Compact Markdown structure:
  ```markdown
  # Bedtime Overnight-Safe Candidates — <YYYY-MM-DD HH:MM TZ>
  Status: REPORT-ONLY (0 threads started, 0 board edits)
  Candidates scanned: <N> | Qualified: <K> (showing up to 5) | Excluded: <E>

  1. **<KEY>-<N>** (`<repo>#<num>`) — <Title>
     - Done-line: <1-line acceptance summary>
     - Check command: `<exact Proof command>`
     - Rollback: <1-line revert path>
     - Why safe: isolated worktree, zero decisions pending, no excluded surfaces.

  ## Excluded Summary (Counts by Reason)
  - Missing exact proof command: <n>
  - Excluded surface (deploy/money/secrets/Ascend/cairn/strata): <n>
  - Waiting on Shyam decision / blocked: <n>
  ```

## 5. Failure Behavior

- **Unreadable board or repo state**: if `overnight board --json`, `decisions.json`, or GitHub snapshot read fails or returns malformed JSON, write an explicit error header (`ERROR: board/repo read failed (<reason>); candidate safety cannot be verified`) to the report + stderr and **exit non-zero**. Never claim "nothing is safe" when the input could not be read!
- **Partial repo failure**: if 1 of N repos fails to read, report that repo explicitly under `## Unread Repos (Excluded Fail-Closed)` and exit non-zero rather than silently omitting it.
- **Atomic write**: write to `<out>.<pid>.tmp` + `fsync` + `os.replace` so readers never observe a half-written report.

## 6. Implementation Slices (`<=150` Runtime Lines / `<=3` Code Files Each)

1. **Slice 1 — Pure Rubric Filter & Report Formatter** (~115 lines, 2 files: `coordinator/overnight/bedtime_report.py`, existing `coordinator/overnight/selftest.py`):
   - Read-only CLI accepting `--snapshot <json>` / `--decisions <json>` / `--out <path>`, enforcing all 5 safety checks, all exclusions, 3–5 cap, empty-list message, and non-zero exit on unreadable input.
2. **Slice 2 — Live Read-Only Wrapper & Morning Digest Link** (~45 lines, 2 files: `coordinator/overnight/bedtime_report.py`, `coordinator/overnight/overnight`):
   - Wire read-only live snapshot loader (zero writes outside report file) and reference latest bedtime report in morning receipt.
3. **Slice 3 — Scheduled LaunchAgent (Only After Shyam's Clock + §4b Sign-Off)** (~35 lines, 1 plist + `install_coordinator.py` entry):
   - Add `dev.coordinator.bedtime.plist` with Shyam's exact confirmed `StartCalendarInterval` hour/minute.

## 7. Approvals Required from Shyam Before Build / Schedule

1. **Exact bedtime report clock time** (hour + minute + timezone; intentionally left unconfigured here).
2. Approval under `loop/tick.md` §4b before adding any new LaunchAgent plist (Slice 3).
