# MO-1285 / #1011 · Ablation P12 (Separate-Vendor Gate and 3-Round Cap)

- **Config registration**: `coordinator/config/factory.json` registers `p12_vendor_gate_cap_ablation` (`bin/models.py`, `overnight/lane_driver.py`) while keeping `experiments: []` so live production traffic is unaffected.
- **Activation stanza (when running live cluster A/B)**:
  ```json
  {"name": "p12_vendor_gate_cap_ablation", "side": "gate", "split": 50, "names": ["p12_vendor_gate_cap_ablation"]}
  ```

## `#844` Locked-Scorer Paired Ablation (`p12_on` vs `p12_off`)

- **Scorer**: `evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --repeats 5` (`score.lock` verified unchanged; `FINAL` never touched).
- **Split**: frozen `HELDOUT` (`n=27` scored, `3` unscored), `5` paired repeats per case (`morph-dsv41flash`).
- **Shyam-validated judge labels**: `133` total labels (`131` with options; DEV 87.9% agreement, HELDOUT 88.9% agreement per `~/Code/coordinator/evals/hillclimb/README.md`).

| Metric | Value |
|---|---|
| `p12_on` mean | `78.52%` (`77.8, 81.5, 77.8, 77.8, 77.8`) |
| `p12_off` mean | `73.33%` (`66.7, 77.8, 74.1, 70.4, 77.8`) |
| Paired lift (`p12_on - p12_off`) | **`+5.19 pts`** |
| `paired_se` | `4.22 pts` |
| Noise band (`2 * paired_se`) | `8.43 pts` |
| `beats_noise` | **`False`** |
| Verdict | **NOT ABOVE NOISE — P12 stays `Planned`** |


### Scope & Measurement Limitation (Why Live Rule Toggling Is Not Yet Measured)

- **Why runtime rule-level toggling cannot yet be measured offline on `#844`**: `evals/ladder/score.py locked` is a text-only decision-card benchmark (`{id, kind, item_text, options} -> option`) with no shell, git, PR, or lane runtime that executes `separate-vendor gate routing and 3-round lane cap in lane_driver.py`. Activating live cluster A/B in `coordinator/config/factory.json` (`experiments: []`) is out of scope for this PR so production traffic stays unchanged; the arm is registered and ready for live activation.
- **What the paired `#844` run below measures**: a **prompt-level proxy ablation** toggling the P12 policy description in the system prompt (`on` vs `off`, 5 paired repeats on frozen `HELDOUT`, `n=27`). Runtime rule-level lift remains **UNVERIFIED** pending live cluster A/B, and because neither live rule lift nor prompt-proxy lift clears `2 * paired_se` (`beats_noise=False`), **P12 stays `Planned`**.

### Honest Assessment

Directionally positive (`+5.19 pts`, winning 4/5 repeats and tying 1/5), but below the `2 * paired_se` noise band (`8.43 pts`, `beats_noise=False`). Per P18 and acceptance criterion 2, **P12 stays `Planned`** rather than being promoted to `Proven`.

### Exact Arm Inputs & Verbatim Scorer Receipt (`p12_on` vs `p12_off`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm p12_on --arm-cmd 'python3 eval_arm.py --mode p12_on' --baseline p12_off --baseline-cmd 'python3 eval_arm.py --mode p12_off' --repeats 5 --json eval_p12.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `6c7e4cf112acee5e`
- **Treatment (`p12_on`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
Separate-vendor gate with 3-round cap (P12) is ACTIVE: approve gate-PASS merges; on 3-round failures or oversized PRs, re-cut into smaller PRs rather than looping.
  ```
- **Baseline (`p12_off`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
Single-vendor review with no round cap.
  ```
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "p12_on",
  "baseline": "p12_off",
  "n": 27,
  "unscored": 3,
  "lift": 5.185185185185186,
  "paired_se": 4.215369057135425,
  "min_detectable_lift": 8.43073811427085,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 77.77777777777777,
      "baseline": 66.66666666666667,
      "lift": 11.1111111111111
    },
    {
      "arm": 81.48148148148148,
      "baseline": 77.77777777777777,
      "lift": 3.7037037037037095
    },
    {
      "arm": 77.77777777777777,
      "baseline": 74.07407407407408,
      "lift": 3.7037037037036953
    },
    {
      "arm": 77.77777777777777,
      "baseline": 70.37037037037037,
      "lift": 7.407407407407405
    },
    {
      "arm": 77.77777777777777,
      "baseline": 77.77777777777777,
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
