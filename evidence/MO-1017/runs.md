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
