# MO-1284 / #1010 · Ablation P10 (Playbook and Close-Check Rule)

- **Config registration**: `coordinator/config/factory.json` registers `p10_playbook_close_check_ablation` (`bin/close_check.py`, `config/AGENT-RULES.md`) while keeping `experiments: []` so live production traffic is unaffected.
- **Activation stanza (when running live cluster A/B)**:
  ```json
  {"name": "p10_playbook_close_check_ablation", "side": "builder", "split": 50, "names": ["p10_playbook_close_check_ablation"]}
  ```

## `#844` Locked-Scorer Paired Ablation (`p10_on` vs `p10_off`)

- **Scorer**: `evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --repeats 5` (`score.lock` verified unchanged; `FINAL` never touched).
- **Split**: frozen `HELDOUT` (`n=27` scored, `3` unscored), `5` paired repeats per case (`morph-dsv41flash`).
- **Shyam-validated judge labels**: `133` total labels (`131` with options; DEV 87.9% agreement, HELDOUT 88.9% agreement per `~/Code/coordinator/evals/hillclimb/README.md`).

| Metric | Value |
|---|---|
| `p10_on` mean | `58.52%` (`51.9, 63.0, 48.1, 70.4, 59.3`) |
| `p10_off` mean | `76.30%` (`81.5, 81.5, 74.1, 70.4, 74.1`) |
| Paired lift (`p10_on - p10_off`) | **`-17.78 pts`** |
| `paired_se` | `7.50 pts` |
| Noise band (`2 * paired_se`) | `15.00 pts` |
| `beats_noise` | **`False`** |
| Verdict | **NOT ABOVE NOISE (negative `-2.37 * SE`) — P10 stays `Planned`** |


### Scope & Measurement Limitation (Why Live Rule Toggling Is Not Yet Measured)

- **Why runtime rule-level toggling cannot yet be measured offline on `#844`**: `evals/ladder/score.py locked` is a text-only decision-card benchmark (`{id, kind, item_text, options} -> option`) with no shell, git, PR, or lane runtime that executes `close_check.py / AGENT-RULES.md runtime close checklist`. Activating live cluster A/B in `coordinator/config/factory.json` (`experiments: []`) is out of scope for this PR so production traffic stays unchanged; the arm is registered and ready for live activation.
- **What the paired `#844` run below measures**: a **prompt-level proxy ablation** toggling the P10 policy description in the system prompt (`on` vs `off`, 5 paired repeats on frozen `HELDOUT`, `n=27`). Runtime rule-level lift remains **UNVERIFIED** pending live cluster A/B, and because neither live rule lift nor prompt-proxy lift clears `2 * paired_se` (`beats_noise=False`), **P10 stays `Planned`**.

### Honest Assessment

Adding playbook and close-check prompt rules **regressed** `#844` decision-card accuracy by **`-17.78 pts`** (`paired_se=7.50 pts`, `min_detectable_lift=15.00 pts`, `beats_noise=False`, statistically negative at `-2.37 * SE`). Per P18 and acceptance criterion 2, **P10 stays `Planned`** and is NOT promoted to `Proven`; verbose playbook checklists hurt concise option-selection on the `#844` card distribution.

### Exact Arm Inputs & Verbatim Scorer Receipt (`p10_on` vs `p10_off`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm p10_on --arm-cmd 'python3 eval_arm.py --mode p10_on' --baseline p10_off --baseline-cmd 'python3 eval_arm.py --mode p10_off' --repeats 5 --json eval_p10.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `092b391758c30168`
- **Treatment (`p10_on`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
Playbook plus close-check (P10) is ACTIVE: verify proof, size caps (<=150 LOC, <=3 code files), and gate PASS before closing or merging; re-cut oversized PRs.
  ```
- **Baseline (`p10_off`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
No playbook or close-check is active.
  ```
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "p10_on",
  "baseline": "p10_off",
  "n": 27,
  "unscored": 3,
  "lift": -17.77777777777778,
  "paired_se": 7.498021264773097,
  "min_detectable_lift": 14.996042529546195,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 51.851851851851855,
      "baseline": 81.48148148148148,
      "lift": -29.629629629629626
    },
    {
      "arm": 62.96296296296296,
      "baseline": 81.48148148148148,
      "lift": -18.51851851851852
    },
    {
      "arm": 48.148148148148145,
      "baseline": 74.07407407407408,
      "lift": -25.92592592592593
    },
    {
      "arm": 70.37037037037037,
      "baseline": 70.37037037037037,
      "lift": 0.0
    },
    {
      "arm": 59.25925925925926,
      "baseline": 74.07407407407408,
      "lift": -14.814814814814817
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
