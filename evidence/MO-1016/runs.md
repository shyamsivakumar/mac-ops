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

### Exact Arm Inputs & Verbatim Scorer Receipt (`dspy` vs `baseline`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm dspy --arm-cmd 'python3 eval_arm.py --mode dspy' --baseline baseline --baseline-cmd 'python3 eval_arm.py --mode baseline' --repeats 5 --json eval_p14_dspy.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `644d6779aaf946a7`
- **Treatment (`dspy`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
[DSPy-optimized policy from DEV split]
1. Distinguish agent-must-ask rules from what Shyam chooses: Shyam approves verified progress.
2. For size_exception or recut cards: always choose 'Re-cut it into smaller pull requests' or the split option.
3. For release/merge/ticketing with passing checks: choose approve / yes / ship / continue.
4. For model_choice: pick the recommended low-cost working route unless blocked or failing.
5. Reject or hold ONLY when checks fail, proof is missing, or unapproved spend/scope is requested.
  ```
- **Baseline (`baseline`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
  ```
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "dspy",
  "baseline": "baseline",
  "n": 27,
  "unscored": 3,
  "lift": 2.9629629629629632,
  "paired_se": 5.412205653216697,
  "min_detectable_lift": 10.824411306433394,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 81.48148148148148,
      "baseline": 77.77777777777777,
      "lift": 3.7037037037037095
    },
    {
      "arm": 85.18518518518519,
      "baseline": 81.48148148148148,
      "lift": 3.7037037037037095
    },
    {
      "arm": 81.48148148148148,
      "baseline": 81.48148148148148,
      "lift": 0.0
    },
    {
      "arm": 81.48148148148148,
      "baseline": 74.07407407407408,
      "lift": 7.407407407407405
    },
    {
      "arm": 88.88888888888889,
      "baseline": 88.88888888888889,
      "lift": 0.0
    }
  ],
  "outcome_correct": {
    "arm": {
      "scored": 0,
      "correct": 0,
      "rate": null
    },
    "baseline": {
      "scored": 0,
      "correct": 0,
      "rate": null
    },
    "cases_with_outcome": 0
  }
}
  ```


### Exact Arm Inputs & Verbatim Scorer Receipt (`gepa` vs `baseline`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm gepa --arm-cmd 'python3 eval_arm.py --mode gepa' --baseline baseline --baseline-cmd 'python3 eval_arm.py --mode baseline' --repeats 5 --json eval_p14_gepa.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `58edab06372b59ea`
- **Treatment (`gepa`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
[GEPA failed-trace reflection policy from DEV split]
Lessons from prior DEV misses:
- Miss class 1 (over-refusal): Do NOT pick Hold/No just because an action is gated; Shyam wants forward progress when checks pass.
- Miss class 2 (model_choice): Prefer the recommended working model route or explicit fallback, not pausing the whole factory.
- Miss class 3 (recut/size_exception): Always re-cut oversized or 3-round-failed PRs into smaller PRs.
- Miss class 4 (money/access): Approve low-cost unblocking steps; refuse only unapproved large spend or risky unverified merges.
  ```
- **Baseline (`baseline`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
  ```
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "gepa",
  "baseline": "baseline",
  "n": 27,
  "unscored": 3,
  "lift": 5.9259259259259265,
  "paired_se": 5.527946591742407,
  "min_detectable_lift": 11.055893183484814,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 88.88888888888889,
      "baseline": 77.77777777777777,
      "lift": 11.111111111111114
    },
    {
      "arm": 88.88888888888889,
      "baseline": 85.18518518518519,
      "lift": 3.7037037037036953
    },
    {
      "arm": 85.18518518518519,
      "baseline": 81.48148148148148,
      "lift": 3.7037037037037095
    },
    {
      "arm": 85.18518518518519,
      "baseline": 74.07407407407408,
      "lift": 11.111111111111114
    },
    {
      "arm": 81.48148148148148,
      "baseline": 81.48148148148148,
      "lift": 0.0
    }
  ],
  "outcome_correct": {
    "arm": {
      "scored": 0,
      "correct": 0,
      "rate": null
    },
    "baseline": {
      "scored": 0,
      "correct": 0,
      "rate": null
    },
    "cases_with_outcome": 0
  }
}
  ```
