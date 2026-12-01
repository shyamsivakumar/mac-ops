# MO-1384 · Allow explicit payload modelSelection for rca/research/chore in coordq

## Baseline red (on origin/main `1a6097d4`)
- `coordq.with_model({"taskType": "rca", "modelSelection": {"instanceId": "morph", "model": "morph-dsv41flash"}})` refused with:
  `refused: taskType 'rca' runs on a model from the build list, but the payload names {'instanceId': 'morph', 'model': 'morph-dsv41flash'}`.

## Round 1 -> Round 2 (Astra gate findings on `191f3cd7`)
1. Checked unfiltered active blocks via `model_list.blocked_identities(table=None)` in both `with_model` and `rebalance_launch_args` so blocks on out-of-list explicit models (e.g. `morph:morph-dsv41flash`) are enforced; tested against a real temp `blocked.json` file without mocking `blocked_identities`.
2. Rejected `task/*` model names in `explicit_model_ok` so non-router instances like `morph:task/bogus` cannot bypass router route validation.
3. Replaced truthy `if not resolved.get("modelSelection"):` with `if "modelSelection" not in resolved or resolved["modelSelection"] is None:` so malformed empty values (`{}`, `""`, `[]`) are refused rather than silently treated as omitted.

## Verification
- `python3 -m unittest -v tests.test_coordq_explicit_model_proof tests.test_orb_amp_model_resolution_proof` -> 16/16 OK (0.056s)
- `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1384/check-proof.md` -> see `evidence/MO-1384/check-proof.md`.
