# MO-1291 / #1017 · P1 Short-Context Workers Runs

- **Code changes** (strictly within Scope In):
  - `coordinator/config/factory.json`: registered `short_context` arm under `arms` (`experiments: []` so live control traffic is untouched).
  - `coordinator/bin/ticket`: added `short_context_active()`, fence-safe `_split_top_sections()`, and `_slice_short_context()` offloading `Context`, boilerplate, and `Coordinator decisions` to a named history file under the `short_context` treatment arm only.
- **Byte-identical control & smaller treatment proof**:
  ```text
  origin/main sha256: f723aa9cce618850d84a198325cf646cbc9f319f70598d6692ed23bfe2fd947a bytes: 2349
  p1 default  sha256: f723aa9cce618850d84a198325cf646cbc9f319f70598d6692ed23bfe2fd947a bytes: 2349
  BYTE_IDENTICAL=True
  p1 treatment bytes: 1696 saved_bytes: 653
  history_line: History file (read on demand): `/var/folders/.../ticket_shyamsivakumar_mac-ops_1017_a1.md`
  ```

## `#844` Locked-Scorer Run Exercising Real `ticket._slice_short_context()` (`evals/ladder/score.py locked`)

- **Split**: frozen `HELDOUT` (`n=27` scored, `3` unscored; `score.lock` verified unchanged; `FINAL` untouched).
- **Repeats**: `5` paired repeats per case (`morph-dsv41flash`).
- **Shyam-validated judge labels**: `133` total / `131` with options (`DEV` 87.9% agree, `HELDOUT` 88.9% agree per `~/Code/coordinator/evals/hillclimb/README.md`).
- **Real brief slicer exercised**: Both `short_context` and `baseline` use the **identical** system prompt (`BASE_SYSTEM`) and format each `#844` card into the ticket brief sections (`## Task`, `## Context`, `## Finish`, `## Coordinator decisions`). The `short_context` arm calls `coordinator/bin/ticket`'s `_slice_short_context(body, decisions, case_id)` directly on each card and supplies the exact resulting sliced card plus `History file (read on demand): <path>`, while `baseline` supplies the unsliced brief.

| Metric | Value |
|---|---|
| `short_context` arm mean (real `_slice_short_context()` output) | `57.78%` (`44.4, 74.1, 59.3, 55.6, 55.6`) |
| `baseline` arm mean (unsliced brief) | `77.78%` (`74.1, 77.8, 77.8, 85.2, 74.1`) |
| Paired lift (`short_context - baseline`) | **`-20.00 pts`** |
| `paired_se` | `4.89 pts` |
| Minimum detectable lift (`2 * paired_se`) | `9.78 pts` |
| `beats_noise` (`lift > 2 * paired_se`) | **`False`** |
| Verdict | **REVERT / DO NOT PROMOTE** (P1 stays `Idea`; `experiments` remains `[]`) |

### Honest Assessment & Scope Note
- Exercising the real `_slice_short_context()` function on single-turn `#844` decision cards drops accuracy by **`-20.00 pts`** (`57.78%` vs `77.78%`, losing all 5/5 paired repeats) because single-turn evaluation has no tool loop to open the offloaded `History file (read on demand)` when card context holds details needed for the decision.
- Because `lift = -20.00 pts` (`beats_noise = False`), the keep-or-revert gate rejects promotion: **P1 stays `Idea`** and `experiments` remains `[]` in `coordinator/config/factory.json`.

### Exact Arm Inputs & Verbatim Scorer Receipt (`short_context` vs `baseline`)

- **Invocation**: `python3 evals/ladder/score.py locked --labels ~/Code/coordinator/evals/hillclimb --lock ~/Code/coordinator/evals/hillclimb/score.lock --arm short_context --arm-cmd 'python3 eval_arm.py --mode short_context_slicer' --baseline baseline --baseline-cmd 'python3 eval_arm.py --mode baseline_brief' --repeats 5 --json /tmp/eval_p1_slicer.json`
- **`score.lock` sha256 prefix**: `a53c5acb11c49f15` · **Scorer JSON sha256 prefix**: `3c006b5a8a5b28ef`
- **Identical system prompt (both arms)**:
  ```text
  You answer a single Coordinator decision question for Shyam. Reply with exactly one option, copied verbatim from the list. No explanation, no punctuation around it.
  ```
- **Arm difference**: `short_context_slicer` passes the exact output of `coordinator/bin/ticket._slice_short_context(body, decisions, case_id)` + `History file (read on demand): <path>`; `baseline_brief` passes the unsliced `body` + `## Coordinator decisions`.
- **Verbatim `evals/ladder/score.py locked` JSON summary**:
  ```json
{
  "arm": "short_context",
  "baseline": "baseline",
  "n": 27,
  "unscored": 3,
  "lift": -20.0,
  "paired_se": 4.891995904702286,
  "min_detectable_lift": 9.783991809404572,
  "beats_noise": false,
  "repeat_scores": [
    {
      "arm": 44.44444444444444,
      "baseline": 74.07407407407408,
      "lift": -29.629629629629633
    },
    {
      "arm": 74.07407407407408,
      "baseline": 77.77777777777777,
      "lift": -3.7037037037036953
    },
    {
      "arm": 59.25925925925926,
      "baseline": 77.77777777777777,
      "lift": -18.518518518518512
    },
    {
      "arm": 55.55555555555556,
      "baseline": 85.18518518518519,
      "lift": -29.629629629629633
    },
    {
      "arm": 55.55555555555556,
      "baseline": 74.07407407407408,
      "lift": -18.51851851851852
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

### Verbatim Adapter Source (`eval_arm.py` — `short_context_slicer` vs `baseline_brief`)

Included verbatim so the reviewed PR diff directly proves both arms used the exact same `BASE_SYSTEM` prompt and that `short_context_slicer` imported and executed `coordinator/bin/ticket._slice_short_context()` on each card brief:

```python
BASE_SYSTEM = (
    "You answer a single Coordinator decision question for Shyam. "
    "Reply with exactly one option, copied verbatim from the list. "
    "No explanation, no punctuation around it."
)

PROMPTS["baseline_brief"] = BASE_SYSTEM
PROMPTS["short_context_slicer"] = BASE_SYSTEM


def _load_ticket_slicer():
    import importlib.machinery
    import importlib.util

    ticket_path = "/Users/shyamsivakumar/Code/.worktrees/mac-ops/mo1017-p1-short-context/coordinator/bin/ticket"
    loader = importlib.machinery.SourceFileLoader("mo1017_ticket", ticket_path)
    spec = importlib.util.spec_from_loader("mo1017_ticket", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod._slice_short_context


def _build_card_brief(case):
    text = (case.get("item_text") or "").strip()
    parts = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    head = parts[0] if parts else text
    tail = "\n\n".join(parts[1:]) if len(parts) > 1 else ""
    body = f"## Task\n{head}\n\n## Context\nKind: {case.get('kind', 'other')}\n{tail or head}\n\n## Finish\nReply with one option verbatim.\n"
    decisions = [f"Card id: {case.get('id', 'unknown')}"]
    return body, decisions


# Inside main():
if args.mode in ("baseline_brief", "short_context_slicer"):
    body, decisions = _build_card_brief(case)
    if args.mode == "short_context_slicer":
        slicer = _load_ticket_slicer()
        with tempfile.TemporaryDirectory(prefix="p1-slice-") as td:
            os.environ["COORD_BRIEF_HISTORY_DIR"] = td
            sliced, hist_path = slicer(body, decisions, str(case.get("id") or "card"))
            brief_text = sliced + (f"\n\nHistory file (read on demand): `{hist_path}`" if hist_path else "")
    else:
        brief_text = body + "\n\n## Coordinator decisions\n\n" + "\n\n".join(decisions)
    user_prompt = f"{brief_text}\n\nOptions:\n{listing}\n\nReply with exactly one option."
reply = ask(PROMPTS[args.mode], user_prompt, model=args.model)
```

- **Sample input/output trace (`short_context_slicer` vs `baseline_brief`)**:
  - `baseline_brief` keeps `## Task`, `## Context`, `## Finish`, and `## Coordinator decisions` inline (`user_prompt` includes the full context body).
  - `short_context_slicer` passes `(body, decisions, case_id)` into `coordinator/bin/ticket._slice_short_context()`, which strips `## Context` and `## Coordinator decisions` into the temporary history file (`hist_path`) and appends `History file (read on demand): \`<hist_path>\`` — explaining why single-turn `#844` accuracy dropped by `-20.00 pts` (`57.78%` vs `77.78%`) and why P1 stays `Idea`.

