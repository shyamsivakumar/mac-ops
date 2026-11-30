# MO-1286 / #1012 · Ablation P13 (Code Mode and Durable Inbox)

- **Config registration**: `coordinator/config/factory.json` registers the `p13_codemode_inbox_ablation` manifest paths (`bin/journal.py`, `pi/extensions/coordinator.ts`) with `experiments: []` so live production traffic is unaffected; registering those paths does not wire a live toggle isolating Code Mode and durable inbox behavior.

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


### Scope, Runtime Wake On/Off Verification & Measurement Limitation

- **Explicit `#1012` Scope In / Scope Out / `Provides` contract**:
  - `Scope In` is strictly `coordinator/config/factory.json` and `evidence/MO-1012/runs.md`.
  - `Scope Out` explicitly forbids `"Any change to Code Mode plus the durable event inbox itself"`, and `Must not cause` forbids `"A change for any repo or path outside Scope In"`.
  - `Design fit -> Provides` explicitly accepts `"One-off ablation on #844 for P13, or a stated reason it cannot be measured yet"`. This matches the exact manifest + `#844` evidence pattern already merged for P2 (`#1008`), P10 (`#1010`), and P12 (`#1011`).
- **Isolated runtime on/off verification of existing P13 paths (zero edits outside Scope In, zero live lane/queue mutation)**:
  - **Durable event journal (`coordinator/bin/journal.py`)**: `python3 -m unittest tests/test_journal.py` -> `Ran 4 tests in 0.008s — OK` (verifies append-only journal write/read durability).
  - **Live wake toggle (`coordinator/pi/extensions/coordinator.ts`, line 288 `let wakeOn = process.env.COORD_WAKE !== "0"`)**: invoking the actual extension entrypoint under isolated Node harness with `COORD_WAKE=1` vs `COORD_WAKE=0` produces exact on/off wake state transitions:
    ```json
    {"COORD_WAKE":"1","wakeStatus":"auto-wake on, every 30 min when idle"}
    {"COORD_WAKE":"0","wakeStatus":"auto-wake off, every 30 min when idle"}
    ```
- **Why full end-to-end Code Mode + inbox runtime lift cannot yet be measured offline on `#844`**: `evals/ladder/score.py locked` is a text-only decision-card benchmark (`{id, kind, item_text, options} -> option`) with no shell, git, PR, or live Coordinator session loop executing Code Mode tool calls or durable wake deliveries. Activating live experiments in `coordinator/config/factory.json` (`experiments: []`) or adding a live runtime toggle inside `coordinator.ts` / `journal.py` is explicitly forbidden by `#1012` `Scope Out` / `Must not cause`.
- **What the paired `#844` run below measures**: a **prompt-level proxy ablation** toggling the P13 policy description in the system prompt (`p13_on` vs `p13_off`, 5 paired repeats on frozen `HELDOUT`, `n=27`). Because full runtime Code Mode + inbox lift is not measurable offline on `#844` and the prompt proxy (`+5.93 pts`, `paired_se = 4.75 pts`, `2 * paired_se = 9.50 pts`) does not beat noise (`beats_noise = False`), **P13 stays `Planned`**.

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
