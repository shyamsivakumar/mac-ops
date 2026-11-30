# Item J — ADK trajectory grading + delusional high-value (report only)

Coder → Shyam approved. **No merges until Shyam picks.** Decision queue unchanged.

Sources: (1) Google Cloud ADK agent course (trajectory grading, deterministic
vs LLM judge, separate verifier, hard stops). (2) hooeem “delusional coding
prompts” high-value quadrant.

---

## 1. ADK-style eval inventory (Coordinator + reviewers)

| Requirement | Status | Evidence | Gap |
| ------------- | -------- | ---------- | ----- |
| Trajectory | Partial | `score.py` quota/turns | No tool-order grade |
| Structured checks | Have | `gate_policy.py` | — |
| LLM judge | Partial | `GATE_BAR` in Astra prompt | No subjective-only path |
| Clean verifier | Partial | Astra gate via `coordq` | Self-review not clean |
| Iteration cap | Have | `GATE_ROUND_CAP` in `lane_driver.py` | Per-PR only |
| Time cap | Have | `AGENT-RULES.md` 5/10/20 min | Several clocks |
| Token budget | Have | coordq spend ledger | Not uniform |

### Bottom line (1)

You already have **separate gate verifier**, **structured verdict lines**,
**round / time / spend stops**. You do **not** yet grade Coordinator or
reviewer success on **tool trajectories**, and the builder’s self-check is
**not** a clean-context verifier.

---

## 2. Delusional high-value — mac-ops counts (real)

### Correction (2026-11-30)

The first version said **200** merged PRs. That number was the `--limit 200`
cap, not the real total. The 18 / 6 counts below cover only the newest 200.
Recount over the full window with `--limit 1000`:

- **594** merged PRs (`merged:>=2026-10-31`; earliest merge 2026-11-01).
- **70** bug-fix PRs by a fixed title rule (rule and full list in
  `bugfix-594.json`). The rule has known false positives, for example #1050
  (spend-cap feature) and #966 (lint-only).
- **33 / 70** changed no `tests/`, `selftest`, or `test_*.py` file.
- **0 / 70** added a property, hypothesis, or fuzz test.

The hand-curated table below is kept as a sample of the newest 200.

### Window (original, truncated to newest 200)

Merged mac-ops PRs with `merged:>=2026-11-01`: **200** shown by `gh pr list`
(capped by `--limit 200`).

### Bug-fix set (authoritative)

**18** PRs whose primary purpose is correcting incorrect/broken coordinator or
check behavior (fix / retry / missing / prune / flush / flake / cooldown /
stall / harden / selftest-correctness / non-deadlocking).  
**Excluded:** greenfield features (e.g. spend-cap delivery as product),
lint-only (#966), design (#897), holdout growth (#996), HQFlow pilots.

### Without a regression or property test file change: **6 / 18**

| PR | Title | Test change? |
| ---- | ------- | -------------- |
| #1274 | Retry gate on `thread_not_found` | **none** (evidence only) |
| #1273 | Drop `flush=True` lane_driver crash | **none** |
| #1271 | Prune receiptless gatedHeads | **none** |
| #1141 | kpane clear message when mod missing | **none** |
| #949 | Fast check runs selftest as installed | **none** |
| #857 | Reference verb only in reference position | **none** |

The other **12 / 18** touched `tests/` and/or `selftest`.  
**Property / hypothesis / fuzz files in those 18:** **0**.

Raw machine dump: methodology + lists in this folder’s companion JSON
(regenerated at report time from `gh`).

### Top 5 implicit assumptions → checked invariants (tick + gate)

| # | Assumption (today implicit) | Where | Proposed invariant |
| --- | ---------------------------- | ------- | ------------------- |
| 1 | Builder SHA is PR head | lane_driver.py, gate_policy.py | OID == SHA |
| 2 | One tick runs | coord-tick flock | Two ticks: one runs |
| 3 | Stale snapshot not PR gone | prune_round_caps | stale ⇒ keep keys |
| 4 | givenUp blocks until head changes | coordq | Same head ⇒ no relaunch |
| 5 | Size matches ticket size | gate_policy.size_text | Count == code_size |

---

## 3. Skill menu PR

High-value quadrant list added as a **menu** on the new `be-delusional` skill
(canonical wiki copy). Gated PR — **do not merge until Shyam picks**:

- Skill PR: <https://github.com/shyamsivakumar/sams-llm-wiki/pull/335>

---

## Links

- Report PR: <https://github.com/shyamsivakumar/mac-ops/pull/1282>
- This report (branch `itemj-adk-delusional`): `evidence/MO-itemJ/REPORT.md`
- Bug-fix JSON: `evidence/MO-itemJ/bugfix-30d.json`
- Skill PR (gated): <https://github.com/shyamsivakumar/sams-llm-wiki/pull/335>
