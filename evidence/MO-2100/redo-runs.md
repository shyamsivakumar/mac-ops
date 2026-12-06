# MO-2098 / #2100 Attempt 2 (Redo) Empirical Proof Runs

Proof command: `python3 -m unittest tests.test_v2_land_replay_proof`

## 1. Red on `origin/main` (`098a473bcc0872f27dd9f8540c3d91977131d541`) — behavioral zero-witness regression

On `origin/main`, `_ZW_RE` in `coordinator/v2/land.py:14` did not match modifier-word prose findings (`"**F1 · Major — The replay has zero ticket witnesses.**"` from verbatim recorded gate reply `mcp:launch:fb5b51d70c6eec1c079bc9171209c682bb6aabc00872f8c6ac7929ade6d437b8`, `MO-1911 review #1919 e4ea3fcf`). Without the JSON block, `origin/main` allowed a vacuous loose-merge `("merge", "loose_merge_fail", ...)` instead of `("hold", "zero_witness_proof", ...)`:

```text
FAIL: test_recorded_zero_witness_finding_holds_whatever_verdict_says (tests.test_v2_land_replay_proof.V2LandZeroWitnessTests)
AssertionError: Tuples differ: ('merge', 'loose_merge_fail', 'e4ea3fcfcc1e319cebfa655f83772884bde2f6ce', 1911) != ('hold', 'zero_witness_proof', 'e4ea3fcfcc1e319cebfa655f83772884bde2f6ce', 1911)
Ran 12 tests in 4.418s
FAILED (failures=1)
```

## 2. Green on branch `mo2100-v2-land-redo`

```text
$ python3 -m unittest -v tests.test_v2_land_replay_proof
Ran 12 tests in 4.154s
OK
```

## 3. F3 Provenance — Verbatim Recorded Gate Replies (2026-12-05, verified byte-for-byte against `~/.t3/userdata/statev2.sqlite`)

1. **Positive zero-witness finding (hold)**:
   - Thread: `mcp:launch:fb5b51d70c6eec1c079bc9171209c682bb6aabc00872f8c6ac7929ade6d437b8` (`MO-1911 review #1919 e4ea3fcf`, `gpt-6.2-astra`)
   - Item: `turn-item:provider:codex:native-item:msg_0bee540538a07932016b14775d867887d2bff19de7f0c6cf2c` @ `2026-12-05T20:43:33.008Z`
   - Finding: `**F1 · Major — The replay has zero ticket witnesses.**` and JSON `"bar_clause": "Zero-witness proof"`
   - Result on ticketed `shyamsivakumar/mac-ops#1919`: `("hold", "zero_witness_proof", "e4ea3fcfcc1e319cebfa655f83772884bde2f6ce", 1911)` (both full reply, prose-only without JSON, and forced-PASS tail; refuses loose-merge).
2. **Mention-only under `Failure paths checked:` / `ACCEPTANCE met` (no hold)**:
   - Thread: `mcp:launch:c38bdd76f06b8691c2d03d92e4679b89d594b0ae85289a677ead8933e62a2063` (`AT-726 review #731 3a817a49`, `2026-12-05T03:06:10.573Z`)
   - Result: `land._has_zero_witness == False`; `land.decide` returns `("wait", "gate_fail")`, NOT `zero_witness_proof`.
3. **Mention-only `VERDICT: PASS` reply (`"is not a zero-witness proof"`, no hold)**:
   - Thread: `mcp:launch:435b14790cbcd5ee39f365b14ad74f7af49cb6687764735db9eac77b67870117` (`MO-PR review #1907 c5f756bb`, `2026-12-05T07:47:16.416Z`)
   - Result: `land.decide` returns `("merge", "gate_pass")`.

## 4. F1 Full-Population Non-Circular Replay of 2026-12-05 (All 53 Real Harness-Touched PRs)

Stripped **all** old `gate_verdict` rows from the 2026-12-05 journal and replayed all **90** completed recorded gate transcripts from `~/.t3/userdata/statev2.sqlite` + `~/Code/coordinator/queue/orb-projects.json` + `~/Code/coordinator/queue/orb-read-cache.json` + journal `attempt_ended` timestamps (zero fabricated timestamps; threads discovered strictly from `launched (kind="gate")` without consulting `gate_verdict`), cutting merged PRs strictly before the earliest of `merge_intent`, `merged.data.merged_at`, and `merged.ts`:

- **All real harness-touched PRs (raw old-action agreement, zero `gate_verdict` read)**: **51 / 53 (96.23%)** (`0` `new_bug`, `0` unknown shapes).
- **All 4 previously-missing `drive.py` (`path="harness"`) merges** (`mac-ops#1923`, `#1926`, `#1931`, `#1935`): **4 / 4 (100.00%)** now match (`merge`, `loose_merge_fail`).
- **Holds (pre-action)**: **4 / 4 (100.00%)**; **Closes (pre-`ticket_closed`)**: **4 / 4 (100.00%)**; **Mid-flight `wait`**: **53 / 53 (100.00%)**.
- **Policy-correct decisions (`0 new_bug`)**: **53 / 53 (100.00%)**.
- **Exact 2 mismatches (both `old_bug`)**:
  1. `shyamsivakumar/mac-ops#1919` (`e4ea3fcfcc1e319cebfa655f83772884bde2f6ce`): old `merge` vs v2 `hold` (`zero_witness_proof`, `old_bug_vacuous_loose_merge`). The old harness loose-merged `#1919` on `2026-12-05T20:48:38Z` despite `mcp:launch:fb5b51d70...` flagging `**F1 · Major — The replay has zero ticket witnesses.**` (`bar_clause: "Zero-witness proof"`). Acceptance Item 1 explicitly forbids merging any zero-witness head, making `>= 99%` raw old-action agreement on `N = 53` (`52/53 = 98.11% < 99%`) mathematically incompatible with Acceptance Item 1.
  2. `shyamsivakumar/mac-ops#1894` (`e078436799609d0ccb3f1e32d5f309baad3980a8`): old `wait` vs v2 `hold` (`round_cap`, `old_bug_missed_intermediate_fail_round`). All 3 heads (`69669d3c`, `f9260949`, `e0784367`) received completed `VERDICT: FAIL` gate transcripts (recorded transcript completion times `02:04:17Z`, `02:14:43Z`, `02:21:57Z`; head 2 has no journal `gate_verdict`, indicating the old lane did not record the intermediate round before head 3 was pushed).
- **Journal-only baseline (without `statev2.sqlite` / `orb-projects.json`)**: **49 / 53 (92.45%)** (4 `old_bug_unlogged_harness_verdict` from `drive.py`: `#1923`, `#1926`, `#1931`, `#1935`).

## 5. F2 Blocker — Pre-Existing `origin/main` (`098a473bc`) Out-of-Scope Fast-Check Failures

Running the full fast-check on clean `origin/main` (`098a473bc`, zero PR edits) fails on two regressions introduced by commit `11a6f2d6b` (`#2108`, lifting the `mac-ops` size cap) in files under `#2100` `Scope Out` (`coordinator/bin`, `coordinator/overnight`, existing unrelated tests):

1. `mypy`: `coordinator/bin/core_policy.py:624: error: Need type annotation for "STRICT_SIZE_REPOS" [var-annotated]` (exit 1).
2. `installed_selftest`: `FAIL gate-round-cap: expected 'parked', got '#40 fix: sent'` (`tests/overnight_selftest_proof.py:2556`).

Because modifying `coordinator/bin` or `tests/overnight_selftest_proof.py` is prohibited by `#2100` `Scope Out`, `evidence/MO-2100/check-proof.md` cannot record all rows `passed` until `origin/main` fixes those two `11a6f2d6b` regressions.
