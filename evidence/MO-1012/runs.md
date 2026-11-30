# MO-1286 / #1012 · Ablation P13 (Code Mode and Durable Inbox)

- **Config registration**: `coordinator/config/factory.json` registers `p13_codemode_inbox_ablation` (`bin/journal.py`, `pi/extensions/coordinator.ts`) while keeping `experiments: []` so live production traffic is unaffected.
- **Activation stanza (when running live cluster A/B)**:
  ```json
  {"name": "p13_codemode_inbox_ablation", "side": "builder", "split": 50, "names": ["p13_codemode_inbox_ablation"]}
  ```

## `#844` Locked-Scorer Paired Ablation (`p13_on` vs `p13_off`)

- **Scorer**: `evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --repeats 5` (`score.lock` verified unchanged; `FINAL` never touched).
- **Split**: frozen `HELDOUT` (`n=27` scored, `3` unscored), `5` paired repeats per case (`morph-dsv41flash`).
- **Shyam-validated judge labels**: `133` total labels (`131` with options; DEV 87.9% agreement, HELDOUT 88.9% agreement per `~/Code/coordinator/evals/hillclimb/README.md`).

| Metric | Value |
|---|---|
| `p13_on` mean | `78.52%` (`81.5, 77.8, 74.1, 81.5, 77.8`) |
| `p13_off` mean | `72.59%` (`66.7, 77.8, 74.1, 70.4, 74.1`) |
| Paired lift (`p13_on - p13_off`) | **`+5.93 pts`** |
| `paired_se` | `4.75 pts` |
| Noise band (`2 * paired_se`) | `9.50 pts` |
| `beats_noise` | **`False`** |
| Verdict | **NOT ABOVE NOISE — P13 stays `Planned`** |


### Scope & Measurement Limitation (Why Live Rule Toggling Is Not Yet Measured)

- **Why runtime rule-level toggling cannot yet be measured offline on `#844`**: `evals/ladder/score.py locked` is a text-only decision-card benchmark (`{id, kind, item_text, options} -> option`) with no shell, git, PR, or lane runtime that executes `Code Mode tool execution and durable journal inbox in coordinator.ts / journal.py`. Activating live cluster A/B in `coordinator/config/factory.json` (`experiments: []`) is out of scope for this PR so production traffic stays unchanged; the arm is registered and ready for live activation.
- **What the paired `#844` run below measures**: a **prompt-level proxy ablation** toggling the P13 policy description in the system prompt (`on` vs `off`, 5 paired repeats on frozen `HELDOUT`, `n=27`). Runtime rule-level lift remains **UNVERIFIED** pending live cluster A/B, and because neither live rule lift nor prompt-proxy lift clears `2 * paired_se` (`beats_noise=False`), **P13 stays `Planned`**.

### Honest Assessment

Directionally positive (`+5.93 pts`, winning 3/5 repeats and tying 2/5), but below the `2 * paired_se` noise band (`9.50 pts`, `beats_noise=False`). Per P18 and acceptance criterion 2, **P13 stays `Planned`** rather than being promoted to `Proven`.

### Exact Arm Inputs & Verbatim Scorer Receipt (`p13_on` vs `p13_off`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm p13_on --arm-cmd 'python3 eval_arm.py --mode p13_on' --baseline p13_off --baseline-cmd 'python3 eval_arm.py --mode p13_off' --repeats 5 --json eval_p13.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `88635aeb6f2391b6`
- **Treatment (`p13_on`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
Code Mode plus durable event inbox (P13) is ACTIVE: trust durable wake receipts and structured state; continue forward progress when state is verified.
  ```
- **Baseline (`p13_off`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
No Code Mode or durable event inbox.
  ```
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "p13_on",
  "baseline": "p13_off",
  "n": 27,
  "unscored": 3,
  "lift": 5.9259259259259265,
  "paired_se": 4.751945448334662,
  "min_detectable_lift": 9.503890896669324,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 81.48148148148148,
      "baseline": 66.66666666666667,
      "lift": 14.81481481481481
    },
    {
      "arm": 77.77777777777777,
      "baseline": 77.77777777777777,
      "lift": 0.0
    },
    {
      "arm": 74.07407407407408,
      "baseline": 74.07407407407408,
      "lift": 0.0
    },
    {
      "arm": 81.48148148148148,
      "baseline": 70.37037037037037,
      "lift": 11.111111111111114
    },
    {
      "arm": 77.77777777777777,
      "baseline": 74.07407407407408,
      "lift": 3.7037037037036953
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
