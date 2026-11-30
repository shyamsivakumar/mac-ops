# MO-1285 / #1011 · Ablation P12 (Separate-Vendor Gate and 3-Round Cap)

- **Config registration**: `coordinator/config/factory.json` registers `p12_vendor_gate_cap_ablation` (`coordinator/bin/models.py`, `coordinator/overnight/lane_driver.py`) while keeping `experiments: []` so live production traffic is unaffected.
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

### Honest Assessment

Directionally positive (`+5.19 pts`, winning 4/5 repeats and tying 1/5), but below the `2 * paired_se` noise band (`8.43 pts`, `beats_noise=False`). Per P18 and acceptance criterion 2, **P12 stays `Planned`** rather than being promoted to `Proven`.
