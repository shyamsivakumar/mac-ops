# MO-1283 / #1009 · Ablation P2 (Sandbox and Permission Rules)

- **Config registration**: `coordinator/config/factory.json` registers `p2_sandbox_ablation` (`runtime/agents/deny-merge-guard.py`, `coordinator/pi/extensions/coordinator.ts`) while keeping `experiments: []` so live production traffic is unaffected.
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

### Honest Assessment

Lift (`-1.48 pts`) does not exceed `2 * paired_se` (`7.97 pts`). Per P18 and acceptance criterion 2, **P2 stays `Planned`**. Note that `#844` scores Shyam's approval preferences on decision cards rather than shell-safety violations; deterministic guard enforcement is separately audited in P3 (`#1013`).
