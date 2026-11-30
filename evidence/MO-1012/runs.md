# MO-1286 / #1012 · Ablation P13 (Code Mode and Durable Inbox)

- **Config registration**: `coordinator/config/factory.json` registers `p13_codemode_inbox_ablation` (`coordinator/bin/journal.py`, `coordinator/pi/extensions/coordinator.ts`) while keeping `experiments: []` so live production traffic is unaffected.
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

### Honest Assessment

Directionally positive (`+5.93 pts`, winning 3/5 repeats and tying 2/5), but below the `2 * paired_se` noise band (`9.50 pts`, `beats_noise=False`). Per P18 and acceptance criterion 2, **P13 stays `Planned`** rather than being promoted to `Proven`.
