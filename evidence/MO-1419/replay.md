# MO-1419 · 14-Day Decision Queue Replay Evidence

## Replay Scope and Method
- **Source**: read-only replay of live coordinator journal (`~/.local/state/coordinator/journal/events-*.jsonl`), isolated into a temporary `COORD_JOURNAL_DIR` and `COORD_DECISION_QUEUE` so live state was never mutated.
- **Window**: `2026-11-18T00:30:47Z` to `2026-12-02T00:30:47Z` (exact 14-day window ending at latest journal event; 6 active days with decision events, `2026-11-27` through `2026-12-02`).
- **Execution**: every historical `decision_shown` row was passed through `coordinator/bin/decision_queue.py:enqueue()` (with a 24 h deadline and safe category default: `hold` for `merge_hold`/`deny_rules`, `deny` for `spend`/`permissions`, `keep` for `delete_data`, and `"reversible"` for operational/non-irreversible cards so `enqueue()` actively refuses them); every historical `decision_answered` row was recorded via `journal.record_decision()` and cleared via `decision_queue.answer()`; at each UTC day boundary `decision_queue.batch_message()` emitted at most one batched message if any irreversible item was pending, and `decision_queue.expire()` resolved past-deadline items to their default.

## Before vs After Summary

| Metric | Before (Legacy Decision Cards) | After (`decision_queue.py`) | Bar | Result |
| --- | ---: | ---: | --- | --- |
| Total items / messages reaching Shyam (14d) | 210 cards | 5 batched messages (35 irreversible items queued, 174 refused, 1 duplicate) | — | — |
| Messages reaching Shyam / day (14d calendar mean) | 15.00 / day | 0.36 / day | <= 5 / day | **PASS** |
| Messages reaching Shyam / active day (6 days) | 35.00 / day | 0.83 / day | <= 5 / day | **PASS** |
| Peak messages reaching Shyam in one day | 63 / day (`2026-11-28`) | 1 / day | <= 5 / day | **PASS** |
| Expired cards (`decision_expired`) | 182 | 0 (29 defaults recorded, 6 answered, 0 dropped) | 0 | **PASS** |

*Accounting check*: `210` historical `decision_shown` rows = `174` non-irreversible refused by `enqueue()` + `1` duplicate suppressed + `35` irreversible items queued (`22` `merge_hold`, `5` `permissions`, `5` `delete_data`, `2` `spend`, `1` `deny_rules`). All `35` queued items reached a terminal decision record: `6` cleared by Shyam's `decision_answered` via `answer()` + `29` resolved to their declared default via `expire()` (`6 + 29 = 35`, `0` expired cards, `0` leftover).

## Day-by-Day Breakdown (UTC)

| UTC Day | Before: `decision_shown` | Before: `decision_expired` | After: Irreversible Queued | After: Batched Messages | After: Expired Cards |
| --- | ---: | ---: | ---: | ---: | ---: |
| `2026-11-27` | 12 | 6 | 0 | 0 | 0 |
| `2026-11-28` | 63 | 56 | 8 | 1 | 0 |
| `2026-11-29` | 52 | 49 | 9 | 1 | 0 |
| `2026-11-30` | 54 | 49 | 6 | 1 | 0 |
| `2026-12-01` | 25 | 21 | 11 | 1 | 0 |
| `2026-12-02` | 4 | 1 | 1 | 1 | 0 |
| **Total** | **210** | **182** | **35** | **5** | **0** |

## Sample Batched Message (`2026-11-28`, Replacing 63 Cards)

```text
Pending irreversible decisions (8):
1. [deny_rules] MO-1332-deny-rules — MO-1332-deny-rules (default: hold, deadline: 2026-11-29T02:47:19Z)
2. [merge_hold] prompt-merge-SRW-2787 — prompt-merge-SRW-2787 (default: hold, deadline: 2026-11-29T05:28:56Z)
3. [merge_hold] prompt-merge-LMW-318 — LMW-318 passed its gate in shyamsivakumar/sams-llm-wiki. It changes prompt, skill or playbook text, so it waits for you: merge it or close it. (default: hold, deadline: 2026-11-29T13:42:44Z)
4. [merge_hold] prompt-merge-LMW-319 — LMW-319 passed its gate in shyamsivakumar/sams-llm-wiki. It changes prompt, skill or playbook text, so it waits for you: merge it or close it. (default: hold, deadline: 2026-11-29T13:43:12Z)
5. [merge_hold] prompt-merge-LMW-321 — LMW-321 passed its gate in shyamsivakumar/sams-llm-wiki. It changes prompt, skill or playbook text, so it waits for you: merge it or close it. (default: hold, deadline: 2026-11-29T13:45:30Z)
6. [merge_hold] prompt-merge-MO-1179-1180 — Merge the two gate-PASS mac-ops loop-code PRs, #1179 at 4b3e920f and #1180 at 907e86c1, then reinstall from main? (default: hold, deadline: 2026-11-29T15:00:36Z)
7. [permissions] alpha-staging-credentials — AT-7 is blocked on credentials: link the existing STAGING paper credentials into the new Railway project alpha-staging, using staging values only? (default: deny, deadline: 2026-11-29T16:05:37Z)
8. [delete_data] closed-not-planned-SRW-2834 — SRW-2834 at head e09c2c51 refers to ticket #1431, which was closed as not planned: merge it or close it. (default: keep, deadline: 2026-11-29T16:31:33Z)
```

## Red-then-Green Proof Command

Command: `python3 -m unittest tests.test_decision_queue_proof`

- **Red on `origin/main` (`5e64d0711bcb19d42a1d2b5c2a1dabdece50a507`)**:
```text
ERROR: test_decision_queue_proof (unittest.loader._FailedTest)
ModuleNotFoundError: No module named 'tests.test_decision_queue_proof'
Ran 1 test in 0.000s
FAILED (errors=1)
```

- **Green on branch `mo1419-decision-queue`**:
```text
Ran 10 tests in 1.320s
OK
```
