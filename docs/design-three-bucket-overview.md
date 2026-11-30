# Design: One Three-Bucket Overview (`Waiting on Shyam` / `Ready for Review` / `Ready to Merge`) (`MO-1396` / `#1199`)

Status: **Design spec only** (0 runtime code lines, 0 code files). Implementation slices wait for design approval; no live `overnight board` or Herdr coordinator panel files are modified in this ticket.

## 1. Goal & Problem Statement

Today actionable items for Shyam are split across separate tools and logs: Needs-you questions live in `decisions.json` (`coordinator/bin/board.py`), open/failing/passing PRs live in `overnight board --json` (`coordinator/overnight/overnight`), held merges (`merge:shyam-review` or loop-code holds) live in `lanes-ledger.json` / `decisions.json`, and active T3 threads live in `t3_thread_list`. Scanning what needs Shyam's attention next requires checking multiple views.

This spec defines a single, deterministic **three-bucket overview** — **Waiting on Shyam**, **Ready for Review**, and **Ready to Merge** — rendered strictly inside the existing `overnight board` CLI (`--overview` / `--overview-json`) and the existing Herdr coordinator panel (`~/.config/herdr-app/mods/coordinator/`), with **no new standalone UI or web app**.

## 2. Hard Invariants & Non-Goals

- **Strictly existing surfaces**: extend `overnight board` (CLI + JSON output) and the existing Herdr coordinator panel only. Do **not** create a new web app, daemon, or standalone UI product.
- **Read-only view**: rendering the overview never mutates GitHub issues/PRs, `decisions.json`, `coordq`, or T3 threads.
- **Degraded-source transparency**: if any backing source is unreadable or stale, mark the affected bucket(s) explicitly as `DEGRADED` instead of displaying an empty bucket as healthy.
- **Zero runtime code changes, zero GitHub Actions/Woodpecker, zero paid services, zero Ascend/`cairn`/`strata` touches, slot cap stays at 6**.

## 3. Data Sources & Deterministic Bucket Classification

### 3.1 Existing Backing Sources (Zero New Databases)

| Source | Path / Command | Used For |
|---|---|---|
| Decisions board | `decisions.json` (read via `alarms.read_board()` / `board.py`) | Open Needs-you questions, manual-merge hold cards (`manual-merge-*`), escalations. |
| Board snapshot | `overnight board --json` (PRs, issues, labels, gate verdicts, check status) | Open PRs, `merge:shyam-review` / `stage:hold` labels, gate PASS/FAIL/pending state. |
| Queue & receipts | `~/.coordinator/queue/` (`coordq status`) + `dispatch-receipts.json` | Pending gatekeep/dispatch items and linked T3 thread IDs. |
| Active T3 threads | `t3_thread_list` (optional live enrichment, bounded timeout) | Threads in `waiting` / `failed` / `interrupted` state needing human decision. |

### 3.2 Deterministic Bucket Rules (Mutually Exclusive Priority Order)

Every item is evaluated in strict precedence order **Bucket 1 -> Bucket 2 -> Bucket 3** so an item never appears ambiguously in two conflicting buckets (while preserving cross-links such as PR number + card ID):

1. **Bucket 1 — `Waiting on Shyam`** (requires a human decision, unblocking answer, or approval before work can proceed):
   - Any active `decisions.json` item with `kind` in `{"decision", "needs_you", "question"}` (excluding `manual-merge-*` cards, which route to Bucket 2/3 below).
   - Any open issue labeled `stage:hold` or with an unanswered `Shyam,` question recorded by the lane/Coordinator.
   - Any unsettled `failed`/`interrupted` T3 thread flagged `coordinator needed` whose blocker requires Shyam (e.g., quota/spend decision, rule exception).
   - *Fields shown*: `id/key`, `repo`, `one-line ask`, `recommended option` (if present), `age`, `action ref` (card ID / issue URL).

2. **Bucket 2 — `Ready for Review`** (code/design exists and awaits human or Astra/Shyam review before merge):
   - Any open PR labeled `merge:shyam-review` (even if Astra already passed — Shyam explicitly requested to review before merge; also subsumes its `manual-merge-<KEY>-<PR>` card).
   - Any open PR with `Builder check: PASS <head>` whose Astra gate review is queued/running, OR whose gate returned `FAIL` with unresolved findings needing human/fixer eye, OR any open `type:design` PR awaiting Shyam's design sign-off.
   - *Fields shown*: `repo#pr`, `title`, `gate status (PASS-held / GATING / FAIL)`, `labels`, `age`, `PR URL`.

3. **Bucket 3 — `Ready to Merge`** (all automated checks and required reviews have PASSED and only the merge step remains):
   - Any open PR that is `MERGEABLE`, has `Builder check: PASS <exact head>`, has an Astra `VERDICT: PASS` on that exact `<head>`, does **not** carry `merge:shyam-review` or `stage:hold`, and is either waiting on a manual-merge hold (e.g. loop-code hold) or queued for `lane_driver.merge_passed_pr()`.
   - *Fields shown*: `repo#pr`, `title`, `head short SHA`, `merge mode (auto-queued vs manual-hold)`, `PR URL`.

*Items not in any of the 3 buckets* (in-progress building threads with no PR, queued backlog tickets) stay out of the 3 attention buckets and appear only as a single footer count (`In flight: <B> building | <Q> queued`).

## 4. Target Surface Integration

1. **CLI (`overnight board --overview` / `overnight board --overview-json`)**:
   - Text output prints the 3 sections in fixed order (`WAITING ON SHYAM`, `READY FOR REVIEW`, `READY TO MERGE`), each with an explicit count header and `[DEGRADED: <source error>]` banner if any backing source failed.
   - JSON output returns:
     ```json
     {
       "generated_at": "2026-11-30T22:55:00Z",
       "sources": {"decisions": "ok", "board": "ok", "queue": "ok", "t3": "ok"},
       "buckets": {
         "waiting_on_shyam": {"status": "ok", "items": []},
         "ready_for_review": {"status": "ok", "items": []},
         "ready_to_merge": {"status": "ok", "items": []}
       },
       "in_flight": {"building": 0, "queued": 0}
     }
     ```
2. **Existing Herdr Coordinator Panel (`~/.config/herdr-app/mods/coordinator/`)**:
   - Consumes `overnight board --overview-json` on its existing refresh poll and renders three collapsible sections inside the existing panel (zero new app, zero new server port).
   - Displays a visible warning badge whenever any bucket has `status: "degraded"`.

## 5. Failure Paths Checked

- **Unreadable `decisions.json` (corrupt JSON / missing file / permission error)**: `sources.decisions = "error: <msg>"`, `waiting_on_shyam.status = "degraded"`, CLI prints `WAITING ON SHYAM [DEGRADED: decisions.json unreadable]` — never renders `0 items` as healthy!
- **GitHub / `overnight board` partial failure**: `waiting_on_shyam` (because `stage:hold` issues come from GitHub), `ready_for_review`, and `ready_to_merge` **all** mark `status = "degraded"` with the failing repo names — never presenting a healthy zero for `waiting_on_shyam` when a held GitHub issue could be unreadable — while still retaining and rendering any readable `decisions.json` cards under the `[DEGRADED: GitHub/board unreadable for <repos>]` banner.
- **Bad input**: PR missing `headRefOid` or malformed `decisions.json` entry -> skipped individually with a `degraded_items` warning rather than crashing the overview.
- **Multi-value input**: a single PR that has both an open `manual-merge-*` decisions card AND `merge:shyam-review` label is deduplicated into exactly one entry in `Ready for Review` (no double counting).

## 6. Implementation Slices (`<=150` Runtime Lines / `<=3` Code Files Each)

1. **Slice 1 — Classifier & `overnight board --overview` / `--overview-json`** (~125 lines, 2 files: `coordinator/overnight/overview.py` + hook in `coordinator/overnight/overnight`, tests in `coordinator/overnight/selftest.py`):
   - Deterministic 3-bucket classifier, deduplication, degraded-source handling, text & JSON output, unit tests for all 4 failure paths.
2. **Slice 2 — Herdr Coordinator Panel Integration** (~80 lines, existing `~/.config/herdr-app/mods/coordinator/` panel files only):
   - Render the 3 sections from `overnight board --overview-json` with degraded-source banner; no new UI product.
