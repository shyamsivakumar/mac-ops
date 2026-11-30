# Design: Nightly Review of That Day's Pushes to `main` (`MO-1397` / `#1200`)

Status: **Design spec only** (0 runtime code lines, 0 code files). **Do NOT build or schedule** until Shyam gives explicit approval on every item in §7 (starting the routine, both standing-rule exceptions, off-Mac placement, and `loop/tick.md` §4b schedule sign-off).

## 1. Goal & Problem Statement

The overnight shift works tickets already filed on the board, but it does not audit commits that landed on `main` during the day for unfiled regressions or silent bugs.

This spec designs a scheduled (off-Mac on `m1` per `#1192` / `docs/design-off-mac-checks.md`) nightly review that inspects only commits pushed to `main` since the last run's bookmark, looks strictly for **provable bugs**, writes a failing test first, applies a minimal fix, and opens at most **3 draft PRs** on a dedicated review branch prefix with a morning handoff note — **never auto-merging** and **never duplicating an existing open review branch**.

## 2. Hard Invariants & Non-Goals

- **Zero auto-merges**: every PR opened by this routine requires human review and manual merge; it never calls `gh pr merge` and never enters `lane_driver.merge_passed_pr()` auto-merge.
- **Zero GitHub Actions or Woodpecker workflows**: agent/CLI execution only.
- **Zero Ascend, `cairn`, or `strata`**: strictly limited to an explicit opt-in repo allowlist (starting with 1 low-risk repo such as `mac-ops` or `strategy-replay-workbench`).
- **Zero paid off-Mac cloud spend without Shyam's explicit yes**: targets the existing `m1` box (`#1192`) first.
- **Zero runtime code changes in this PR**; slot cap stays at **6**; no `bypassPermissions` / `danger-full-access`.

## 3. Bookmark-Based Commit Selection (No Rolling 24-Hour Window)

A raw rolling 24-hour window misses commits during downtime and re-reviews commits across clock/schedule drift. Instead, use a durable per-repo commit bookmark:
- **Bookmark file**: `~/.coordinator/nightly-review-bookmarks.json` (or `$COORD_NIGHTLY_BOOKMARKS` in tests), keyed by `<owner/repo>`:
  ```json
  {
    "shyamsivakumar/mac-ops": {
      "last_reviewed_sha": "b7ddc6ee...",
      "updated_at": "2026-11-30T23:00:00Z",
      "last_status": "ok"
    }
  }
  ```
- **Commit range**: after `git fetch origin main`, compute `git rev-list --reverse <last_reviewed_sha>..origin/main`.
  - If `<last_reviewed_sha>` is absent (first run): initialize bookmark to current `origin/main` and inspect only the last 1 day of commits once, OR record baseline and begin reviewing from the next push forward (deterministic bootstrap).
  - If `<last_reviewed_sha>` is no longer an ancestor of `origin/main` (unexpected history rewrite): **fail closed**, do not advance bookmark, and record an explicit error in the morning handoff note.
- **Commit advancement guarantee**: advance `last_reviewed_sha` atomically (`tmp` + `fsync` + `os.replace`) **only after** the full review pass for that repo finishes cleanly. On any error, timeout, or partial read, leave `last_reviewed_sha` unchanged so zero commits are skipped.

## 4. Provable-Bug Rubric & Failing-Test-First Fix Flow

### 4.1 Provable-Bug Criteria (Zero Style Nits)

A finding qualifies for a fix **only** if it is a concrete behavioral defect backed by at least one verifiable authority:
1. **Explicit code comment / docstring / spec contract** violated by the commit.
2. **Type or runtime contract error** (guaranteed `TypeError`, `KeyError`, `AttributeError`, unhandled exception, off-by-one, or resource leak on reachable inputs).
3. **Existing test or regression gap** where a concrete failing input can be reproduced deterministically right now.
- **Explicitly ignored**: formatting, naming preferences, refactor suggestions, theoretical nits without a reproducer, or changes outside the `bookmark..origin/main` diff.

### 4.2 Failing-Test-First Workflow

For each candidate provable bug (strictly bounded to **<= 3 draft PRs total per nightly run** across all repos):
1. **Deduplication check (before branching)**: list remote branches matching `nightly-review/<repo-short>-*` and open PRs with head prefix `nightly-review/<repo-short>-`. If an open branch or open PR already targets the same `(file, function/symbol)` or offending commit SHA, **skip it** and log `skipped: already covered by <branch/PR>`.
2. **Branch creation**: create branch `nightly-review/<repo-short>-<YYYYMMDD>-<short-offending-sha>-<slug>` off `origin/main` in an isolated ephemeral worktree on `m1` (using the exact same `nightly-review/<repo-short>-` prefix checked in Step 1 so a pushed branch whose draft PR creation failed is always discovered and deduped on the next run).
3. **Red step (failing test first)**: add a minimal reproducer test (into an existing test module when possible; or a new proving test file *only* if Shyam grants the standing-rule exception in §7) and execute it against `origin/main`, capturing the verbatim **FAIL** output. If the test does not fail on `origin/main`, abort and discard the worktree (not a provable bug).
4. **Green step (minimal fix)**: apply the smallest possible fix (`<= 60` runtime lines, `<= 2` code files), re-run the new test (**PASS**) plus the repo's full local check suite (`PASS`).
5. **Open DRAFT PR (`<= 3` per run)**: push the `nightly-review/...` branch and open a **DRAFT** PR (`gh pr create --draft`) labeled `nightly-review`, `merge:shyam-review` (belt-and-suspenders block against any auto-merge), quoting: offending `main` SHA, failing-test red output, minimal fix diff summary, passing green check output, and `Auto-merge: FORBIDDEN`.

## 5. Morning Handoff Note Format

Write atomically to `~/Code/coordinator/loop/nightly-review-<YYYY-MM-DD>.md`:
- `Status`: `OK` or `ERROR (<reason>; bookmark unchanged)`
- `Range reviewed per repo`: `<old_sha>..<new_sha> (<N> commits)`
- `Draft PRs opened (max 3)`: link, offending commit, 1-line provable bug, red->green proof summary
- `Skipped (deduped)`: existing open `nightly-review/` branch or PR covering the issue
- `Rejected candidates`: count of non-provable / non-reproducing items discarded
- If a run fails partway, report `ERROR: <cause>` explicitly — **never** report "no bugs found" on failure.

## 6. Off-Mac (`m1`) Placement & Implementation Slices (`<=150` Lines / `<=3` Files Each)

Runs on `m1` via the placement/remote-runner layer designed in `#1192` (`docs/design-off-mac-checks.md`), keeping heavy test loops off the primary Mac.

1. **Slice 1 — Bookmark Store & Commit-Range / Branch-Dedupe Module** (~110 lines, 2 files: `coordinator/overnight/nightly_review.py`, existing test file):
   - Atomic bookmark read/advance (unchanged on failure), `rev-list` range check, `nightly-review/` open-branch/PR dedupe, <=3 cap enforcer, unit tests for failure/corrupt/dedupe cases.
2. **Slice 2 — `m1` Runner Wrapper & Morning Handoff Writer** (~120 lines, 2 files: `coordinator/overnight/nightly_review.py`, `coordinator/bin/offmac.py`):
   - Ephemeral worktree invocation on `m1`, red->green verification gate, `--draft` PR opener with `merge:shyam-review` label, atomic handoff writer.
3. **Slice 3 — Schedule Wiring (Only After All §7 Approvals)** (~35 lines, 1 plist + `install_coordinator.py`):
   - Add nightly schedule targeting `m1` for 1 opt-in repo first under a 24h watch.

## 7. Explicit Shyam Approvals Required Before Any Build Starts

This routine conflicts with two standing repo rules and adds a new scheduled job. **Zero build tickets may start until Shyam explicitly answers YES to all applicable items:**

1. **Run the routine at all + `loop/tick.md` §4b schedule sign-off**: approve running a nightly `main` review schedule on an opt-in repo allowlist.
2. **Standing-rule exception #1 (Draft PRs)**: `AGENT-RULES.md` requires opening PRs as `READY`, never draft. Approve opening nightly-review PRs strictly as **DRAFT** (`--draft`) so they cannot trigger normal auto-merge lanes.
3. **Standing-rule exception #2 (New proving test file)**: `AGENT-RULES.md` / `ticket size` forbids adding a new test file in `mac-ops` (and discourages them elsewhere). Approve either (a) strictly appending to existing test files only, or (b) granting an explicit exception for new proving test files on `nightly-review/*` branches.
4. **Off-Mac placement & spend**: confirm using existing `m1` (`$0` extra spend); any paid cloud runner requires separate explicit spend approval from Shyam.
