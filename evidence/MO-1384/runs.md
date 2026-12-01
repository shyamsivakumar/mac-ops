# MO-1384 Runs

## Summary
- Added `EXPLICIT_MODEL_TASK_TYPES = ("rca", "research", "chore")` and `explicit_model_ok()` in `coordinator/bin/coordq`.
- Updated `with_model()` so explicit out-of-list `modelSelection` payloads for `rca`, `research`, and `chore` are accepted when well-formed, not `router` or `openai-api`, Amp-compatible (on orb-enabled repos), and unblocked (or deferred at enqueue).
- Updated `rebalance_launch_args()` to preserve unblocked explicit selections while rerouting blocked explicit selections instead of dispatching into a blocked provider.
- Kept strict list validation intact for `standard`, `fix`, `review`, `panel`, `ui`, `risky`, `design`, etc.

## Proof Run
- `python3 -m unittest tests.test_coordq_explicit_model_proof`: verified explicit model acceptance for `rca`/`research`/`chore`, strict refusal for other task types, safety/block/Amp guards, and `rebalance_launch_args` preservation/rerouting.
- Full fast check recorded in `evidence/MO-1384/check-proof.md`.
