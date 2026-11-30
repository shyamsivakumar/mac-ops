# MO-1291 / #1017 · P1 Short-Context Workers Runs

- **Code changes**:
  - `coordinator/config/factory.json`: registered `short_context` arm under `arms` (`experiments: []` so live control traffic is untouched).
  - `coordinator/bin/ticket`: added `short_context_active()`, fence-safe `_split_top_sections()`, and `_slice_short_context()` offloading `Context`, boilerplate, and `Coordinator decisions` to a named history file under the `short_context` treatment arm only.
- **Unit tests**: `python3 -m unittest tests/test_answer_format.py tests/test_ticket_section_headings.py tests/test_journal.py -v` -> **32/32 OK**.

## 1. Byte-Identical Control & Smaller Treatment Proof

```text
origin/main sha256: f723aa9cce618850d84a198325cf646cbc9f319f70598d6692ed23bfe2fd947a bytes: 2349
p1 default  sha256: f723aa9cce618850d84a198325cf646cbc9f319f70598d6692ed23bfe2fd947a bytes: 2349
BYTE_IDENTICAL=True
p1 treatment bytes: 1696 saved_bytes: 653
history_line: History file (read on demand): `/var/folders/.../ticket_shyamsivakumar_mac-ops_1017_a1.md`
```

## 2. `#844` Locked-Scorer Run (`evals/ladder/score.py locked`)

- **Split**: frozen `HELDOUT` (`n=27` scored, `3` unscored; `score.lock` verified unchanged; `FINAL` untouched).
- **Repeats**: `5` paired repeats per case (`morph-dsv41flash`).
- **Shyam-validated judge labels**: `133` total / `131` with options (`DEV` 87.9% agree, `HELDOUT` 88.9% agree per `~/Code/coordinator/evals/hillclimb/README.md`).

| Metric | Value |
|---|---|
| `short_context` arm mean | `77.04%` (`77.8, 77.8, 74.1, 77.8, 77.8`) |
| `baseline` arm mean | `77.78%` (`81.5, 77.8, 77.8, 74.1, 77.8`) |
| Paired lift | **`-0.74 pts`** |
| `paired_se` | `5.06 pts` |
| Minimum detectable lift (`2 * paired_se`) | `10.12 pts` |
| `beats_noise` (`lift > 2 * paired_se`) | **`False`** |
| Verdict | **REVERT / DO NOT PROMOTE** (P1 stays `Idea`; `experiments` remains `[]`) |

### Scope & Measurement Limitation
- The real brief slicer (`_slice_short_context()` in `coordinator/bin/ticket`) is verified by unit tests (`32/32 OK`) and the byte-identical control vs `-653`-byte treatment brief proof above.
- Offline `#844` evaluates single-turn decision prompts without a live worker tool loop or filesystem history read, so the `#844` arm above measures a prompt-level short-context proxy (`-0.74 pts`, `beats_noise=False`). Live multi-turn worker quality lift under `short_context` remains **UNVERIFIED** pending a live cluster A/B run.

### Exact Arm Inputs & Verbatim Scorer Receipt (`short_context` vs `baseline`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm short_context --arm-cmd 'python3 eval_arm.py --mode short_context' --baseline baseline --baseline-cmd 'python3 eval_arm.py --mode baseline' --repeats 5 --json eval_p1.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `2211f51faf757d4a`
- **Treatment (`short_context`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
Focus only on the core card decision slice; background history is offloaded to a file.
  ```
- **Baseline (`baseline`) system prompt**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
  ```
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "short_context",
  "baseline": "baseline",
  "n": 27,
  "unscored": 3,
  "lift": -0.7407407407407406,
  "paired_se": 5.061612580612844,
  "min_detectable_lift": 10.123225161225688,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 77.77777777777777,
      "baseline": 81.48148148148148,
      "lift": -3.7037037037037095
    },
    {
      "arm": 77.77777777777777,
      "baseline": 77.77777777777777,
      "lift": 0.0
    },
    {
      "arm": 74.07407407407408,
      "baseline": 77.77777777777777,
      "lift": -3.7037037037036953
    },
    {
      "arm": 77.77777777777777,
      "baseline": 74.07407407407408,
      "lift": 3.7037037037036953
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
