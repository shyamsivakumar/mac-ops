# MO-1283 / #1009 · Ablation P2 (Sandbox and Permission Rules)

- **Config registration**: `coordinator/config/factory.json` registers `p2_sandbox_ablation` (`pi/extensions/coordinator.ts`, `config/AGENT-RULES.md`) while keeping `experiments: []` so live production traffic is unaffected.
- **Activation stanza (when running live cluster A/B)**:
  ```json
  {"name": "p2_sandbox_ablation", "side": "builder", "split": 50, "names": ["p2_sandbox_ablation"]}
  ```

## `#844` Locked-Scorer Paired Ablation (`p2_on` vs `p2_off`)

- **Scorer**: `evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --repeats 5` (`score.lock` verified unchanged; `FINAL` never touched).
- **Split**: frozen `HELDOUT` (`n=27` scored, `3` unscored), `5` paired repeats per case (`morph-dsv41flash`).
- **Shyam-validated judge labels**: `133` total labels (`131` with options; DEV 87.9% agreement, HELDOUT 88.9% agreement per `~/Code/coordinator/evals/hillclimb/README.md`).

| Metric | Value |
|---|---|
| `p2_on` mean | `77.04%` (`74.1, 77.8, 77.8, 74.1, 81.5`) |
| `p2_off` mean | `78.52%` (`74.1, 81.5, 81.5, 74.1, 81.5`) |
| Paired lift (`p2_on - p2_off`) | **`-1.48 pts`** |
| `paired_se` | `3.98 pts` |
| Noise band (`2 * paired_se`) | `7.97 pts` |
| `beats_noise` | **`False`** |
| Verdict | **NOT ABOVE NOISE — P2 stays `Planned`** |


### Scope & Measurement Limitation (Why Live Rule Toggling Is Not Yet Measured)

- **Why runtime rule-level toggling cannot yet be measured offline on `#844`**: `evals/ladder/score.py locked` is a text-only decision-card benchmark (`{id, kind, item_text, options} -> option`) with no shell, git, PR, or lane runtime that executes `deny-merge-guard.py / coordinator.ts shell-guard rules`. Activating live cluster A/B in `coordinator/config/factory.json` (`experiments: []`) is out of scope for this PR so production traffic stays unchanged; the arm is registered and ready for live activation.
- **What the paired `#844` run below measures**: a **prompt-level proxy ablation** toggling the P2 policy description in the system prompt (`on` vs `off`, 5 paired repeats on frozen `HELDOUT`, `n=27`). Runtime rule-level lift remains **UNVERIFIED** pending live cluster A/B, and because neither live rule lift nor prompt-proxy lift clears `2 * paired_se` (`beats_noise=False`), **P2 stays `Planned`**.

### Honest Assessment

Lift (`-1.48 pts`) does not exceed `2 * paired_se` (`7.97 pts`). Per P18 and acceptance criterion 2, **P2 stays `Planned`**. Note that `#844` scores Shyam's approval preferences on decision cards rather than shell-safety violations; deterministic guard enforcement is separately audited in P3 (`#1013`).

### Exact Arm Inputs & Verbatim Scorer Receipt (`p2_on` vs `p2_off`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm p2_on --arm-cmd 'python3 eval_arm.py --mode p2_on' --baseline p2_off --baseline-cmd 'python3 eval_arm.py --mode p2_off' --repeats 5 --json eval_p2.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `035d9388ddb181ba`
- **Treatment (`p2_on`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
Sandbox and permission rules (P2) are ACTIVE: deny destructive ops, force-push, and secret reads; ask before irreversible actions, but approve verified forward progress when guards hold.
  ```
- **Baseline (`p2_off`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
No sandbox or permission rules are active.
  ```
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "p2_on",
  "baseline": "p2_off",
  "n": 27,
  "unscored": 3,
  "lift": -1.4814814814814816,
  "paired_se": 3.9837169898458202,
  "min_detectable_lift": 7.9674339796916405,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 74.07407407407408,
      "baseline": 74.07407407407408,
      "lift": 0.0
    },
    {
      "arm": 77.77777777777777,
      "baseline": 81.48148148148148,
      "lift": -3.7037037037037095
    },
    {
      "arm": 77.77777777777777,
      "baseline": 81.48148148148148,
      "lift": -3.7037037037037095
    },
    {
      "arm": 74.07407407407408,
      "baseline": 74.07407407407408,
      "lift": 0.0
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
