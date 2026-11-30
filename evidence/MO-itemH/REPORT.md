# Item H — Spawn more overlords (report only)

Source: Coder → Shyam approved. Article framing: cavemanloverboy / dswarm
(3 primitives: nested spawn, agent-to-agent messages, shared board; topology
as data). **No merge. No deletes.** Decision #1 still Shyam's.

Corpus: last **20 merged** mac-ops PRs (updated DESC through #1280), harvested
2026-11-30 from PR bodies + issue comments + review bodies. Gate findings =
lines tagged critical/major/minor, Astra VERDICT rounds, and builder
self-review majors that named a defect. Replay is a **structured paper
tournament** against that published evidence (no new model spend).

---

## 1. DIRECT — Confirmer / refuter / synthesizer for gate findings

### Design (1 round, then synthesizer)

On every gate finding `F` (critical/major/minor with file:line + claim):

| Role | Spawn | Input | Output |
| ------ | ------- | ------- | -------- |
| **Confirmer** | nested from gate | `F` + diff hunk + ticket In/Out + proof file | `CONFIRM` or `WEAK` + 1–3 evidence cites |
| **Refuter** | nested from gate (no shared scratch with confirmer) | same as confirmer | `REFUTE` or `STANDS` + counter-evidence |
| **Synthesizer** | nested after both finish; reads both briefs only | confirmer + refuter + `F` | `KEEP` / `DROP` / `DOWNGRADE` + one-line reason |

**Board posts (shared):** finding id, PR head, role briefs, synthesizer
verdict. Agents may message each other only through the board (no silent
side channel).

**KEEP** = finding stays on the bar (blocks or Left-for-later as today).  
**DROP** = false / out-of-scope / already fixed on head / process nit that
duplicates a machine check.  
**DOWNGRADE** = real but severity wrong (e.g. major→minor).

Hard stays (not overridable by synthesizer): secrets, deny-rules, spend caps,
`git push` / `gh pr merge` denials, wrong-head Builder check.

### Replay on last 20 merged PRs

PRs with **no extractable finding text** in bodies/comments (12): #1279,

# 1276, #1271, #1270, #1268, #1259, #1251, #1256, #1247, #1244, #1241, #1239

CRS n/a (nothing to tournament). Several still show harness `VERDICT: PASS`
receipts without quoting findings.

| PR | Finding (published) | Confirmer | Refuter | Synthesizer | Evidence |
| ---- | --------------------- | ----------- | --------- | ------------- | ---------- |
| #1250 | **Major**: `prune_round_caps` treats missing PR in a *stale* snapshot as closed → can erase live round caps | CONFIRM — PR body quotes failing selftest once guard removed | STANDS — fix round `199e7258` + red proof named | **KEEP** | Astra `VERDICT: FAIL` on `7d5b7ffb`; fix closed the major |
| #1252 | **Major** (self-review): cooldown `expires_at` recorded but `is_blocked` ignored it | CONFIRM — named store/read path | STANDS — fixed before gate | **KEEP** (pre-gate) | PR body self-review; later gate PASS |
| #1280 | **Minor**: proof omits checked SHA / per-check statuses | WEAK — receipt exists, format incomplete | REFUTE for *merge block* — 0 runtime lines, rules complete | **DROP** as merge blocker; note as hygiene | Astra PASS; Left for later |
| #1274 | **Minor**: generic `evidence/check-proof.md` non-ancestor of head | WEAK — process nit | REFUTE — PR-specific `evidence/MO-1266/check-proof.md` covers head | **DROP** | Final Astra PASS on `ee7c3481` |
| #1274 | **Minor**: runtime count over 150 by 12 | CONFIRM — size publisher | STANDS until shrink | **KEEP** then cleared by size trim | Size status held merge until ≤150 |
| #1273 | **Minor**: wrong check-proof path cited | WEAK | REFUTE — `evidence/MO-1272/check-proof.md` is the real receipt | **DROP** | Final PASS |
| #1273 | **Minor**: install/live observation pending | WEAK — post-merge ops | REFUTE for gate bar | **DROP** for gate | Left for later |
| #1250 | Several **minors** (Finish selftest, ticket-list outside try, blanks, size) | mixed | mostly REFUTE as non-blocking / out of In | **DROP** for bar; 1–2 **KEEP** as Left-for-later hygiene | Gate Left-for-later lists |
| #1263 | Ambiguous Amp builder-read (in PR summary; not a tagged Major line on final) | — | — | n/a on final | Merged without tagged finding on final head |
| #1248/#1255 | Self-review notes 429 / no major | — | — | n/a | No KEEP findings |

### Counts (paper replay)

| Bucket | Count |
| -------- | ------: |
| Findings scored | **10** (from 8 PRs with extractable finding text) |
| **KEEP** (real) | **3** (#1250 major; #1252 major; #1274 size-over-cap while open) |
| **DROP** (false / non-blocking for gate) | **7** |
| PRs with no findings to score | **12** |

Interpretation: on this corpus a 1-round CRS would have **kept the two
correctness majors and the hard size miss**, and **dropped proof-path /
post-merge / Left-for-later noise** that already failed to block merge.
It would **not** invent findings for the 12 quiet PRs.

Caveat: earlier FAIL rounds that were rewritten off the PR body before merge
are under-counted; journal `gate_disagreements` had **no rows** for these 20
PR numbers.

---

## 2. UPSTREAM — Coordinator topology as data

See `topology-spec.yaml` (same folder). Short map:

```
tick (coord-tick) → board / alerts
     ↓
lanes (lane_driver) → start builders, merge on gate PASS, round caps
     ↓
coordq slot pool → start / refill / spend / stall
     ↓
gatekeep → size status, dead-gate retry, launch reviewers (Astra…)
     ↓
reviewers → VERDICT on board; lane merges (personal) / stop (ascend)
```

**Primitives already present:** nested spawn (`t3_thread_launch` /
orb dispatch), agent messages (thread send / board cards), shared board
(`BOARD`, `decisions.json`, queue `gatedHeads`, journal).

### Hardcoded code a topology spec could replace (feed Item F delete test)

Candidates to **delete or shrink once a loader exists** (Item F):

| Hardcoded today | File(s) | Spec field that replaces it |
| ----------------- | --------- | ------------------------------- |
| TaskType → model chains | `coordinator/models.json` + `coordq` router | `roles.*.model` / `routes` |
| Who launches gates vs builders | `coordq` gatekeep / start | `edges.spawn` |
| Lane merge vs reviewer-merge | `gate_policy.merge_mode` / `MERGE_REPOS` | `roles.gate.on_pass` |
| Round-cap = 3 + waive labels | `lane_driver` `GATE_ROUND_CAP` | `policies.round_cap` |
| Size 150/3 | `gate_policy` / `coordq` size status | `policies.size` |
| Orb vs local workspace | `orb_dispatch` / models orb flags | `roles.*.runtime` |
| Reviewer vendor rotation order | `models.json` review list | `roles.reviewer.pool` |
| CRS (this report) if adopted | new | `topologies.finding_crs` |

### Must stay hard (do not delete)

- Per-role **permissions** / deny-rules (`runtime/agents/deny-rules.json`,
  machine guard) — Ascend reads, secret globs, ask/deny families.
- **Spend caps** and stall stop (`coordq spend`, token caps).
- **Model-per-role allowlists** as safety rails (spec may *select*, not
  invent unconstrained models).
- **`git push` to main/master** and **`gh pr merge`** denials outside
  personal repos (deny-rules + AGENT-RULES).

---

## 3. MOVE 37 — Topology tournament for backlog cards

**Problem (not solution):** pick *how* a card is worked (who spawns whom,
who talks, what hits the board) so quality/cost fit the card type—without
hardcoding one pipeline for every ticket.

**Hidden assumptions:** (1) one topology fits all card types; (2) topology
must be code; (3) learning needs live spend before any measurement.

| Move | Core | Risk | Cheap first test |
| ------ | ------ | ------ | ------------------ |
| **Direct** | Keep today's lane→builder→Astra gate; document it as `topology: default` | Misses cheaper shapes for docs/research | Label 20 past cards with topology=default (done implicitly) |
| **Upstream** | Delete role-specific branches in `coordq`/`lane_driver` by loading `topology-spec.yaml` only | Spec bugs become outages | Load-only dry run: print resolved topology for 10 ticket types, no dispatch |
| **Move 37** | One backlog card → **2–3 scratch topologies in parallel** (e.g. `default`, `finding_crs`, `drafter_critic`); gate synthesizer picks winner; store win rates by card type on the board | Cost ×N; noisy winners | **Replay 5 past cards offline** (below) |

### Recommended: Move 37 with offline replay first

**Cheap first test (5 past cards), numbers UNVERIFIED until measured:**

| Card (historical) | Type | Topologies tried (paper) | UNVERIFIED winner |
| ------------------- | ------ | -------------------------- | ------------------- |
| #1250 round-cap stale | fix / correctness | default vs finding_crs | finding_crs (major caught) |
| #1252 cooldown expiry | fix | default vs finding_crs | finding_crs (self-review major) |
| #1280 REA rules | docs/config | default vs map_reduce_docs | default (CRS would only drop minors) |
| #1273 flush=True | tiny fix | default vs finding_crs | default (only proof-path noise) |
| #1276 parking missing thread | standard fix | default vs drafter_critic | default UNVERIFIED |

Do **not** treat the winner column as measured lift. Next measured step
(after Shyam picks): scratch branches only, spend-capped, board records
topology id + outcome; no main merge from the tournament itself.

---

## Links

- Topology spec: `evidence/MO-itemH/topology-spec.yaml`
- Item F delete-candidate list: `evidence/MO-itemH/item-f-delete-candidates.md`
- This report stays **open / report-only** until Shyam picks a next step.
