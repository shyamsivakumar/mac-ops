# Design: Automatic Follow-Up Routing From One Coordinator Chat (`MO-1393` / `#1196`)

Status: **Design spec only** (0 runtime code lines, 0 code files). Implementation waits for design approval; `COORD_INBOX_SHADOW=1` and all live routing code remain untouched in this ticket.

## 1. Goal & Problem Statement

Today Shyam (and Coder, when forwarding a Shyam-approved note) must manually pick the right Herdr tab (`t56` Coordinator, `t1j` Harness, repo builder tabs, etc.) before sending a follow-up. Messages sent to the wrong tab mix unrelated workstreams, force manual re-forwarding, or stall waiting on the right session.

This spec defines single-chat follow-up routing built directly onto the existing Coordinator, `coordinator/bin/inbox_worker.py` (currently `COORD_INBOX_SHADOW=1`), Herdr `hc` tab metadata, and `t3_thread_send` — without adopting Copybook's `coordinator` or `parallel-goal-fleet` skill.

## 2. Hard Invariants & Non-Goals

- **Build on existing Coordinator + `inbox_worker.py`**: do *not* replace the pi Coordinator with Copybook's `coordinator` or `parallel-goal-fleet` skill.
- **Keep `COORD_INBOX_SHADOW=1` unchanged in this PR**: live routing flips only after explicit design approval and a shadow-mode validation window.
- **Hard approval gates (never auto-routed)**: deploys, money/spend/trading capital, secrets/key rotation, force-pushes/`--no-verify`, and anything touching Ascend, `cairn`, or `strata` always hold for explicit Shyam confirmation.
- **Fail-closed on ambiguity**: an ambiguous target queues a Needs-you clarification or holds for confirmation rather than injecting into the wrong live session.
- **Zero runtime code changes, zero GitHub Actions/Woodpecker, zero paid services, slot cap stays at 6**.

## 3. Routing Pipeline

### 3.1 Stage 1 — Parse & Classify Inbound Note

Inbound messages arrive in the single Coordinator chat (from Shyam directly, or from Coder with a verified approved prefix such as `From Coder (Shyam approved):` validated by `coordinator/bin/handoff_check.py`):
1. **Split multi-ask messages**: segment on explicit item boundaries (numbered lists, repo/ticket prefixes like `MO-1393`, `AT-71`, `SRW#2764`, or distinct tab names).
2. **Extract routing signals per ask**:
   - Explicit ticket/PR reference (`owner/repo#<n>`, `MO-<n>`, `AT-<n>`, `SRW-<n>`).
   - Explicit repo/workstream token (`mac-ops`, `alpha-agent`, `strategy-replay-workbench`, `harness`).
   - Action class: `status_or_summary`, `follow_up_instruction`, `new_work`, or `gated_sensitive_action`.

### 3.2 Stage 2 — Target Tab & Thread Resolution (Per Ask)

Resolve each parsed ask independently and deterministically against read-only live metadata (`herdr-app ls` / `hc` tab registry, `~/.coordinator/dispatch-receipts.json`, and active T3 threads):
1. **Exact ticket/PR match**: if the ask names a ticket or PR with an active builder/gate thread receipt (`ticket:<repo>#<n>` or `gate:<repo>#<pr>`), resolve its destination to that exact T3 thread (`t3:<threadId>`, only if unsettled and sendable; otherwise resolve to the owning Coordinator/Harness tab).
2. **Exact owning Herdr tab match**: if the ask does not map to a specific active T3 thread and targets harness/mac-ops work -> `hc:t1j` (`Personal / Harness`); if it targets cross-repo triage/board -> `hc:t56` (`Coordinator`); if a single live repo tab uniquely owns the named repo -> that tab.
3. **Ambiguous or zero match -> HOLD (fail closed)**: if zero live targets match, or two or more live tabs/threads tie on score for that single ask, do **not** send. Record `disposition: HOLD_AMBIGUOUS` and raise a Needs-you `decisions.json` card (2–4 numbered options with `(Recommended: ...)`) asking Shyam which session should receive the note.

### 3.3 Stage 3 — Hard Safety & Approval Gates (Per Ask)

Before coalescing or emitting any `SEND` via `inbox_worker.py` (extending its existing `SEND <target>: <msg>` / `NOTHING: <reason>` contract), scan each parsed ask individually against the deterministic safety deny-list:
1. **Deploys / production releases / LaunchAgent mutations**
2. **Money / live broker / spend / paid plans**
3. **Secrets / `.env` / credentials / key rotation**
4. **Destructive git (`git push --force`, `--no-verify`, `git reset --hard`, branch/repo deletion)**
5. **Protected scopes (`Ascend`, `cairn`, `strata`)**

Any match sets that ask's `disposition: HOLD_APPROVAL` and raises a `decisions.json` Needs-you card — never auto-forwarded even if the resolved target tab is unambiguous.

### 3.4 Stage 4 — Coalesce Only Matching Resolved Destination & Disposition

After Stage 2 (target resolution) and Stage 3 (safety/approval check) complete for every ask in the batch window (matching `inbox_worker.py`'s existing batch pass):
- Coalesce ONLY asks that share **both** the exact same resolved destination (`t3:<threadId>` or `hc:<tabId>`) **and** the exact same approval disposition (`SEND` with `SEND`; never merge a `SEND` ask with a `HOLD_APPROVAL` or `HOLD_AMBIGUOUS` ask).
- Preserve Shyam's exact text verbatim inside the coalesced message, with zero added instructions or weakened constraints per `handoff_check.py`.
- Two asks that both mention `t1j` but cite different tickets with distinct active T3 builder threads resolve to two different `t3:<threadId>` destinations in Stage 2, so they stay separate and are never falsely held as ambiguous.

### 3.5 Stage 5 — Summary Holdback

When Shyam sends a batch containing both actionable follow-ups and a summary/status ask (or when multiple target sessions are actively executing routed follow-ups):
- **Hold back summary synthesis** (`summary_holdback: true`) until routed follow-ups are acknowledged/dispatched (or until the next bounded summary window), rather than interrupting worker tabs with redundant status polls or flooding the main chat with stale pre-route summaries.
- Pure read-only status questions ("where is PR #1337?") are answered directly by the Coordinator from local state (`overnight board --json`, which reports open PR, ticket, and lane state) without poking worker tabs.

## 4. Integration With Existing `inbox_worker.py`

- **Reuse existing transport & shadow harness**: `coordinator/bin/inbox_worker.py` already owns locking (`inbox.worker.lock`), heartbeat (`inbox.worker.heartbeat`), `inbox_outbox.py`, `inbox_replay.py`, and `COORD_INBOX_SHADOW=1`.
- **Shadow validation first**: run the new parser/coalescer/resolver under `COORD_INBOX_SHADOW=1`, logging proposed `ROUTE <target> | HOLD_AMBIGUOUS | HOLD_APPROVAL | HOLDBACK_SUMMARY` lines into the outbox/journal without sending a single live message until accuracy is empirically verified on replayed Coordinator chats.
- **No Copybook coordinator skill**: pi Coordinator + `inbox_worker.py` + `hc` + `t3_thread_send` remain the sole orchestration path.

## 5. Failure Paths Checked

- **Mid-wait state change**: target thread settles or closes between resolution and send -> verify sendable state right before `t3_thread_send`; on `thread_not_sendable`, fall back to holding for Coordinator instead of dropping the note.
- **Bad input**: empty message, malformed tab ID (`../evil`), or unknown ticket syntax -> `NOTHING: invalid input` (zero sends).
- **Partial failure**: `herdr-app ls` or T3 list fails -> fail closed (`HOLD_UNREADABLE`), never guess a fallback tab.
- **Multi-value input**: message containing 3 asks (2 for `t1j`, 1 sensitive deploy ask) -> coalesces the 2 `t1j` asks into 1 route and holds the deploy ask separately for Shyam's approval.

## 6. Implementation Slices (`<=150` Runtime Lines / `<=3` Code Files Each)

1. **Slice 1 — Pure Parser, Coalescer & Safety Gate** (~120 lines, 2 files: `coordinator/bin/followup_router.py`, existing test file):
   - Parse, coalesce, safety-gate, and summary-holdback logic with unit tests covering all 4 failure paths. Zero live routing.
2. **Slice 2 — Shadow-Mode Resolver Wiring in `inbox_worker.py`** (~75 lines, 2 files: `coordinator/bin/inbox_worker.py`, existing test file):
   - Wire `followup_router` behind `COORD_INBOX_SHADOW=1`, log proposed routes via `inbox_outbox.py` + replay proof via `inbox_replay.py`.
3. **Slice 3 — Controlled Live Enablement + 24h Watch** (~30 lines, 1–2 files + `loop/watch-*.md`):
   - Only after Shyam reviews shadow logs and approves flipping `COORD_INBOX_SHADOW=0` for low-risk follow-ups (keeping all 5 hard safety gates permanent).
