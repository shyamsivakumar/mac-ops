# Empirical Proof: `best-of-25` run on a real harness ticket

Target ticket: **Unblock `alpha-agent` PR checks (>300s `scripts/check.sh` cap + settled-thread `thread_not_sendable` check reroute)**.

## 1. Problem, invariants, and success metric
- **Outcome**: Every `alpha-agent` builder can finish `bash scripts/check.sh` and record an exact-head `Builder check: PASS <sha>` line, and `lane_driver.py`'s `fix-check` action never fails with `thread_not_sendable` on settled builder threads.
- **Hard invariants**: (1) Zero new launchd plists without Shyam approval (`tick.md` 4b); (2) <= 3 code files, <= 150 runtime lines; (3) never weaken existing tests or bypass exact-head gate verification; (4) stay inside the 20-minute builder turn cap.
- **Success metric**: `alpha-agent` `check-missing` / `timeout 300` first-pass gate failures caused by the 300s cap drop from **3/3 active PRs (`#459`, `#463`, `#464`)** to **0**, and `send()` reroutes settled threads (`settled=True`) instead of calling `t3_thread_send` (`0` `thread_not_sendable` errors).

## 2. 25 distinct implementations (5 spreads)
### Direct fixes (1–5)
1. Raise `timeout 300` to `timeout 900` for full repo checks (`scripts/check.sh`) in `AGENT-RULES.md` + `lane_driver.py`.
2. Add `and not thread.get("settled")` in `lane_driver.py:send()` so settled threads reroute to fresh worktrees.
3. Raise the global shell command cap from `timeout 300` to `timeout 900` for all commands in `AGENT-RULES.md`.
4. Add a `checkTimeout` per-repo override field in `~/.coordinator/tickets.json` and read it in `lane_driver.py`.
5. Retry `t3_thread_send` once into a fresh worktree on catching `thread_not_sendable` in `coordq`.

### Upstream / elimination (6–10)
6. Split `alpha-agent/scripts/check.sh` into a fast deterministic unit tier (<60s) + slow Bot 1 reconciliation tier.
7. Run Bot 1 close reconciliation tests in parallel (`pytest -n auto`) inside `alpha-agent/scripts/check.sh`.
8. Cache fixture setup / SQLite DB snapshots across `alpha-agent` tests so `check.sh` drops under 180s.
9. Run `ticket gate --pre-pr --print-brief` self-gate before pushing so missing `Builder check: PASS` never reaches Astra.
10. Require `ticket preflight` to reject PRs whose body lacks `Builder check: PASS <HEAD>` before `coordq gatekeep`.

### Different architecture / data model (11–15)
11. Dedicated Mac `alpha-agent` check publisher launchd daemon (`at/agent-check`, like `com.srw.agent-check.plist`).
12. Generalize `srw-agent-check/publisher.mjs` into a multi-repo publisher reading `macPublisher: true` from `tickets.json`.
13. Event-driven `inbox_worker.py` check runner triggered on PR head push webhook/poll, posting commit status via `heavy`.
14. Persist a structured `check-receipt.json` per commit SHA in `~/.local/state/coordinator/checks/` consumed by `gate_policy.py`.
15. Decouple check execution from builder threads into a dedicated stateless check-runner T3 thread pool.

### Reuse existing tool / library / OSS (16–20)
16. Reuse `heavy` wrapper (`~/.local/bin/heavy`) directly inside `alpha-agent` `scripts/check.sh` with a 900s lease.
17. Reuse `mac_ops_fast_check.py`'s `--proof` receipt generator pattern for `alpha-agent`.
18. Reuse `pytest-xdist` + `pytest-timeout` in `alpha-agent` to bound per-test hangs without killing the suite at 300s.
19. Reuse `lane_driver.py`'s existing `worktree_only=True` fresh-worktree reroute path for settled threads.
20. Reuse `coordq`'s existing `t3_thread_read` `settled` field already fetched on line 940 of `lane_driver.py`.

### Bold Move 37 (21–25)
21. Let the Mac check daemon run incremental diff-impacted tests first, posting provisional status, then full suite in background.
22. Auto-detect slow suites: when a builder exits 124 on `timeout 300`, `lane_driver` automatically promotes the repo to `timeout 900`.
23. Eliminate `Builder check: PASS` prose lines completely — `coordq gatekeep` verifies cryptographic SHA receipts from `heavy`.
24. Run `alpha-agent` Bot 1 close reconciliation continuously in a warm shadow container so PR checks only replay deltas (<10s).
25. Have `ticket gate` auto-attach a live Mac `heavy` check run if `Builder check: PASS` is absent, zero builder round-trip.

## 3. Score table (1–5: Impact, Effort⁻¹, Risk⁻¹, Reversibility, Invariant Fit; max 25)
| # | Impact | Effort⁻¹ | Risk⁻¹ | Revers. | Inv. Fit | Total |
|---:|:---:|:---:|:---:|:---:|:---:|:---:|
| 1 | 5 | 5 | 5 | 5 | 5 | **25** |
| 2 | 5 | 5 | 5 | 5 | 5 | **25** |
| 3 | 4 | 5 | 2 | 5 | 3 | 19 |
| 4 | 4 | 4 | 4 | 5 | 5 | 22 |
| 5 | 4 | 3 | 3 | 4 | 4 | 18 |
| 6 | 5 | 3 | 3 | 4 | 4 | 19 |
| 7 | 4 | 4 | 3 | 5 | 4 | 20 |
| 8 | 4 | 2 | 3 | 4 | 4 | 17 |
| 9 | 5 | 4 | 5 | 5 | 5 | **24** |
| 10 | 4 | 4 | 5 | 5 | 5 | 23 |
| 11 | 5 | 2 | 3 | 3 | 2 | 15 |
| 12 | 5 | 2 | 2 | 3 | 2 | 14 |
| 13 | 4 | 2 | 2 | 3 | 3 | 14 |
| 14 | 4 | 3 | 4 | 4 | 4 | 19 |
| 15 | 4 | 2 | 3 | 3 | 3 | 15 |
| 16 | 3 | 4 | 4 | 5 | 5 | 21 |
| 17 | 4 | 3 | 4 | 5 | 5 | 21 |
| 18 | 4 | 4 | 4 | 5 | 4 | 21 |
| 19 | 5 | 5 | 5 | 5 | 5 | **25** |
| 20 | 5 | 5 | 5 | 5 | 5 | **25** |
| 21 | 4 | 2 | 2 | 3 | 3 | 14 |
| 22 | 4 | 3 | 3 | 4 | 4 | 18 |
| 23 | 5 | 2 | 3 | 3 | 4 | 17 |
| 24 | 5 | 1 | 2 | 2 | 2 | 12 |
| 25 | 5 | 2 | 3 | 3 | 3 | 16 |

## 4. Shortlist & combinations
- **Shortlist**: `#1` (immediate 900s full-check cap, zero launchd), `#2 + #19 + #20` (1-line `settled` guard reusing existing `t3_thread_read` + `worktree_only` reroute), `#9` (self-gate via `--print-brief` / `--pre-pr`), `#4` (per-repo override if future repos need >900s), `#12` (multi-repo Mac publisher later once Shyam approves launchd).
- **Combo A (Chosen)**: `#1 + #2 + #19 + #20` as Unit 1 (`alpha-check-cap`, 15 runtime lines, zero new plists) + `#9` as Unit 2 (`self-gate`, cuts 10/14 first-pass gate FAILs).
- **Combo B**: `#12` multi-repo publisher — rejected for Unit 1 because launchd schedule/job changes require Shyam sign-off (`tick.md` 4b) and block `#459`/`#463`/`#464` while waiting.

## 5. Pressure-test & honest 100x check
- **Ideal / anything better?** For immediate unblocking inside `tick.md` 4b invariants, Combo A is strictly dominant: zero launchd change, 15 runtime lines, fixes BOTH the 300s abort AND `thread_not_sendable` on settled threads in one reversible PR. Folding in `#9` (self-gate) as Unit 2 targets the other observed gate-FAIL driver (10/14 PRs failing round 1).
- **World class?** Matches deterministic CI contract discipline: explicit timeout tiering (300s ordinary cmd / 600s bootstrap / 900s full repo check) + fail-closed state machine checking `settled` before `t3_thread_send`.
- **100x better? Honest multiplier**: **Not 100x** — strictly limiting the claim to what is measured below: **3.0x timeout headroom** on `alpha-agent` full-repo checks (`300s -> 900s`) and **0/1 -> 1/1 settled-thread reroute** in isolated `lane_driver.send()` tests (`actions=["send"] -> actions=["fresh"]`). Live completion counts, elapsed `scripts/check.sh` times on `#459`/`#463`/`#464`, and post-deploy gate pass rates remain **UNVERIFIED** until the live lane runs them.

## 6. Measured before / after
- **Before (baseline on `716e7a5a`)**:
  - `AGENT-RULES.md:9`: `timeout 300` cap for non-bootstrap commands; `lane.check_step("shyamsivakumar/alpha-agent", ...)` omitted an explicit `timeout 900` override, and `fix-check` capped commands at `timeout 300`.
  - `lane_driver.py:950`: `sendable` omitted `not thread.get("settled")` -> isolated `send_to({"status": "completed", "settled": True, ...})` attempted `t3_thread_send` (`actions=["send"]`), hitting `thread_not_sendable`.
  - `ticket.assemble_brief(..., type="design")`: no `best-of-25` skill reference (`0` matches).
- **After (measured on head)**:
  - `alpha-check-cap` (`58de147f`, merged in `#1323`): `lane.check_step("shyamsivakumar/alpha-agent", ...)` emits `timeout 900 bash scripts/check.sh` (`3.0x` timeout ceiling vs `300s`); isolated `send_to({"status": "completed", "settled": True, ...})` returns `"fresh (old settled): receipt"` with `actions=["fresh"]` (`1/1` rerouted); `coordinator/overnight/selftest.py` exits `0` (all suites `PASS`). Live `#459`/`#463`/`#464` completion counts and elapsed times are not claimed here and remain `UNVERIFIED` pending live lane runs.
  - `best-of-25`: `test_best_of_25_only_on_non_trivial_tickets` verifies `BEST_OF_25_SKILL_PATH` appears for `type="design"` and `type="large"` and is omitted for `standard`, `chore`, `quick` (`10/10` tests in `tests/test_answer_format.py` `OK`).
