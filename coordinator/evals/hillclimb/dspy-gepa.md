# P14 — DSPy and GEPA Passes on the Frozen `#844` Eval Set

## Setup

- **Task**: Coordinator decision-card option selection (`~/Code/coordinator/evals/hillclimb`), predicting Shyam's approval choice across factory decision cards (`model_choice`, `size_exception`, `recut`, `release/merge`, `money/access`).
- **Frozen Split**: `HELDOUT` (`n = 27` scored cases, `3` unscored cases without discrete options). `FINAL` split was never touched.
- **Scorer**: `evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --repeats 5` (`score.lock` verified unchanged before and after runs).
- **Model**: `morph-dsv41flash` (`5` paired repeats per case, same temperature/decoding settings across baseline and treatment arms).
- **Judge / Label Validation**: `133` total labels (`131` with options; DEV `87.9%` agreement, HELDOUT `88.9%` agreement per `~/Code/coordinator/evals/hillclimb/README.md`).

### Candidates Evaluated (Derived from DEV Split Only)

1. **DSPy pass (`dspy`)**: Score-driven policy rules distilled from DEV split accuracy — distinguishes agent-must-ask rules from Shyam's approval preferences, splits oversized/recut cards into smaller PRs, approves verified progress, picks recommended low-cost working model routes, and rejects/holds only on failing checks, missing proof, or unapproved spend/scope.
2. **GEPA pass (`gepa`)**: Failed-trace reflection rules distilled from four recurring DEV miss classes (over-refusal on passing checks, pausing factory instead of picking working fallback model, failing to re-cut oversized/3-round-failed PRs, over-refusing low-cost unblocking steps).

## Held-Out Results (`n = 27`, `repeats = 5`)

| Pass | Arm Mean (5 repeats) | Baseline Mean (5 repeats) | Paired Lift | `paired_se` | Noise Band (`2 * SE`) | `beats_noise` | Prompt PR Opened? |
|---|---|---|---:|---:|---:|---|---|
| **DSPy (`dspy`)** | `83.70%` (`81.5, 85.2, 81.5, 81.5, 88.9`) | `80.74%` (`77.8, 81.5, 81.5, 74.1, 88.9`) | **`+2.96 pts`** | `5.41 pts` | `10.82 pts` | **`False`** | **No** |
| **GEPA (`gepa`)** | `85.93%` (`88.9, 88.9, 85.2, 85.2, 81.5`) | `80.00%` (`77.8, 85.2, 81.5, 74.1, 81.5`) | **`+5.93 pts`** | `5.53 pts` | `11.06 pts` | **`False`** | **No** |

## Verdict

- **Neither DSPy (`+2.96 pts` vs `10.82 pts` noise band) nor GEPA (`+5.93 pts` vs `11.06 pts` noise band) beat the `2 * paired_se` noise floor on the frozen held-out split (`beats_noise = False`).**
- **GEPA was directionally strongest** (won 4/5 repeats, tied 1/5, hitting `88.9%` twice — right at the `88.9%` HELDOUT judge-agreement ceiling), which explains why a `> 11 pts` lift above an `80%` baseline is mathematically near the ceiling on `n = 27`.
- Per `#1016` acceptance criterion 2 and P18: **no prompt-change PR is opened** and **P14 stays `Planned`**. Re-testing requires a larger held-out set (`n >= 100`) or a lower-ceiling task where `2 * paired_se` is smaller than the headroom to the label ceiling.
