# MO-1290 / #1016 · P14 DSPy and GEPA Passes on Frozen `#844` Eval Set

## Commands Run

1. **DSPy pass (`dspy` vs `baseline`, `repeats=5`, frozen `HELDOUT`)**:
   ```
   evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --repeats 5
   ```
   - Wall time: `334.8s` (`morph-dsv41flash`, `n=27` scored, `3` unscored)
   - Result: `arm=83.70%` (`81.5, 85.2, 81.5, 81.5, 88.9`), `baseline=80.74%` (`77.8, 81.5, 81.5, 74.1, 88.9`)
   - **`lift = +2.96 pts`**, **`paired_se = 5.41 pts`**, **`min_detectable_lift = 10.82 pts`**, **`beats_noise = False`**

2. **GEPA pass (`gepa` vs `baseline`, `repeats=5`, frozen `HELDOUT`)**:
   ```
   evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --repeats 5
   ```
   - Wall time: `336.6s` (`morph-dsv41flash`, `n=27` scored, `3` unscored)
   - Result: `arm=85.93%` (`88.9, 88.9, 85.2, 85.2, 81.5`), `baseline=80.00%` (`77.8, 85.2, 81.5, 74.1, 81.5`)
   - **`lift = +5.93 pts`**, **`paired_se = 5.53 pts`**, **`min_detectable_lift = 11.06 pts`**, **`beats_noise = False`**

## Invariants Verified

- `~/Code/coordinator/evals/hillclimb/score.lock`: untouched (`sha256` unchanged).
- `FINAL` split: untouched.
- Prompt / skill / playbook files changed: **0** (per acceptance criterion 2, no prompt-change PR is opened because neither pass cleared `2 * paired_se`).
- Status: **P14 stays `Planned`** (`0 Proven` under P18).
