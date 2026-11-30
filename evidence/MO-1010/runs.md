# MO-1284 / #1010 · Ablation P10 (Playbook and Close-Check Rule)

- **Config registration**: `coordinator/config/factory.json` registers `p10_playbook_close_check_ablation` (`coordinator/bin/close_check.py`, `coordinator/config/AGENT-RULES.md`) while keeping `experiments: []` so live production traffic is unaffected.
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

### Honest Assessment

Adding playbook and close-check prompt rules **regressed** `#844` decision-card accuracy by **`-17.78 pts`** (`paired_se=7.50 pts`, `min_detectable_lift=15.00 pts`, `beats_noise=False`, statistically negative at `-2.37 * SE`). Per P18 and acceptance criterion 2, **P10 stays `Planned`** and is NOT promoted to `Proven`; verbose playbook checklists hurt concise option-selection on the `#844` card distribution.
